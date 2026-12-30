# Plan: roadmap mode with workers on the OCI box

Item 17 of the roadmap `complete-history`. Two repos: `agents` (scripts) and `skills` (text). Paths below are relative
to the worktrees `~/worktrees/roadmap-remote-workers/{agents,skills}`.

**As built** (after the reviews of the commits and the trial): `review.md` has what differs. Above all: the copy of the roadmap
lies in the checkout's `.git/roadmap.md`, `spawn_worker.sh` gives Codex the trust for the launch folder, and a git command
that fails on the host ends `remove`.

## Goal

An item's worker can run on `oci-box` while the roadmap, the orchestrator, the merge and the push stay on the Mac.
The orchestrator reads its status, waits for it and writes to it as for a local worker, gets its branch for the three
checks and the merge, and knows what the box's nightly run and its idle stop mean for that worker.

Not in scope: an orchestrator on the box, other hosts than SSH + herdr ones, moving a running item between machines,
any change of the box's nightly run or its watchdog.

## What is there (measured 2026-12-29, 18:00)

- `spawn_worker.sh --remote-host` starts a worker in the box's herdr (tried today with Astra). It returns `host`.
- `wait_worker.py` is local only: herdr, `ps` and the status file are read on this machine. All its herdr calls go
  through `handoff_launcher._run([binary, ...])`; besides that it uses `ps`, `Path.read_text`, `st_mtime` and
  `HERDR_PANE_ID`.
- Pane IDs of the two herdr servers can be the same (`w5:p2` on both). `ssh oci-box herdr agent list`: 1.2 s.
- `ps -Ao pid=,ppid=,pgid=,etime=,command=` works on both systems. The box has `flock`, no `lockf`.
- **Idle stop** (the box's `oci_idle_watchdog.sh`, every 5 minutes): the box stops itself after 6 idle
  checks. An agent counts only while its turn runs, and agent activity alone at most 8 hours. A worker that waits
  for an answer is idle: the box stops about 30 to 45 minutes later, and every pane goes with it. Polls over SSH
  without a terminal do not count as activity.
- **After a stop** herdr restores its session at the next start and by default resumes the agents
  (`session.resume_agents_on_restore`), if their hooks report a session. The box has these hooks for Claude and Codex.
  Not seen yet with a worker; the trial shows it.
- **Night**: start 23:50 Monday to Friday, cron 00:05 Tuesday to Saturday: `pull-all-repos` updates every checkout in
  `~/projects`, `~/skills` and `~/dotfiles`; `codex update`; the pipeline (writes `stocks.duckdb`; half of the memory);
  a repair agent may commit and push in the pipeline's checkout. Usually over by 01:30, but with a late vendor file it
  tries again every 20 minutes **until 14:00**. A process that holds `stocks.duckdb` open, also read-only, keeps an
  attempt from opening it, and an attempt that fails for another reason than the missing file ends the retries: one read
  at the wrong moment loses the build. So the end of the run is a fact of the process, not of the clock. **The night
  check** has two parts: from 23:45 to 00:10 by the box's clock the run counts as on, on every evening, whatever runs; at any
  other time it is on while `pgrep -f '(^|/)(bash|sh) [^ ]*run_nightly_pipeline\.sh'` finds something (the watchdog's own test).
  It is one command that prints `night` or `free`; only `free` counts, so a connection that fails is never a yes. It is
  written once, in `oci-box/SKILL.md`.
- **The box's `~/skills` is at `e32f6e3` of 12-18**: local changes under `.system/` block its nightly fast-forward
  (`ff-blocked`, 25 commits behind on 12-29). A worker there reads old review skills. Repairing it changes the box, so it
  is a question for the orchestrator, not part of this change; the skill says to check the version.

## Design

### 1. `wait_worker.sh --remote-host HOST` (agents)

The wait runs on the Mac and asks the box over SSH, instead of running on the box: a connection that breaks then costs
one check and not the report, the notes of what was reported stay in one place, and the box's older `agents` checkout
does not matter.

- A frozen dataclass `Machine(binary, host=None)` takes the place of the parameter `binary` and has `run(argv, check)`,
  local through `handoff_launcher._run`, remote as `ssh -o BatchMode=yes -o ConnectTimeout=10 <host> <shlex.join(argv)>`
  with no standard input and a timeout of 40 s. Exit status 255 or a timeout raises `HostUnreachable(AdapterError)`.
  `compact_session.py` calls `read_screen`, `list_agents` and `send_message` with a string: it moves to `Machine` too,
  with a test that replaces only the subprocess.
- **Status file**: `--status-file` is a path on the host, absolute or beginning with `~/`. One remote call of `python3`
  prints, as JSON, the path as the host resolves it, the file's age by the host's clock, and its text. A missing file is a
  `status_error`, as today; for a path below the Mac's home the error adds that an unquoted `~/` is the likely cause.
- **`--send-file` with an unreadable `--status-file` is refused** with exit 2, on both kinds of machine, before the lock is
  taken or a running wait is replaced: this is what catches a forgotten `--remote-host`, because the box's path does not
  exist on the Mac. A file without a `## Status` section still passes, and so does a call without `--status-file`.
- **The worker must be the status file's**: with a host, if the status file lies in `~/worktrees/<item>/`, a message goes
  out only to an agent whose folder is in the same `~/worktrees/<item>/`; otherwise exit 2, naming the agent's folder.
  Pane IDs may be given out anew when the box starts again. Not for local workers: their log may lie in another worktree.
- **Lock**: the key is the host and the terminal, never the status file: one wait per worker, also when two calls name
  different status files or none. **Notes**: the key is the host and the resolved path of the status file. So `w5:p2` on two
  machines are two workers. A test takes over with other status arguments.
- **`HERDR_PANE_ID`** is not taken out of the reviewers on a remote host: there the same ID is another agent.
- **New reason `unreachable`**: the host has not answered for `--unreachable-minutes` (default 5). Meaning: the box
  has stopped, or the network is down; the worker is not gone. It ends the wait also if the first look fails, then with
  `sent: false` if there was a message. A herdr error from a host that answers counts as today (`FAILED_CHECKS`).
- **A connection that breaks while the message is sent**: `send_failed` with `send_error: host_unreachable`: it may have
  arrived; look at the screen before sending again.
- The result and the `worker:` line of `--text` name the host, and `session` has the agent's session ID from the same
  record: the caller writes it down while the worker lives. Default time between checks: 30 s with a host.
- A host that drops between the end of the wait and the reading of the status also gives `unreachable`.
- `unreachable` prints no status and notes nothing.

### 2. `remote_worktree.sh` (agents, new; `orchestration/remote_worktree.py`)

The item's checkout on the box is a repository of its own, `~/worktrees/<item>/<package>`, filled only from the Mac.
Not a `git worktree` of `~/projects/<repo>` there: that checkout is the nightly run's, its `main` is GitHub's and lacks
the Mac's merges that are not pushed, and a worker's git commands would touch the same `.git`. The new repository has
no remote, so a bare `git push` goes nowhere. `<package>` is the folder name of `--repo`, so imports work as in a worktree.

| Action | What it does |
|---|---|
| `create <item> --repo R --branch B [--from main]` | refuses if the folder exists; `git init`; writes item, package and branch into that repository's git config as the mark of ownership; pushes `--from` to `refs/remotes/mac/<from>`; checks out new branch B from it |
| `send <item> --repo R [--from main]` | pushes the Mac's `main` (or a held branch) to `mac/<from>`, fast-forward only |
| `fetch <item> --repo R --branch B` | fetches B into the Mac's branch B, fast-forward only; prints the commit, the files that are not committed on the box, the ignored files there (top entries with their size), and `ready_to_merge`: the box is on B at exactly this commit with no uncommitted or untracked file |
| `remove <item> --repo R --branch B [--discard-ignored]` | the checks below, then deletes the folder there, the roadmap copy and the item's folder if nothing else is in it, and the Mac's branch B with `-d` |

`remove` checks everything, on both machines, before it deletes anything. It refuses if: the folder's real path is
not `<home>/worktrees/<item>/<package>` (a link on the way); the mark is missing or names another item, package or branch;
HEAD is not on B; a file is not committed or a stash exists; HEAD or any local branch has a commit that the Mac's `main`
lacks (asked on the Mac; an unknown commit counts as lacking); the Mac's branch B is checked out or not in `main`; there
are ignored files other than Python's caches, which it lists, unless `--discard-ignored`. Git's transfers have a
timeout of 10 minutes.

`<item>` must match `[A-Za-z0-9][A-Za-z0-9._-]*`, so the path cannot leave `~/worktrees`. JSON on one line, exit 0 or 2
(refused, with the reason) or 6 (SSH or git failed). `--remote-host` is required.

### 3. The skill (skills)

- **New `orchestrate-workers/references/roadmap-remote-workers.md`**, read when an item is to run on another machine.
  It lists only what differs from `roadmap-mode.md`, which has 84 KB already:
  1. *What stays on the Mac*: roadmap, orchestrator, merge, push. *Which items fit*, as checks: the user says so; the data
     is on the box; the repos that it imports are there with the commits it needs, or are put into the item's folder
     with `create`; its reviewers are logged in there. Going live on the Mac is done by a local worker from the
     "Going live" section of the item's log.
  2. *Before the first item*: `box up` and spawn-worker's preparation; the versions of `~/skills` and `agents` there
     against the Mac's. If a review skill that the rules name differs, tell the user, and start no item there that
     needs a review until they decide; never reset, stash or pull there by hand. What runs there by itself.
  3. *Start*: `remote_worktree.sh create`; a copy of the roadmap at `~/worktrees/<item>/roadmap.md` (`scp`), which the
     worker does not edit, sent again before a message about a changed part; spawn with `--remote-host`; the status
     table's handle with its host, `oci-box w5:p2`, and at the first report the session ID and the folder.
  4. *Rules for workers there*, to be put into the roadmap: own folder only, nothing changed in `~/projects`, no push,
     data read-only and never held open, heavy jobs under `flock <lock file>`, a lock per machine; before any job or
     read of the data the night check, at any hour, and only `free` counts; nothing started that cannot end by 23:45; both also
     for the reviewers and everything else that the worker starts; the log is
     committed before each stop.
  5. *Status, wait, message*: the same command with `--remote-host`; every other herdr command with `ssh <host>`.
  6. *The box stops*: what `unreachable` means; `box up`; find the worker again by its folder and session ID in `ssh <host>
     herdr agent list` and correct the handle in the table before any message; if it is not there, `claude --resume` /
     `codex resume` with the recorded ID in the same folder; if that is not possible, a new worker with the branch
     and the log. `unreachable` may also have been the network alone: `uptime -s` on the box says whether it started again since
     the last report. Only then are the worker's jobs gone, and the message says so; otherwise they may still run: just wait again. No attempt to keep the box awake.
  7. *The night*: a timer at 23:15 on evenings with a run: every worker there has stopped, or gets a message to stop at a
     safe point with its log committed. No spawn and no message from 23:45 until the night check prints `free`, whatever
     wakes the orchestrator meanwhile. The timer for the morning makes that check, and does not release the workers by itself.
  8. *Merge*: `send`, the worker merges `mac/main`, tests and commits, `fetch`, then the three checks and the merge as they are.
     Only with `ready_to_merge`: otherwise its tests saw files that the commit lacks, and it goes back to the worker.
     If the code also runs on the Mac, one step between: a detached worktree of the fetched commit at
     `~/worktrees/<item>.mac/<package>` (not on branch B, which would block `fetch` and `remove`; not the box's path), the
     tests there as one command under the Mac's lock with `PYTHONPATH`, only their last lines read, then the worktree is
     removed. A failure goes to the item's worker with the output, and no merge.
  9. *Close*: `remove`, reviewers and tabs over `ssh`.
  What was tried and what was not is marked, from the trial.
- **`roadmap-mode.md`**: "One machine" becomes "the roadmap, you and the merge on one machine; a worker may run on
  another"; pointers at the status table, "Waiting" (`unreachable`), "Shared limits", "Worktrees".
- **`SKILL.md` §3**: its rule against tasks whose result lands on the Mac gets the roadmap exception.
- **`spawn-worker`** `remote-workers.md` and `attended-mode.md`: `wait_worker.sh --remote-host` in place of running it on the host.
- **`oci-box/SKILL.md`**: the idle stop and the night in three lines, so that they are written once and the new file refers to them.

## Alternatives not taken

- *Run `wait_worker.sh` on the box through one long SSH call*: no code, but a lost connection loses the report after it
  was noted as reported, and it needs the box's checkout up to date.
- *Copy the log to the Mac and wait on the copy*: two truths, and the wait still needs herdr and `ps` of the box.
- *Branches through GitHub*: a push needs the user's approval, and the box would see unmerged work.
- *Keep the box awake while a worker waits*: against the watchdog's purpose (it stopped a cost of 14 hours twice).

## Steps

1. `wait_worker.py` with `Machine`, tests; 2. `remote_worktree.py`, wrapper, tests against real git repositories with
a stand-in for `ssh`; 3. `docs/architecture.md`, `CLAUDE.md` in `agents`; 4. the skill files; 5. commit in both repos;
6. reviews by both reviewers; 7. the trial; 8. what the trial shows goes into the text, committed and reviewed again.

## Verification

- Unit tests: argv and quoting of remote calls, host in lock and note keys, refused Mac path, `unreachable` at the first
  look, during a wait and while sending, a short break that does not end the wait, age by the host's clock,
  `HERDR_PANE_ID`; each refusal of `remote_worktree.sh`. The whole suite; `projects-deps-check` for `agents`.
- **Trial** (before 23:45): a small repository made for it, a roadmap with two items, one worker on the Mac and one on
  the box, and a fresh session as orchestrator that has only the new skill text, `PYTHONPATH` and the paths of the
  worktrees' scripts and skill; it prints `agents.__file__` first. Spawn; `NEEDS (1)` read by a wait while a job of
  the box's worker still runs (job detection on Linux, `needs_you_now`); the answer as a message; a commit on the box's
  branch; `fetch`; the tests in the Mac's detached worktree; the three checks; the merge; `remove`. The box's worker writes only in
  its own `~/worktrees/<item>`. Then one idle worker is left until the box stops by itself: what the wait reports,
  pane, terminal and session IDs before and after `box up`, and a message to the worker found again. Not in the trial, and
  marked so: reviews started by a worker on the box, the night, going live.

## Risks and rollback

- A regression in the local wait hits every running session at the merge: local calls keep their path, and the
  existing 76 tests stay unchanged except for the renamed parameter.
- A message to the wrong agent when `--remote-host` is forgotten, or after the box has started again: the two checks before
  a message (design 1), and the host beside the handle in the status table.
- `remove` deletes a folder: only after the checks above, and only below `~/worktrees/<item>/`.
- Rollback: revert the commits; without `--remote-host` nothing differs.
