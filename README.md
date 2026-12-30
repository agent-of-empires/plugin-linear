# Linear plugin for Agent of Empires

A refresh failure for a checkout with cached issues keeps that data visible and marks the affected session stale.
A failure for a checkout with no cached issues is shown as unavailable, not stale; cached issues from other checkouts alone do not mark the session stale.
A rate limit is session-wide rather than per checkout: it comes from one request, then every request on that key stops until the advertised reset. Sessions with cached issues are marked stale, and checkouts with no cached issues show the rate-limit state, including sessions whose own request was never sent.

The Linear plugin resolves issue state for session branches and displays it in the session list and a Linear pane. It uses Linear's GraphQL API directly; the only `linear` CLI call is `linear auth token --header` to resolve credentials when no token is set in the environment. When a branch, its recent commits, and the session title name no issue, it can ask the GitHub CLI (`gh`) for the branch's pull request title, body, and comments and read a Linear link from that text; this lookup is optional, cached per commit, and controlled by the `use_pull_requests` setting.

## Install and authenticate

AoE 1.27.0 or later (plugin SDK API 27) and Python 3.10+ are required. The manifest nests `status`, `refresh` and `open` under a `linear` command group, and the host rejects command groups below API 27, so an older release refuses the manifest rather than loading it without the nesting. v1.26.0 reports API 25. v1.27.0 is the first release that reports API 27 and it also carries the host-side suggestion handlers; it is not tagged yet. Install a clean checkout or source archive with `aoe plugin install <source>`. The host builds the Python worker into `.aoe-build/`; `pip` access to package dependencies is required. Local source trees must not contain symlinks such as `.venv`.

The token is resolved on every refresh, in a fixed order: `LINEAR_API_KEY`, then `LINEAR_TOKEN` (`LINEAR_TOKEN` is an alternate name for an API key, not an OAuth access token by itself), then the installed Linear CLI's `Authorization` header from `linear auth token --header` (the header value works for both a personal API key and a `Bearer` OAuth access token), then a token file: the one named by `LINEAR_API_KEY_FILE` when it is set, which is an override and suppresses the default, otherwise `~/.config/linear/api_key`. The CLI is run non-interactively with a 5-second timeout and no token is logged; a blank token, a missing CLI, a non-zero exit, malformed output, or a timeout falls back to the token file. The file holds one line, mode `0600`. Use a token with read access; a personal API key is the simplest choice. Both the CLI and the file are read per refresh, so re-authenticating the CLI or replacing a rejected file-backed key needs no daemon restart; a key taken from the environment changes only when the daemon is restarted with the new value. A credential that Linear rejects (401/403) is skipped on later refreshes when a lower-priority source has a token, so a rejected CLI token cannot lock out a valid token file without a restart.

The CLI and file are not conveniences. AoE fixes the daemon's environment when the daemon starts and hands that copy to every plugin worker, so a daemon started from a session that cannot read the platform credential store never sees an exported key: on macOS an SSH session cannot authorize a Keychain item, and `security find-generic-password -w` then fails with `errSecInteractionNotAllowed` and prints nothing. Asking the Linear CLI and reading a file the user owns are the same answer `gh auth token` gives from `~/.config/gh/hosts.yml`. The plugin never writes credentials to its manifest, config, logs, or issue cache, and the file is read rather than copied anywhere.

The manifest claims the reserved `agent-of-empires.*` namespace, which AoE refuses to install unless the fetched source tree is featured-verified. agent-of-empires/agent-of-empires#5664 merged that pin, but it attests `plugin-linear` 0.1.0 at tag `v0.1.0` (`69383b7`, an API 7 tree that predates this work), so it does not cover this manifest. Until 0.2.0 is tagged from the tree carrying this manifest and a pin for that tag is published, `gh:` installs of this branch fail with a reserved-namespace error. Local development is unaffected: `aoe plugin install --dev <dir>` bypasses the gate. Because the publishable tag is 0.1.0 and it does not contain this manifest, `gh:agent-of-empires/plugin-linear` resolves only with explicit consent (`--yes` or interactive confirmation) to fall back to the default branch, which must contain this manifest before it can install this plugin.

The manifest prompts for `net`, `runtime.worker`, `session.read`, `process.spawn`, `fs.read`, and `browser_open` capabilities. Build creates an isolated venv under `.aoe-build/`; the host launches `.aoe-build/venv/bin/aoe-linear-worker`.

## Features

- `Linear: status` returns the branch and its linked issues, with actionable auth/network/GraphQL errors.
- `Linear: refresh` schedules an update of all active session panes in the worker's outer loop; the plugin polls at the configurable interval (default 120 seconds, `0` disables polling). Each refresh reuses one HTTP client. A rate limit stops remaining requests, retains completed results, and uses last-good state until the advertised reset time.
- `Linear: open issue` opens the issue currently shown on the session row.
- Branch resolution combines Linear's issue `branchName` metadata with up to five distinct issue identifiers embedded in branch names (for example `feature/ENG-123-add-cache`), including team keys that start with a digit (`athal/0din-2360-...`); dependency-update branches and pull request slugs such as `athal/pr-85-work` name no issue. When a worktree branch is a slug of the task title instead (for example `litellm`), up to three identifiers from commits authored on the branch and the AoE session title are tried as well. If those name no issue, the branch's pull request title, body, and comments are read with `gh pr list` and tried as the last resort; the lookup is skipped when `gh` is missing or unauthenticated and cached per commit for 10 minutes so polling does not repeat it. A failed speculative GraphQL lookup (such as `UTF-8` in a branch name) does not discard other matches. Authentication, transport, and rate-limit failures remain visible. Multiple matches are shown in the pane; the selected issue can be changed there.
- Session refresh considers the session checkout and host-provided `workspace_repos`, deduplicates repeated issue records, and keeps prior UI state while sessions are unavailable.
- The session row carries one Linear badge and nothing else: a single workflow-state mark, drawn as that state's icon in the web dashboard and as a glyph in the terminal (`◌` backlog, `○` todo, `◐` in progress, `●` done, `×` canceled), tinted by the state, naming the issue in its tooltip, and linked to the issue's URL. Clicking it opens the issue, the way the GitHub plugin's badge opens a pull request. The row shows no issue identifier and no status column, so it stays quiet; the pane carries identifiers, titles, and details.
- Pane details include issue status, priority, team, assignee, project, cycle, description, up to 10 recent comments, and attached resources. The selected issue appears in the pane header; the selector lists only alternate issues. Attachments may include linked pull requests when Linear has attached them.
- Keeps previously loaded issue data visible and marks it stale when refresh fails.
- Shows an unavailable state when a refresh fails before any issue data is cached.
- Treats a checkout as not using Linear when neither its branch, its recent commit subjects, nor the session title names a Linear issue, so a missing key or a failed request shows a neutral state instead of an error badge or callout.
- Coexists with the GitHub plugin: sessions without Linear work get a cleared Linear badge, so the row is left to whatever else claims it.
- Suggestions independently discover your Linear work queue, without depending on existing AoE sessions: issues assigned to you in the configured workflow states (default: exact state names `Triage`, `Todo`, `Up Next`, `In Progress`, and `Testing`), and projects you lead whose status is in the configured project statuses (default: `Planned`). Cycle membership is not part of the rule, so a workspace that stopped using cycles still gets suggestions. An issue already covered by an active session is omitted, so in-progress work with no session still appears while work that already has a session does not; archived sessions do not count, so an issue whose session ended and is waiting in Testing is still suggested. Completed and canceled issues are never suggested, and neither is an issue another open issue blocks, since it cannot be started yet. Items are grouped under their Linear project name (or their team name, for an issue with no project). The host can disable the source and controls its refresh interval. Successful refreshes publish the highest-priority 500 items through `suggestions.set`, which replaces the whole set, so an issue that leaves the configured states (to another workflow state, done, or canceled) is retracted at the next successful refresh instead of lingering; moving between configured states keeps it suggested, and failures preserve the last-good snapshot.
- Each suggestion links to its Linear issue and exposes its description as untrusted preview text, separate from its draft prompt. The host owns session creation, prompting, trust defaults, and permission checks.
- Session panes stay under the host's 64 KiB payload limit by dropping older comments, then truncating long descriptions when needed.

The plugin declares only a `row-badge` and a `pane`. It publishes no status column, sort key, or filter facet, so Linear adds no column, sort option, or filter to the dashboard's toolbar; workflow and priority are readable in the pane.

## Install from source

AoE 1.27.0 or later (plugin SDK API 27) is required, and that release is not tagged yet; see [Install and authenticate](#install-and-authenticate). Install a clean checkout or source archive with `aoe plugin install <source>`. The host builds the Python worker into `.aoe-build/` during installation. Python 3.10+ and `pip` access to the package dependencies are required. For a local install, use a clean source tree (no `.venv` or other symlinks); the AoE installer rejects symlinks in local plugin sources.

The manifest claims the reserved `agent-of-empires.*` namespace, which install and load both refuse unless the fetched source tree hashes to a featured-index pin. agent-of-empires/agent-of-empires#5664 merged that pin for 0.1.0 at tag `v0.1.0`; it is a maintainer attestation of one specific tree, so every source change needs a newly tagged release and a new pin. Tag `v0.1.0` exists but predates this manifest (API 7, `69383b7`), and a tag cannot be moved once it has been published, so this work needs its own release before any pin can cover it. `gh:agent-of-empires/plugin-linear` therefore cannot resolve to a tag containing this manifest yet; AoE can fall back to the default branch only with explicit consent (`--yes` or an interactive confirmation). That branch must contain this manifest before it can install this plugin.

## Commands

The CLI exposes them as `aoe linear status`, `aoe linear refresh`, and `aoe linear open`; that nesting comes from the manifest's `[[command_groups]]` entry, which needs SDK API 27. The worker handles `linear.status`, `linear.open`, and `linear.refresh` requests and `linear.select_issue` pane actions, and routes the `plugin.agent-of-empires.linear.status`, `plugin.agent-of-empires.linear.open`, and `plugin.agent-of-empires.linear.refresh` names to the same handlers. The `open` command is a host-side `open-ui-link` action for the selected issue; reader failures always signal worker shutdown, and poll failures log only the exception class, never potentially sensitive exception text.

The worker also answers the suggestion methods, whose shapes are fixed by the AoE API 23 suggestions contract; suggestion settings are read with `config.get` and the source is toggled through the host's `suggestions.sources` RPC rather than local config.

### GitHub plugin feature mapping

Linear is an issue tracker, not a source-control or CI provider. This plugin reports Linear issue/workflow state and attached issue resources only. Linear does not provide GitHub's pull-request mergeability/conflicts, review decisions or reviewer roster, CI check runs, unresolved review threads, PR diff statistics, merge verdict, or PR timeline. The plugin does not infer or synthesize those states. A linked pull request is shown only when it exists as a Linear issue attachment; it is a link, not a PR status integration.

## Settings

- **Refresh interval**: 0–86400 seconds (default 120); zero disables background polling.
- **Show priority**: controls priority badges in the issue selector.
- **Read Linear links from pull request text** (`use_pull_requests`, on by default): allows one cached `gh pr list` lookup per unresolved checkout, used only when the branch, its recent commits, and the session title name no Linear issue. Background refresh and the `status` and `open` commands honor it. Turn it off to skip all `gh` calls for pull request text; `linear auth token --header` can still run to resolve credentials when no environment token is set.
- **Show Linear status for snoozed sessions** (`include_snoozed`, off by default): the session list keeps a snoozed session as a sunk row, and turning this on keeps its Linear row badge live. It costs Linear requests for parked work, since every poll re-queries those branches.
- **Ignore Git submodules**: excludes initialized nested child submodules during checkout discovery; the session's primary checkout is retained.
- **Suggestion workflow states**: comma-separated exact Linear state names; defaults to `Triage, Todo, Up Next, In Progress, Testing`.
- **Suggestion project statuses**: comma-separated Linear project status names or lifecycle types whose projects you lead qualify; defaults to `Planned`. A status name that matches a lifecycle type (such as `planned`) also matches a renamed status of that type.
- **Suggestion teams/projects**: optional comma-separated exact Linear team keys/IDs and project names/IDs; empty means no additional scope restriction. The team scope applies to project suggestions through the project's associated teams.
- **Suggestion project mapping**: map a Linear project (or the team of an issue without a project) to registered AoE projects in Settings › Suggestions. The key is the Linear ID, so a rename keeps the mapping and two groups with the same name stay apart; Settings shows the ID rather than the name. Mappings saved under the old name key are not used, so link each repository once more. Existing plugin-specific `suggestion_project_mappings` settings are no longer read and must be recreated in the host.

Settings writes reach the running worker as the host's `plugin.settings.changed` notification, so a change applies on the next poll without restarting the worker.

## Development

Requires Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run pre-commit install
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv build
```

Worker-host smoke test, including an interleaved refresh during startup, a malformed request, and a subsequent status request:

```sh
uv run pytest tests/test_main.py::test_worker_host_smoke_answers_startup_rpcs_and_status
```

Issue lookups use Linear GraphQL at `https://api.linear.app/graphql`. Linear reports rate limits as HTTP 400 with `extensions.code == "RATELIMITED"` and no `Retry-After` header; the client then serves last-good data until the advertised reset time in the `X-RateLimit-*` headers. Missing credentials are reported as an actionable auth state; there is no fabricated data fallback.

### Live verification and remaining release gates

On 2026-10-18, the status handler and real NDJSON worker both passed four authenticated scenarios: an API-provided VCS branch, an identifier-bearing branch containing an unrelated `UTF-8` identifier, a `fix/issue-42`-style unknown identifier, and an issue with an attachment. The attachment also produced a linked-resource pane payload. This is API/protocol verification, not browser-render verification; dashboard QA still stops at the passphrase sign-in screen.

Anonymized real GraphQL replies are recorded in [`tests/fixtures/linear_live.json`](tests/fixtures/linear_live.json) and used by the offline client, resolver, refresh, and attachment-rendering regressions. String content and identities are redacted, and cycle numbers are replaced with a synthetic value; response envelopes, nulls, and workflow types are retained. Boundary tests still use synthetic inputs. No live-network test or credential is needed to run the suite.

## Release

Release Please opens a PR with the next version and changelog. If GitHub
requests approval to run the bot's checks, select **Approve workflows to run**
on the latest commit. Review the release PR and merge after CI passes.

Before using this workflow, enable a tag ruleset that covers stable release
tags and blocks updates and deletions without bypass, while allowing Release
Please to create tags. The publisher cannot lock a tag during publication.

A retry leaves invalid or unexpected draft assets untouched. Ask a maintainer
to inspect the draft if publication stops for this reason or if workflow files
changed on `main` after the tagged commit. A retry of an older version does not
replace a newer stable release as Latest. If a newer run supersedes a pending
publisher, retry the unpublished draft from `main`.

The merge tags the release commit and creates a draft. GitHub Actions checks
that exact commit and uploads the source archive and SHA-256 before making
it public. Retry an unpublished draft with
`gh workflow run release.yml --ref main -f tag=vX.Y.Z`. Do not move release tags
or use this workflow to change an already published release.

If Release Please fails before creating a draft, fix the failure and rerun
**Release Please** from `main` (`gh workflow run release-please.yml --ref main`).
Use `release.yml` only after a draft exists. If a tag exists but the draft
cannot be recovered, leave the tag unchanged and ask a maintainer to recover
the draft for that exact commit.

## License

MIT. See [LICENSE](LICENSE).
