TRIAL FINISHED

# Report: trial of roadmap mode with workers on oci-box, 2026-12-29

Text followed: `/Users/jianfuchen/worktrees/roadmap-remote-workers/skills` at `55849d8`; scripts: `.../agents` at `073aacb`.
Short names: **RRW** = `orchestrate-workers/references/roadmap-remote-workers.md`, **RM** = `references/roadmap-mode.md`,
**SW** = `spawn-worker/SKILL.md`, **RW** = `spawn-worker/references/remote-workers.md`.

## Findings: where the text was wrong, missing or ambiguous

1. **RRW "Start": the documented spawn does not start a Codex worker, and the usual way out changes `~/dotfiles`.**
   `spawn_worker.sh … --agent codex` returned `"startup_unconfirmed": true`, `"folder_trust_rescued": false`. The pane stood
   at Codex 0.180.0's dialog "Trust this folder? … Your trust decision will be saved". RM ("Waiting", `blocked`) says to
   answer a dialog with `send-keys`. On the box `~/.codex/config.toml` is a symlink to `~/dotfiles/.codex/config.linux.toml`, so
   that answer writes into `~/dotfiles`, which RRW's own rules call read-only ("`~/projects`, `~/skills` and `~/dotfiles` are
   read-only"). Every new item folder is a new repository, so it comes up for every Codex worker there. Nothing in RRW, RW or
   SW mentions it. The launcher's rescue has tests for the exact dialog text, and did not act on this one; I did not look
   into why. If it had acted, it would have written into `~/dotfiles` without a word.
   - `-c 'projects."<path>".trust_level="trusted"'` does not suppress the dialog (tried).
   - What worked: `CODEX_HOME=~/worktrees/<item>/codex-home` with a config of its own that trusts the folder, and links to the
     box's `auth.json` and global `AGENTS.md`. The worker has none of the hooks and none of `~/skills` that way.
2. **RRW "Start" does not say what to do when the spawn returns `startup_unconfirmed`.** The spawn's exit and its JSON look like
   a success; only the line above the JSON says otherwise.
3. **RRW "Rules for workers": "you write nowhere else on this machine" cannot hold literally.** The spawn itself writes
   `~/.local/state/agents/spawn/…`, and the agents write `~/.claude…` or `~/.codex…`.
4. **RRW "Rules for workers": "`flock <lock file> <command>`" names no place for the lock file.** A lock that several items share
   cannot be in one item's folder, and the first rule forbids every other place.
5. **RRW "Start": the checkout has a second, older copy of a roadmap that is tracked in git** (`<package>/docs/roadmap.md`), beside
   `~/worktrees/<item>/roadmap.md`. The text says nothing about it. I added a rule: "ignore it and leave it unchanged".
6. **RM "The roadmap file" does not say what to do with a tracked roadmap during the run**: whether its edits are committed
   to `main`. If they are, `main` moves at every edit and each branch needs another merge. I leave them uncommitted.
7. **RRW "When the box has stopped": "a wait ends with `unreachable`" does not happen for a worker that waits for an answer.** Its
   wait has already ended with `stopped`, and a new plain wait would end with `stopped` again at once. So nothing tells the
   orchestrator that the box went down, unless a wait starts after the stop. Checked at 18:34 and 19:41, below.
8. **RM "Order of work", step 5, has no version for an ordinary item**: the three checks need `<approved commit>`, which an
   item without a review does not have. I ran them without `^<approved commit>` and looked at which files changed.
9. **RRW "The night": "A timer at 23:15"** is later than a roadmap's own limit can be, as here (nothing on the box after 23:15).
   Set for 22:55.
10. **RM "Workers", labels: "Your own tab is labelled `0.`"**: my tab was `17.trial`, a label given by whoever started this
    session, perhaps for an item of another run. The text does not consider an orchestrator that is itself a worker. Renamed to
    `0.wordcount` as written.
11. **RM "Waiting" and RRW give `--status-file` with the log's path, but `--send-file` needs that file to exist.** A worker that has to be
    prompted by hand before it has a log can only get `herdr agent prompt`.

12. **RRW "Rules for workers": "`~/skills` … read-only" does not hold for a Claude worker.** At 18:29:09, as worker 3 started,
    `~/skills/synced/<id>/manifest.json` and `.last-complete-round` on the box were rewritten. I take it that Claude Code syncs its
    account's skills into `~/.claude/skills`, which is `~/skills`; I did not trace the process. Undone: nothing.
13. **RM "Workers", status section, and "Order of work", step 5, do not fit together on who clears a merge request.** "A merge that is
    yours: each is such a need", so the branch is committed with `NEEDS (2): Please merge …` as its first line, and the log
    on `main` says that for good, although the item is closed. My first version of the roadmap's rules left that sentence out, and
    worker 1 wrote `NEEDS: nothing` with its branch ready; I added it at 18:32.
14. **RRW "Close", step 2: `remove` "deletes the checkout, the copy of the roadmap and the Mac's branch"** is only so if the item's folder holds
    nothing else. With `codex-home` there it kept the folder and the roadmap copy, printed
    `"left_in_item_folder": ["codex-home", "roadmap.md"]`, and exited 0. `--help` says it right.
15. **RRW "Close", step 3: "The worker's tab stays open as on the Mac"**: after `remove` it is an agent in a deleted folder
    (`"cwd": "… (deleted)"`), and its `sleep 600` still ran. The text does not say to look for jobs of the worker before `remove`.
16. **The box's stop at 19:41 was not the idle stop, so that part of the trial is not shown.** The idle watchdog's journal has no
    "stopping instance" line. Its last entry, 19:38:37, is `active: terminal input 0m ago`; the shutdown began about 19:40:41. I
    did not run `box stop`, and did not find out who or what stopped the box. Another session was using it: a Codex agent in
    `~/worktrees/codex-trial`, a folder made at 18:44. I noticed only after I had sent the answer to item 3, and had taken the
    stop for the idle one until then.
17. **RRW "When the box has stopped" has no step that tells an idle stop from another one.** Step 2 (`uptime -s`) only tells a stop from a
    lost connection. The difference is in `journalctl` on the box (`oci_idle_watchdog.sh`).
18. **RRW, same section: "the box stops about half an hour after the last worker there has ended its turn" did not hold here.** The last turn of
    my workers ended at 18:34, and 66 minutes later the watchdog still had the box as active. Its reasons were `terminal
    input` and `agent output fresh`, which count for everybody on the box, also for other sessions.
19. **RW "Spawn and address the result": "`unreachable` says that the host has not answered for some minutes".** A wait that is started when the box is
    already down returned `unreachable` after 10 seconds. `--unreachable-minutes` (5) counts only once the host has
    answered: a failure of the first look returns at once (`orchestration/wait_worker.py:1168`). The report then has no `request`, `session` or `waited_seconds`.
20. **RRW "When the box has stopped", step 3: "herdr brings its panes and their sessions back" holds only for an agent whose session herdr knows.**
    Claude came back under the same handle, as `claude --resume <id>`. The Codex worker without the herdr hook did not: its
    pane came back as a bare shell.
21. **RRW, same step: the text does not say that the worker comes back without its spawn flags.** The process is `claude --resume <id>`, with no
    `--model`, `--effort` or `--pmode`. Here nothing was lost: the pane showed auto mode, and the
    transcript has `claude-opus-5-6`, `medium` for its turns before and after the stop. Whether that comes from the session or
    from equal defaults on the box, I did not test.
22. **RRW "Close", step 3: "it goes when the box stops"** (the worker's tab). Panes come back after a stop: worker 3's did, and the bare
    shell of worker 2's. What happens to a tab whose folder was removed was not seen: no stop followed the removal of item 3.
23. **RM "Owning the items" and "Worktrees" do not think of a second session in the same repository.** At 19:45 `git branch -a` showed a
    branch `trial/codex` that is not from this run. It touched none of my merges, and I left it.

## What the trial has shown, and what not

- Shown: `create`, `send`, `fetch` and `remove` on the box; the wait with `--remote-host`; `needs_you_now` for a request while the
  worker's own job runs; `unreachable` on a stopped box; a Claude worker found again under the same handle and answered; the merge
  with its tests and checks.
- **Not shown: a stop of the box by its own idle watchdog** (finding 16), so item 3's condition "until the box has stopped by itself
  once" was not met. Also not shown: `unreachable` out of a wait that was already running, a Codex worker's return after a
  stop, a review on the box, the night.
- Changed on the box outside `~/worktrees/<item>/`: the launcher's prompt files in `~/.local/state/agents/spawn/`, the agents' own
  files in `~/.claude` and `~/.codex`, Claude's saved folder trust, herdr's tabs, and `~/skills/synced` (finding 12).
  `~/dotfiles/.codex/config.linux.toml` has the same checksum as before; I ran no `box stop` and no `box resize`.
- Left as they are: `docs/roadmap.md` (changed) and `docs/archive.md` (new) in the trial's repository are not committed. The tabs
  `1.longest`, `2.frequencies` (a bare shell) and `3.lines` are open.
- My own slip: I ran the script that set up the roadmap with the system's `python3`, not the `ml` one. It only edited text.

## Steps

| Time | Step | Command | What it printed |
|---|---|---|---|
| 18:26 | import check | `python -c "import agents; print(agents.__file__)"` | `/Users/jianfuchen/worktrees/roadmap-remote-workers/agents/__init__.py` |
| 18:27 | wake the box | `box up` | `box is up` after 3 s; it already ran, `uptime -s` 17:43:51 |
| 18:27 | machine profile | `herdr machine list --json` | `oci-box`, session `default`, enabled: reused |
| 18:27 | readiness | `ssh oci-box herdr status server` | running, 0.9.0, compatible |
| 18:27 | compare the skills | `git -C ~/skills log -1 --format=%h` on both | Mac `53131f3`, box `e32f6e3`: they differ; no item has a review, so not looked at further |
| 18:27 | reviewers | `command -v codex claude agy` | all three there; Codex logged in |
| 18:27 | night check | the oci-box skill's command | `free` |
| 18:27 | timer | `CronCreate` 22:55, once | `e483ab14` |
| 18:28 | item 1 worktree | `git worktree add -b roadmap/longest …` | at `ef96cc8` |
| 18:28 | create, item 2 | `remote_worktree.sh create wordcount-frequencies …` | 4 s, `commit ef96cc8…`, `from mac/main` |
| 18:28 | create, item 3 | `remote_worktree.sh create wordcount-lines …` | 4 s, the same; no remote, `mac/main` there on both |
| 18:28 | roadmap copies | `scp … oci-box:worktrees/<item>/roadmap.md` | fine, both |
| 18:28 | spawn 1 | `spawn_worker.sh 1.longest … --workspace-label skills --agent claude --model opus --effort medium --pmode auto` | `w40:p2R`, `prompt_sent: true` |
| 18:28 | spawn 2 | `spawn_worker.sh 2.frequencies … --remote-workspace investment --agent codex --model gpt-6.3-astra --effort medium` | `wA:pG`, `startup_unconfirmed: true` (finding 1) |
| 18:29 | spawn 3 | `spawn_worker.sh 3.lines … --remote-workspace investment --agent claude --model opus --effort medium --pmode auto` | `wA:pH`, `folder_trust_rescued: true` |
| 18:30 | wait 1 | `wait_worker.sh w40:p2R …` | 46 s, `stopped`, `NEEDS: nothing`, ready to merge |
| 18:30–18:31 | spawn 2 again, by hand | `ctrl+c`, `herdr tab create`, `herdr agent start … --kind codex`, three tries | third try with its own `CODEX_HOME`: `agent_started`, pane `wA:pJ`; the config in `~/dotfiles` has the same checksum before and after |
| 18:31 | wait 3 | `wait_worker.sh wA:pH --remote-host oci-box …` | 102 s, `stopped`, `NEEDS (1)`: does an empty last line count; session `e0e8c94d-…` |
| 18:31 | first prompt, item 2 | `herdr agent prompt wA:pJ` over ssh | `working` 4 s later |
| 18:31 | item 1: checks, tests, merge | the three checks; `pytest -q`; `git merge --ff-only roadmap/longest` | `main` at `ef96cc8`; one commit, three files, no merges; 4 passed; `main` now `25f782a` |
| 18:32 | item 1: remove, close | `git worktree remove`, `branch -d`, `rmdir`; `archive_roadmap_parts.sh` | all fine; `every_line_kept: yes` |
| 18:32 | wait 2 | `wait_worker.sh wA:pJ --remote-host oci-box …` | 35 s, **`needs_you_now`**, `waiting_for: 1 background job(s)`, `NEEDS (1)`: does punctuation count? The wait ended for a request while `sleep 600` ran. No `session` line: this Codex has no herdr hook |
| 18:32 | send, item 2 | `remote_worktree.sh send wordcount-frequencies …` | `sent mac/main`, `25f782a…`; then `scp` of the roadmap |
| 18:33 | message to 2 | `wait_worker.sh wA:pJ … --send-file -` | `sent: True`; 66 s, `needs_you_now`, `NEEDS (2)`: please merge; 7 tests passed on the box |
| 18:34 | fetch, item 2 | `remote_worktree.sh fetch …` | 3 s, `732b5ea…`, `"ready_to_merge": true`, nothing uncommitted or ignored |
| 18:34 | the Mac's tests | RRW "Merge", step 3, as written | `7 passed`; folder removed |
| 18:34 | three checks | without `^<approved commit>` | two commits, only `counting.py`, its tests, the log; one merge without changes by hand; `main` at `25f782a`, contained in the branch |
| 18:34 | merge, item 2 | `git merge --ff-only roadmap/frequencies` | `main` now `732b5ea` |
| 18:34 | remove, item 2 | `remote_worktree.sh remove …` | 2 s, checkout removed, `branch_deleted: true`, `codex-home` and `roadmap.md` left (finding 14). To be deleted after the stop |
| 18:34 | watch for the stop | `box status` once a minute on the Mac | started; the text names no way to learn of the stop (finding 7) |
| 18:34 | plain wait 3, while it stands stopped | `wait_worker.sh wA:pH --remote-host oci-box …` | ended by itself with `stopped` again and an unchanged status: finding 7 holds, a wait cannot be left running for a worker that waits for an answer |
| 19:41 | the stop | the `box status` watch | `STOPPED` seen at 19:41:37, not by the idle watchdog (finding 16) |
| 19:41 | wait 3, started on the stopped box | `wait_worker.sh wA:pH --remote-host oci-box …` | 10 s, `unreachable`, `status_error: … port 22: Operation timed out`, exit 0 |
| 19:42 | wake | `box up` | `instance is STOPPED; starting...`, `box is up` after 34 s |
| 19:42 | did it stop | `ssh oci-box uptime -s` | `2026-12-29 19:42:12`, after the last report: it did stop |
| 19:42 | find the worker | `ssh oci-box herdr agent list` | `wA:pH` with session `e0e8c94d-…`, `idle`, in its folder: same handle, nothing to restart |
| 19:42 | send, item 3 | `remote_worktree.sh send wordcount-lines …`, `scp` of the roadmap | `mac/main` at `732b5ea…` |
| 19:42 | input line, answer to 3 | `herdr agent read … | tail`; `wait_worker.sh wA:pH … --send-file -` | input line empty; sent |
| 19:43–19:44 | wait 3 after the answer | the same command | 104 s, `stopped`, `NEEDS (2)`: merge; 11 tests passed on the box |
| 19:44 | fetch, item 3 | `remote_worktree.sh fetch wordcount-lines …` | 2 s, `5533036…`, `"ready_to_merge": true` |
| 19:44 | the Mac's tests, three checks | as for item 2 | `11 passed`; code and tests in one commit, else only the log; one merge without changes by hand; `main` at `732b5ea`, contained in the branch |
| 19:45 | merge, item 3 | `git merge --ff-only roadmap/lines` | `main` now `5533036`; 11 tests pass there |
| 19:45 | remove, item 3 | `remote_worktree.sh remove wordcount-lines …` | 3 s, `"left_in_item_folder": []`, `branch_deleted: true` |
| 19:45 | the rest of item 2 on the box | `rm -r …/codex-home`, `rm …/roadmap.md`, `rmdir` | gone; only the other session's `codex-trial` is left in `~/worktrees` there |
| 19:45 | close the run | `CronDelete e483ab14`; `archive_roadmap_parts.sh`; `glance` | all three items closed, no timer and no future item left; skill still at `55849d8` |
