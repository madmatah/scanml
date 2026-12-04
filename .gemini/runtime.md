# Antigravity

Invoke a skill as a slash command, for example `/combined-review`. Resolve project guidance against the trusted checkout
where the skill was loaded, even when reviewing another revision. Read `.agents/rules/repository.md` at session start
and read each other file in `.agents/rules/` from the index in `AGENTS.md` > Rules when its condition applies, because
Antigravity does not auto-load rule files without an Antigravity `trigger` frontmatter.

## Worktrees and agents

Use the built-in `research` subagent for read-only codebase exploration and code mapping, invoked with `Workspace:
"inherit"` and `Model` set from `.agents/rules/configuration.md` > Client model mappings (`searcher` or `checker`).

Antigravity registers no static project role files. Give each subagent its worktree path and the absolute path to its
role definition in the trusted checkout. Define each needed role in the session with `define_subagent` from its trusted
Markdown definition, then launch it with `invoke_subagent` (`Workspace: "inherit"` so it can read the trusted checkout
and work in the given worktree while obeying `.agents/rules/configuration.md` > Agent automation, "An agent given a
worktree works only there"). Set `EnableWriteTools: false` for read-only roles (every `*-reviewer`, `review-panel` and
`review-triage`) so shell and file-writing tools stay disabled. Set `EnableWriteTools: true` for roles that edit files
or run commands, such as `fixer` or a writing role given by a workflow. For an implementation slice, define an
`implementer` subagent with `EnableWriteTools: true` following `.agents/skills/implement/SKILL.md` and launch each slice
with `Workspace: "inherit"` and the stakes-mapped `Model`.

`invoke_subagent` runs asynchronously. Wait reactively for completion messages without polling or a shell sleep loop.
Every subagent whose role or contract asks for a final report sends that report to its caller via `send_message`.

Select the tier from `.agents/rules/configuration.md` > Agent automation and pass the mapped Antigravity `Model`
(`inherit`, `pro`, `flash` or `flash_lite`) on `invoke_subagent`. Antigravity subagents do not accept a per-subagent
effort override; start the session on the model and effort intended for `inherit`-mapped tiers (`frontier` and `judge`
by default), and differentiate judge and checker work through the mapped model tier.

## Reviews

When delivering code you wrote, delegate the review to a fresh coordinator subagent (`define_subagent` with
`EnableWriteTools: true` and `EnableSubagentTools: true`, launched with `invoke_subagent`, `Workspace: "inherit"`, at
the coordinator's mapped `Model`) given the review skill path, its arguments and the trusted guidance root. The
coordinator returns its final report via `send_message`. Wait reactively for completion messages without a shell sleep
loop.

In `/combined-review`, define `review-panel` once with `EnableWriteTools: false` and invoke one panel per nonempty tier
in parallel with `Workspace: "inherit"`, passing the tier's mapped `Model` from `.agents/rules/configuration.md` >
Client model mappings (for example `inherit` for `judge`, `flash` for `checker`) and the prompt in
`.agents/skills/combined-review/SKILL.md` > Run the panels. In `/expert-review`, include the absolute paths (or scopes)
of **all** `*-reviewer.md` definitions in `.agents/roles/` in the `review-triage` brief so triage never needs directory
listing; define `review-triage` and each picked `*-reviewer` with `EnableWriteTools: false` and invoke them with
`Workspace: "inherit"` at their declared tier's mapped `Model`.

Read-only subagents (`EnableWriteTools: false`) read known file paths themselves with `read_file`, but may lack grep,
glob or directory-listing tools: their searches and directory listings go to the coordinator in a `send_message`, and
come back in one, as `.agents/skills/expert-review/SKILL.md` > Run the experts, "Relay the evidence that a reviewer
cannot read" says. Each `review-panel`, `*-reviewer` and `review-triage` brief says so.

If a panel or expert report comes back partial, send it one follow-up with `send_message` using its conversation ID.
Report measured cost only when the client supplies it; otherwise mark unavailable counts as unknown.
