## Purpose

<!-- Why this pull request exists: the need or the problem, in a few sentences. -->

## Proposal

<!-- The solution in broad strokes: what it is made of, not how each line works. If the branch is stacked on another, name its pull request. -->

## Screenshots

<!-- The screens a visible change or fix changes, before and after; a screenshot can also show that a change works, even one that does not touch the UI. They are published as `.agents/skills/pull-request/SKILL.md` > Show a visible change says, once the pull request is open: until then, the section keeps this comment. They are public, and a published picture stays readable by anyone with its link: invented data only, never a real library, a phone's screen capture or production. "None" when nothing shows. -->

## How to test

<!-- Steps for the reviewer: what to run, what to try, what to look for. -->

<details>
<summary>How it was tested</summary>

<!-- What the author ran and observed: the tests added, the manual checks. -->

</details>

## Review

<!-- What was reviewed, by whom and how, and what was not: the experts of /combined-review, or of /expert-review, that ran and the findings fixed or answered, the other tools or agents, the manual checks. -->

## Checklist

<!-- Tick an item only once it holds. -->

### Quality

- [ ] Each commit passes `scripts/check.sh --last-commit`, and the whole gate, `scripts/check.sh`, ran locally too when the change touches the gate itself, as `.agents/skills/deliver-branch/SKILL.md` > Shape the history, "Run each check once, at its level" says.
- [ ] A visible change of the web UI was checked in a browser, one of the app in its screenshot tests, and a change to the `ocr` service passes `scripts/verify-sandbox.sh` on the development stack.
- [ ] `/combined-review` ran once on the completed branch, with its plan, when it has one, as `.agents/skills/deliver-branch/SKILL.md` > Review says, and again on the fixes of its blocking findings, when the first fixer fixed any, and this pull request names the fixes no expert checked; every finding is fixed or answered here, and the review section says what was not reviewed; when the branch changes the skills or agents that review or fix it, this pull request names the definitions that reviewed it, and says when they are not the branch's.

### History

- [ ] Each commit is atomic, and its message follows `.agents/skills/writing-commits/SKILL.md` > The rules of a commit message: a header as "A commit header follows the commit style" says, with the scope of "A commit scope names where the change belongs", a body that says why unless the change speaks for itself, and a footer as "A commit footer holds only what tools read" says; no `fixup!`, `amend!` or `squash!` commit is left.

### Documentation

- [ ] The documents describe the new state: `docs/foundations.md`, the references of `docs/`, `README.md`, `AGENTS.md`, `.agents/`, `.claude/`, `.codex/`, `.gemini/`.
- [ ] Every external work brought in, including a library shipped in a build, is credited in `CREDITS.md`.

### Hygiene

- [ ] No secret, credential or `.env` file is committed, and no real document name or personal information is committed or written here, apart from what credits a work.
- [ ] No project-management material is committed: status, roadmap, decisions, plans, handoffs, notes, `TODO`, nor where that material lives.
- [ ] No file is committed by accident: build output, logs, temporary captures, an APK.
- [ ] `VERSION` is unchanged: only a release pull request changes it.
