"""Linear API token resolution.

A token is found once per refresh, in a fixed order:

1. ``LINEAR_API_KEY`` / ``LINEAR_TOKEN`` in the environment.
2. The installed Linear CLI's ``Authorization`` header: ``linear auth token
   --header``, run non-interactively with a timeout. Its value works for both a
   personal API key and a Bearer OAuth token. A missing, blank, failing, or
   timed-out CLI falls through to the file.
3. A token file: ``LINEAR_API_KEY_FILE`` when set, else ``~/.config/linear/api_key``.

A credential Linear rejects (401/403) is remembered in memory and skipped by
later resolves when a lower-priority source is available.

The CLI and file are not conveniences. AoE fixes the daemon's environment when
the daemon starts and hands that copy to every plugin worker, so a worker
inherits the environment of whatever shell launched AoE, once. When that shell
is an SSH session, a platform credential store that needs interaction cannot be
read at all: on macOS ``security find-generic-password -w`` fails with
``errSecInteractionNotAllowed`` and prints nothing, so the daemon starts with
no token and every worker after it inherits the absence, with no way to correct
it short of restarting the daemon. Asking the Linear CLI and reading a file the
user owns are the same answer ``gh auth token`` gives from
``~/.config/gh/hosts.yml``, and both are read on every refresh, so a rejected
key can be replaced or re-authenticated without a restart. A key taken from the
environment cannot be: the daemon fixes its environment when it starts.

The plugin still never writes, caches, or logs a token: the CLI output is only
parsed, the file is read, and the result is held only for the request that
needed it.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from subprocess import DEVNULL, CompletedProcess, TimeoutExpired, run

TOKEN_ENV_VARS = ("LINEAR_API_KEY", "LINEAR_TOKEN")
KEY_FILE_ENV_VAR = "LINEAR_API_KEY_FILE"
DEFAULT_KEY_FILE = "~/.config/linear/api_key"
CLI_TIMEOUT_SECONDS = 5.0

_rejected_lock = threading.Lock()
_rejected_tokens: set[str] = set()


def token_fingerprint(token: str) -> str:
    """Return a stable, non-secret identifier for a credential."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def note_auth_rejected(token: str) -> None:
    """Remember that Linear rejected a credential so later resolves can try the next source."""
    with _rejected_lock:
        _rejected_tokens.add(token_fingerprint(token))


def _is_rejected(token: str) -> bool:
    fingerprint = token_fingerprint(token)
    with _rejected_lock:
        return fingerprint in _rejected_tokens


# A token is a single short line, so the head of the file is enough to find it
# and a mistake such as a binary blob at that path stays cheap to read.
_MAX_HEAD_BYTES = 4096


def _clean(value: str | None) -> str | None:
    """Return the token without surrounding whitespace, or None when it is empty."""
    if value is None:
        return None
    token = value.strip()
    return token or None


def token_file(source: Mapping[str, str]) -> Path:
    """Return the token file to read.

    ``LINEAR_API_KEY_FILE`` is an override: setting it selects that path and
    suppresses the default rather than being tried ahead of it.

    An override naming an unresolvable home (``~nosuchuser/key``) raises
    ``RuntimeError`` from ``expanduser()``. ``resolve_token()`` turns that into
    an absent token; a caller that must not fail should go through it.
    """
    return Path(source.get(KEY_FILE_ENV_VAR) or DEFAULT_KEY_FILE).expanduser()


def _read_token_file(path: Path) -> str | None:
    """Return the file's first non-blank line as a token, or None when there is none.

    Only the head of the file is read, and a decoding failure counts as no token.
    This runs before the callers' Linear error handling, so raising here would
    turn a malformed file into a failed status request and a refresh that never
    publishes a snapshot.

    The head is split with ``splitlines()`` rather than read with ``readline()``,
    so a file saved with bare carriage returns still yields its token instead of
    one value with a stray CR inside it. Leading blank lines are skipped. The
    first line is decoded with ``utf-8-sig`` to drop a byte-order mark, which
    ``strip()`` leaves in place and Linear then rejects.
    """
    try:
        with path.open("rb") as handle:
            head = handle.read(_MAX_HEAD_BYTES)
    except OSError:
        return None
    for index, line in enumerate(head.splitlines()):
        try:
            token = _clean(line.decode("utf-8-sig" if index == 0 else "utf-8"))
        except UnicodeDecodeError:
            return None
        if token is not None:
            return token
    return None


def _run_linear_cli() -> CompletedProcess[bytes]:
    """Run ``linear auth token --header`` without a terminal so it cannot prompt."""
    return run(
        ["linear", "auth", "token", "--header"],
        stdin=DEVNULL,
        capture_output=True,
        timeout=CLI_TIMEOUT_SECONDS,
        check=False,
    )


def _parse_authorization_header(output: str) -> str | None:
    """Extract a printable ASCII Authorization value, or None when malformed."""
    for line in output.splitlines():
        cleaned = _clean(line)
        if cleaned is None:
            continue
        name, separator, value = cleaned.partition(":")
        if not separator or name.strip().lower() != "authorization":
            return None
        token = _clean(value)
        if token is None or not token.isascii() or not token.isprintable():
            return None
        return token
    return None


def _linear_cli_token() -> str | None:
    """Return the installed Linear CLI's token, or None when it is unavailable.

    The CLI prints an ``Authorization: <value>`` header for both personal API
    keys and OAuth access tokens; the value is what the client sends. A missing
    binary, timeout, non-zero exit, undecodable output, or malformed output all
    count as no token so resolution can fall through to the file. Output is
    parsed only, never logged.
    """
    try:
        result = _run_linear_cli()
    except (OSError, TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        output = result.stdout.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    return _parse_authorization_header(output)


def resolve_token(env: Mapping[str, str] | None = None) -> str | None:
    """Return the Linear token; LINEAR_TOKEN is an alternate env var name.

    A credential that Linear rejected in this worker is skipped when a later
    source can supply a usable token, so a file-backed operator recovers after
    one failed refresh without restarting. When no alternative remains, the
    first candidate is returned so the caller still reports the rejection.
    """
    source = os.environ if env is None else env
    rejected: list[str] = []
    for key in TOKEN_ENV_VARS:
        token = _clean(source.get(key))
        if token is None:
            continue
        if not _is_rejected(token):
            return token
        rejected.append(token)
    token = _linear_cli_token()
    if token is not None:
        if not _is_rejected(token):
            return token
        rejected.append(token)
    try:
        file_token = _read_token_file(token_file(source))
    except RuntimeError:
        file_token = None
    if file_token is not None:
        if not _is_rejected(file_token):
            return file_token
        rejected.append(file_token)
    return rejected[0] if rejected else None
