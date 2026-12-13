This week's lane scoreboard: how each lane did on the issues finished in the
last seven days.

1. First, if one of your "Lane eval" or "Eval ..." issues is still open and
   none of its eval runs has had a run for a day, finish it now as "Running
   an eval" says, counting each unfinished run as failed.
2. Find this week's issues: the company's issues that are done, with a
   `completedAt` in the last seven days and a `class` key-value label. Leave
   out eval runs (an `eval` label). The issue list doesn't carry an issue's
   review, so read each one with `paperclipGetIssue`.
3. For each, note:
   - its class, and its lane: the agent that wrote it
     (`executionState.returnAssignee` when it was reviewed, else its
     assignee) and the effort in its `assigneeAdapterOverrides`;
   - whether review approved it the first time: no review round asked for
     changes, counted from its activity as your soul says;
   - whether its pull request's checks passed (`gh pr checks` on
     workbench), if it has one;
   - how long it took, from `startedAt` to `completedAt`;
   - what it cost (`paperclipApiRequest`, `GET` `/issues/<id>/cost-summary`),
     in tokens for a CLI lane, as your soul says;
   - whether lane-fallback moved it: its comment that an agent "ran out of
     its plan's allowance".
4. From `/companies/<company>/heartbeat-runs?limit=200`, count each
   agent's runs this week that failed with `errorCode` `provider_quota`.
5. Write the `scoreboard` document on this issue: a table with a row per
   lane (class, agent, effort) and columns for issues, first-time approvals,
   checks passed, median time, cost and allowance failures. Under it, at
   most five lines on what stands out. A week with too few issues to say
   anything is a fine answer; say so.
6. If the numbers clearly show a lane doing worse than the one after it, or
   running out of allowance week after week, propose a change as your soul
   says, and link it here.
7. In the first scoreboard of a month, also write last month's in the vault:
   a section for the month in `02. Areas/Homelab/Lane Scoreboard.md`, from
   the month's `scoreboard` documents, plus any lane eval's results. Create
   the note if it isn't there, as the vault's `AGENTS.md` says.
8. Comment with the headline, and set this issue to done.
