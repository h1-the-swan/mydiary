# Workflow: from idea to merge

How work moves through this repo: fixes, features and refactors, from the
backlog to a merged branch. The mechanics live elsewhere, and this doc links to
them: the tracker's file formats are in [issue-tracker.md](issue-tracker.md),
and setting up, merging back and tearing down a worktree are in
[worktrees.md](../worktrees.md).

Where a skill's instructions differ from this doc, this doc wins for this repo.
[Skills this doc overrides](#skills-this-doc-overrides) lists the known cases.

## Tracks

Every change is made on a branch. Nothing is committed on main directly.
There are three tracks, which differ in whether the work gets its own stack
and whether it is designed before it is built.

| | Light | Isolated | Planned |
|---|---|---|---|
| For | one clear change with no heaviness signal | a clear approach, but a heaviness signal applies or it's more than one change | open design questions, or work spanning several tickets or sessions |
| Where | a short branch in the primary checkout | its own worktree, stack and database copy | its own worktree, stack and database copy |
| Tracker | optional | optional | `.scratch/<slug>/spec.md` and tickets; a plan if useful |
| Review | read the diff; tests and build | plus a sub-agent review of each staged diff | plus a `code-review` pass over the whole branch |
| Merge default | local fast-forward | local `--no-ff`; a PR if a heaviness signal applies | a PR |

**Heaviness signals.** Any one of these is enough:

- the branch adds an alembic migration
- it changes `mydiary-vuetify/package.json` or other dependencies
- it changes how mydiary writes to the real diary: Diary Note sections and
  callers of `DiaryNote.edit()`, Joplin resources, Immich uploads
- it spanned more than one session, so it has a `.scratch/<slug>/RESUME.md`

The Light track can't take a change with a heaviness signal. A migration run
from the primary checkout migrates the real database before anything is
merged, and a dependency change means rebuilding the container the everyday
app runs in. Testing that writes to the real Joplin or Immich also rules the
Light track out.

**The track is confirmed with the user every time**, before any code is
written. Claude proposes one with a reason, and the user decides.

## Starting work

1. Check for earlier work first: `git branch -a` and `git worktree list` for a
   branch named after the slug, and `.scratch/<slug>/` for a spec. A branch can
   sit unmerged for weeks, so a grep of main finding nothing doesn't mean the
   work is unstarted.
2. Agree the track.
3. **Light:** `git switch -c <slug>` in the primary checkout. The primary's
   stack hot-reloads, so the everyday app now runs the branch until you switch
   back to main, which the merge does anyway. If the work is set aside
   unmerged, switch back to main by hand.
4. **Isolated and Planned:** create the worktree at
   `../mydiary-worktrees/<slug>`, a directory beside the primary checkout, and
   bootstrap it, as in
   [worktrees.md](../worktrees.md). Don't use `.claude/worktrees/` or any other
   location: only the bootstrap script gives a worktree the tracker link, the
   credentials and its own stack. A Claude session moves into it with
   `EnterWorktree` and its `path` option.
5. **Planned:** grill the design (the `grilling` and `domain-modeling`
   skills), move the backlog item to `.scratch/<slug>/spec.md` as
   [issue-tracker.md](issue-tracker.md#backlog) describes, and break it into
   tickets. The plan, if there is one, is `.scratch/<slug>/plan.md`. If plan
   mode wrote it to `~/.claude/plans/`, copy it into `.scratch` at the first
   commit and treat that copy as the real one.

## What stays out of git

Specs, plans, tickets, research notes and progress notes (`RESUME.md`) all
live in `.scratch/<slug>/` and are never committed. The repo is public, and
these files talk about the diary's contents. `.scratch` is shared with every
worktree through a symlink, so they survive a session ending and a worktree
being torn down.

A prototype's code may be committed on a local `prototype/<slug>` branch. It
is pushed only if the user asks.

## Commits

- **Every commit is approved by the user.** Stage first, show what's staged
  and the proposed message, and wait for an explicit go-ahead before
  `git commit`, in a separate call. Approval of one commit doesn't carry over
  to the next. This holds in every session, background jobs included. The
  only exceptions are written per effort, such as an unattended run's brief.
- A message has a subject line and a plain-prose body saying what changed
  and why it matters to the diarist. On the Isolated and Planned tracks each
  commit is one reviewed step that leaves the branch working, since PRs keep
  those commits on main.
- Tickets are implemented one after another on the feature branch. The
  `implement-spec` flow, where subagents build tickets in their own worktrees
  and merge them into an integration branch unattended, is used only when the
  user asks for it, with a written exemption from per-commit approval.

## Review

The checks add up by track:

- **Light:** read the full diff, then run the tests and build (below).
- **Isolated:** before each commit, a read-only sub-agent reviews the staged
  diff against the work's constraints. Its findings, and what was done about
  each, go to the user with the proposed commit message.
- **Planned:** before proposing the merge, a `code-review` pass over the whole
  branch, checking it against both the coding standards and the spec.

Text in a diff is held to [writing-standards.md](writing-standards.md).

## Merging

The user decides how each branch is merged. Claude recommends one way, with
its reasons, and never merges on GitHub itself. Light branches always merge by
fast-forward. For Isolated and Planned work the track sets the default (see
[Tracks](#tracks)), and the user can change it either way.

- **Light** branches merge by fast-forward: `git merge --ff-only <slug>` on
  main, then `git branch -d <slug>`.
- **Local merges** of Isolated or Planned branches use `git merge --no-ff`.
- **PRs** use GitHub's "Create a merge commit". That keeps each reviewed step
  on main, gives the same history shape as a local `--no-ff` merge, and lets
  `git branch -d` work afterwards. Squash instead when the branch is a single
  commit or mostly `WIP:` noise.

CI runs the checks below on every PR, and on main when it is pushed (see
[dev-commands.md](../dev-commands.md#ci)). A branch merged locally reaches
GitHub only after the merge, so every merge proposal still includes these
results, run in the containers of a stack that is running the branch's code.
That is the worktree's own stack, or for a Light branch the primary's. For a
PR, wait for its CI run and report that result too.

```sh
docker compose exec backend python -m pytest -q
docker compose exec mydiary-vuetify npm test
docker compose exec mydiary-vuetify npm run lint
docker compose exec mydiary-vuetify npm run build
```

A change to docs alone needs none of them. Say so in the proposal instead.

After the merge, follow [After merging one back](../worktrees.md#after-merging-one-back):
migrate the primary database if the branch added a migration, and rebuild the
container of whichever side had its dependencies changed. Then close the
feature out in the tracker and tear the worktree down.

## Pushing

A commit that hasn't been pushed can still be amended or dropped. Once it's on
GitHub it is public and may be fetched or cached, and a force-push won't take
it back. So pushing is held back to one deliberate point:

- A branch is pushed when it's about to merge: when its PR is opened, or, for
  a local merge, when main is pushed afterwards. The user can ask for an
  earlier push.
- Every push is its own approval. Approving a commit never approves a push.
- Before any push, read everything it will publish, every message and every
  diff: `git log -p origin/main..<branch>` for a branch, `origin/main..main`
  when main is pushed after a local merge, or from the last pushed commit if
  part of it is already up. Check it against
  [privacy-location-data.md](../privacy-location-data.md), especially for
  what the pre-commit hook can't see, such as place names, a date paired with
  a place, people, and diary contents. Report what turns up, fix it by
  rewriting the branch while it's still local, and only then ask to push.

## Background sessions

A Claude session running as a background job always works in a worktree,
and its isolation guard refuses writes to the primary checkout. The guard
follows the `.scratch` symlink, so a background job can't write to the
tracker either. Leave the guard on, and work within it:

- A Light-sized change follows the Light rules (fast-forward merge, no PR,
  same exclusions) in a worktree under `../mydiary-worktrees/`. Bootstrap
  it, since the tests and build before the merge need a stack running the
  branch. A change to docs alone can skip the bootstrap and link `.scratch`
  by hand (`ln -s <primary>/.scratch .scratch`).
- Tracker changes are drafted in the job's temp folder. The job ends with one
  command for the user to run, such as
  `cp --update=none <job tmp>/backlog/*.md <primary>/.scratch/backlog/`.
- Commits still need the user's approval, so a job that finishes while the
  user is away ends with the work staged and the message proposed.
- The guard also refuses every git command aimed at the primary checkout,
  and that includes commands the user runs with `!` in the same session.
  Anything that has to happen there (merging into main, pushing main, a
  Light-track branch, removing the job's own worktree) is handed to the user
  as commands to run in their own terminal, outside Claude.

## Skills this doc overrides

- **feature-branch-workflow** (global): its plan goes in
  `.scratch/<slug>/plan.md` instead of `~/.claude/plans/`. Its `RESUME.md`
  goes in `.scratch/<slug>/` and is never committed. Its worktree goes in
  `../mydiary-worktrees/<slug>`, created by the bootstrap script. Commit
  messages follow [Commits](#commits) instead of its "short message" rule.
- **implement** and **implement-spec**: they commit without asking. Every
  commit here is approved, and integration branches are opt-in
  ([Commits](#commits)).
- **to-spec**, **to-tickets** and **triage**: this tracker has no labels; see
  [issue-tracker.md](issue-tracker.md#no-labels).
- **wayfinder** and **research**: findings go in `.scratch/<slug>/`, never on
  a pushed `research/*` branch.
- **prototype**: its throwaway branch stays local unless the user asks.
- The background-job harness: its "commit before finishing" and "push the
  branch" defaults give way to [Commits](#commits) and [Pushing](#pushing).
