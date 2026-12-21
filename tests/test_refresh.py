from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx

from aoe_linear_plugin import client, refresh
from aoe_linear_plugin.auth import token_fingerprint
from aoe_linear_plugin.uistate import ROW_BADGE_SLOT, session_payloads


def _checkout(path: Path, branch: str) -> None:
    subprocess.run(["git", "init", "-b", branch, str(path)], check=True, capture_output=True)


def test_active_rate_limit_serves_last_good_snapshot_without_http(monkeypatch, tmp_path: Path) -> None:
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [{"identifier": "ENG-1"}],
                "repos": [{"path": str(tmp_path), "branch": "ENG-1", "issues": [{"identifier": "ENG-1"}]}],
            }
        ],
        "auth": {"present": True},
    }
    monkeypatch.setattr(refresh, "_state", {"snapshot": previous, "backoff_until": 9999999999.0})
    snapshot = refresh.build_snapshot([{"id": "s1", "project_path": str(tmp_path)}], env={})
    assert snapshot["sessions"][0]["issues"] == [{"identifier": "ENG-1"}]
    assert snapshot["sessions"][0]["stale"] is True
    assert snapshot["rate_limited"] is True


def test_shared_checkout_is_queried_once_for_multiple_sessions(
    monkeypatch, tmp_path: Path, recorded_linear_responses
) -> None:
    _checkout(tmp_path, "recorded/live-1-branch")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload["query"])
        recorded = recorded_linear_responses["branch_match"]
        return httpx.Response(recorded["http_status"], json=recorded["body"])

    shared_path = str(tmp_path)
    sessions = [
        {"id": "one", "project_path": shared_path},
        {"id": "two", "project_path": shared_path},
    ]
    snapshot = refresh.build_snapshot(sessions, env={"LINEAR_API_KEY": "token"}, transport=httpx.MockTransport(respond))
    assert len(requests) == 1
    assert [session["issues"][0]["identifier"] for session in snapshot["sessions"]] == ["LIVE-1", "LIVE-1"]


def test_workspace_repos_sharing_branch_are_queried_once(monkeypatch, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a", "b")]
    for path in paths:
        _checkout(path, "ENG-7-change")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    requested = []

    def respond(request: httpx.Request) -> httpx.Response:
        requested.append(json.loads(request.content)["variables"]["branchName"])
        return httpx.Response(
            200,
            json={"data": {"issueVcsBranchSearch": {"id": "i7", "identifier": "ENG-7", "title": "Task"}}},
        )

    session = {
        "id": "s1",
        "project_path": str(tmp_path),
        "workspace_repos": [{"source_path": str(path), "branch": "ENG-7-change"} for path in paths],
    }
    snapshot = refresh.build_snapshot(
        [session],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    assert requested == ["ENG-7-change"]
    assert [[issue["identifier"] for issue in repo["issues"]] for repo in snapshot["sessions"][0]["repos"]] == [
        ["ENG-7"],
        ["ENG-7"],
    ]


def test_commit_subject_links_a_branch_named_after_the_work(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "litellm")

    def no_pull_request_lookup(path: str, branch: str) -> list[str]:
        raise AssertionError("pull request text is only a last resort")

    monkeypatch.setattr(refresh, "pull_request_hints", no_pull_request_lookup)
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "0DIN-2360: wait for install readiness",
        ],
        check=True,
        capture_output=True,
    )
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        if "branchName" in variables:
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": None}})
        issue = {"id": "i1", "identifier": "0DIN-2360", "title": "Wait", "state": {"type": "started"}}
        if variables["id"] == "0DIN-2360":
            return httpx.Response(200, json={"data": {"issue": issue}})
        return httpx.Response(200, json={"data": None, "errors": [{"message": "Entity not found: Issue"}]})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path), "title": "Loki installer readiness"}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    session = snapshot["sessions"][0]
    assert [issue["identifier"] for issue in session["issues"]] == ["0DIN-2360"]
    assert session["linked"] is True
    badge = next(item["payload"] for item in session_payloads(snapshot) if item["slot"] == ROW_BADGE_SLOT[0])
    assert badge["items"][0]["text"] == "◐"


def test_pull_request_text_links_a_slug_branch(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "status")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    monkeypatch.setattr(
        refresh,
        "pull_request_hints",
        lambda _path, _branch: ["Status replies fixes 0DIN-2361"],
    )

    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        if "branchName" in variables:
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": None}})
        if variables["id"] == "0DIN-2361":
            issue = {"id": "i2", "identifier": "0DIN-2361", "title": "Status replies", "state": {"type": "started"}}
            return httpx.Response(200, json={"data": {"issue": issue}})
        return httpx.Response(200, json={"data": None, "errors": [{"message": "Entity not found: Issue"}]})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path), "title": "Status replies"}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    session = snapshot["sessions"][0]
    assert [issue["identifier"] for issue in session["issues"]] == ["0DIN-2361"]
    assert session["linked"] is True
    badge = next(item["payload"] for item in session_payloads(snapshot) if item["slot"] == ROW_BADGE_SLOT[0])
    assert badge["items"][0]["text"] == "◐"


def test_pull_request_lookup_is_skipped_when_the_branch_names_an_issue(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-7-do-work")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def lookup(*_args, **_kwargs):
        raise AssertionError("branch already names an issue")

    monkeypatch.setattr(refresh, "pull_request_hints", lookup)

    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        if "branchName" in variables:
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": {"id": "1", "identifier": "ENG-7"}}})
        return httpx.Response(200, json={"data": None, "errors": [{"message": "Entity not found: Issue"}]})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path), "title": "Do the work"}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    assert [issue["identifier"] for issue in snapshot["sessions"][0]["issues"]] == ["ENG-7"]


def test_checkouts_sharing_a_branch_keep_their_own_hints(monkeypatch, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a", "b")]
    for path, message in zip(paths, ("ENG-1 cache work", "ENG-2 queue work"), strict=True):
        _checkout(path, "litellm")
        subprocess.run(
            [
                "git",
                "-C",
                str(path),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--allow-empty",
                "-m",
                message,
            ],
            check=True,
            capture_output=True,
        )
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        if "branchName" in variables:
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": None}})
        identifier = variables["id"]
        if identifier in {"ENG-1", "ENG-2"}:
            issue = {
                "id": identifier.lower(),
                "identifier": identifier,
                "title": identifier,
                "state": {"type": "started"},
            }
            return httpx.Response(200, json={"data": {"issue": issue}})
        return httpx.Response(200, json={"data": None, "errors": [{"message": "Entity not found: Issue"}]})

    sessions = [
        {"id": "s1", "project_path": str(paths[0]), "title": "cache layer"},
        {"id": "s2", "project_path": str(paths[1]), "title": "queue worker"},
    ]
    snapshot = refresh.build_snapshot(
        sessions,
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    assert [issue["identifier"] for issue in snapshot["sessions"][0]["issues"]] == ["ENG-1"]
    assert [issue["identifier"] for issue in snapshot["sessions"][1]["issues"]] == ["ENG-2"]


def test_auth_failure_stops_later_branch_requests(monkeypatch, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a", "b")]
    for index, path in enumerate(paths, start=1):
        _checkout(path, f"ENG-{index}")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    requested = []

    def respond(request: httpx.Request) -> httpx.Response:
        requested.append(json.loads(request.content)["variables"]["branchName"])
        return httpx.Response(401)

    sessions = [{"id": str(index), "project_path": str(path)} for index, path in enumerate(paths)]
    snapshot = refresh.build_snapshot(
        sessions,
        env={"LINEAR_API_KEY": "revoked"},
        transport=httpx.MockTransport(respond),
    )

    assert requested == ["ENG-1"]
    assert [session["repos"][0]["error"]["kind"] for session in snapshot["sessions"]] == ["auth", "auth"]


def test_missing_credentials_preserve_project_path(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    project_path = str(tmp_path)

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "title": "session title", "project_path": project_path}],
        env={},
    )

    assert snapshot["sessions"][0]["project_path"] == project_path
    assert snapshot["sessions"][0]["title"] == "session title"


def test_http_failure_marks_last_good_issue_data_stale(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [{"id": "i1", "identifier": "ENG-1", "priority": 1, "state": {"type": "started"}}],
                "repos": [
                    {
                        "path": str(tmp_path),
                        "branch": "ENG-1",
                        "issues": [{"id": "i1", "identifier": "ENG-1", "priority": 1, "state": {"type": "started"}}],
                    }
                ],
            }
        ]
    }
    monkeypatch.setattr(refresh, "_state", {"snapshot": previous, "backoff_until": 0.0})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )

    assert [issue["identifier"] for issue in snapshot["sessions"][0]["issues"]] == ["ENG-1"]
    assert snapshot["sessions"][0]["stale"] is True
    assert snapshot["sessions"][0]["repos"][0]["error"]["kind"] == "network"
    badge = next(item["payload"] for item in session_payloads(snapshot) if item["slot"] == ROW_BADGE_SLOT[0])
    assert badge["items"][0]["text"] == "◐"


def test_suggestion_rate_limit_pauses_session_polling(monkeypatch, tmp_path: Path) -> None:
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [{"identifier": "ENG-1"}],
                "repos": [{"path": str(tmp_path), "branch": "ENG-1", "issues": [{"identifier": "ENG-1"}]}],
            }
        ],
        "auth": {"present": True},
    }
    monkeypatch.setattr(refresh, "_state", {"snapshot": previous, "backoff_until": 0.0})
    # Suggestion polling hit the limit; the cooldown is shared for this credential.
    client.note_rate_limit(float("inf"))

    snapshot = refresh.build_snapshot([{"id": "s1", "project_path": str(tmp_path)}], env={})

    assert snapshot["rate_limited"] is True
    assert snapshot["sessions"][0]["issues"] == [{"identifier": "ENG-1"}]
    assert snapshot["sessions"][0]["stale"] is True


def test_refresh_stops_when_another_surface_arms_the_cooldown_mid_run(monkeypatch, tmp_path: Path) -> None:
    """A run already paging stops instead of spending requests during a shared cooldown."""
    first, second = tmp_path / "a", tmp_path / "b"
    _checkout(first, "ENG-1")
    _checkout(second, "ENG-2")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    fetched: list[str] = []

    def fetch(_client, branch, _hints):
        fetched.append(branch)
        # Suggestion polling hits the limit for this token while refresh is under way.
        client.note_rate_limit(30, token="token")
        return [], None

    monkeypatch.setattr(refresh, "_fetch_branch", fetch)

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(first)}, {"id": "s2", "project_path": str(second)}],
        env={"LINEAR_API_KEY": "token"},
    )

    assert fetched == ["ENG-1"]
    assert snapshot["rate_limited"] is True
    errors = [(session["repos"][0]["error"] or {}).get("kind") for session in snapshot["sessions"]]
    assert errors == [None, "rate_limited"]


def test_http_rate_limit_sets_retry_backoff(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def response(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(response),
    )
    assert snapshot["rate_limited"] is True
    assert snapshot["sessions"][0]["repos"][0]["error"]["kind"] == "rate_limited"
    assert refresh._state["backoff_until"] > 0


def test_linear_graphql_rate_limit_sets_reset_backoff(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    monkeypatch.setattr("aoe_linear_plugin.client.time.time", lambda: 1700000000.0)
    monkeypatch.setattr(refresh.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def response(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            headers={"X-RateLimit-Requests-Reset": "1700000045000"},
            json={"errors": [{"message": "Rate limited", "extensions": {"code": "RATELIMITED"}}]},
        )

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(response),
    )

    assert snapshot["rate_limited"] is True
    assert snapshot["sessions"][0]["repos"][0]["error"]["kind"] == "rate_limited"
    assert snapshot["sessions"][0]["repos"][0]["error"]["retry_after"] == 45.0
    assert refresh._state["backoff_until"] == 1045.0


def test_missing_token_does_not_spend_pull_request_lookups(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "status")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def lookup(*_args, **_kwargs):
        raise AssertionError("a refresh that cannot reach Linear must not spawn gh")

    monkeypatch.setattr(refresh, "pull_request_hints", lookup)
    snapshot = refresh.build_snapshot([{"id": "s1", "project_path": str(tmp_path)}], env={})

    assert snapshot["sessions"][0]["linked"] is False
    assert snapshot["auth"]["present"] is False


def test_rate_limit_cooldown_is_scoped_to_the_credential() -> None:
    client.note_rate_limit(30, token="token-a")
    assert client.rate_limit_cooldown("token-b") == 0.0
    assert client.rate_limit_cooldown("token-a") > 0.0


def test_credential_change_does_not_reuse_cached_issues_on_auth_failure(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [{"id": "i1", "identifier": "ENG-1"}],
                "repos": [{"path": str(tmp_path), "branch": "ENG-1", "issues": [{"id": "i1", "identifier": "ENG-1"}]}],
            }
        ]
    }
    monkeypatch.setattr(
        refresh,
        "_state",
        {"snapshot": previous, "backoff_until": 0.0, "credential": token_fingerprint("old-token")},
    )

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "new-token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(401)),
    )

    assert snapshot["credential"] == token_fingerprint("new-token")
    assert snapshot["sessions"][0]["issues"] == []
    assert snapshot["sessions"][0].get("stale") is None
    assert snapshot["sessions"][0]["repos"][0]["error"]["kind"] == "auth"


def test_rate_limited_credential_switch_does_not_promote_old_snapshot(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [{"id": "i1", "identifier": "ENG-1"}],
                "repos": [{"path": str(tmp_path), "branch": "ENG-1", "issues": [{"id": "i1", "identifier": "ENG-1"}]}],
            }
        ]
    }
    monkeypatch.setattr(
        refresh,
        "_state",
        {"snapshot": previous, "backoff_until": 0.0, "credential": token_fingerprint("old-token")},
    )
    client.note_rate_limit(30, token="new-token")

    first = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "new-token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(500)),
    )
    assert first["rate_limited"] is True
    assert first["sessions"][0]["issues"] == []

    monkeypatch.setattr(client, "_cooldown", {})
    second = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "new-token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(401)),
    )

    assert second["credential"] == token_fingerprint("new-token")
    assert second["sessions"][0]["issues"] == []
    assert second["sessions"][0].get("stale") is None
    assert second["sessions"][0]["repos"][0]["error"]["kind"] == "auth"


def test_credential_change_ignores_previous_rate_limit_backoff(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "ENG-1")
    monkeypatch.setattr(
        refresh,
        "_state",
        {"snapshot": {"sessions": []}, "backoff_until": 9999999999.0, "credential": token_fingerprint("old-token")},
    )

    def respond(request: httpx.Request) -> httpx.Response:
        variables = json.loads(request.content)["variables"]
        if "branchName" in variables:
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": {"id": "i1", "identifier": "ENG-1"}}})
        return httpx.Response(200, json={"data": {"issue": None}})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "new-token"},
        transport=httpx.MockTransport(respond),
    )

    assert snapshot.get("rate_limited") is None
    assert [issue["identifier"] for issue in snapshot["sessions"][0]["issues"]] == ["ENG-1"]


def test_http_failure_without_cached_issue_data_does_not_mark_snapshot_stale(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "feature/unlinked")
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [],
                "repos": [{"path": str(tmp_path), "branch": "feature/unlinked", "issues": []}],
            }
        ]
    }
    monkeypatch.setattr(refresh, "_state", {"snapshot": previous, "backoff_until": 0.0})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )

    session = snapshot["sessions"][0]
    assert session.get("stale") is None
    # The branch names no Linear issue, so the failure is not the user's problem to see.
    assert session["linked"] is False
    assert session["repos"][0]["error"] is None


def test_rate_limit_without_cached_issue_data_does_not_mark_snapshot_stale(monkeypatch, tmp_path: Path) -> None:
    previous = {
        "sessions": [
            {
                "session_id": "s1",
                "issues": [],
                "repos": [{"path": str(tmp_path), "branch": "feature/unlinked", "issues": []}],
            }
        ]
    }
    monkeypatch.setattr(refresh, "_state", {"snapshot": previous, "backoff_until": 9999999999.0})

    snapshot = refresh.build_snapshot([{"id": "s1", "project_path": str(tmp_path)}], env={})

    assert snapshot["sessions"][0].get("stale") is None
    assert snapshot["sessions"][0]["linked"] is False
    assert snapshot["sessions"][0]["repos"][0]["error"] is None
    assert snapshot["rate_limited"] is True


def test_missing_credentials_are_reported_only_for_linear_branches(monkeypatch, tmp_path: Path) -> None:
    linear = tmp_path / "linear"
    other = tmp_path / "other"
    _checkout(linear, "ENG-12-change")
    _checkout(other, "main")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(linear)}, {"id": "s2", "project_path": str(other)}],
        env={},
    )

    sessions = {session["session_id"]: session for session in snapshot["sessions"]}
    assert sessions["s1"]["linked"] is True
    assert sessions["s1"]["repos"][0]["error"]["kind"] == "auth"
    assert sessions["s2"]["linked"] is False
    assert sessions["s2"]["repos"][0]["error"] is None


def test_rate_limit_backoff_reports_linked_new_sessions(monkeypatch, tmp_path: Path) -> None:
    linked = tmp_path / "linked"
    other = tmp_path / "other"
    _checkout(linked, "ENG-12-change")
    _checkout(other, "main")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 9999999999.0})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(linked)}, {"id": "s2", "project_path": str(other)}],
        env={},
    )

    sessions = {session["session_id"]: session for session in snapshot["sessions"]}
    assert sessions["s1"]["linked"] is True
    assert sessions["s1"]["repos"][0]["error"]["kind"] == "rate_limited"
    assert sessions["s2"]["linked"] is False
    assert sessions["s2"]["repos"][0]["error"] is None
    assert snapshot["rate_limited"] is True


def test_unlinked_branch_that_fails_to_look_up_stays_quiet(monkeypatch, tmp_path: Path) -> None:
    _checkout(tmp_path, "main")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    snapshot = refresh.build_snapshot(
        [{"id": "s1", "project_path": str(tmp_path)}],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(lambda _: httpx.Response(503)),
    )

    session = snapshot["sessions"][0]
    assert session["linked"] is False
    assert session["repos"][0]["error"] is None
    assert session.get("stale") is None


def test_unlinked_repo_does_not_mask_a_linked_repo_failure(monkeypatch, tmp_path: Path) -> None:
    linear = tmp_path / "linear"
    other = tmp_path / "other"
    _checkout(linear, "ENG-12-change")
    _checkout(other, "main")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    session = {
        "id": "s1",
        "project_path": str(linear),
        "workspace_repos": [
            {"source_path": str(linear), "branch": "ENG-12-change"},
            {"source_path": str(other), "branch": "main"},
        ],
    }
    snapshot = refresh.build_snapshot(
        [session],
        env={"LINEAR_API_KEY": "token"},
        transport=httpx.MockTransport(respond),
    )

    repos = {repo["branch"]: repo for repo in snapshot["sessions"][0]["repos"]}
    assert repos["ENG-12-change"]["error"]["kind"] == "network"
    assert repos["main"]["error"] is None


def test_rate_limit_keeps_completed_results_and_stops_remaining_requests(monkeypatch, tmp_path: Path) -> None:
    paths = [tmp_path / name for name in ("a", "b", "c")]
    for index, path in enumerate(paths, start=1):
        _checkout(path, f"ENG-{index}")
    monkeypatch.setattr(refresh, "_state", {"snapshot": {"sessions": []}, "backoff_until": 0.0})
    requested = []

    def respond(request):
        branch = json.loads(request.content)["variables"]["branchName"]
        requested.append(branch)
        if branch == "ENG-1":
            return httpx.Response(200, json={"data": {"issueVcsBranchSearch": {"id": "i1", "identifier": "ENG-1"}}})
        return httpx.Response(429, headers={"Retry-After": "30"})

    sessions = [{"id": str(index), "project_path": str(path)} for index, path in enumerate(paths)]
    snapshot = refresh.build_snapshot(sessions, env={"LINEAR_API_KEY": "key"}, transport=httpx.MockTransport(respond))
    assert requested == ["ENG-1", "ENG-2"]
    assert snapshot["sessions"][0]["issues"] == [{"id": "i1", "identifier": "ENG-1"}]
    assert snapshot["sessions"][0].get("stale") is None
    assert [session["repos"][0]["error"]["kind"] for session in snapshot["sessions"][1:]] == [
        "rate_limited",
        "rate_limited",
    ]
    cached = refresh.build_snapshot(sessions, env={"LINEAR_API_KEY": "key"}, transport=httpx.MockTransport(respond))
    assert requested == ["ENG-1", "ENG-2"]
    assert cached["sessions"][0]["issues"] == snapshot["sessions"][0]["issues"]
    assert cached["sessions"][0]["stale"] is True
