"""Status and open command behavior."""

from __future__ import annotations

import os
import webbrowser
from typing import Any
from urllib.parse import quote

import httpx

from aoe_linear_plugin.auth import resolve_token
from aoe_linear_plugin.client import LinearClient
from aoe_linear_plugin.discovery import checkout_for_path, commit_messages, pull_request_hints
from aoe_linear_plugin.errors import LinearError
from aoe_linear_plugin.resolver import branch_is_linear, identifiers_in_text, resolve_branch, selected_issue

AUTH_HINT = (
    "Set LINEAR_API_KEY (or LINEAR_TOKEN) with Linear read access, sign in with the Linear CLI "
    "(linear auth login), or write the key to ~/.config/linear/api_key."
)

# ``(path, branch) -> linked``. A branch can be linked only through Linear's VCS metadata, which
# no local hint names (an issue whose branch is ``status``). The command path polls, so a lookup
# failure after an earlier success must report the outage instead of the checkout looking
# unlinked. The worker refreshes from one thread, so a plain dict is enough.
_known_links: dict[tuple[str, str], bool] = {}
_LINK_MEMORY_LIMIT = 64


def _remember_link(key: tuple[str, str], *, linked: bool) -> None:
    """Record the latest evidence, dropping only the oldest entry to stay bounded.

    A poll for an already remembered checkout must not cost the other checkouts their linkage,
    since one of them may depend on it to report the next outage instead of looking unlinked.
    """
    if key in _known_links:
        _known_links[key] = linked
        return
    if len(_known_links) >= _LINK_MEMORY_LIMIT:
        del _known_links[next(iter(_known_links))]
    _known_links[key] = linked


def issue_url(issue: dict[str, Any]) -> str:
    """Use Linear's canonical URL, falling back to the standard identifier route."""
    url = issue.get("url")
    if isinstance(url, str) and url.startswith("https://linear.app/"):
        return url
    identifier = issue.get("identifier")
    return f"https://linear.app/issue/{quote(identifier, safe='-')}" if isinstance(identifier, str) else ""


def _summary(issue: dict[str, Any] | None, branch: str) -> str:
    if issue is None:
        return f"Linear: no issue linked to {branch}"
    state = issue.get("state") or {}
    return f"{issue.get('identifier', 'Issue')}: {issue.get('title', '')} ({state.get('name', 'unknown')})"


def linear_status(
    path: str = ".",
    *,
    env: dict[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    selected: str | None = None,
    use_pull_requests: bool = True,
) -> dict[str, Any]:
    """Return fail-soft issue state for the current branch."""
    result: dict[str, Any] = {
        "summary": "Linear: not a git checkout",
        "branch": None,
        "issues": [],
        "selected": None,
        "linked": False,
        "error": None,
    }
    checkout = checkout_for_path(path)
    if checkout is None:
        return result
    branch = checkout["branch"]
    result["branch"] = branch
    # A checkout whose branch, recent commits, and pull request text never name a Linear issue
    # is treated as not using Linear, so a missing key or an unreachable API reports a neutral
    # summary instead of an error. Commit subjects and pull request text recover worktree
    # branches named after the task instead; the pull request lookup runs only as a last resort.
    key = (checkout["path"], branch)
    hints = commit_messages(checkout["path"])
    branch_linked = branch_is_linear(branch)
    if use_pull_requests and not branch_linked and not any(identifiers_in_text(hint) for hint in hints):
        hints.extend(pull_request_hints(checkout["path"], branch))
    evidence = branch_linked or any(identifiers_in_text(hint) for hint in hints)
    # Linkage proven earlier stays known, so this poll can report a failure rather than calling
    # a branch unlinked just because the request that would have proved it did not answer.
    linked = evidence or _known_links.get(key, False)
    result["linked"] = linked
    result["summary"] = f"Linear: no issue linked to {branch}"
    token = resolve_token(os.environ if env is None else env)
    if token is None:
        if linked:
            result["summary"] = "Linear: set LINEAR_API_KEY to show linked issues"
            result["error"] = {"kind": "auth", "hint": AUTH_HINT}
        return result
    try:
        with LinearClient(token, transport=transport) as client:
            issues = resolve_branch(client, branch, hints=hints)
    except LinearError as exc:
        if not linked:
            return result
        result["summary"] = f"Linear: {str(exc).splitlines()[0]}"
        result["error"] = {
            "kind": exc.kind,
            "hint": str(exc),
            **({"retry_after": exc.retry_after} if exc.retry_after is not None else {}),
        }
        return result
    current = selected_issue(issues, selected)
    result["issues"] = issues
    # A successful lookup is authoritative: it either found the issue or proved there is none,
    # so remembered linkage is replaced rather than added to.
    result["linked"] = evidence or bool(issues)
    _remember_link(key, linked=result["linked"])
    result["selected"] = current.get("identifier") if current else None
    result["summary"] = _summary(current, branch)
    return result


# The command surface already has one keyword per host concern; splitting them would move the
# complexity into every caller.
def linear_open(  # noqa: PLR0913
    path: str = ".",
    *,
    env: dict[str, str] | None = None,
    transport: httpx.BaseTransport | None = None,
    selected: str | None = None,
    open_browser: bool = False,
    use_pull_requests: bool = True,
) -> dict[str, str]:
    """Resolve an issue URL and optionally open it in the browser."""
    status = linear_status(
        path,
        env=env,
        transport=transport,
        selected=selected,
        use_pull_requests=use_pull_requests,
    )
    issue = selected_issue(status["issues"], selected)
    if issue is None:
        error = status["error"]
        if error:
            raise ValueError(error["hint"])
        if status["linked"]:
            raise ValueError("No Linear issue is linked to this branch.")
        # Fail soft for a checkout Linear is not part of, like the GitHub plugin's compare fallback.
        return {"url": "", "kind": "none", "identifier": ""}
    url = issue_url(issue)
    if open_browser:
        webbrowser.open(url)
    return {"url": url, "kind": "issue", "identifier": issue.get("identifier", "")}
