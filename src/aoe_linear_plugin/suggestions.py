"""Discover current-user Linear work that qualifies as session suggestions."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from aoe_linear_plugin.auth import resolve_token
from aoe_linear_plugin.client import LinearClient, rate_limit_cooldown
from aoe_linear_plugin.errors import LinearError, LinearGraphQLError, LinearRateLimitError

MAX_ITEMS = 500
CRITERION = "assigned_up_next"
# The host rejects a longer mapping key, which is also the group heading a user reads.
MAX_KEY_BYTES = 256

# The queue is the work a session would start next. It covers the workflow states an issue passes
# through before it is done (triage, backlog, in progress, and verification) and the projects a
# lead is responsible for before that project has started. Cycle membership is deliberately not
# part of the rule, so a workspace that stopped using cycles still produces suggestions.
DEFAULT_STATES = ["Triage", "Todo", "Up Next", "In Progress", "Testing"]
DEFAULT_PROJECT_STATUSES = ["Planned"]

# A project status has a name the workspace can change and a lifecycle type it cannot, so a
# configured status that names a type keeps matching a renamed status of that type.
PROJECT_STATUS_TYPES = frozenset({"backlog", "planned", "started", "paused", "completed", "canceled"})

# Linear's ID comparator accepts only canonical UUIDs. A team key such as `ENG` in that
# comparator makes the entire filter fail argument validation, so classify scope values by shape.
TEAM_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

ISSUES_QUERY = """query AssignedSuggestionIssues($after: String, $filter: IssueFilter!) {
      issues(first: 100, after: $after, filter: $filter) {
        nodes {
          id identifier title url description priority createdAt
          state { name type }
          assignee { id }
          team { id key name }
          project { id name }
        }
        pageInfo { hasNextPage endCursor }
      }
    }"""

PROJECTS_QUERY = """query SuggestedLeadProjects($after: String, $filter: ProjectFilter!) {
      projects(first: 100, after: $after, filter: $filter) {
        nodes {
          id name url description slugId priority createdAt
          status { id name type }
          lead { id }
        }
        pageInfo { hasNextPage endCursor }
      }
    }"""


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _bounded(value: str, limit: int) -> str:
    return value.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _setting_list(value: Any, default: list[str], name: str) -> list[str]:
    if value is None:
        return default
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a comma-separated list.")
    return sorted({part.strip() for part in value.split(",") if part.strip()}) or default


def _refuse_while_limited() -> None:
    """Stop before spending a request Linear is currently rejecting for this credential."""
    remaining = rate_limit_cooldown()
    if remaining > 0:
        raise LinearRateLimitError(
            "Linear rate limit reached; suggestion refresh will retry after the reset.",
            retry_after=remaining,
        )


def _valid_source_url(url: Any) -> bool:
    if not isinstance(url, str) or not url:
        return False
    try:
        parsed_url = urlsplit(url)
    except ValueError:
        return False
    return (
        url.isascii()
        and not any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\" for char in url)
        and "://" in url
        and parsed_url.scheme.lower() in {"http", "https"}
        and parsed_url.hostname is not None
        and parsed_url.hostname.isascii()
        and "%" not in parsed_url.hostname
        and parsed_url.username is None
        and parsed_url.password is None
        and len(url.encode("utf-8")) <= 2048
    )


def _scoped(issue: dict[str, Any], teams: set[str], projects: set[str]) -> bool:
    team = issue.get("team") or {}
    project = issue.get("project") or {}
    return (not teams or team.get("key") in teams or team.get("id") in teams) and (
        not projects or project.get("name") in projects or project.get("id") in projects
    )


def _pages(
    client: LinearClient,
    query: str,
    variables: dict[str, Any],
    connection_key: str,
    label: str,
) -> list[dict[str, Any]]:
    """Collect every node of one paginated Linear connection."""
    after: str | None = None
    seen_cursors: set[str] = set()
    nodes: list[dict[str, Any]] = []
    while True:
        # Session polling shares this credential, so a later page during a cooldown the other
        # surfaces established would only spend a request Linear is already rejecting.
        _refuse_while_limited()
        result = client.execute(query, {**variables, "after": after})
        connection = result.get(connection_key)
        page = connection.get("pageInfo") if isinstance(connection, dict) else None
        batch = connection.get("nodes") if isinstance(connection, dict) else None
        if not isinstance(batch, list) or not isinstance(page, dict) or not isinstance(page.get("hasNextPage"), bool):
            raise LinearGraphQLError(f"Linear returned an incomplete {label} page.")
        nodes.extend(node for node in batch if isinstance(node, dict))
        if not page["hasNextPage"]:
            return nodes
        cursor = page.get("endCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            raise LinearGraphQLError(f"Linear returned an invalid {label} pagination cursor.")
        seen_cursors.add(cursor)
        after = cursor


def _group_key(*names: Any) -> str | None:
    """The human-readable key AoE groups and maps this suggestion's session under.

    The host shows the key as the suggestion group's heading, so a Linear project name
    (or, for an issue without a project, its team name) reads better than an opaque UUID.
    A missing name falls back to the next candidate, and the last is the stable id.
    """
    for name in names:
        if isinstance(name, str) and name.strip():
            return _bounded(name.strip(), MAX_KEY_BYTES)
    return None


def _disambiguate_mapping_keys(items: list[dict[str, Any]]) -> None:
    """Keep two different Linear groups from sharing one mapping key.

    The host stores the user's project mapping per key, so two groups that happen to
    share a readable name, such as one project name per team, would share one mapping
    and a session started from either could open in the other's repository. A key one
    group holds is left as it is. A key several groups hold is replaced by the name
    plus the group's stable id, which an issue inside a project and that project's own
    suggestion share, so the two stay linked to one mapping.
    """
    owners: dict[str, set[str]] = {}
    for item in items:
        key = item.get("mapping_key")
        group = item.get("_group_id")
        if isinstance(key, str) and isinstance(group, str):
            owners.setdefault(key, set()).add(group)
    # A key one group holds is reserved first, so a generated key can never take it.
    taken = {key for key, groups in owners.items() if len(groups) == 1}
    assigned: dict[tuple[str, str], str] = {}
    for key in sorted(key for key, groups in owners.items() if len(groups) > 1):
        for group in sorted(owners[key]):
            assigned[key, group] = _unique_mapping_key(key, group, taken)
            taken.add(assigned[key, group])
    for item in items:
        key = item.get("mapping_key")
        group = item.get("_group_id")
        if isinstance(key, str) and isinstance(group, str) and (key, group) in assigned:
            item["mapping_key"] = assigned[key, group]


def _unique_mapping_key(name: str, group: str, taken: set[str]) -> str:
    """The name plus a stable id, cut so the id survives and no other key holds it.

    The id is what tells two same-named groups apart, so it is appended after the name
    is cut to fit, never cut with it. A name that a generated key would collide with is
    already in ``taken``, and the id plus a counter keeps the result distinct from it.
    """
    attempt = 0
    while True:
        marker = f" ({group})" if attempt == 0 else f" ({group} {attempt})"
        room = max(0, MAX_KEY_BYTES - len(marker.encode("utf-8")))
        candidate = f"{_bounded(name, room)}{marker}"
        if candidate not in taken:
            return candidate
        attempt += 1


def _suggestion(issue: dict[str, Any]) -> dict[str, Any] | None:
    issue_id = issue.get("id")
    identifier = issue.get("identifier")
    title = issue.get("title")
    url = issue.get("url")
    if not (
        isinstance(issue_id, str)
        and issue_id.strip()
        and isinstance(identifier, str)
        and identifier.strip()
        and isinstance(title, str)
        and title.strip()
    ):
        return None
    if not _valid_source_url(url) or len(issue_id.encode("utf-8")) > 256:
        raise LinearGraphQLError("Linear returned an invalid suggestion identity or URL.")
    project = issue.get("project") or {}
    project_name = project.get("name")
    description = issue.get("description")
    details = (
        description.strip()
        if isinstance(description, str) and description.strip()
        else "No issue description provided."
    )
    team = issue.get("team") or {}
    state_name = (issue.get("state") or {}).get("name") or "Linear"
    priority = issue.get("priority")
    team_name = team.get("name") or "Linear"
    display_title = _bounded(f"{identifier}: {title}", 512)
    mapping_key = _group_key(project_name, team.get("name"), team.get("key"), team.get("id"))
    group_id = _group_key(project.get("id"), team.get("id"))
    return {
        "id": issue_id,
        "title": display_title,
        "reason": _bounded(f"Assigned to you · {state_name} · {team_name}", 2048),
        "source_url": url,
        "source_ref": _bounded(identifier, 2048),
        "preview": _bounded(details, 16384),
        **({"mapping_key": mapping_key} if isinstance(mapping_key, str) and mapping_key else {}),
        "criterion": CRITERION,
        "variables": {
            "identifier": _bounded(identifier, 2048),
            "title": _bounded(title, 2048),
            "url": _bounded(_text(url), 2048),
            "team": _bounded(str(team_name), 2048),
            "project": _bounded(_text(project_name), 2048),
        },
        "draft": {
            "title": display_title,
            "prompt": _bounded(f"Work on this Linear issue: {title} ({identifier}).\n\nSource: {url}", 65536),
        },
        "_priority": (
            priority if isinstance(priority, int) and not isinstance(priority, bool) and 1 <= priority <= 4 else 5
        ),
        "_created": issue.get("createdAt") or "",
        "_group_id": group_id,
    }


def _project_suggestion(project: dict[str, Any]) -> dict[str, Any] | None:
    """One project the viewer leads, described the same way an issue suggestion is."""
    project_id = project.get("id")
    name = project.get("name")
    url = project.get("url")
    if not isinstance(project_id, str) or not project_id.strip():
        return None
    if not isinstance(name, str) or not name.strip():
        return None
    if not _valid_source_url(url) or len(project_id.encode("utf-8")) > 256:
        raise LinearGraphQLError("Linear returned an invalid suggestion identity or URL.")
    status = project.get("status") or {}
    status_name = status.get("name")
    if not isinstance(status_name, str) or not status_name:
        status_name = "Project"
    description = project.get("description")
    details = (
        description.strip()
        if isinstance(description, str) and description.strip()
        else "No project description provided."
    )
    slug = project.get("slugId")
    priority = project.get("priority")
    display_title = _bounded(name, 512)
    mapping_key = _group_key(name, project_id)
    group_id = _group_key(project_id)
    if mapping_key is None:
        raise LinearGraphQLError("Linear returned an invalid suggestion project key.")
    return {
        "id": project_id,
        "title": display_title,
        "reason": _bounded(f"You lead this project · {status_name}", 2048),
        "source_url": url,
        "source_ref": _bounded(slug if isinstance(slug, str) and slug.strip() else name, 2048),
        "preview": _bounded(details, 16384),
        "mapping_key": mapping_key,
        "criterion": CRITERION,
        "variables": {
            "identifier": _bounded(slug if isinstance(slug, str) else "", 2048),
            "title": _bounded(name, 2048),
            "url": _bounded(_text(url), 2048),
            "team": "",
            "project": _bounded(name, 2048),
        },
        "draft": {
            "title": display_title,
            "prompt": _bounded(f"Work on this Linear project: {name}.\n\nSource: {url}", 65536),
        },
        "_priority": (
            priority if isinstance(priority, int) and not isinstance(priority, bool) and 1 <= priority <= 4 else 5
        ),
        "_created": project.get("createdAt") or "",
        "_group_id": group_id,
    }


def _team_filter(scope: set[str]) -> dict[str, Any]:
    """Match a project with any associated team in scope, so paging cannot hide a match.

    Linear's id comparator accepts UUIDs only, so a configured team key must never be sent to
    it. Split by shape: keys use the string comparator and UUIDs use the id comparator.
    """
    values = sorted(scope)
    ids = [value for value in values if TEAM_ID.fullmatch(value)]
    keys = [value for value in values if not TEAM_ID.fullmatch(value)]
    clauses: list[dict[str, Any]] = []
    if keys:
        clauses.append({"key": {"in": keys}})
    if ids:
        clauses.append({"id": {"in": ids}})
    return {"some": clauses[0] if len(clauses) == 1 else {"or": clauses}}


def _project_status_filter(statuses: Iterable[str]) -> dict[str, Any]:
    """Match a configured project status by its workspace name or by its lifecycle type."""
    names = sorted(statuses)
    types = sorted({name.lower() for name in names if name.lower() in PROJECT_STATUS_TYPES})
    clauses: list[dict[str, Any]] = [{"name": {"in": names}}]
    if types:
        clauses.append({"type": {"in": types}})
    return {"or": clauses}


def _queue_issues(
    issues: Iterable[dict[str, Any]],
    viewer_id: str,
    *,
    states: set[str],
    covered: set[str],
) -> list[dict[str, Any]]:
    """Issues assigned to the viewer in an eligible, unfinished, uncovered state."""
    output: list[dict[str, Any]] = []
    for issue in issues:
        state = issue.get("state") or {}
        assignee = issue.get("assignee") or {}
        if (
            assignee.get("id") != viewer_id
            or state.get("name") not in states
            or state.get("type") in {"completed", "canceled"}
        ):
            continue
        identifier = issue.get("identifier")
        if isinstance(identifier, str) and identifier.casefold() in covered:
            continue
        suggestion = _suggestion(issue)
        if suggestion:
            output.append(suggestion)
    return output


def _queue_projects(
    projects: Iterable[dict[str, Any]],
    viewer_id: str,
    *,
    statuses: list[str],
    project_scope: set[str],
) -> list[dict[str, Any]]:
    """Lead projects whose status matches, re-checking what the request filtered on.

    Team scope is left to the request: a project's team connection is paginated, so checking the
    first page here could drop a project whose matching team sits beyond it.
    """
    status_names = set(statuses)
    status_types = {name.lower() for name in status_names if name.lower() in PROJECT_STATUS_TYPES}
    output: list[dict[str, Any]] = []
    for project in projects:
        lead = project.get("lead") or {}
        project_id = project.get("id")
        status = project.get("status") or {}
        matches_status = status.get("name") in status_names or (
            isinstance(status.get("type"), str) and status["type"].lower() in status_types
        )
        if lead.get("id") != viewer_id or not isinstance(project_id, str) or not matches_status:
            continue
        # The project scope names the AoE projects a suggestion can target, so it applies to a
        # project suggestion the same way it applies to an issue inside that project.
        if project_scope and not {project.get("name"), project_id} & project_scope:
            continue
        suggestion = _project_suggestion(project)
        if suggestion:
            output.append(suggestion)
    return output


def discover_suggestions(
    client: LinearClient,
    *,
    settings: dict[str, Any] | None = None,
    session_identifiers: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Fetch eligible current-user work and return a complete, qualified snapshot.

    ``session_identifiers`` are the issues already linked to an active session, and an issue
    covered by one is omitted: that session is the thing a suggestion would otherwise duplicate,
    which matters for in-progress work. Archived sessions are not in the snapshot, so work whose
    session is already finished, such as an issue waiting in Testing, still gets suggested.
    """
    config = settings or {}
    states = set(_setting_list(config.get("suggestion_up_next_states"), DEFAULT_STATES, "suggestion_up_next_states"))
    teams = set(_setting_list(config.get("suggestion_team_scope"), [], "suggestion_team_scope"))
    projects = set(_setting_list(config.get("suggestion_project_scope"), [], "suggestion_project_scope"))
    project_statuses = _setting_list(
        config.get("suggestion_project_statuses"),
        DEFAULT_PROJECT_STATUSES,
        "suggestion_project_statuses",
    )
    covered = {
        identifier.casefold()
        for identifier in session_identifiers
        if isinstance(identifier, str) and identifier.strip()
    }
    viewer = client.execute("query SuggestionViewer { viewer { id } }").get("viewer")
    viewer_id = viewer.get("id") if isinstance(viewer, dict) else None
    if not isinstance(viewer_id, str) or not viewer_id:
        raise LinearGraphQLError("Linear did not return the authenticated user identity.")
    assigned_issues = _pages(
        client,
        ISSUES_QUERY,
        {
            "filter": {
                "assignee": {"id": {"eq": viewer_id}},
                "state": {"name": {"in": sorted(states)}, "type": {"nin": ["completed", "canceled"]}},
                # Work waiting on another open issue is not work a session can start yet;
                # Linear counts a link whose blocker is closed as a related link, not this.
                "hasBlockedByRelations": {"eq": False},
            }
        },
        "issues",
        "assigned-issues",
    )
    project_filter: dict[str, Any] = {
        "lead": {"id": {"eq": viewer_id}},
        "status": _project_status_filter(project_statuses),
    }
    if teams:
        project_filter["accessibleTeams"] = _team_filter(teams)
    lead_projects = _pages(
        client,
        PROJECTS_QUERY,
        {"filter": project_filter},
        "projects",
        "lead-projects",
    )
    scoped_issues = (issue for issue in assigned_issues if _scoped(issue, teams, projects))
    candidates = [
        *_queue_issues(scoped_issues, viewer_id, states=states, covered=covered),
        *_queue_projects(lead_projects, viewer_id, statuses=project_statuses, project_scope=projects),
    ]
    output: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for suggestion in candidates:
        if suggestion["id"] not in seen_ids:
            seen_ids.add(suggestion["id"])
            output.append(suggestion)
    _disambiguate_mapping_keys(output)
    for item in output:
        item.pop("_group_id")
    output.sort(key=lambda item: (item.pop("_priority"), item.pop("_created"), item["id"]))
    return output[:MAX_ITEMS]


def build_suggestions(
    settings: dict[str, Any] | None = None,
    *,
    env: dict[str, str] | None = None,
    session_identifiers: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """Use the existing daemon token configuration to build a fresh snapshot."""
    token = resolve_token(os.environ if env is None else env)
    if token is None:
        raise LinearError("Set LINEAR_API_KEY in the AoE daemon's environment and restart the daemon.")
    _refuse_while_limited()
    with LinearClient(token) as client:
        return discover_suggestions(client, settings=settings, session_identifiers=session_identifiers)
