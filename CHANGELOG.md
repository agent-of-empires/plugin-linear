# Changelog

## [0.7.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.6.0...v0.7.0) (2026-12-30)


### Features

* **auth:** resolve the Linear token from the Linear CLI ([#67](https://github.com/agent-of-empires/plugin-linear/issues/67)) ([071a7e0](https://github.com/agent-of-empires/plugin-linear/commit/071a7e0f0f8ee4cea00c0f16ba3b3a14cf0b91f2))


### Bug Fixes

* **hooks:** allow Git merge and autosquash messages ([#75](https://github.com/agent-of-empires/plugin-linear/issues/75)) ([cf69a64](https://github.com/agent-of-empires/plugin-linear/commit/cf69a6460a556ce6e2402128207c931ff8e19817))
* **release:** preserve the verified tag when publishing ([#76](https://github.com/agent-of-empires/plugin-linear/issues/76)) ([06bf5ae](https://github.com/agent-of-empires/plugin-linear/commit/06bf5aeb70529a14bad6fb82e6a2962195d8ad91))
* **suggestions:** page Linear once when suggestions are switched on again ([#71](https://github.com/agent-of-empires/plugin-linear/issues/71)) ([992408c](https://github.com/agent-of-empires/plugin-linear/commit/992408c8154896655f2591e24b400617d20a4a5a))
* **suggestions:** send no Linear requests while polling and suggestions are off ([#70](https://github.com/agent-of-empires/plugin-linear/issues/70)) ([aca0f83](https://github.com/agent-of-empires/plugin-linear/commit/aca0f8393501eba7b0fad1943983baf52c177a5c))

## [0.6.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.5.3...v0.6.0) (2026-12-12)


### Features

* **uistate:** link the session row badge to its issue ([#57](https://github.com/agent-of-empires/plugin-linear/issues/57)) ([279205f](https://github.com/agent-of-empires/plugin-linear/commit/279205faa317a4d75c0ed97e26c1a159d810b186))

## [0.5.3](https://github.com/agent-of-empires/plugin-linear/compare/v0.5.2...v0.5.3) (2026-12-12)


### Bug Fixes

* **suggestions:** give groups that share a name one key each ([#63](https://github.com/agent-of-empires/plugin-linear/issues/63)) ([cdc6cde](https://github.com/agent-of-empires/plugin-linear/commit/cdc6cde42dcd62b1739b46a871914fe7301cf968))
* **suggestions:** split team keys from UUID filters ([#61](https://github.com/agent-of-empires/plugin-linear/issues/61)) ([2c70823](https://github.com/agent-of-empires/plugin-linear/commit/2c70823dfbd4884bada7dbf18eaf52c71a5873b1)), closes [#60](https://github.com/agent-of-empires/plugin-linear/issues/60)

## [0.5.2](https://github.com/agent-of-empires/plugin-linear/compare/v0.5.1...v0.5.2) (2026-12-08)


### Bug Fixes

* **suggestions:** group by project name and skip blocked issues ([#58](https://github.com/agent-of-empires/plugin-linear/issues/58)) ([63feba1](https://github.com/agent-of-empires/plugin-linear/commit/63feba1a3a8a3b33dcc58d0710a4a01c0a1a665b))

## [0.5.1](https://github.com/agent-of-empires/plugin-linear/compare/v0.5.0...v0.5.1) (2026-12-08)


### Bug Fixes

* **suggestions:** refresh coverage when a session switches branches ([#55](https://github.com/agent-of-empires/plugin-linear/issues/55)) ([269d486](https://github.com/agent-of-empires/plugin-linear/commit/269d486159356658ddaa2c3e7a48e74e49a5723b))

## [0.5.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.4.0...v0.5.0) (2026-12-04)


### Features

* **suggestions:** queue assigned work states and lead projects ([#53](https://github.com/agent-of-empires/plugin-linear/issues/53)) ([73d2336](https://github.com/agent-of-empires/plugin-linear/commit/73d2336ccd6a95b7c7f820fdd7ecca1033633ee3))

## [0.4.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.3.0...v0.4.0) (2026-11-29)


### Features

* **linear:** contribute assigned up-next suggestions ([#16](https://github.com/agent-of-empires/plugin-linear/issues/16)) ([a712036](https://github.com/agent-of-empires/plugin-linear/commit/a712036deab63621f278d77aa7a2568472754787))

## [0.3.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.2.0...v0.3.0) (2026-11-28)


### Features

* **manifest:** nest commands under a linear command group ([#46](https://github.com/agent-of-empires/plugin-linear/issues/46)) ([15eddb0](https://github.com/agent-of-empires/plugin-linear/commit/15eddb0eb20cf1aac5ec7d2523f58dcf5f8db6f0))


### Bug Fixes

* **manifest:** declare api_version 27 for the linear command group ([#48](https://github.com/agent-of-empires/plugin-linear/issues/48)) ([673f495](https://github.com/agent-of-empires/plugin-linear/commit/673f495d2ab2b8e13ae1b574015a5cc8b41f95a7))

## [0.2.0](https://github.com/agent-of-empires/plugin-linear/compare/v0.1.1...v0.2.0) (2026-11-26)


### Features

* **api:** add authenticated Linear GraphQL lookup ([#8](https://github.com/agent-of-empires/plugin-linear/issues/8)) ([4dd6642](https://github.com/agent-of-empires/plugin-linear/commit/4dd6642fd2c8b08c6a80779cf09696446073c81e))
* **commands:** add Linear status and open handlers ([#10](https://github.com/agent-of-empires/plugin-linear/issues/10)) ([a5bb0eb](https://github.com/agent-of-empires/plugin-linear/commit/a5bb0eb53f8651419d0f3d814c6ea9cf227f2494))
* **kanban:** publish Linear workflow and priority facets ([#20](https://github.com/agent-of-empires/plugin-linear/issues/20)) ([9805bcc](https://github.com/agent-of-empires/plugin-linear/commit/9805bccc9fc2cde89a7a7d26391bb0f74243f423))
* **linear:** make snoozed session row status opt-in ([#29](https://github.com/agent-of-empires/plugin-linear/issues/29)) ([3971503](https://github.com/agent-of-empires/plugin-linear/commit/39715033481877e24a5268b5a2ba4a713e9eca58))
* **linear:** resolve issues from commit and pull request text ([#32](https://github.com/agent-of-empires/plugin-linear/issues/32)) ([4248a98](https://github.com/agent-of-empires/plugin-linear/commit/4248a9863969a3a6c72ff61073a52e5ea5b0375b))
* **refresh:** cache Linear issues and honor rate limits ([#11](https://github.com/agent-of-empires/plugin-linear/issues/11)) ([c665621](https://github.com/agent-of-empires/plugin-linear/commit/c665621cc7353d3180198daa5719b9739411d0da))
* **resolution:** discover issues across checkouts ([#9](https://github.com/agent-of-empires/plugin-linear/issues/9)) ([30a5b69](https://github.com/agent-of-empires/plugin-linear/commit/30a5b69174e4e299236762e24398aac7ddee920a))
* **row:** show one status glyph instead of the issue identifier ([#30](https://github.com/agent-of-empires/plugin-linear/issues/30)) ([f2d27a2](https://github.com/agent-of-empires/plugin-linear/commit/f2d27a27cbbbc9c8e09686e082e19fe816490886))
* **ui:** show Linear issues in sessions ([#12](https://github.com/agent-of-empires/plugin-linear/issues/12)) ([ca79aff](https://github.com/agent-of-empires/plugin-linear/commit/ca79affc257b09e9c384e8614605f5ac030c3109))
* **worker:** connect Linear plugin to AoE host ([#13](https://github.com/agent-of-empires/plugin-linear/issues/13)) ([9f1eff2](https://github.com/agent-of-empires/plugin-linear/commit/9f1eff279991cd741756e0d5cc4ad71a2935d328))


### Bug Fixes

* **auth:** read the token from a file when the environment has none ([#42](https://github.com/agent-of-empires/plugin-linear/issues/42)) ([acab384](https://github.com/agent-of-empires/plugin-linear/commit/acab38473a251a06665d0dd7b970143511c5accd))
* **linear:** keep checkouts that do not use linear quiet ([#27](https://github.com/agent-of-empires/plugin-linear/issues/27)) ([e15503a](https://github.com/agent-of-empires/plugin-linear/commit/e15503a7813aa80af364312378202af6044936c9))
* **linear:** report outages and stop misreading branch text ([#37](https://github.com/agent-of-empires/plugin-linear/issues/37)) ([98e4623](https://github.com/agent-of-empires/plugin-linear/commit/98e46230560d9bbfb2b9628bf4ff24efb7c3523b))
* **plugin:** add supported AoE manifest and worker ([a058d71](https://github.com/agent-of-empires/plugin-linear/commit/a058d7190fc7a96630885e7bff95703a603ee3f5))
* **ui:** render row status by workflow state, not priority ([#28](https://github.com/agent-of-empires/plugin-linear/issues/28)) ([2c480c0](https://github.com/agent-of-empires/plugin-linear/commit/2c480c065c088d10b8f908f4d4e821e776ef2ced))
* **worker:** contain unexpected dispatch errors ([713cca1](https://github.com/agent-of-empires/plugin-linear/commit/713cca13625ac72663a254aa5f01f787fbfefb8d))
* **worker:** ignore malformed notifications ([8134039](https://github.com/agent-of-empires/plugin-linear/commit/8134039fae3b627ad2dfcbbff0b7971b4f87337d))
* **worker:** validate JSON-RPC requests ([eca0705](https://github.com/agent-of-empires/plugin-linear/commit/eca0705e745580ba8775ebf4aaa3837dd54f9d4f))

## 0.1.1

- Resolve the token from `~/.config/linear/api_key` (or `LINEAR_API_KEY_FILE`) when the environment has none, so a worker authenticates even when its daemon was started from an SSH session that could not read the Keychain; the key is re-read on every refresh, so replacing it needs no restart.
- Read a bounded head of the key file and end its first line at a carriage return as well as a newline, drop a byte-order mark, and treat an unresolvable `~user` in `LINEAR_API_KEY_FILE` as no token, so a malformed or mistyped file reports an auth state instead of failing the status request and stopping refresh publication.
- Read commit-subject hints only from commits authored on the branch, so a checkout sitting on `main` no longer attributes an inherited `ENG-12` commit to the current session.
- Treat pull request number slugs such as `athal/pr-85-work` as branch text that is not a Linear issue, so the pull request lookup still discovers the real link.
- Keep a branch known to be linked when a later poll's Linear request fails, reporting the outage instead of calling the checkout unlinked.
- Skip the `gh` pull request lookup when no Linear token is configured, since the text cannot change the auth snapshot and each cold checkout costs up to `GH_TIMEOUT`.

## 0.1.0

- Match Linear identifiers whose team key starts with a digit (`0DIN-2360`), which worktree branches such as `athal/0din-2360-...` previously never resolved.
- Fall back to AoE session titles and recent commit subjects when a worktree branch is a slug with no Linear identifier in it.
- Read the branch's pull request title, body, and comments with `gh` when local hints name no issue, cached per commit and opt-out with the `use_pull_requests` setting.

- Initial Linear GraphQL plugin with branch-linked issue lookup, multi-checkout discovery, worker commands, session UI, and configurable polling.
- Use Linear workflow icons and colors, render comments and attached resources, and avoid duplicating the selected issue in its selector.
- Preserve valid branch matches when speculative identifiers fail, and bound speculative lookups to five.
- Reuse the refresh HTTP client and retain completed results when a rate limit interrupts a refresh.
- Keep the worker alive after malformed requests or repaint failures, and defer refresh requests until the outer event loop.
- Include pre-commit tooling and clarify personal API key configuration in the daemon environment.
- Verify four status scenarios against the live Linear API and worker; use sanitized recorded replies in regression tests.
- Keep checkouts whose branch names no Linear issue quiet instead of reporting auth, transport, or rate-limit errors, and clear the Linear badge, status column, and sort key when a session has no Linear work.
- Color the session row badge and status text by the Linear workflow state alone, so an urgent or cached issue no longer renders a status it does not have (staleness stays on its own labelled chip).
- Print Linear's short workflow category ("Started", not "In Progress") in the row status text, keeping the exact state name in its tooltip, so the row still fits when a second plugin owns a status column on the same session.
