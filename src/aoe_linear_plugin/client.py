"""Small authenticated Linear GraphQL client."""

from __future__ import annotations

import json
import math
import threading
import time
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from aoe_linear_plugin.auth import note_auth_rejected, token_fingerprint
from aoe_linear_plugin.errors import LinearAuthError, LinearGraphQLError, LinearNetworkError, LinearRateLimitError

API_URL = "https://api.linear.app/graphql"
ISSUE_FIELDS = """
  id identifier title url description priority branchName
  state { id name type color }
  assignee { id name displayName }
  team { id key name }
  project { id name url }
  cycle { id name number startsAt endsAt }
  labels { nodes { id name color } }
  attachments { nodes { id title subtitle url } }
  comments(last: 10) { nodes { id body user { name } } }
"""

# Linear rate limits are per credential, not per caller: the surfaces sharing a token
# share its reset, while a CLI credential switch must not inherit the old token's pause.
_cooldown_lock = threading.Lock()
_cooldown: dict[str, float] = {}


def _cooldown_key(token: str | None) -> str:
    return "" if token is None else token_fingerprint(token)


def rate_limit_cooldown(token: str | None = None) -> float:
    """Seconds left before Linear accepts requests again for this credential."""
    keys = [""] if token is None else [_cooldown_key(token), ""]
    with _cooldown_lock:
        hoists = [_cooldown.get(key, 0.0) for key in keys]
    return max(0.0, max(hoists) - time.monotonic())


def note_rate_limit(retry_after: float | None, token: str | None = None) -> None:
    """Remember Linear's reset time so later polls do not spend requests on a limited key."""
    key = _cooldown_key(token)
    until = time.monotonic() + (retry_after if retry_after is not None else 60.0)
    with _cooldown_lock:
        _cooldown[key] = max(_cooldown.get(key, 0.0), until)


class LinearClient:
    """Linear GraphQL transport with token auth and bounded timeouts."""

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = token
        self._client = httpx.Client(
            transport=transport,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            headers={"Authorization": token, "Content-Type": "application/json"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LinearClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def execute(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute one GraphQL query; partial GraphQL errors are not ignored."""
        try:
            response = self._client.post(API_URL, json={"query": query, "variables": variables or {}})
        except httpx.HTTPError as exc:
            raise LinearNetworkError("Could not reach Linear. Check network connectivity.") from exc
        if response.status_code in (401, 403):
            note_auth_rejected(self._token)
            raise LinearAuthError(
                "Linear rejected the API key. A key from `linear auth token`, LINEAR_API_KEY_FILE, or "
                "~/.config/linear/api_key is read again on the next refresh; a key taken from the environment "
                "changes only when the daemon is restarted with the new value."
            )
        if response.status_code == 429:
            retry_after = _rate_limit_delay(response.headers)
            note_rate_limit(retry_after, self._token)
            raise LinearRateLimitError(
                "Linear rate limit reached; cached issue data is being shown.",
                retry_after=retry_after,
            )
        if response.status_code >= 500:
            raise LinearNetworkError(f"Linear returned HTTP {response.status_code}; retry later.")
        try:
            return _graphql_response_data(response)
        except LinearRateLimitError as exc:
            note_rate_limit(exc.retry_after, self._token)
            raise

    def issue_by_identifier(self, identifier: str) -> dict[str, Any] | None:
        query = f"query IssueByIdentifier($id: String!) {{ issue(id: $id) {{{ISSUE_FIELDS}}} }}"
        issue = self.execute(query, {"id": identifier}).get("issue")
        return issue if isinstance(issue, dict) else None

    def issue_for_branch(self, branch: str) -> dict[str, Any] | None:
        """Look up one issue by its exact Linear VCS branch metadata."""
        query = f"""query IssueVcsBranchSearch($branchName: String!) {{
          issueVcsBranchSearch(branchName: $branchName) {{{ISSUE_FIELDS}}}
        }}"""
        issue = self.execute(query, {"branchName": branch}).get("issueVcsBranchSearch")
        return issue if isinstance(issue, dict) else None


def _graphql_response_data(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except (json.JSONDecodeError, ValueError) as exc:
        if response.status_code >= 400:
            raise LinearNetworkError(f"Linear returned HTTP {response.status_code}; check the API request.") from exc
        raise LinearNetworkError("Linear returned an invalid JSON response.") from exc
    if not isinstance(payload, dict):
        raise LinearNetworkError("Linear returned an invalid GraphQL response.")
    errors = payload.get("errors")
    if errors:
        raise _graphql_error(errors, response.headers)
    if response.status_code >= 400:
        raise LinearNetworkError(f"Linear returned HTTP {response.status_code}; check the API request.")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise LinearGraphQLError("Linear returned no GraphQL data.")
    return data


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        delay = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (OverflowError, TypeError, ValueError):
            return None
        if retry_at.tzinfo is None:
            return None
        delay = retry_at.timestamp() - time.time()
        if not math.isfinite(delay) or delay <= 0 or delay > 3600.0:
            return None
        return delay
    return min(max(delay, 0.0), 3600.0) if math.isfinite(delay) else None


def _rate_limit_delay(headers: httpx.Headers) -> float | None:
    resets: dict[str, float] = {}
    exhausted: list[float] = []
    for budget in ("Requests", "Endpoint-Requests", "Complexity"):
        value = headers.get(f"X-RateLimit-{budget}-Reset")
        if value is None:
            continue
        try:
            reset = float(value)
        except ValueError:
            continue
        if not math.isfinite(reset):
            continue
        resets[budget] = reset
        remaining_value = headers.get(f"X-RateLimit-{budget}-Remaining")
        if remaining_value is None:
            continue
        try:
            remaining = float(remaining_value)
        except ValueError:
            continue
        if math.isfinite(remaining) and remaining <= 0:
            exhausted.append(reset)
    candidates = exhausted or list(resets.values())
    if candidates:
        return min(max(max(candidates) / 1000.0 - time.time(), 0.0), 3600.0)
    return _retry_after(headers.get("Retry-After"))


def _graphql_error(errors: Any, headers: httpx.Headers) -> LinearGraphQLError | LinearRateLimitError:
    items = [error for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []
    for error in items:
        extensions = error.get("extensions")
        if isinstance(extensions, dict) and extensions.get("code") == "RATELIMITED":
            delay = _rate_limit_delay(headers)
            return LinearRateLimitError(
                "Linear rate limit reached; cached issue data is being shown.",
                retry_after=delay,
            )
    messages = [str(error.get("message", "GraphQL error"))[:200] for error in items[:3]]
    safe_message = "; ".join(messages) or "GraphQL operation failed"
    return LinearGraphQLError(f"Linear GraphQL error: {safe_message}")
