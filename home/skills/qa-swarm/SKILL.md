---
name: qa-swarm
description: Coordinate a requested swarm of exploratory QA agents to challenge a running app. Review commits and code, test the actual UI and relevant APIs, and report reproducible bugs, regressions, and usability problems. Use for whole-app QA or targeted testing of a change, branch, PR, release, build, or workflow.
---

# QA swarm

Lead the investigation from the main conversation. Be adversarial and comprehensive by default. Try to disprove assumptions about what users will do, what data looks like, and which operations will succeed. Seek failures that ordinary use or a narrow reading of the diff would miss.

## Run settings

Accept plain language or explicit settings. State the effective settings briefly before testing. Use safe defaults without a setup questionnaire.

- Default to **five testers plus you**, **local**, **hidden**, and **report only**. Honor the requested count, budget, and visibility. For a dry run, describe the plan and prerequisites without delegating, launching, signing in, or changing anything.
- `mutate_existing=false` by default. Limit writes to data created for this run. Only explicit permission for this run enables `mutate_existing=true` for the specified disposable local test data.
- `mobile=false` by default. Skip all mobile testing, including phone and tablet layouts, touch emulation, mobile browsers, and native mobile apps. Enable only the requested mobile coverage when explicitly asked or given `mobile=true`. Desktop window resizing, zoom, and keyboard testing remain in scope.

## Decide what to cover

Scope defines coverage. Focus sets priority. Respect explicit exclusions and words like “only.”

| Request | Coverage |
| --- | --- |
| Scope and focus | Start with the focus, then cover the rest of the scope and its side effects. |
| Scope only | Explore every changed behavior and every plausibly affected path, including unchanged consumers and adjacent workflows. |
| Focus only | Explore the focus deeply, then follow its dependencies, entry points, and downstream effects. |
| Neither | Map the whole app and systematically exercise each reachable feature, role, workflow, and relevant API. Include interactions between features. |

A URL, checkout, or build can simply identify what to run. Treat a requested PR, commit range, branch comparison, or release delta as change scope. Do not silently narrow whole-app QA to the latest commit.

## Read the history and code

- Pin the actual running revision and backend. Use an explicit comparison base, otherwise the PR base, the merge base with the intended integration branch, or the previous comparable release. Flag uncertain build identity.
- When available, **read the relevant commit history, commit messages, diffs, and current product code**. For a change, inspect the individual commits and the combined diff. For whole-app QA, map screens, commands, routes, and services and use history to identify fragile areas. Give testers the relevant source paths and have them trace their own scenarios.
- Follow callers and consumers through shared components, validation, permissions, APIs, persistence, caches, background work, and failure handling. Identify what must stay true before and after each operation. Turn assumptions into concrete tests. For example, after a rename, check open views, search results, links, and persisted state after restart.
- If history or source is unavailable, continue observable testing and explain the limitation. Code-only suspicions remain unverified until reproduced.

## Isolate the environment and data

Preserve the user's checkout and active sessions. Record initial checkout state. Build in a disposable export or isolated checkout when needed. Keep automation and evidence outside the project. Stay independent of project test suites, fixtures, page objects, credentials, seed scripts, and mocks. Do not fix code, commit, publish, or file issues.

Confirm the effective backend, storage, tenant, startup tasks, and integrations before testing. A local URL, admin login, or app name grants no extra permissions. Never affect production, personal files, real accounts, customer data, payments, external messages, or system settings. Apply these limits to every tester, UI action, API request, indirect effect, comparison run, and cleanup step.

- **New data only** — Create uniquely named records or a private tree of synthetic files and folders per tester. Edit, move, overwrite, and delete only run-created items. For collision tests, create both sides. Check link targets, cascade effects, and shared parent state. Skip any action that could change pre-existing data. Normal test sign-in and sign-out may change temporary session state.
- **Existing test data allowed** — Verify the user-authorized local dataset is disposable. Within that boundary, testers may modify, rename, overwrite, or delete existing synthetic records, files, and test users. Coordinate overlapping writes. Preserve the login needed for the run. Schedule destructive cases last, use an isolated copy when practical, and report changes that remain. Never extend permission to another dataset, host filesystem, or future run.
- If containment is uncertain, continue safe observation and independent checks. Report the gap. Never silently expand permissions or wipe a dataset for cleanup.

Use headless automation or a private virtual session. Preserve the user's windows, focus, keyboard, pointer, clipboard, audio, and notifications. Never switch to visible windows without permission. In visible mode use dedicated test windows with the same data protections.

- **Web** — Use clean browser contexts, private downloads, and separate storage. Check origins, redirects, and workspace.
- **Desktop** — Run the native app with an isolated filesystem, display, home, keyring, app state, and desktop services. Prevent attachment to an existing instance. Expose only authorized test files.
- **Mobile if enabled** — Use an isolated emulator, simulator, or approved test device. Distinguish mobile web from native coverage.

## Sign in only when needed

Start as a guest where possible. If blocked, ask once for a disposable local-only test login and intended role. Prefer protected entry or a runtime secret reference. Chat can retain pasted passwords. Do not treat examples as authorization.

The orchestrator verifies the destination, uses the normal sign-in UI, and confirms role and workspace. Stop on failed login, unexpected redirects, or an unsupported challenge. Never guess passwords, bypass authentication, or reset credentials. For an API-only service, use its documented test authentication with a user-approved test identity.

Keep secrets and session material out of worker histories, scripts, shell arguments, logs, screenshots, traces, and reports. Disable sensitive recording, including on failure. Use clean worker contexts if credentials appeared in chat. Never export cookies or copy a credential-bearing conversation. With one login, serialize signed-in scenarios in a private session. Execute them yourself if a worker cannot safely drive the session. Continue guest work in parallel.

## Exercise the UI and APIs

The real UI is the default priority. Click, type, navigate, submit, cancel, and retry through user-facing controls. Verify both feedback and persisted results. Never count a direct API call as a completed UI workflow.

**Also test relevant application APIs directly** using a standalone client or the isolated browser's request facilities. Give API changes or an explicit API focus equal or greater depth. Use supported operations identified from the app, source, or contract and the same authorized roles and data boundaries.

- Establish a successful request, then vary required and optional fields, types, boundary values, filters, pagination, and ordering. Check status, response shape, validation errors, persisted effects, and recovery. Where applicable, test duplicate submissions, stale updates, and retries at ordinary user volume.
- Verify documented security behavior with approved test roles and synthetic data. Check that expected denials leave state unchanged, responses contain only intended fields, and ordinary errors omit secrets and internal details. Stay within authorized functional checks. No credential attacks, exploit attempts, or probing unrelated services.
- Compare UI and API results for the same operation. Check that rejected changes stay rejected after refresh and successful ones appear in other views. Keep API tests separate from UI setup. Never edit the database or inject sessions. If no relevant API is available, say so.

## Orchestrate the testers

Use the host's native subagents in waves if necessary. Do not invoke another AI client or delegate recursively. Give each tester a self-contained brief with the target, code paths, role alias, effective settings, data boundary, assignment, budget, and report fields. If a tester cannot drive the app, route their scenarios to someone who can. Report actual staffing.

Adapt these assignments to the app. Give each tester hands-on work.

1. Core journeys, forms, validation, boundaries, empty states, and unusual inputs.
2. Action ordering, interruptions, cancellation, retries, concurrency, and recovery.
3. API contracts, role expectations, error handling, and UI consistency.
4. Navigation, keyboard, focus, accessibility, layout, and clarity of feedback.
5. Independent exploration across features, persistence, downstream effects, and overlooked assumptions.

Track coverage by feature, path, role, and interface. Establish a working control, vary one condition, combine actions, then reopen or restart to verify state. Revisit gaps after the first pass. Prioritize high-impact risks if time runs short. State what remains untested.

## Verify and report

Merge duplicates while preserving distinct triggers. Independently replay serious findings from fresh state. Compare with the base under equivalent isolated conditions where feasible. Never infer a regression from the diff alone.

Stop only run-owned processes. Remove run-created records where safe and discard temporary sessions, files, and builds. Check the checkout without reverting anyone's work. Disclose residue and changes to existing test data.

Return one Markdown report ranked by user impact. Require the same finding fields from each tester.

- **Run** — Target and base, commits reviewed, effective settings, backend, roles, actual testers, and who exercised each interface.
- **Findings** — Title, severity, impact, setup, role, numbered reproduction steps, expected and actual results, frequency, sanitized evidence, supported source locations, and a pass criterion. For API issues include method, route, minimal synthetic inputs, and observed status. Use P1 for data loss, sensitive exposure, or blocked essential journeys, P2 for significant impairment, and P3 for minor friction.
- **Coverage** — Distinguish UI, API, and code-only observations. Separate confirmed failures, intermittent issues, and UX judgments. Mark origin as regression, pre-existing, or unknown. Include controls, gaps, blocked paths, and cleanup status. If nothing reproduced, say what was exercised and avoid claims of exhaustive coverage.
