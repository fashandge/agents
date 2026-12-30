# Item 17: roadmap mode with workers on the OCI box — log

## Status

NEEDS (2): the merge and the push of both repos, which are yours: `agents` first, then `skills`. The conditions of the user's approval are met: both reviewers approve the last code and skill commits, and the trial passed.

- **State** (2026-12-29 19:52): done on my side. Approved by Astra and Fable (in Neon's place) in round 4: `agents` `89f03be`, `skills` `26f065a`. After them only a commit of documents in `agents` (this folder). `main` has not moved in either repo, so both are fast-forwards. 831 tests pass on the final state.
- **What the merge changes at once**: running sessions use `wait_worker.sh` and `spawn_worker.sh` from the main checkout. For local workers three things are new: `--send-file` with a `--status-file` that cannot be read sends nothing (exit 2); it also refuses if another session has taken the pane meanwhile; and Codex starts without its trust question, because the spawn trusts the launch folder for that run and saves nothing. The rest is only with `--remote-host`.
- **After the push**: `spawn_worker.sh` runs the box's own copy there, so a Codex worker can start on the box only after the box has the push (the night's run brings it). The skill has the check.
- **Trial**: three items to the end, two of them on the box; the box was stopped with `box stop`, on the user's yes, not by its idle timer. Report: `trial-report.md` beside this file. Its findings on the new text are in the final commits. Untested, and marked so in the skill: a review that a worker on the box starts, the two timers of the night, going live, a worker that herdr does not bring back, a connection lost while the box runs.
- **Q39 is done** (2026-12-29 19:33, on the user's yes): the box's `~/skills` stands at `53131f3`, GitHub's `main`, no longer at `e32f6e3`.
  Before: 33 tracked files differed, all under `.system/`, no local commits, and all 56 files of `.system/` were the Mac's byte for byte. A copy was set aside, the differences discarded, then fast-forwarded.
  After: Codex starts there and wrote `.system/` again, the same 56 files as the copy; git ignores them now, so they cannot block the update again. **`git status` is not empty: it still lists `notebooklm/`**, an untracked folder of 224 MB that was there before and blocks nothing; I left it. An old stash of 2026-08-08 is still there too.
  The copy `~/skills-system.before-repair/` on the box is no longer needed; it is the user's to delete.
- **Leftovers, for `roadmap-mode.md`** (found by the trial, older than this item): what to do with a roadmap that git tracks; the three checks for an item without a review, which has no approved commit; who sets the `NEEDS` line back when the need is the merge itself; the label of an orchestrator that is itself a worker. And in `agents`: the durable launcher (`handoff_agent.sh`) does not know Codex 0.180's trust dialog.
- **Made outside the worktrees**: everything of the trial is removed, on the box too; its folder on the Mac, `~/worktrees/roadmap-remote-workers-trial/`, goes with this commit. Left: the copy named under Q39. Reviewers stay open until the merge: `17.astra` `w40:p2N` (`01a2c4b2-518b-7ad2-9722-a8db400a828e`), `17.fable` `w40:p2P` (`12b0c569-c495-42fa-9fd0-306444149a41`).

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

## Review of the commits

### Round 1 — gpt-6.3-astra: REVISE, fable: REVISE (2026-12-29 18:34), on `073aacb` and `55849d8`

| From | Finding | Disposition |
|---|---|---|
| Astra blocker, Fable minor | `remove`: a git command that fails on the host reads as an empty answer | FIXED: any unexpected failure ends the action |
| Astra major | Another agent can take the terminal between the check and the message | FIXED: folder and session are looked at again after the lock |
| Astra major | `create` through a linked item folder; a foreign `roadmap.md` overwritten and deleted | FIXED: refused; the copy lies in the checkout's `.git/roadmap.md` |
| Astra major | After a stop, an answer that was not sent is forgotten | FIXED: jobs and message are separate steps |
| Astra major | The Mac's tests: exit status of `tail`, a branch name for the commit | FIXED |
| Astra major | The night check says `free` when `pgrep` fails | FIXED: only status 1 and a valid clock |
| Fable major | The morning is circular: a stopped box cannot answer the check | FIXED: `box up`, then the check |
| Fable minors | `send` before a message about `main`; whole paths in the table; no session; the `ssh` in the copied check; limit of the deletion; empty `--remote-host`; examples that name a repo above | FIXED |

### Round 2 — gpt-6.3-astra: REVISE, fable: REVISE (2026-12-29 18:43), on `623caa4` and `871cea4`

| From | Finding | Disposition |
|---|---|---|
| Astra major | A session that was known and is gone passes the check | FIXED, also another kind of agent |
| Astra major | The skill still answers Codex's trust dialog, which writes into `~/dotfiles` | FIXED after the trial: the dialog is never answered; a restored Codex is resumed with the trust for the run |
| Astra major | A lock named after the roadmap lets two roadmaps run heavy jobs at once | FIXED: one path for the machine |
| Astra major, Fable major | The Mac's tests run on although the worktree was not made | FIXED: chained, and the last line names the commit; tried in zsh with a good commit, a folder left over and a failing test |

### Round 3 — gpt-6.3-astra: REVISE, fable: APPROVE (2026-12-29 19:46), on `89f03be` and `45d8cd7`

| From | Finding | Disposition |
|---|---|---|
| Astra major | After a stop, ctrl+c could go to a reviewer or to a worker that is not at the dialog | FIXED: one unambiguous pane, and the dialog seen first |

### Round 4 — gpt-6.3-astra: APPROVE, fable: APPROVE (2026-12-29 19:47), on `89f03be` and `26f065a`

No findings.

## Trial

`trial-report.md` is the report of the orchestrator of the trial (session `b9269b7a-d7dc-45e2-8eb7-60dd97d08a61`), which had only the
skill text of `55849d8`. Two things that it did not know: `box stop` was run by this session on the user's yes (its finding 16),
and the worker in `codex-trial` was this session's, for a Codex worker started by the final code. That one showed: no trust dialog
at the spawn, `unreachable` out of a running wait, the return after the stop with the dialog, the resume with the trust for the run, a
message and a new status after it, and `remove`, which first refused the branch that was not merged.
