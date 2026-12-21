from __future__ import annotations

import subprocess
from pathlib import Path

import httpx
import pytest

from aoe_linear_plugin import auth
from aoe_linear_plugin.auth import CLI_TIMEOUT_SECONDS, resolve_token, token_file
from aoe_linear_plugin.client import LinearClient
from aoe_linear_plugin.errors import LinearAuthError


def _key_file(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "api_key"
    path.write_text(content, encoding="utf-8")
    return path


def _completed(returncode: int = 0, stdout: bytes = b"") -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(["linear", "auth", "token"], returncode, stdout=stdout, stderr=b"")


def _stub_cli(monkeypatch, respond):
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return respond(*args, **kwargs)

    monkeypatch.setattr(auth, "run", record)
    return calls


def test_cli_token_is_resolved_when_the_environment_has_none(monkeypatch) -> None:
    calls = _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"Authorization: cli-token\n"))
    assert resolve_token({}) == "cli-token"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (["linear", "auth", "token", "--header"],)
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] == CLI_TIMEOUT_SECONDS
    assert kwargs["capture_output"] is True
    assert kwargs["check"] is False


def test_cli_bearer_header_is_preserved(monkeypatch) -> None:
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"authorization:   Bearer oauth-token  \n"))
    assert resolve_token({}) == "Bearer oauth-token"


def test_cli_token_beats_the_token_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"Authorization: cli-token\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "cli-token"


def test_environment_beats_the_cli(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    calls = _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"Authorization: cli-token\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path), "LINEAR_API_KEY": "env-token"}) == "env-token"
    assert calls == []


def test_non_header_cli_output_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"cli-token\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_blank_cli_token_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b" \n\t\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_failing_cli_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(returncode=1, stdout=b"Authorization: cli-token\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_missing_cli_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")

    def missing(*_args, **_kwargs):
        raise FileNotFoundError

    _stub_cli(monkeypatch, missing)
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_timed_out_cli_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")

    def timed_out(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(["linear", "auth", "token"], CLI_TIMEOUT_SECONDS)

    _stub_cli(monkeypatch, timed_out)
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_undecodable_cli_output_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"\xff\xfe"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_non_ascii_cli_token_falls_back_to_the_file(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout="Authorization: cli-töken\n".encode()))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_rejected_cli_token_falls_back_to_the_file_on_the_next_resolve(monkeypatch, tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    _stub_cli(monkeypatch, lambda *_a, **_k: _completed(stdout=b"Authorization: cli-token\n"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "cli-token"
    with (
        LinearClient("cli-token", transport=httpx.MockTransport(lambda _: httpx.Response(401))) as client,
        pytest.raises(LinearAuthError),
    ):
        client.execute("query { viewer { id } }")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_token_file_is_read_when_the_environment_has_none(tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_environment_beats_the_token_file(tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path), "LINEAR_API_KEY": "env-token"}) == "env-token"
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path), "LINEAR_TOKEN": "alias-token"}) == "alias-token"


def test_a_blank_environment_value_falls_through_to_the_file(tmp_path: Path) -> None:
    path = _key_file(tmp_path, "file-token\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path), "LINEAR_API_KEY": "   "}) == "file-token"


def test_a_blank_or_missing_file_resolves_to_no_token(tmp_path: Path) -> None:
    assert resolve_token({"LINEAR_API_KEY_FILE": str(_key_file(tmp_path, "\n \n"))}) is None
    assert resolve_token({"LINEAR_API_KEY_FILE": str(tmp_path / "absent")}) is None
    # A directory at that path is unreadable rather than fatal.
    assert resolve_token({"LINEAR_API_KEY_FILE": str(tmp_path)}) is None


def test_only_the_first_line_is_used_as_the_token(tmp_path: Path) -> None:
    path = _key_file(tmp_path, "  first-token  \nsecond line\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "first-token"


def test_leading_blank_lines_are_skipped(tmp_path: Path) -> None:
    """A file that starts with a blank line still yields its token."""
    assert resolve_token({"LINEAR_API_KEY_FILE": str(_key_file(tmp_path, "\n  \ntok\n"))}) == "tok"


def test_a_valid_first_line_survives_undecodable_later_bytes(tmp_path: Path) -> None:
    """Undecodable bytes after the token are never read, so they cannot raise."""
    path = tmp_path / "api_key"
    path.write_bytes(b"file-token\n\xff\xfe\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_an_undecodable_first_line_resolves_to_no_token(tmp_path: Path) -> None:
    """A UTF-16 or invalid-UTF-8 file is an absent token, not an exception."""
    path = tmp_path / "api_key"
    path.write_bytes("utf16-token\n".encode("utf-16"))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) is None


def test_carriage_returns_also_end_the_first_line(tmp_path: Path) -> None:
    """A file saved with bare CR separators still yields just its token."""
    path = tmp_path / "api_key"
    path.write_bytes(b"file-token\rsecond line\r")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_carriage_return_before_undecodable_bytes_keeps_the_token(tmp_path: Path) -> None:
    """The CR ends the line, so the undecodable bytes after it are never read."""
    path = tmp_path / "api_key"
    path.write_bytes(b"file-token\r\xff")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_a_byte_order_mark_is_not_part_of_the_token(tmp_path: Path) -> None:
    """A key file edited on Windows must not carry U+FEFF into the header."""
    path = tmp_path / "api_key"
    path.write_bytes(b"\xef\xbb\xbffile-token\n")
    assert resolve_token({"LINEAR_API_KEY_FILE": str(path)}) == "file-token"


def test_reading_the_file_is_bounded(tmp_path: Path) -> None:
    """A path holding one huge line is read for its head, not to the end."""
    path = tmp_path / "api_key"
    path.write_bytes(b"a" * 10000)
    token = resolve_token({"LINEAR_API_KEY_FILE": str(path)})
    assert token is not None
    assert len(token) == 4096


def test_an_unresolvable_home_in_the_override_resolves_to_no_token() -> None:
    """expanduser() raises for a mistyped ``~user``; resolution must not."""
    assert resolve_token({"LINEAR_API_KEY_FILE": "~aoe-no-such-user-override/key"}) is None


def test_the_override_does_not_fall_through_to_the_default(monkeypatch, tmp_path: Path) -> None:
    """LINEAR_API_KEY_FILE selects a path; the default is not tried after it."""
    default = tmp_path / "default"
    default.write_text("home-token\n", encoding="utf-8")
    monkeypatch.setattr("aoe_linear_plugin.auth.DEFAULT_KEY_FILE", str(default))
    assert resolve_token({"LINEAR_API_KEY_FILE": str(tmp_path / "absent")}) is None
    assert resolve_token({}) == "home-token"


def test_the_default_file_lives_under_the_config_dir(monkeypatch, tmp_path: Path) -> None:
    """The documented default, which a daemon-started worker reads with no env at all."""
    monkeypatch.setattr("aoe_linear_plugin.auth.DEFAULT_KEY_FILE", "~/.config/linear/api_key")
    monkeypatch.setenv("HOME", str(tmp_path))
    default = tmp_path / ".config" / "linear" / "api_key"
    assert token_file({}) == default
    default.parent.mkdir(parents=True)
    default.write_text("home-token\n", encoding="utf-8")
    assert resolve_token({}) == "home-token"
