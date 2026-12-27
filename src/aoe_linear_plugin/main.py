"""NDJSON JSON-RPC worker entry point."""

from __future__ import annotations

import itertools
import json
import os
import queue
import sys
import threading
import time
from typing import Any

from aoe_linear_plugin import refresh as refresh_data
from aoe_linear_plugin import suggestions as suggestion_data
from aoe_linear_plugin.errors import LinearError
from aoe_linear_plugin.handlers import linear_open, linear_status
from aoe_linear_plugin.uistate import PANE_SLOT, ROW_BADGE_SLOT, SELECT_METHOD, session_payloads

DEFAULT_REFRESH_SECS = 120
DEFAULT_SUGGESTION_REFRESH_SECS = 15 * 60
RPC_TIMEOUT = 10.0
SETTINGS_CHANGED = "plugin.settings.changed"
# Internal wake-up the suggestion thread queues on the inbox; the host never sends it.
SUGGESTIONS_DONE = "linear.suggestions.done"
EOF = object()
_ids = itertools.count(1_000_000)


class UnknownMethodError(Exception):
    """No worker handler is registered for the requested method."""


def _parse_message(raw: str) -> dict[str, Any] | None:
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _response(msg_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id: Any, kind: str, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32000, "message": message, "data": {"kind": kind}}}


def _session_identifiers(snapshot: dict[str, Any]) -> set[str]:
    """Issues that an active session already covers, so the queue does not repeat them."""
    return {
        issue["identifier"]
        for session in snapshot.get("sessions", [])
        for issue in session.get("issues", [])
        if isinstance(issue, dict) and isinstance(issue.get("identifier"), str)
    }


def _path(params: dict[str, Any]) -> str:
    args = params.get("args") or {}
    return args.get("path") or params.get("cwd") or "."


class Runtime:
    """Single stdin reader, bounded host RPC waits, and serialized refresh loop."""

    def __init__(self, stdin: Any = None, stdout: Any = None) -> None:
        self.stdin = stdin if stdin is not None else sys.stdin
        self.stdout = stdout if stdout is not None else sys.stdout
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.lock = threading.Lock()
        self.stopped = False
        self.snapshot: dict[str, Any] = {"sessions": [], "auth": {"present": False}}
        self.selected: dict[str, str] = {}
        self.pushed: set[str] = set()
        self.interval = DEFAULT_REFRESH_SECS
        self.ignore_submodules = True
        self.show_priority = True
        self.suggestion_settings: dict[str, Any] = {}
        self.use_pull_requests = True
        self.include_snoozed = False
        self.next_refresh = 0.0
        self.suggestion_interval = DEFAULT_SUGGESTION_REFRESH_SECS
        self.next_suggestion_refresh = 0.0
        self.suggestion_refresh_due = False
        self.refresh_due = False
        self.configure_due = False
        self.suggestions_in_flight = False
        self.suggestion_refresh_pending = False
        self.suggestions_ready = False
        self.suggestion_outcome: dict[str, Any] | None = None
        self.suggestion_coverage_resync = False
        # Tri-state: None until the source is first consulted, so an unknown source still gets
        # a coverage check while a switched-off one costs nothing.
        self.suggestion_source_enabled: bool | None = None
        # Set when the disabled period skipped coverage validation for this snapshot, and only
        # cleared by a refresh that actually rebuilt it.
        self.suggestion_rebuild_pending = False
        self.published_coverage: frozenset[str] | None = None
        self.discarded_coverage: frozenset[str] | None = None

    def send(self, message: dict[str, Any]) -> None:
        with self.lock:
            self.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
            self.stdout.flush()

    def _read(self) -> None:
        try:
            for raw in self.stdin:
                message = _parse_message(raw)
                if message is not None:
                    self.inbox.put(message)
        finally:
            self.inbox.put(EOF)

    def call_host(self, method: str, params: dict[str, Any], timeout: float = RPC_TIMEOUT) -> Any:
        request_id = next(_ids)
        self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                message = self.inbox.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                return None
            if message is EOF:
                self.stopped = True
                self.inbox.put(EOF)
                return None
            if message.get("id") == request_id and "method" not in message:
                return message.get("result")
            self.handle(message)
        return None

    def sessions(self) -> list[dict[str, Any]] | None:
        """List the sessions whose Linear row status this worker keeps up to date.

        Archived and trashed sessions have no row at all, so they are always excluded. A
        snoozed session is still a sunk row in the TUI and the host still serves its UI state,
        but polling it spends Linear requests on parked work, so keeping its row badge and
        status column is opt-in through the `include_snoozed` setting.
        """
        exclude = ["archived", "trashed"] if self.include_snoozed else ["archived", "snoozed", "trashed"]
        result = self.call_host("sessions.list", {"exclude": exclude})
        values = result.get("sessions") if isinstance(result, dict) else None
        if not isinstance(values, list):
            return None
        valid = all(isinstance(item, dict) and isinstance(item.get("id"), str) for item in values)
        if not valid:
            return None
        # Mirror the exclusion list in case the host ignores the request parameter.
        return [item for item in values if not any(item.get(flag) for flag in exclude)]

    def refresh(self, sessions: list[dict[str, Any]] | None = None) -> None:
        sessions = self.sessions() if sessions is None else sessions
        if sessions is None or self.stopped:
            return
        previous = self.snapshot
        self.snapshot = refresh_data.build_snapshot(
            sessions,
            ignore_submodules=self.ignore_submodules,
            use_pull_requests=self.use_pull_requests,
        )
        if not self.snapshot.get("rate_limited"):
            # A backoff fallback reuses the cached checkouts instead of inspecting them, so it
            # cannot settle the re-enablement requirement the way a discovered build does.
            self.suggestion_rebuild_pending = False
        coverage = self._coverage()
        credential_changed = (
            isinstance(previous, dict)
            and previous.get("credential") is not None
            and previous.get("credential") != self.snapshot.get("credential")
        )
        if credential_changed or (
            self.published_coverage is not None
            and coverage
            not in {
                self.published_coverage,
                self.discarded_coverage,
            }
        ):
            # The queue was built for a different identity or session coverage, so leaving it
            # in place would mix viewers or keep suggesting work whose session ended.
            self.suggestion_refresh_due = True
        self._push()
        active = {item.get("session_id") for item in self.snapshot.get("sessions", [])}
        self._remove_vanished(active)
        self.pushed = {sid for sid in active if isinstance(sid, str)}

    def _suggestion_enabled(self) -> bool:
        sources = self.call_host("suggestions.sources", {})
        values = sources.get("sources") if isinstance(sources, dict) else None
        if not isinstance(values, list):
            raise LinearError("Could not read Linear suggestion source settings from AoE.")
        matching = [
            source
            for source in values
            if isinstance(source, dict) and source.get("criterion") == suggestion_data.CRITERION
        ]
        if len(matching) != 1 or not isinstance(matching[0].get("enabled"), bool):
            raise LinearError("AoE returned invalid Linear suggestion source settings.")
        return bool(matching[0]["enabled"])

    def _publish_suggestions(self, items: list[dict[str, Any]]) -> None:
        result = self.call_host("suggestions.set", {"items": items})
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise LinearError("AoE rejected the Linear suggestions snapshot.")

    def _suggestion_error(self, message: str) -> None:
        self.send(
            {
                "jsonrpc": "2.0",
                "id": next(_ids),
                "method": "suggestions.error",
                "params": {"message": message.encode("utf-8")[:4096].decode("utf-8", errors="ignore")},
            }
        )

    def _coverage(self) -> frozenset[str]:
        return frozenset(_session_identifiers(self.snapshot))

    def _session_ids(self) -> list[str]:
        return sorted(str(session.get("session_id")) for session in self.snapshot.get("sessions", []))

    def _host_sessions_changed(self, discovered: list[Any]) -> bool:
        """Whether the host reports different sessions than the snapshot discovery used.

        The snapshot only advances on the refresh interval, so it cannot answer this itself when
        polling is disabled; an unanswered host request is not evidence of a change.
        """
        active = self.sessions()
        if active is None:
            return False
        return sorted(str(session.get("id")) for session in active) != discovered

    def _discard_covered_snapshot(self) -> None:
        """Keep the last-good queue for now: retry once, then wait for the next interval.

        A snapshot the host's sessions have already outrun can be dropped again for the same
        coverage, so re-paging Linear immediately every time would spin.
        """
        coverage = self._coverage()
        self.refresh_due = True
        # Never clear a refresh the host or a settings change already queued; only decline to
        # re-arm discovery for a coverage this worker has already discarded once.
        if coverage != self.discarded_coverage:
            self.suggestion_refresh_due = True
        self.discarded_coverage = coverage

    def _publish_suggestion_items(self, items: list[dict[str, Any]]) -> None:
        try:
            self._publish_suggestions(items)
            # A switched-off source publishes an empty queue, which no session change can make stale.
            self.published_coverage = None if self.suggestion_source_enabled is False else self._coverage()
            self.discarded_coverage = None
        except (LinearError, ValueError, TypeError) as exc:
            self._suggestion_error(str(exc))
        except Exception:  # noqa: BLE001  a rejected snapshot must not block session refresh.
            self._suggestion_error("Linear suggestion refresh failed unexpectedly.")

    def _start_suggestion_refresh(self) -> None:
        """Page Linear on a worker thread so commands keep flowing during discovery.

        Only the network work leaves the loop thread: ``call_host`` drains the inbox while it
        waits for a reply, so two threads waiting on host RPCs would steal each other's
        responses. The thread hands its outcome back through the inbox instead.
        """
        self.suggestion_refresh_due = False
        if self.suggestions_in_flight:
            # Discovery already covers this request; republish as soon as it reports back.
            self.suggestion_refresh_pending = True
            return
        self.next_suggestion_refresh = time.monotonic() + self.suggestion_interval
        try:
            enabled = self._suggestion_enabled()
            if self.suggestion_source_enabled is False:
                # While the source was off the freshness check skipped the checkout probe, so
                # nothing the snapshot holds was validated against the live branches: the
                # coverage may describe a branch the session has already left.
                self.suggestion_rebuild_pending = True
            self.suggestion_source_enabled = enabled
            if not enabled:
                self._publish_suggestion_items([])
                return
            if self.suggestion_rebuild_pending:
                # Rebuild first: while the source was off nothing validated these checkouts, so
                # the snapshot may describe a branch the session has already left.
                self.refresh()
                if self.suggestion_rebuild_pending:
                    # The rebuild did not land, so this pass declines to discover on coverage the
                    # disabled period never validated. The flag outlives the failed attempt, and
                    # the deadline above retries it without restoring probes while the source is
                    # off.
                    return
            settings = dict(self.suggestion_settings)
            self.suggestions_in_flight = True
            threading.Thread(
                target=self._discover_suggestions,
                args=(settings, _session_identifiers(self.snapshot), self._session_ids()),
                name="linear-suggestions",
                daemon=True,
            ).start()
        except (LinearError, ValueError, TypeError) as exc:
            self.suggestions_in_flight = False
            self._suggestion_error(str(exc))
        except Exception:  # noqa: BLE001  suggestion failures must not block session refresh.
            self.suggestions_in_flight = False
            sys.stderr.write("Linear suggestion refresh failed unexpectedly.\n")
            self._suggestion_error("Linear suggestion refresh failed unexpectedly.")

    def _discover_suggestions(self, settings: dict[str, Any], covered: set[str], session_ids: list[str]) -> None:
        """Run the paging requests off the loop thread and hand the outcome back."""
        credential: list[str] = []
        try:
            outcome: dict[str, Any] = {
                "items": suggestion_data.build_suggestions(
                    settings, session_identifiers=covered, credential_out=credential
                )
            }
        except (LinearError, ValueError, TypeError) as exc:
            outcome = {"message": str(exc)}
        except Exception:  # noqa: BLE001  one discovery crash must not end the worker.
            sys.stderr.write("Linear suggestion refresh failed unexpectedly.\n")
            outcome = {"message": "Linear suggestion refresh failed unexpectedly."}
        # The loop drops this result if the scope, identity, or sessions it was built against changed.
        outcome["settings"] = settings
        outcome["covered"] = covered
        outcome["sessions"] = session_ids
        if credential:
            outcome["credential"] = credential[0]
        self.inbox.put({"method": SUGGESTIONS_DONE, "params": outcome})

    def _finish_suggestions(self, params: Any) -> None:
        """Stage a discovery result; the loop publishes it so host RPCs stay unserialized."""
        self.suggestions_in_flight = False
        self.suggestion_outcome = params if isinstance(params, dict) else {}
        self.suggestions_ready = True

    def _flush_suggestions(self) -> None:
        """Publish a complete successful snapshot, or report failure without clearing it."""
        self.suggestions_ready = False
        outcome = self.suggestion_outcome or {}
        self.suggestion_outcome = None
        if self.suggestion_refresh_pending:
            self.suggestion_refresh_pending = False
            self.suggestion_refresh_due = True
        settings = outcome.get("settings")
        if isinstance(settings, dict) and settings != self.suggestion_settings:
            # Workflow states or scopes changed while this query was paging, so the snapshot
            # describes a superseded queue: keep the last-good one and refetch instead.
            self.suggestion_refresh_due = True
            return
        items = outcome.get("items")
        if isinstance(items, list):
            credential = outcome.get("credential")
            snapshot_credential = self.snapshot.get("credential")
            if isinstance(credential, str) and snapshot_credential != credential:
                # The query used another identity's token or resumed after the snapshot switched
                # identity, so its coverage and queue cannot be published for the current one.
                self.refresh_due = True
                self.suggestion_refresh_due = True
                self.discarded_coverage = self._coverage()
                return
            discovered = outcome.get("sessions")
            if isinstance(discovered, list) and self._host_sessions_changed(discovered):
                # A session started or vanished while this query was paging, and the snapshot
                # may never learn about it, so rebuild both instead of publishing the queue.
                self.suggestion_coverage_resync = False
                self._discard_covered_snapshot()
                return
            if outcome.get("covered") != self._coverage():
                # A session started or vanished while this query was paging, so its session
                # coverage is superseded: keep the last-good queue and refetch instead of
                # publishing a snapshot that hides work or repeats a session.
                self._discard_covered_snapshot()
                return
            self._publish_suggestion_items(items)
            return
        message = outcome.get("message")
        self._suggestion_error(
            message if isinstance(message, str) and message else "Linear suggestion refresh failed unexpectedly."
        )

    def _remove_vanished(self, active: set[Any]) -> None:
        for sid in self.pushed - active:
            for slot, slot_id in (ROW_BADGE_SLOT, PANE_SLOT):
                params = {"slot": slot, "id": slot_id, "session_id": sid}
                self.send({"jsonrpc": "2.0", "id": next(_ids), "method": "ui.state.remove", "params": params})

    def _push(self) -> None:
        for params in session_payloads(self.snapshot, self.selected, show_priority=self.show_priority):
            self.send({"jsonrpc": "2.0", "id": next(_ids), "method": "ui.state.set", "params": params})

    def _command_result(self, method: str, params: dict[str, Any]) -> Any:
        if method in ("plugin.agent-of-empires.linear.status", "plugin.agent-of-empires.linear.open"):
            if not isinstance(params, dict) or set(params) - {"path", "selected"}:
                raise ValueError("Unknown parameter")
            path = params.get("path", ".")
            selected = params.get("selected")
            if not isinstance(path, str) or (selected is not None and not isinstance(selected, str)):
                raise ValueError("path and selected must be strings")
            if method == "plugin.agent-of-empires.linear.status":
                return linear_status(path, selected=selected, use_pull_requests=self.use_pull_requests)
            return linear_open(
                path,
                selected=selected,
                open_browser=True,
                use_pull_requests=self.use_pull_requests,
            )
        if method == "linear.status":
            return linear_status(
                _path(params),
                selected=params.get("issue"),
                use_pull_requests=self.use_pull_requests,
            )
        if method in ("linear.open", "plugin.agent-of-empires.linear.open"):
            return linear_open(
                _path(params),
                selected=params.get("issue"),
                use_pull_requests=self.use_pull_requests,
            )
        if method in ("linear.refresh", "plugin.agent-of-empires.linear.refresh", SELECT_METHOD):
            return {"accepted": True}
        raise UnknownMethodError(method)

    def _after_command(self, method: str, params: dict[str, Any]) -> None:
        if method in ("linear.refresh", "plugin.agent-of-empires.linear.refresh"):
            self.refresh_due = True
        elif method == SELECT_METHOD:
            sid = params.get("session_id")
            identifier = params.get("issue")
            if isinstance(sid, str) and isinstance(identifier, str):
                self.selected[sid] = identifier
                self._push()

    def _request_suggestion_refresh(self, params: Any) -> None:
        if isinstance(params, dict):
            minutes = params.get("refresh_minutes")
            if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes in (5, 15, 30, 60, 120):
                self.suggestion_interval = minutes * 60
        self.suggestion_refresh_due = True

    def handle(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        if not isinstance(method, str):
            return
        if method == SUGGESTIONS_DONE:
            self._finish_suggestions(message.get("params"))
            return
        if method == SETTINGS_CHANGED:
            # The host notifies after a settings write; the outer loop re-reads config.get and
            # repaints, so a toggle such as include_snoozed applies without a worker restart.
            self.configure_due = True
            return
        self._dispatch(method, message)

    def _dispatch(self, method: str, message: dict[str, Any]) -> None:
        params = message.get("params") or {}
        msg_id = message.get("id")
        try:
            if method == "suggestions.refresh":
                self._request_suggestion_refresh(params)
                return
            result = self._command_result(method, params)
            self._after_command(method, params)
        except UnknownMethodError:
            if isinstance(msg_id, int):
                self.send(_error(msg_id, "method_not_found", f"Unknown method: {method}"))
            return
        except (LinearError, ValueError) as exc:
            if isinstance(msg_id, int):
                self.send(_error(msg_id, getattr(exc, "kind", "invalid_request"), str(exc)))
            return
        except Exception:  # noqa: BLE001  isolate malformed requests and unexpected repaint failures.
            if isinstance(msg_id, int):
                self.send(_error(msg_id, "internal_error", "Linear command failed unexpectedly."))
            return
        if isinstance(msg_id, int):
            self.send(_response(msg_id, result))

    def _configure(self) -> None:
        result = self.call_host("config.get", {"key": "ui_refresh_secs"})
        value = result.get("value") if isinstance(result, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            self.interval = min(value, 86400)
        else:
            raw = os.environ.get("AOE_LINEAR_UI_REFRESH_SECS")
            if raw is not None:
                try:
                    self.interval = min(max(0, int(raw)), 86400)
                except ValueError:
                    self.interval = DEFAULT_REFRESH_SECS
        self._configure_boolean("ignore_submodules")
        self._configure_boolean("show_priority")
        self._configure_boolean("use_pull_requests")
        self._configure_boolean("include_snoozed")
        for key in (
            "suggestion_up_next_states",
            "suggestion_team_scope",
            "suggestion_project_scope",
            "suggestion_project_statuses",
        ):
            result = self.call_host("config.get", {"key": key})
            value = result.get("value") if isinstance(result, dict) else None
            if isinstance(value, str):
                self.suggestion_settings[key] = value

    def _configure_boolean(self, key: str) -> None:
        result = self.call_host("config.get", {"key": key})
        value = result.get("value") if isinstance(result, dict) else None
        if isinstance(value, bool):
            setattr(self, key, value)

    def _apply_settings_change(self) -> None:
        """Reload settings after a host settings write so the next poll uses the new values."""
        self.configure_due = False
        self._configure()
        self.refresh_due = True
        # Suggestion scope and workflow states are settings too; republish the queue now
        # instead of leaving the old scope visible until the next suggestion deadline.
        self.suggestion_refresh_due = True

    def _scheduled_refresh(self) -> None:
        self.refresh_due = False
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001  one failed poll must not terminate the worker.
            sys.stderr.write(f"Linear refresh failed unexpectedly ({type(exc).__name__}).\n")
        finally:
            self.next_refresh = time.monotonic() + self.interval if self.interval else float("inf")

    def _checkout_branches(self, sessions: list[dict[str, Any]]) -> dict[str, frozenset[tuple[str, str]]]:
        """Each session's checkout identity, from local git only.

        A session keeps its id when it switches branches, and the branch is what decides which
        issues it covers. Local discovery costs a git call per checkout and no Linear request,
        which is what makes it affordable on the suggestion path with polling disabled.
        """
        branches: dict[str, frozenset[tuple[str, str]]] = {}
        for session in sessions:
            session_id = session.get("id")
            if not isinstance(session_id, str):
                continue
            checkouts = refresh_data.discover_checkouts(session, ignore_submodules=self.ignore_submodules)
            branches[session_id] = frozenset((checkout["path"], checkout["branch"]) for checkout in checkouts)
        return branches

    def _snapshot_checkout_branches(self) -> dict[str, frozenset[tuple[str, str]]]:
        """The checkout identity the snapshot's coverage was built from."""
        branches: dict[str, frozenset[tuple[str, str]]] = {}
        for session in self.snapshot.get("sessions", []):
            repos = session.get("repos")
            session_id = session.get("session_id")
            if not isinstance(session_id, str):
                continue
            # A session the snapshot recorded no checkouts for covers no branches, which has to
            # compare equal to a session that locally discovers none.
            if not isinstance(repos, list):
                branches[session_id] = frozenset()
                continue
            branches[session_id] = frozenset(
                (repo["path"], repo["branch"])
                for repo in repos
                if isinstance(repo, dict) and isinstance(repo.get("path"), str) and isinstance(repo.get("branch"), str)
            )
        return branches

    def _sessions_changed(self) -> bool:
        """Whether the host reports sessions the snapshot's coverage no longer describes.

        Suggestion eligibility derives session coverage from that snapshot, which only advances
        on the refresh interval and never advances when polling is disabled, so a session created
        or archived since then would otherwise keep stale coverage forever. A session that stays
        while it switches branches is the same problem in a different shape: it keeps its id but
        covers a different issue, which would both hide the old one and suggest the new one. Ids
        are therefore compared together with the branches the snapshot's coverage came from. An
        unanswered host request is not evidence of a change and leaves coverage in place, and a
        switched-off source skips the check so it cannot become polling by another name.
        """
        if self.suggestion_source_enabled is False:
            return False
        active = self.sessions()
        if active is None:
            return False
        current = {session.get("id") for session in active}
        known = {session.get("session_id") for session in self.snapshot.get("sessions", [])}
        if current != known:
            return True
        return self._checkout_branches(active) != self._snapshot_checkout_branches()

    def _work_pending(self) -> bool:
        """Whether work queued outside the loop still has to run before waiting."""
        return self.configure_due or self.refresh_due or self.suggestion_refresh_due or self.suggestions_ready

    def _run_due_work(self) -> None:
        """Run the settings reload, pending publish, and refreshes that are due."""
        if self.configure_due:
            self._apply_settings_change()
        if self.suggestions_ready:
            self._flush_suggestions()
        if self.refresh_due or time.monotonic() >= self.next_refresh:
            self._scheduled_refresh()
        if not self.stopped and (self.suggestion_refresh_due or time.monotonic() >= self.next_suggestion_refresh):
            if not self.suggestion_coverage_resync and self._sessions_changed():
                # Rebuild the snapshot first so coverage is not derived from a session list that
                # is already out of date; the next pass retries once either way.
                self.suggestion_coverage_resync = True
                self.refresh_due = True
                self.suggestion_refresh_due = True
            else:
                self.suggestion_coverage_resync = False
                self._start_suggestion_refresh()

    def run(self) -> None:
        threading.Thread(target=self._read, daemon=True).start()
        self._configure()
        while not self.stopped:
            self._run_due_work()
            if self.stopped:
                break
            if self._work_pending():
                # Host RPCs above dispatch messages from the inbox, so a refresh request or a
                # settings change can arrive mid-refresh. Run it now instead of sleeping until
                # the next deadline, which can be hours away.
                continue
            deadline = min(self.next_refresh, self.next_suggestion_refresh)
            timeout = max(0.0, deadline - time.monotonic())
            try:
                item = self.inbox.get(timeout=timeout)
            except queue.Empty:
                continue
            if item is EOF:
                break
            self.handle(item)


def main() -> None:
    Runtime().run()


if __name__ == "__main__":
    main()
