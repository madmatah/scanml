---
name: release
description: Prepares a new ScanMyLib release for GitHub, from what main holds since the last one, as a pull request that it merges once its checks pass and a workflow then publishes. Use when the user wants to release, ship or publish a new version, asks which version comes next, or a release could not be published and has to be completed. Not for deploying a release to an installation.
argument-hint: "[major|minor|patch]"
---

# Prepare a release

A release is the maintainer's work on GitHub: a pull request of its own, `chore(release): X.Y.Z`, with one commit that
sets `VERSION` and adds the release's section to `CHANGELOG.md`. Once it is merged, `.github/workflows/release.yml`
tags `vX.Y.Z` on its release commit (or on the last edit of its notes right after it) and publishes a GitHub release
with that section as its notes. This skill prepares that pull request, merges it when `.agents/rules/releases.md`,
"The session that runs the `release` skill merges the release pull request, and no other" allows it, and checks the
publication.
Deploying is not part of it: each installation deploys the releases it chooses (`scripts/deploy.sh`), when its owner
asks. Its worktree is removed after the merge, as any other.

If the user gave an increment with the invocation (`major`, `minor` or `patch`), use it instead of the one the commits
give (`--bump`).

Each block of commands below runs as one command, and each block starts by going where it works: a block in a worktree
starts with `cd` to it, as `.agents/rules/configuration.md` > Agent automation, "An agent given a worktree works
only there" says, and a block in the primary checkout with `cd ~/Dev/scanmylib`.

## Check that a release can start

```bash
cd ~/Dev/scanmylib && git fetch --prune --tags origin   # --prune: branches deleted on origin are forgotten
gh run list --workflow ci.yml --branch main --limit 1    # CI green on the last commit of main
gh run list --workflow release.yml --limit 1             # the last release's publication
gh pr list --state open                                  # no release pull request open yet
git worktree list | grep .claude/worktrees/release        # leftovers of an earlier release
git branch --all --list 'release' 'release/*' 'origin/release' 'origin/release/*'
```

Stop and tell the user if CI is not green on the last commit of `main`, or if a release pull request is already open. A
failed release run is not a reason to stop: its release could not be published, and this procedure completes it
([Propose the version](#propose-the-version)). Name the other open pull requests: they are not in this release, must
not be merged while its pull request is open, and leave its merge to the user while one stays open ([Merge the release
pull request](#merge-the-release-pull-request)). A worktree `.claude/worktrees/release-…` or a branch `release` or
`release/…`, local or on `origin`, is a previous release's that was not removed after its merge: tell the user, and
remove it with their agreement (a branch `release` also stands in the way of any `release/…` one).

## Test the sandbox with its engine

CI passes on `main` without the OCR sandbox's unit tests that need an engine's environment, which skip there, since CI
has no sandbox. They run here, on the commit the release is made from, before the user sees its draft
(`.agents/rules/releases.md`). The release's own commit changes only `VERSION` and `CHANGELOG.md`, so testing
`origin/main` tests the release.

From the primary checkout, a worktree on `main` as on `origin`, without a branch until the version is known, with the
`.env` of the development stack, which names the machine's sandbox:

```bash
cd ~/Dev/scanmylib && git worktree add --detach .claude/worktrees/release-next origin/main
cd ~/Dev/scanmylib/.claude/worktrees/release-next && scripts/dev-env.sh
```

When `ocr/setup/` or `ocr/Dockerfile` changed since the last release, a deployment of this release installs a new
sandbox, and the machine's sandbox is not the one to test. This fails when they changed:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-next \
  && git diff --quiet "v$(cat VERSION)" HEAD -- ocr/setup ocr/Dockerfile
```

In that case, run `cd ~/Dev/scanmylib/.claude/worktrees/release-next && scripts/dev-env.sh --own-sandbox` instead, and
install the development stack's own sandbox from this commit, as `.agents/skills/running-tests/SKILL.md` > A change to
the sandbox's setup says, with the user's approval of its downloads, every time: a sandbox installed before, by another
commit or from another worktree of the development slot, which shares it, is not this commit's. The release's notes then
say that its deployment needs `--new-sandbox` ([Propose the version](#propose-the-version)).

Then run the block of `.agents/skills/running-tests/SKILL.md` > A change under `ocr/`, with
`~/Dev/scanmylib/.claude/worktrees/release-next` as `<worktree>`. Nothing may fail. It builds the development slot's
`scanmylib-dev-ocr:latest` from this commit: a session that runs the development stack with the real OCR builds its
own image again first, with `scripts/dev.sh build ocr` or `scripts/dev.sh up --real-ocr`.

If a test fails, the release does not go on: tell the user what failed, and remove the worktree, whose `.env` is
ignored and goes with it:

```bash
cd ~/Dev/scanmylib && git worktree remove .claude/worktrees/release-next
```

Once the fix is merged, start again from [Check that a release can start](#check-that-a-release-can-start).

## Propose the version

In the worktree the tests ran in:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-next && scripts/release.py      # or: scripts/release.py --bump LEVEL
```

It prints the last release, the commits since, the next version and why, the draft of the release's section of
`CHANGELOG.md` (Keep a Changelog: features under Added, fixes under Fixed, breaking changes under Changed), and the
commits it leaves out (refactor, perf, style, test, build, ci, docs, chore). It changes nothing. It refuses when there is nothing to
release, or when commits are still to fold (`fixup!`, `amend!`): those are folded in their pull request before it is
merged; if one reached `main` anyway, `main` is never rewritten, and with the user's agreement `--allow-unfolded`
releases it as it is. It warns about commits that do not follow Conventional Commits: look at what they change before
settling the increment.

If `VERSION` has no tag although its release commit is merged, that release could not be published: features, fixes or
breaking changes were merged between the commit its notes were written on and it, or its section has no entry (the
workflow's run says which). `scripts/release.py` then completes it, in a new pull request for the same version: it
drafts the commits merged since the notes were written, which [Open the release pull
request](#open-the-release-pull-request) adds to the release's section, or, for a section without entries, the whole
section again from the release's commits. If the release can be published as it is, it says so: it is waiting for its
run, or its tag is not fetched.

When the sandbox's setup changed since the last release ([Test the sandbox with its
engine](#test-the-sandbox-with-its-engine)), add to the draft, under Changed, an entry that says that deploying this
release needs `scripts/deploy.sh --new-sandbox`, which installs the new sandbox next to the running one (`README.md` >
Updating): nothing else tells the installations.

Show the user the version, the reason, the draft and the commits left out, in their language. Wait for their go-ahead,
another increment, or changes to the draft: entries reworded, merged or removed, a left-out commit that matters to the
readers added, a Security or Removed section.

## Open the release pull request

The release's branch is named after its version, `release/vX.Y.Z`, and so is its worktree:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-next && git switch -c release/vX.Y.Z
cd ~/Dev/scanmylib && git worktree move .claude/worktrees/release-next .claude/worktrees/release-vX.Y.Z
cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z && scripts/release.py --commit     # same --bump as accepted
```

It writes `VERSION` and the section (dated today, UTC) and commits them as `chore(release): X.Y.Z` with the commit the
notes were written on (trailer `Release-Base`). Apply the changes the user asked for to `CHANGELOG.md`, and the entry
about a new sandbox, then
`cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z && git add CHANGELOG.md && git commit --amend --no-edit`: the
release stays one commit, with its trailer. Then:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z \
  && scripts/release.py --description > /path/to/release-pr.md \
  && git push --set-upstream origin release/vX.Y.Z \
  && gh pr create --base main --title "chore(release): X.Y.Z" --body-file /path/to/release-pr.md
```

`/path/to/release-pr.md` is a file outside the repository.

The description is what merging does, then the notes exactly as they will be published, from the section as committed.
Nothing else goes in it: the commits left out and the review are for the chat. Give the user the link.

Later changes to the notes are made the same way, then
`cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z && git push --force-with-lease`, and the description is
regenerated so that it shows them:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z \
  && scripts/release.py --description > /path/to/release-pr.md \
  && gh api -X PATCH "repos/{owner}/{repo}/pulls/<number>" -F body=@/path/to/release-pr.md
```

The notes can also be edited on GitHub, as commits that change `CHANGELOG.md` only (suggestions); pull them, then
regenerate the description the same way. Remind the user to merge nothing else before the release: a feature, fix or
breaking change merged in between is missing from the notes, and the workflow then publishes nothing.

## Merge the release pull request

Once the user approved the notes, and the last change to them is pushed, check the conditions of
`.agents/rules/releases.md`, "The session that runs the `release` skill merges the release pull request, and no
other":

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z && gh pr view <number> --json headRefOid,files   # its files
gh pr checks <number> --watch                                                          # CI passes
gh pr list --state open                                                                # this pull request alone
```

The sandbox's tests passed on its commit in [Test the sandbox with its engine](#test-the-sandbox-with-its-engine),
since the release does not go on otherwise. When the files are not `VERSION` and `CHANGELOG.md` alone, CI fails or
another pull request is open, tell the user which, and leave the merge to them: once they say it is merged, check the
publication as below. Otherwise merge it, rebased, as "Rebase and merge" would, pinned to the `headRefOid` read above,
so that a push after the check makes the merge fail rather than land a commit that was not checked:

```bash
cd ~/Dev/scanmylib/.claude/worktrees/release-vX.Y.Z && gh pr merge <number> --rebase --match-head-commit <headRefOid>
```

When the merge fails, tell the user why, and leave it to them.

## Check the publication

```bash
cd ~/Dev/scanmylib && gh run list --workflow release.yml --limit 1
gh release view vX.Y.Z
```

Tell the user whether the release is published, with its link, or what the workflow reported. If it published nothing
(features, fixes or breaking changes merged in between, or an empty section), the release is completed by this procedure
again, from [Check that a release can start](#check-that-a-release-can-start). Commits merged after the release commit,
other than edits of its notes, belong to the next release.

## Rules

- This procedure applies `.agents/rules/releases.md`: what a release is tested on, what changes `VERSION`, what is
  merged while a release pull request is open, who merges it, and what tags.
- It merges only its own pull request, under the conditions of `.agents/rules/releases.md`, and never deploys or
  changes production: deploying stays the user's.
- An urgent fix follows the same path: its own pull request, then a release. A patch, unless `main` already holds
  unreleased features, which ship with it.
