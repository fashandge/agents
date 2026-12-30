# Item 17: roadmap mode with workers on the OCI box — log

## Status

NEEDS (1): a question for the user, which stops nothing here: may the box's `~/skills` be repaired? It has been stuck at `e32f6e3` (12-18), because local changes under `.system/` block its nightly fast-forward, so a worker on the box reads old review skills, and this item's skill will not reach the box either. Without a yes, the new skill says to start no item there that has a review.

- **State** (2026-12-29 18:30): plan approved by both reviewers in round 3; built and committed on both branches; the reviews of the commits and the trial come next. The trial ends before 23:45.
- **Reviewers**: `17.astra` (`gpt-6.3-astra` high) and `17.fable` (`fable` high), in Neon's place: Neon had 1% of its 5-hour quota left (resets 19:48).
- **Merge**: `agents` first, then `skills`: the skill names `--remote-host` and `remote_worktree.sh`. The merge changes `wait_worker.sh` for running sessions; a wait that runs keeps the code that it loaded.
- **Changed for local workers too**: `--send-file` with a `--status-file` that cannot be read is refused (exit 2, nothing sent).
- Paths: `docs/plans/2026-12-29_roadmap-remote-workers/plan.md` and this file, in the `agents` worktree.

## Plan review

### Round 1 — gpt-6.3-astra: REVISE, fable: REVISE (2026-12-29 18:14)

Every finding was checked against the code; none was rejected.

| From | Finding | Disposition |
|---|---|---|
| Astra major, Fable minor | A message can reach a local pane with the same ID | ACCEPTED: unreadable status file refuses `--send-file` before the lock; on a host the agent's folder must be the item's |
| Astra major | `compact_session.py` calls three of the changed functions with a string (lines 157, 173, 199) | ACCEPTED: moves with them, test at the subprocess boundary |
| Astra major, Fable minor | `remove`: links, foreign repository, detached HEAD, ignored files, half-way stop | ACCEPTED: real path, mark of ownership, expected branch, all checks on both machines first, ignored files listed |
| Astra major, Fable major | The night's run can last until 14:00; no mechanism makes workers quiet by 23:45 | ACCEPTED: the process is the test, timer at 23:15, worker rule |
| Astra major, Fable minor | Session ID and handle after a stop | ACCEPTED: the wait prints the session ID; the worker is found again by folder and session |
| Fable major | The Mac's test before the merge is undefined and collides with `fetch` and `remove` | ACCEPTED: detached worktree at `<item>.mac`, one command, part of the trial |
| Both, minor | The trial must run the candidate's code; a remote job in the trial | ACCEPTED |
| Fable minor | Old skills on the box: say what follows; "which items fit" as checks | ACCEPTED |
| Fable nit | stdin, a drop before the status is read, resolved path, `python3` for the age, timeouts, read-only copy | ACCEPTED |

### Round 2 — gpt-6.3-astra: REVISE, fable: REVISE (2026-12-29 18:17)

| From | Finding | Disposition |
|---|---|---|
| Astra major | `unreachable` can be the network alone; jobs may still run | ACCEPTED: `uptime -s` decides |
| Astra major | The lock must not depend on the status path | ACCEPTED: lock by host and terminal, notes by host and path |
| Astra major | A dirty checkout on the box: tests passed with files the commit lacks | ACCEPTED: `fetch` prints `ready_to_merge` |
| Fable major | The process test says "no run" from 23:45 to 00:05 | ACCEPTED: the night check has a clock part, prints `night` or `free` |

### Round 3 — gpt-6.3-astra: APPROVE, fable: APPROVE (2026-12-29 18:18)

No findings. Reviewers: `17.astra` `w40:p2N` (session `01a2c4b2-518b-7ad2-9722-a8db400a828e`), `17.fable` `w40:p2P`. Both stay for the
review of the commits.

## Building

- `agents`: `wait_worker.sh --remote-host` and `remote_worktree.sh`, with tests at the process boundary (a stand-in for `ssh` and
  herdr, real git repositories). 816 tests pass. `compact_session.py` moved with the changed functions.
- `skills`: new `orchestrate-workers/references/roadmap-remote-workers.md`; pointers in `roadmap-mode.md` and `SKILL.md`;
  `spawn-worker` (two references) and `oci-box` (idle stop, night, night check).
