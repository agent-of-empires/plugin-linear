from __future__ import annotations

import io
import itertools
import json
import os
import selectors
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

from aoe_linear_plugin import main as worker
from aoe_linear_plugin.client import LinearClient
from aoe_linear_plugin.main import Runtime
from aoe_linear_plugin.uistate import PANE_SLOT


def test_worker_status_request_returns_actionable_auth_error(tmp_path: Path, monkeypatch) -> None:
    subprocess.run(["git", "init", "-b", "ENG-9-fix", str(tmp_path)], check=True, capture_output=True)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    params = {"args": {"path": str(tmp_path)}}
    runtime.handle({"jsonrpc": "2.0", "id": 8, "method": "linear.status", "params": params})
    message = json.loads(output.getvalue())
    assert message["id"] == 8
    assert message["result"]["error"]["kind"] == "auth"
    assert "LINEAR_API_KEY" in message["result"]["error"]["hint"]
    assert message["result"]["branch"] == "ENG-9-fix"


def _worker_environment(tmp_path: Path) -> dict[str, str]:
    token_vars = {"LINEAR_API_KEY", "LINEAR_TOKEN", "LINEAR_API_KEY_FILE"}
    environment = {key: value for key, value in os.environ.items() if key not in token_vars}
    # The child is a fresh interpreter, so the fixture's patched default path does not
    # reach it; an absent override keeps it off the developer's real ~/.config key too.
    environment["LINEAR_API_KEY_FILE"] = str(tmp_path / "absent-api-key")
    # The child does not inherit the autouse test fixture, so put a failing `linear`
    # stub first on PATH and keep any real installed CLI out of reach.
    bin_dir = tmp_path / "test-bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "linear"
    stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    environment["PATH"] = f"{bin_dir}{os.pathsep}{environment.get('PATH', '')}"
    return environment


def test_worker_host_smoke_answers_startup_rpcs_and_status(tmp_path: Path) -> None:
    """Stream against the real worker so startup replies cannot be dropped as an input race."""
    subprocess.run(["git", "init", "-b", "ENG-8-fix", str(tmp_path)], check=True, capture_output=True)
    environment = _worker_environment(tmp_path)
    output = []
    with (
        subprocess.Popen(
            [sys.executable, "-m", "aoe_linear_plugin.main"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=environment,
        ) as process,
        selectors.DefaultSelector() as selector,
    ):
        assert process.stdin is not None
        assert process.stdout is not None
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            for message in (
                {"jsonrpc": "2.0", "id": 41, "method": "linear.refresh"},
                {"jsonrpc": "2.0", "id": 43, "method": "linear.status", "params": {"args": "oops"}},
            ):
                process.stdin.write((json.dumps(message) + "\n").encode())
            process.stdin.flush()
            for _ in range(100):
                assert selector.select(timeout=10), "Worker stopped responding"
                message = json.loads(process.stdout.readline())
                output.append(message)
                method = message.get("method")
                if method == "config.get":
                    key = message["params"]["key"]
                    value = {"ui_refresh_secs": 0, "ignore_submodules": True, "show_priority": True}.get(key, "")
                    result = {"value": value}
                elif method == "sessions.list":
                    result = {"sessions": [{"id": "s1", "project_path": str(tmp_path)}]}
                elif method == "suggestions.sources":
                    result = {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}
                elif method == "suggestions.set":
                    result = {"ok": True, "accepted": 0, "dropped": 0}
                else:
                    if {41, 42, 43} <= {item.get("id") for item in output} and any(
                        item.get("method") == "ui.state.set" and item["params"]["slot"] == "pane" for item in output
                    ):
                        break
                    continue
                response = {"jsonrpc": "2.0", "id": message["id"], "result": result}
                process.stdin.write((json.dumps(response) + "\n").encode())
                if method == "sessions.list":
                    process.stdin.write(
                        (
                            json.dumps(
                                {
                                    "jsonrpc": "2.0",
                                    "id": 42,
                                    "method": "linear.status",
                                    "params": {"args": {"path": str(tmp_path)}},
                                }
                            )
                            + "\n"
                        ).encode()
                    )
                process.stdin.flush()
            else:
                pytest.fail("Worker did not finish startup and status requests")
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        assert process.returncode == 0
    status = next(message["result"] for message in output if message.get("id") == 42)
    assert status["branch"] == "ENG-8-fix"
    assert status["error"]["kind"] == "auth"
    assert next(message["result"] for message in output if message.get("id") == 41) == {"accepted": True}
    assert next(message["error"] for message in output if message.get("id") == 43)["data"]["kind"] == "internal_error"
    assert any(message.get("method") == "ui.state.set" for message in output)


def test_manual_refresh_repaints_all_active_session_panes(monkeypatch) -> None:
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    sessions = [{"id": "s1", "project_path": ""}, {"id": "s2", "project_path": ""}]
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    monkeypatch.setattr(runtime, "call_host", lambda *_args, **_kwargs: {"sessions": sessions})

    runtime.handle({"jsonrpc": "2.0", "id": 9, "method": "linear.refresh", "params": {"session_id": "s1"}})
    assert runtime.refresh_due is True
    runtime._scheduled_refresh()

    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    panes = [
        message["params"]
        for message in messages
        if message.get("method") == "ui.state.set" and message["params"]["slot"] == PANE_SLOT[0]
    ]
    assert {pane["session_id"] for pane in panes} == {"s1", "s2"}


def test_snoozed_session_keeps_row_status_when_opted_in(tmp_path: Path, monkeypatch) -> None:
    """Opted in, the TUI keeps a snoozed session as a sunk row, so its Linear status must persist."""
    subprocess.run(["git", "init", "-b", "ENG-7-snoozed", str(tmp_path)], check=True, capture_output=True)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    host_calls = []
    config = {"ui_refresh_secs": 0, "ignore_submodules": True, "show_priority": True, "include_snoozed": True}

    def call_host(method, params, timeout=worker.RPC_TIMEOUT):
        host_calls.append((method, params))
        if method == "config.get":
            return {"value": config.get(params["key"], "")}
        return {"sessions": [{"id": "s1", "project_path": str(tmp_path), "snoozed": True}]}

    monkeypatch.setattr(runtime, "call_host", call_host)
    runtime._configure()
    runtime.refresh()

    exclude = next(params["exclude"] for method, params in host_calls if method == "sessions.list")
    assert exclude == ["archived", "trashed"]
    pushed = [
        message["params"]
        for message in (json.loads(line) for line in output.getvalue().splitlines())
        if message.get("method") == "ui.state.set" and message["params"].get("session_id") == "s1"
    ]
    assert {item["slot"] for item in pushed} == {"row-badge", "pane"}


def test_snoozed_session_row_status_is_opt_in(tmp_path: Path, monkeypatch) -> None:
    """Without the setting, a snoozed session gets no Linear row status even if the host ignores exclude."""
    subprocess.run(["git", "init", "-b", "ENG-7-snoozed", str(tmp_path)], check=True, capture_output=True)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    host_calls = []

    def call_host(method, params, timeout=worker.RPC_TIMEOUT):
        host_calls.append((method, params))
        return {"sessions": [{"id": "s1", "project_path": str(tmp_path), "snoozed": True}]}

    monkeypatch.setattr(runtime, "call_host", call_host)
    runtime.refresh()

    exclude = next(params["exclude"] for method, params in host_calls if method == "sessions.list")
    assert exclude == ["archived", "snoozed", "trashed"]
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert not [message for message in messages if message["params"].get("session_id") == "s1"]


def test_settings_change_notification_reloads_snoozed_setting(tmp_path: Path, monkeypatch) -> None:
    """The host notifies on a settings write, so a toggled include_snoozed must apply without a restart."""
    subprocess.run(["git", "init", "-b", "ENG-7-snoozed", str(tmp_path)], check=True, capture_output=True)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    config = {"ui_refresh_secs": 0, "ignore_submodules": True, "show_priority": True, "include_snoozed": False}
    excludes = []

    def call_host(method, params, timeout=worker.RPC_TIMEOUT):
        if method == "config.get":
            return {"value": config.get(params["key"], ""), "revision": 1}
        excludes.append(params["exclude"])
        return {"sessions": [{"id": "s1", "project_path": str(tmp_path), "snoozed": True}]}

    monkeypatch.setattr(runtime, "call_host", call_host)
    runtime._configure()
    assert runtime.include_snoozed is False
    assert output.getvalue() == ""

    config["include_snoozed"] = True
    runtime.handle(
        {
            "jsonrpc": "2.0",
            "method": worker.SETTINGS_CHANGED,
            "params": {"revision": 2, "changed_keys": ["include_snoozed"]},
        }
    )
    assert runtime.configure_due is True
    assert output.getvalue() == "", "a settings notification must not be answered"

    runtime._apply_settings_change()
    runtime.refresh()

    assert runtime.include_snoozed is True
    assert excludes == [["archived", "trashed"]]
    pushed = [
        message["params"]["slot"]
        for message in (json.loads(line) for line in output.getvalue().splitlines())
        if message.get("method") == "ui.state.set" and message["params"].get("session_id") == "s1"
    ]
    assert set(pushed) == {"row-badge", "pane"}


def test_settings_change_notification_marks_suggestions_due(monkeypatch) -> None:
    """A suggestion scope or state change must republish the queue, not wait for the deadline."""
    runtime = Runtime(stdout=io.StringIO())
    config = {"ui_refresh_secs": 0, "suggestion_up_next_states": "Up Next"}

    def call_host(method, params, timeout=worker.RPC_TIMEOUT):
        return {"value": config.get(params["key"], "")}

    monkeypatch.setattr(runtime, "call_host", call_host)
    runtime._configure()
    runtime.suggestion_refresh_due = False
    runtime.next_suggestion_refresh = float("inf")
    assert runtime.suggestion_settings["suggestion_up_next_states"] == "Up Next"

    config["suggestion_up_next_states"] = "Todo"
    runtime.handle(
        {
            "jsonrpc": "2.0",
            "method": worker.SETTINGS_CHANGED,
            "params": {"revision": 2, "changed_keys": ["suggestion_up_next_states"]},
        }
    )
    runtime._apply_settings_change()

    assert runtime.suggestion_settings["suggestion_up_next_states"] == "Todo"
    assert runtime.suggestion_refresh_due is True


def test_refresh_requested_while_suggestions_are_running_reruns_without_waiting_for_the_deadline(
    monkeypatch,
) -> None:
    """A refresh that arrives during discovery must rerun now, not at the next deadline."""
    runtime = Runtime(stdout=io.StringIO())
    started = threading.Event()
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    monkeypatch.setattr(runtime, "_discover_suggestions", lambda *_args: started.set())
    monkeypatch.setattr(runtime, "_publish_suggestion_items", lambda _items: None)
    runtime.next_suggestion_refresh = float("inf")

    runtime.suggestions_in_flight = True
    runtime.handle({"method": "suggestions.refresh", "params": {}})
    runtime._start_suggestion_refresh()

    assert not started.is_set()
    assert runtime.suggestion_refresh_pending is True
    assert runtime.suggestion_refresh_due is False
    assert runtime.next_suggestion_refresh == float("inf")

    # The discovery result wakes the loop, which reruns instead of sleeping until the deadline.
    runtime.handle({"method": worker.SUGGESTIONS_DONE, "params": {"items": []}})
    runtime._flush_suggestions()

    assert runtime.suggestion_refresh_due is True
    assert runtime.suggestion_refresh_pending is False
    runtime._start_suggestion_refresh()
    assert started.wait(timeout=5)


def test_discovery_started_before_a_scope_change_does_not_replace_the_queue(monkeypatch) -> None:
    """A snapshot paged against superseded settings must keep the last-good queue."""
    runtime = Runtime(stdout=io.StringIO())
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.suggestion_settings = {"suggestion_up_next_states": "Up Next"}
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}})
    monkeypatch.setattr(
        worker.suggestion_data,
        "build_suggestions",
        lambda settings, **_kwargs: [{"id": settings["suggestion_up_next_states"]}],
    )
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)
    runtime._start_suggestion_refresh()
    stale = runtime.inbox.get(timeout=5)

    runtime.suggestion_settings["suggestion_up_next_states"] = "Todo"
    runtime.handle(stale)
    runtime._flush_suggestions()

    assert published == []
    assert runtime.suggestion_refresh_due is True


def test_discovery_whose_session_coverage_changed_does_not_replace_the_queue(monkeypatch) -> None:
    """A snapshot built before a session appeared or vanished is superseded, like a scope change."""
    runtime = Runtime(stdout=io.StringIO())
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}})
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", lambda *_args, **_kwargs: [{"id": "one"}])
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)
    monkeypatch.setattr(runtime, "sessions", list)
    runtime._start_suggestion_refresh()
    stale = runtime.inbox.get(timeout=5)

    # A session for an uncovered issue appeared while the query was paging.
    runtime.snapshot = {"sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}]}
    runtime.handle(stale)
    runtime._flush_suggestions()

    assert published == []
    assert runtime.suggestion_refresh_due is True


def test_session_changed_while_paging_rebuilds_instead_of_publishing(monkeypatch) -> None:
    """The snapshot cannot notice a session that appeared mid-discovery when polling is off."""
    runtime = Runtime(stdout=io.StringIO())
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}})
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", lambda *_args, **_kwargs: [{"id": "one"}])
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)
    monkeypatch.setattr(runtime, "sessions", list)
    runtime._start_suggestion_refresh()
    outcome = runtime.inbox.get(timeout=5)

    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s9"}])
    runtime.handle(outcome)
    runtime._flush_suggestions()

    assert published == []
    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is True


def test_snapshot_matching_current_session_coverage_is_published(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.snapshot = {"sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}]}
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}})
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", lambda *_args, **_kwargs: [{"id": "two"}])
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1"}])
    runtime._start_suggestion_refresh()
    fresh = runtime.inbox.get(timeout=5)

    runtime.handle(fresh)
    runtime._flush_suggestions()

    assert published == [[{"id": "two"}]]
    assert runtime.suggestion_refresh_due is False


def test_suggestion_result_from_another_credential_is_not_published(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}],
        "credential": "credential-a",
    }
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1"}])
    monkeypatch.setattr(runtime, "_host_sessions_changed", lambda _discovered: False)

    def discover(_settings, **kwargs):
        kwargs["credential_out"].append("credential-b")
        return [{"id": "other-viewer-issue"}]

    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", discover)
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)

    runtime._start_suggestion_refresh()
    runtime.handle(runtime.inbox.get(timeout=5))
    runtime._flush_suggestions()

    assert published == []
    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is True


def test_suggestion_result_for_the_snapshot_credential_is_published(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}],
        "credential": "credential-a",
    }
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1"}])
    monkeypatch.setattr(runtime, "_host_sessions_changed", lambda _discovered: False)

    def discover(_settings, **kwargs):
        kwargs["credential_out"].append("credential-a")
        return [{"id": "current-viewer-issue"}]

    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", discover)
    published: list[list[dict[str, object]]] = []
    monkeypatch.setattr(runtime, "_publish_suggestion_items", published.append)

    runtime._start_suggestion_refresh()
    runtime.handle(runtime.inbox.get(timeout=5))
    runtime._flush_suggestions()

    assert published == [[{"id": "current-viewer-issue"}]]


def test_credential_change_during_refresh_marks_the_queue_for_republish(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}],
        "auth": {"present": True},
        "credential": "credential-a",
    }
    monkeypatch.setattr(
        worker.refresh_data,
        "build_snapshot",
        lambda *_args, **_kwargs: {
            "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}],
            "auth": {"present": True},
            "credential": "credential-b",
        },
    )

    runtime.refresh([{"id": "s1"}])

    assert runtime.suggestion_refresh_due is True


def test_session_change_after_publication_marks_the_queue_for_republish(monkeypatch) -> None:
    """A published queue built for other sessions must not survive a session list change."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.published_coverage = frozenset({"ENG-1"})
    snapshot = {
        "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-2"}]}],
        "auth": {"present": True},
    }
    monkeypatch.setattr(worker.refresh_data, "build_snapshot", lambda *_args, **_kwargs: snapshot)

    runtime.refresh([{"id": "s1"}])

    assert runtime.suggestion_refresh_due is True


def test_repeated_coverage_discards_wait_for_the_interval_after_one_retry() -> None:
    """Re-paging Linear for the same superseded coverage on every pass would spin."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {"sessions": [{"session_id": "s1", "issues": []}]}

    runtime._discard_covered_snapshot()

    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is True

    runtime.refresh_due = False
    runtime.suggestion_refresh_due = False
    runtime._discard_covered_snapshot()

    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is False

    # A refresh the host queued itself is not the worker re-arming discovery, so it survives.
    runtime.suggestion_refresh_due = True
    runtime._discard_covered_snapshot()

    assert runtime.suggestion_refresh_due is True


def test_unchanged_session_coverage_does_not_require_a_republish(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.published_coverage = frozenset({"ENG-1"})
    snapshot = {
        "sessions": [{"session_id": "s1", "issues": [{"identifier": "ENG-1"}]}],
        "auth": {"present": True},
    }
    monkeypatch.setattr(worker.refresh_data, "build_snapshot", lambda *_args, **_kwargs: snapshot)

    runtime.refresh([{"id": "s1"}])

    assert runtime.suggestion_refresh_due is False


def test_issue_selection_repaints_cached_pane_without_network() -> None:
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    runtime.snapshot = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [
                    {"identifier": "ENG-1", "title": "First", "state": {"name": "Todo"}},
                    {"identifier": "ENG-2", "title": "Second", "state": {"name": "Started"}},
                ],
                "repos": [],
            }
        ]
    }
    params = {"session_id": "s1", "issue": "ENG-2"}
    runtime.handle({"method": "linear.select_issue", "params": params})
    assert runtime.selected["s1"] == "ENG-2"
    pushed = [json.loads(line) for line in output.getvalue().splitlines()]
    pane = next(
        message["params"]["payload"]
        for message in pushed
        if message.get("method") == "ui.state.set" and message["params"]["slot"] == PANE_SLOT[0]
    )
    assert pane["blocks"][0]["title"] == "ENG-2 · Started"
    selector = next(block for block in pane["blocks"] if block.get("title") == "Other linked issues")
    assert [row["prefix"] for row in selector["children"]] == ["ENG-1"]


def test_suggestion_discovery_does_not_block_command_replies(monkeypatch) -> None:
    """Paging Linear off the loop thread keeps status and refresh commands answering."""
    release = threading.Event()
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    monkeypatch.setattr(runtime, "_sessions_changed", lambda: False)

    def discover(_settings: dict[str, object], **_kwargs: object) -> list[object]:
        release.wait(5)
        return []

    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", discover)
    runtime.next_refresh = float("inf")
    runtime.next_suggestion_refresh = 0.0

    runtime._run_due_work()

    assert runtime.suggestions_in_flight is True
    runtime.handle({"jsonrpc": "2.0", "id": 7, "method": "linear.refresh"})
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[-1] == {"jsonrpc": "2.0", "id": 7, "result": {"accepted": True}}
    release.set()


def test_changed_sessions_rebuild_the_snapshot_before_suggestion_discovery(monkeypatch) -> None:
    """Coverage comes from the snapshot, so a session change refreshes it before discovering."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.next_refresh = float("inf")
    runtime.next_suggestion_refresh = 0.0
    monkeypatch.setattr(runtime, "_sessions_changed", lambda: True)
    started: list[bool] = []
    monkeypatch.setattr(runtime, "_start_suggestion_refresh", lambda: started.append(True))

    runtime._run_due_work()

    assert started == []
    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is True
    assert runtime.suggestion_coverage_resync is True

    # The retry proceeds even when the session set still looks changed, so it cannot spin.
    runtime.refresh_due = False
    runtime._run_due_work()

    assert started == [True]
    assert runtime.suggestion_coverage_resync is False


def test_session_change_detection_treats_an_unanswered_host_request_as_unchanged(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {"sessions": [{"session_id": "s1", "issues": []}]}

    monkeypatch.setattr(runtime, "sessions", lambda: None)
    assert runtime._sessions_changed() is False
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1"}])
    assert runtime._sessions_changed() is False
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1"}, {"id": "s2"}])
    assert runtime._sessions_changed() is True


def test_same_session_id_branch_change_refreshes_coverage_with_polling_off(tmp_path: Path, monkeypatch) -> None:
    """A session that switches branches keeps its id, so ids alone cannot decide freshness."""
    subprocess.run(["git", "init", "-b", "ENG-1-old", str(tmp_path)], check=True, capture_output=True)
    path = os.path.realpath(str(tmp_path))
    runtime = Runtime(stdout=io.StringIO())
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "repos": [{"path": path, "branch": "ENG-1-old"}], "issues": []}]
    }
    session = {"id": "s1", "project_path": path}
    monkeypatch.setattr(runtime, "sessions", lambda: [session])
    runtime.next_refresh = float("inf")  # background polling off

    assert runtime._sessions_changed() is False

    subprocess.run(
        ["git", "-C", str(tmp_path), "symbolic-ref", "HEAD", "refs/heads/ENG-2-new"],
        check=True,
        capture_output=True,
    )

    assert runtime._sessions_changed() is True

    started: list[bool] = []
    monkeypatch.setattr(runtime, "_start_suggestion_refresh", lambda: started.append(True))
    monkeypatch.setattr(runtime, "_scheduled_refresh", lambda: None)
    runtime.next_suggestion_refresh = 0.0
    runtime._run_due_work()

    # The queue is rebuilt from a snapshot of the new branch instead of discovering on stale coverage.
    assert started == []
    assert runtime.refresh_due is True
    assert runtime.suggestion_refresh_due is True
    assert runtime.suggestion_coverage_resync is True


def test_disabled_source_does_not_probe_checkout_branches(monkeypatch) -> None:
    """With the source off, the coverage check must not turn into background polling."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.suggestion_source_enabled = False
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "repos": [{"path": "/repo", "branch": "main"}], "issues": []}]
    }
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1", "project_path": "/repo"}])
    monkeypatch.setattr(
        worker.refresh_data,
        "discover_checkouts",
        lambda *_args, **_kwargs: pytest.fail("probed checkouts for a disabled source"),
    )

    assert runtime._sessions_changed() is False


def test_session_change_with_polling_and_source_off_waits_for_the_source(monkeypatch) -> None:
    """With both off nothing asks Linear; turning the source on rebuilds and discovers once."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.interval = 0
    enabled = False
    sessions = [{"id": "s1"}]
    builds: list[list[str]] = []
    discoveries: list[set[str]] = []

    def call_host(method, _params):
        if method == "suggestions.sources":
            return {"sources": [{"criterion": "assigned_up_next", "enabled": enabled}]}
        return {"sessions": sessions} if method == "sessions.list" else {"ok": True}

    def build_snapshot(active, **_kwargs):
        builds.append([session["id"] for session in active])
        issues = [{"identifier": f"ENG-{len(active)}"}]
        return {"sessions": [{"session_id": session["id"], "repos": [], "issues": issues} for session in active]}

    def build_suggestions(_settings, *, session_identifiers, **_kwargs):
        discoveries.append(session_identifiers)
        return []

    def suggestions_requested() -> None:
        runtime.handle({"method": "suggestions.refresh"})
        while runtime._work_pending() or runtime.suggestions_in_flight:
            if not runtime._work_pending():
                runtime.handle(runtime.inbox.get(timeout=5))
            runtime._run_due_work()

    monkeypatch.setattr(runtime, "call_host", call_host)
    monkeypatch.setattr(runtime, "_checkout_branches", lambda active: {item["id"]: frozenset() for item in active})
    monkeypatch.setattr(worker.refresh_data, "build_snapshot", build_snapshot)
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", build_suggestions)
    suggestions_requested()
    assert builds == [["s1"]]  # the refresh at startup

    sessions.append({"id": "s2"})
    suggestions_requested()
    assert builds == [["s1"]]
    assert discoveries == []

    enabled = True
    suggestions_requested()
    assert builds == [["s1"], ["s1", "s2"]]
    assert discoveries == [{"ENG-2"}]


def test_failed_clear_is_retried_when_the_sessions_change(monkeypatch) -> None:
    """The host may still hold the old queue, so its coverage has to outlive a rejected clear."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.published_coverage = frozenset({"ENG-1"})
    clears: list[list[object]] = []

    def call_host(method, params):
        if method == "suggestions.sources":
            return {"sources": [{"criterion": "assigned_up_next", "enabled": False}]}
        clears.append(params["items"])
        return {"ok": len(clears) > 1}

    def session_changed(identifier: str) -> None:
        snapshot = {"sessions": [{"session_id": "s1", "issues": [{"identifier": identifier}]}]}
        monkeypatch.setattr(worker.refresh_data, "build_snapshot", lambda *_args, **_kwargs: snapshot)
        runtime.refresh([{"id": "s1"}])
        if runtime.suggestion_refresh_due:
            runtime._start_suggestion_refresh()

    monkeypatch.setattr(runtime, "call_host", call_host)
    runtime._start_suggestion_refresh()
    assert clears == [[]]

    session_changed("ENG-2")
    assert clears == [[], []]

    session_changed("ENG-3")  # that clear landed, so there is nothing left to retry
    assert clears == [[], []]


def test_reenabling_the_source_rebuilds_coverage_before_discovering(monkeypatch) -> None:
    """A source that was off never validated branches, so the first enabled run cannot publish."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.suggestion_source_enabled = False
    runtime.snapshot = {
        "sessions": [{"session_id": "s1", "repos": [{"path": "/repo", "branch": "ENG-1-old"}], "issues": []}]
    }
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    steps: list[str] = []

    def refresh() -> None:
        steps.append("rebuild")
        runtime.snapshot = {
            "sessions": [{"session_id": "s1", "repos": [{"path": "/repo", "branch": "ENG-2-new"}], "issues": []}]
        }
        runtime.suggestion_rebuild_pending = False

    def build_suggestions(_settings, **_kwargs):
        steps.append("discover")
        return []

    monkeypatch.setattr(runtime, "refresh", refresh)
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", build_suggestions)

    runtime._start_suggestion_refresh()
    runtime.inbox.get(timeout=5)

    # The rebuilt coverage is in place before discovery reads it.
    assert steps == ["rebuild", "discover"]
    assert runtime.suggestion_rebuild_pending is False


def test_failed_rebuild_keeps_the_requirement_instead_of_discovering(monkeypatch) -> None:
    """A rebuild that never lands must not fall through to discovery on stale coverage."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.suggestion_source_enabled = False
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    attempts: list[str] = []
    discovered: list[str] = []

    def refresh() -> None:
        attempts.append("rebuild")
        if len(attempts) < 3:
            return  # the host does not answer sessions.list yet
        runtime.suggestion_rebuild_pending = False

    def build_suggestions(_settings, **_kwargs):
        discovered.append("discover")
        return []

    monkeypatch.setattr(runtime, "refresh", refresh)
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", build_suggestions)

    runtime._start_suggestion_refresh()
    assert attempts == ["rebuild"]
    assert discovered == []
    assert runtime.suggestion_rebuild_pending is True

    # The requirement outlives the failed attempt instead of being cleared by it.
    runtime._start_suggestion_refresh()
    assert attempts == ["rebuild", "rebuild"]
    assert discovered == []
    assert runtime.suggestion_rebuild_pending is True

    # Once a rebuild succeeds, discovery runs against it.
    runtime._start_suggestion_refresh()
    runtime.inbox.get(timeout=5)
    assert attempts == ["rebuild", "rebuild", "rebuild"]
    assert discovered == ["discover"]
    assert runtime.suggestion_rebuild_pending is False


def test_rate_limited_rebuild_does_not_settle_the_requirement(monkeypatch) -> None:
    """A backoff build reuses cached checkouts, so it cannot clear the pending rebuild."""
    runtime = Runtime(stdout=io.StringIO())
    runtime.suggestion_rebuild_pending = True
    monkeypatch.setattr(runtime, "sessions", lambda: [{"id": "s1", "project_path": "/repo"}])
    monkeypatch.setattr(
        worker.refresh_data,
        "build_snapshot",
        lambda *_args, **_kwargs: {
            "sessions": [{"session_id": "s1", "repos": [{"path": "/repo", "branch": "ENG-1-old"}], "issues": []}],
            "rate_limited": True,
        },
    )

    runtime.refresh()

    assert runtime.suggestion_rebuild_pending is True

    # A build that actually inspected the checkouts does settle it.
    monkeypatch.setattr(worker.refresh_data, "build_snapshot", lambda *_args, **_kwargs: {"sessions": []})
    runtime.refresh()
    assert runtime.suggestion_rebuild_pending is False


def test_disabled_suggestion_source_does_not_query_linear(monkeypatch) -> None:
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": False}]}})
    runtime.inbox.put({"id": 101, "result": {"ok": True, "accepted": 0, "dropped": 0}})
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", lambda _: pytest.fail("queried disabled source"))
    runtime._start_suggestion_refresh()
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[-1]["params"] == {"items": []}


def test_host_rejection_reports_error_without_publishing_an_empty_replacement(monkeypatch) -> None:
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    runtime.inbox.put({"id": 100, "result": {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}})
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", lambda *_args, **_kwargs: [{"id": "one"}])
    monkeypatch.setattr(runtime, "sessions", list)
    runtime._start_suggestion_refresh()
    outcome = runtime.inbox.get(timeout=5)
    # The host rejects suggestions.set, which must not be replaced by an empty queue.
    runtime.inbox.put({"id": 101, "error": {"code": -32602, "message": "invalid"}})
    runtime.handle(outcome)
    runtime._flush_suggestions()
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [message["method"] for message in messages] == [
        "suggestions.sources",
        "suggestions.set",
        "suggestions.error",
    ]
    assert messages[-1]["params"]["message"] == "AoE rejected the Linear suggestions snapshot."


def test_issue_that_leaves_the_queue_is_retracted_by_the_next_publish(monkeypatch) -> None:
    """`suggestions.set` replaces the whole set, so an issue that left the configured workflow
    states is published away instead of staying visible until its dismissal expires."""
    published: list[list[dict[str, object]]] = []
    runtime = Runtime(stdout=io.StringIO())
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: True)
    monkeypatch.setattr(runtime, "_host_sessions_changed", lambda _discovered: False)
    monkeypatch.setattr(
        runtime,
        "_publish_suggestions",
        lambda items: published.append(items) or {"ok": True},
    )

    for items in ([{"id": "eng-1"}], []):
        monkeypatch.setattr(
            worker.suggestion_data,
            "build_suggestions",
            lambda *_args, _queued=items, **_kwargs: _queued,
        )
        runtime._start_suggestion_refresh()
        runtime.handle(runtime.inbox.get(timeout=5))
        runtime._flush_suggestions()

    assert published == [[{"id": "eng-1"}], []]


def test_suggestion_refresh_uses_host_interval_independently(monkeypatch) -> None:
    runtime = Runtime(stdout=io.StringIO())
    runtime.handle({"method": "suggestions.refresh", "params": {"refresh_minutes": 30}})
    assert runtime.suggestion_refresh_due
    monkeypatch.setattr(runtime, "_suggestion_enabled", lambda: False)
    monkeypatch.setattr(runtime, "_publish_suggestion_items", lambda _items: None)
    monkeypatch.setattr(worker.time, "monotonic", lambda: 100)
    runtime._start_suggestion_refresh()
    assert runtime.next_suggestion_refresh == 1900
    assert not runtime.suggestion_refresh_due


def test_suggestions_failure_notifies_without_empty_snapshot(monkeypatch) -> None:
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    runtime.snapshot = {"sentinel": "keep"}

    def fail(_settings, **_kwargs):
        raise worker.LinearError("Linear unavailable")

    monkeypatch.setattr(
        runtime, "call_host", lambda *_: {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}
    )
    monkeypatch.setattr(worker.suggestion_data, "build_suggestions", fail)
    runtime._start_suggestion_refresh()
    runtime.handle(runtime.inbox.get(timeout=5))
    runtime._flush_suggestions()
    message = json.loads(output.getvalue())
    assert message["method"] == "suggestions.error"
    assert message["params"] == {"message": "Linear unavailable"}
    assert runtime.snapshot == {"sentinel": "keep"}


def test_unknown_worker_method_returns_json_rpc_error() -> None:
    output = io.StringIO()
    runtime = Runtime(stdin=io.StringIO(""), stdout=output)
    runtime.handle({"jsonrpc": "2.0", "id": 3, "method": "linear.unsupported"})
    message = json.loads(output.getvalue())
    assert message["error"]["data"]["kind"] == "method_not_found"
    assert "linear.unsupported" in message["error"]["message"]


@pytest.mark.parametrize("params", [{"args": "oops"}, "oops", ["oops"]])
def test_malformed_request_returns_error_and_preserves_next_request(params, tmp_path, monkeypatch) -> None:
    subprocess.run(["git", "init", "-b", "ENG-9", str(tmp_path)], check=True, capture_output=True)
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    runtime.handle({"id": 1, "method": "linear.status", "params": params})
    runtime.handle({"id": 2, "method": "linear.status", "params": {"cwd": str(tmp_path)}})
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[0]["error"]["data"]["kind"] == "internal_error"
    assert messages[1]["id"] == 2
    assert messages[1]["result"]["error"]["kind"] == "auth"


def test_repaint_exception_does_not_kill_dispatch_or_leak_details(monkeypatch) -> None:
    output = io.StringIO()
    runtime = Runtime(stdout=output)

    def fail():
        raise TypeError("sensitive response data")

    monkeypatch.setattr(runtime, "_push", fail)
    runtime.handle({"id": 1, "method": "linear.select_issue", "params": {"session_id": "s1", "issue": "ENG-1"}})
    runtime.handle({"id": 2, "method": "linear.refresh"})
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert messages[0]["error"]["data"]["kind"] == "internal_error"
    assert "sensitive response data" not in output.getvalue()
    assert messages[1] == {"jsonrpc": "2.0", "id": 2, "result": {"accepted": True}}


def test_refresh_during_host_wait_preserves_outer_reply(monkeypatch) -> None:
    monkeypatch.setattr(worker, "_ids", itertools.count(100))
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    runtime.inbox.put({"id": 9, "method": "linear.refresh"})
    runtime.inbox.put({"id": 100, "result": {"value": 0}})
    assert runtime.call_host("config.get", {"key": "ui_refresh_secs"}) == {"value": 0}
    assert runtime.refresh_due is True
    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [message.get("method") for message in messages] == ["config.get", None]
    assert messages[1]["result"] == {"accepted": True}


def test_failed_poll_preserves_command_loop(monkeypatch, capsys) -> None:
    runtime = Runtime(stdout=io.StringIO())

    def fail():
        raise KeyError("sensitive response data")

    monkeypatch.setattr(runtime, "refresh", fail)
    runtime._scheduled_refresh()
    assert runtime.next_refresh > worker.time.monotonic()
    assert "sensitive response data" not in capsys.readouterr().err
    runtime.handle({"id": 2, "method": "linear.refresh"})
    assert runtime.refresh_due is True


def test_unexpected_suggestion_failure_preserves_queue_and_refreshes_session_surfaces(monkeypatch, capsys) -> None:
    monkeypatch.setenv("LINEAR_API_KEY", "test-token")

    def respond(request):
        query = json.loads(request.content)["query"]
        if "SuggestionViewer" in query:
            return httpx.Response(200, json={"data": {"viewer": {"id": "viewer-1"}}})
        if "SuggestedLeadProjects" in query:
            return httpx.Response(
                200,
                json={"data": {"projects": {"nodes": [], "pageInfo": {"hasNextPage": False}}}},
            )
        return httpx.Response(
            200,
            json={
                "data": {
                    "issues": {
                        "nodes": [{"state": "sensitive response data", "assignee": {"id": "viewer-1"}}],
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            },
        )

    monkeypatch.setattr(
        worker.suggestion_data,
        "LinearClient",
        lambda token: LinearClient(token, transport=httpx.MockTransport(respond)),
    )
    fresh_snapshot = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [
                    {
                        "identifier": "ENG-1",
                        "title": "Updated issue",
                        "state": {"name": "Started", "type": "started"},
                    }
                ],
            }
        ]
    }
    output = io.StringIO()
    runtime = Runtime(stdout=output)
    monkeypatch.setattr(
        runtime,
        "call_host",
        lambda method, *_: (
            {"sources": [{"criterion": "assigned_up_next", "enabled": True}]}
            if method == "suggestions.sources"
            else {"sessions": [{"id": "s1"}]}
        ),
    )
    monkeypatch.setattr(worker.refresh_data, "build_snapshot", lambda *_args, **_kwargs: fresh_snapshot)
    last_good_queue = [{"id": "keep"}]
    host_queue = last_good_queue

    runtime._start_suggestion_refresh()
    runtime.handle(runtime.inbox.get(timeout=5))
    runtime._flush_suggestions()
    runtime._scheduled_refresh()

    messages = [json.loads(line) for line in output.getvalue().splitlines()]
    for message in messages:
        if message.get("method") == "suggestions.set":
            host_queue = message["params"]["items"]
    assert host_queue == last_good_queue
    error = next(message for message in messages if message.get("method") == "suggestions.error")
    assert error["params"] == {"message": "Linear suggestion refresh failed unexpectedly."}
    panes = {
        message["params"]["slot"]: message["params"]["payload"]
        for message in messages
        if message.get("method") == "ui.state.set" and message["params"].get("session_id") == "s1"
    }
    assert panes["pane"]["blocks"][0]["title"] == "ENG-1 · Started"
    assert [item["text"] for item in panes["row-badge"]["items"]] == ["◐"]
    assert "row-column" not in panes
    assert runtime.snapshot == fresh_snapshot
    assert runtime.next_refresh > worker.time.monotonic()
    assert "sensitive response data" not in output.getvalue() + capsys.readouterr().err
