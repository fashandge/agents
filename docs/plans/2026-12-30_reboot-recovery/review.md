# Item 22: a roadmap run that survives a restart of the computer

## Status

NEEDS: nothing. The box's real restart waits for "you may write now" on 2026-12-31 after 07:33.

**State (2026-12-30 21:03):** **approved, and being landed** in the slot that the orchestrator gave (Q61: the push may carry the user's two commits, `skills` `f7731c5` and `agents` `f7a0d12`): code `040ba02` (Astra, round 34), skill `c091c10` (round 13), 1,146 tests pass, and so do the tests of the ten projects that depend on `agents`. All rehearsals passed: R1, R1b, R2 (Mac and box), R3 and R4 simulated, and a Codex session as a run's holder ("R5"). "Landed" at the end of this log says what was merged, pushed and installed.

- **`NEEDS (6)`, answered (the orchestrator, 2026-12-30 evening): the whole slot together, after the Codex session has committed.** Then, in this order: I merge that work into both branches (in `agents` it also changes `docs/architecture.md`), finish the three sentences, give Astra what is new, and report; then I get the slot for the merge of `agents`, the merge of `skills`, and the launchd job. The three sentences stand on my branch as a draft against the uncommitted text, not reviewed. A wake-up through `codex queue` is future item F66, not part of this one.
- **`NEEDS (6)` as asked:** *What I do in the slot, in this order:* (1) `agents`: `merge --ff-only` in `~/projects/agents` and push (the branch is up to date with `main`; the three untracked files of the Codex session there are not touched). (2) `skills`: the same in `~/skills`. (3) The launchd job, by the steps of "Going live". *What changes at once with (1):* `glance --set in-flight` and `--set next` refuse a list in the old form, `wait_worker.sh` can end with `restarted`, and `roadmap_run.sh` and `item_cleanup.sh` exist. You bring the roadmap's lists into the new form right after it.
  - **`~/skills` cannot take my merge now.** `SKILL.md`, `roadmap-mode.md` and `roadmap-remote-workers.md` are changed there and not committed, and git refuses a merge over them. I stash and overwrite nothing. When that work is on `main`, I merge it into my branch; tried in a temporary folder at 20:21: **all three files merge without a conflict**. What I add then (below) goes to the skill's reviewer first.
  - **So the choice is yours:** the whole slot after the Codex session has committed (what I propose, because the commands and their guide then come together), or (1) alone now.
- **Where the Codex work and mine do not fit together** (read from its diff, `codex-waits.md` and `codex_wake.py` at 20:21). Nothing contradicts, but three sentences are missing in "After a restart", and I write them once that work is on `main`:
  1. **The wake-up does not reach a Codex orchestrator.** `roadmap_run.sh claim` and `check` work in a Codex session, so there is never a second orchestrator. The user is told through Discord and types any line into the tab. That agrees with `codex-waits.md` ("never type into that pane"; "a reboot requires resuming the run"). *Corrected at 20:24:* I had first given the missing transcript as the reason. In truth the command would have gone on without one; only that it cannot recognize Codex's input line kept it from typing, and its message to the user was then a wrong one ("the input line is not empty"). It is an explicit rule now, with a test and a message of its own; Astra sees it with the rest. A wake-up through `codex queue` is F66.
  2. **Waits, watches and timers after a restart:** in Codex they are IDs in `codex_wake.sh list`, which says `interrupted` for what the restart ended. Step 5 of "What you do after a restart" has to say: cancel those and register each with a fresh ID.
  3. **`roadmap_run.sh check` at the beginning of a turn:** I wrote that a turn started by one's own wait or timer needs none, because those live in one's process. A Codex notice comes through a queue for the conversation, so there it needs the check.
  - Also: the reports of `codex_wake` under `~/.local/state/agents/codex_wake` belong to the leftovers that no cleanup covers (F63).
- **`NEEDS (5)`, answered (the orchestrator, 2026-12-30 evening): A.** One walk for every question of safety, one question for the type of a thing, and any error ends the look with nothing deleted. **The stop rule from now on counts only findings against the design:** the rule "whole or not at all", what counts as something to keep, and the records. A finding about a single wrong or hidden answer I repair in the one walk and send the next round without asking, as many as it takes (Q57). Near an approval Astra reads the module once as a whole, so that the approval is of all of it.
- **`NEEDS (3)`, answered (the orchestrator's decision, 2026-12-30 evening; the user is told and has not seen it yet): A.** A recorded folder goes whole or stays whole; what must stay in it keeps it, listed with its size and the reason, until somebody moves that thing out, which is the item's worker's task before it reports that it is finished. The limit is accepted and goes into the documentation, the skill and the prompt to Astra. The stop rule stays: two rounds in a row with findings in code that the round before added, and I stop.
- **`NEEDS (4)`, answered: planned for 2026-12-31 after 07:33**, after `box up`, the night check, and the orchestrator's word that item 25 is at a safe point. **I wait for "you may write now".** New on the box: a second volume, `/mnt/minute-bars`, mounted by `/etc/fstab`, with the minute database behind a link; item 27 (oci-storage) works on it tonight. I look before and after the restart that it is mounted: this is its first watched start.
- **The real restart of the box (Q48), as asked with `NEEDS (4)`.** It tests the recovery, not the deletion. *What runs there now (17:49, a read-only look):* herdr's default session with four agents, `wA:p1` (Codex in `~/projects/investment`, idle), and item 25's `wA:pM`, `wA:pN` (at work) and `wA:pP`; the night pipeline is not running; my own session has one plain shell. *What I need:* your word that item 25 is at a safe point and the slot. *What I do then:* the run of R4 again with a throwaway worker in my own session; when it is in the middle of a step, a last look (the script stops by itself if any agent of the default session is at work), `sudo systemctl reboot`, and after the start the same look again: the home folder's identity (`64512 33695482 1783562499.792000000` now), the four panes, the ledger. The simulated run took 18 minutes. The default session comes back by its own service; its agents are resumed once a client attaches, which the Mac's herdr does by itself. Item 25's worker then gets your restart message. Script: `scratch/r4_real_box_restart.sh` (without the word `go` it only looks).
- **Change of model (Q59, the user, 2026-12-30):** Fable high until 17:36, when its weekly limit ended (back 2027-01-04); from then on Claude Opus 5.6 at high effort, the same session resumed in pane `w40:p32`. For the reviewers the author is Opus now, with Fable's work before it: Astra reviews, and Neon may be the second from 2027-01-02 15:40 Pacific. No large fan-out of subagents: the Claude models' shared weekly limit is 84% used until 01-04.
- **The stop rule, counted:** round 9 had two of six findings in code that the narrowing had just added; round 10 has three of five in code of round 9 (the last look right before the deletion, twice, and `refuse_to_expose`), and the skill's finding is about a refusal's text from there too.
- **`NEEDS (2)`, answered (Q57, 2026-12-30, about 15:10), the user's words: "A, continue More rounds of reviews if necessary".** A was: make the deleting narrower, not cleverer. (1) While any backup or kept path on record, of any item on that machine, does not stand at its recorded place as the recorded object, the cleanup deletes nothing there, until a call settles it; the cleanup no longer takes a new object at such a path for the backup by itself, and no longer searches for a backup that was moved. (2) `forget` takes out one record, never the record of an object that lies in a recorded folder. (3) On the box the time an object was made is read with its fraction, and where a recorded time cannot be compared, the path is not deleted. (4) A repository with submodules is never removed by the cleanup. The orchestrator's rule with it: where a finding can be met by refusing and saying why, refuse, and take out the code that the rule makes unnecessary; **if two rounds in a row again find cases in code that the round before added, I stop with a `NEEDS (n)`**. From 2027-01-02 23:40 UTC Neon may read as well.
- **Reviewers (orchestrator's decision, 2026-12-30):** Astra alone, for the plan and the commits; Neon has no quota until 2027-01-02 23:40 UTC and joins only if rounds are left then. Where Q47 and section 22 say "reviewers", Astra's approval counts. The tests of the cleanup show it refusing each thing that it must not delete.
- **The two questions, in short:** "The answer" below.
- **Decisions passed on:** Q47 yes (what starts by itself may be installed once the reviewers approve and the simulated restart passes; steps and undo under "Going live" here; write slot by `NEEDS (n)` first). Q48 yes (one real restart of the box, by day, after the simulated one has passed; what runs there into this status and a `NEEDS (n)` first; over by 23:30, the box as found). Review level raised to very complex and critical. Item names: `item 8 (one-table)`, status view `- 8 (one-table): …`.
- **Rules taken 2026-12-30 11:39:** an `rm` with its path written out or its variables guarded, in a command of its own; a review runs up to eight rounds. The `rm` rule also goes into the skill (part of this item; no hook, Q50).
- **Going live:** the section below has the steps and their undo. Nothing is installed. I ask for the write slot before the merge too (the orchestrator's word, 14:44), since the merge changes its own commands at once; it brings the roadmap's lists into the new form right after it. The job's command is rehearsed (R1, R1b); loading the job itself is not, and cannot be without doing it. **A merge alone changes what the orchestrator's own commands do, at once**: `edit_roadmap_lines.sh glance --set in-flight` and `--set next` refuse the old form of those lists (the present roadmap's "Next" has it), and `wait_worker.sh` can end with `restarted`. Nothing on the box, in the bucket or in a live database changes.
- **Made outside the worktrees:** `~/worktrees/reboot-recovery/scratch/` (my scripts) and `~/worktrees/reboot-recovery/rehearsal/` (throwaway folders); a herdr session of its own, `reboot-rehearsal` (`~/.config/herdr/sessions/reboot-rehearsal/`), running under a tmux server of the same name. All go when the item is closed.
- **The box (orchestrator, 2026-12-30):** item 25 (unindexed-returns) has its worker in the box's default herdr session, with long jobs. I never stop or restart the box or that server without the orchestrator's word; my rehearsals there stay in a herdr session of my own; heavy jobs share `flock /tmp/heavy-job.lock`. The real restart (Q48) is asked for with a `NEEDS (n)` first.
- **On the box, mine:** a herdr session of its own, `reboot-rehearsal`, with its client under a tmux server of the same name there; the Mac's rehearsal herdr had made that session by itself through herdr's saved machine. Also a folder `~/worktrees/reboot-recovery-rehearsal/` (a ledger and the rehearsal's state folder); the worker of R3 and R4 and its checkout are gone. The box restarted by itself at 12:22 (its idle stop, then item 25's start). In the rehearsal's panes the box is named `oci-box-rehearsal` and the name `oci-box` is refused, so nothing of a rehearsal reaches the default session there.
- **On the box at 11:28:** woken by me with `box up` for a read-only look; no agents, no worktrees, night check `free`. Nothing made there.
- **What was built:** `roadmap_run.sh` (who holds a run; the wake-up), `item_cleanup.sh` (record and clean up what an item made, here or on a host), the wait's reason `restarted`, the status view's form `- 8 (one-table): …` in `edit_roadmap_lines.sh`, a launchd job as a template (`scripts/launchd/`, `docs/roadmap-run-wake.md`), and the skill's text: "After a restart", the cleanup in "Worktrees", item names, the `rm` rule. "Built" below has the details and where it differs from the plan.
- **The automatic permission check stopped one command of mine** (12:05): a first try of the cleanup on throwaway folders under `~/worktrees`. I did not repeat it; the tests run in pytest's temporary folders with a home of their own. The rehearsal R2 needs such a run on real throwaway folders: if the check stops it again, that is a `NEEDS (n)`.
- **Findings for other items** (future items F61 to F63 now, by the orchestrator; from the trial of R1): (1) `spawn_worker.sh` does not rescue Claude Code's dialog "Trust this repository?", which a worktree of a repository that is not yet trusted raises: both rehearsal workers stood there `blocked` until the orchestrator answered. Unattended, a run stalls there. Not part of this item. (2) A worker writes its last status after its push, so its log is left uncommitted and keeps its worktree from being removed until the worker lands it once more.
- **Leftovers:** (1) not covered by the cleanup, as the plan says: a session's own scratch folder under `/tmp`, and the small files of `spawn_worker` and `wait_worker` in `~/.local/state/agents` (5.6 MB). (2) Plain and on-call runs have no recovery after a restart: only roadmap mode has a session that owns the workers.

## Going live

**What a merge of the two branches changes by itself.** `~/projects/agents/scripts/` is what every session runs, so from the merge on: `edit_roadmap_lines.sh glance --set in-flight` and `--set next` refuse a list in the old form and say how it is written (`--shown` still prints the block, with `old form`); `wait_worker.sh` can end with `restarted`, and `gone` can carry `saw`; `roadmap_run.sh` and `item_cleanup.sh` exist. An orchestrator takes the skill up at its next check of the skill's commit. Nothing on the box, in the bucket or in a live database changes; the box gets both repos with its nightly update, and the cleanup's part for the box does not wait for that, because it is sent there with each call.

**The one step that goes live: the launchd job on the Mac** (Q47: yes, after the reviewer's approval and the simulated restart, with the write slot first). Rehearsed: the command that it runs, in launchd's bare environment, six calls in R1 and eight in R1b. Not rehearsed: loading the job, which cannot be tried without doing it; with no run on record its script ends before it starts Python.

1. Both branches are on `main` (the job runs the main checkout's script).
2. `plutil -lint ~/projects/agents/scripts/launchd/com.jianfuchen.roadmap-run-wake.plist` says `OK`.
3. `env -i HOME="$HOME" /bin/zsh -c 'exec "$HOME/projects/agents/scripts/roadmap_run.sh" wake --dry-run --text'` ends with status 0 and types nothing.
4. `cp ~/projects/agents/scripts/launchd/com.jianfuchen.roadmap-run-wake.plist ~/Library/LaunchAgents/`, then `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jianfuchen.roadmap-run-wake.plist`.
5. Check: `launchctl print gui/$(id -u)/com.jianfuchen.roadmap-run-wake` shows it loaded, with a last exit code of 0 after its first run; `~/Library/Logs/roadmap-run-wake.log` exists.
6. It acts only for a run that has claimed itself. The present run's orchestrator claims when it takes the new skill up: `roadmap_run.sh claim <its roadmap>`. That is its step, not mine.

**Undo:** `launchctl bootout gui/$(id -u)/com.jianfuchen.roadmap-run-wake`, then `rm ~/Library/LaunchAgents/com.jianfuchen.roadmap-run-wake.plist`. For one run only: `roadmap_run.sh release <roadmap>` from its orchestrator.

**What runs differently afterwards:** every two minutes a small script; with no record it does nothing. After a restart of the Mac or of herdr, once herdr is open, the tab of an orchestrator that has claimed its run gets one typed line that begins `[roadmap_run wake`, and the orchestrator recovers the run. `docs/roadmap-run-wake.md` in `agents` has this for later readers.

## The answer

**How do the workers and the orchestrator survive a restart and go on?** Most of it survives already: herdr brings back every tab and resumes each Claude and Codex session in its pane, and commits, worktrees, the roadmap and the logs are on disk. Three things are lost: every background command (waits, watches, jobs, timers), the files under `/tmp`, and above all the turn: nothing tells a resumed session to go on. So the run needs (1) one program that types one line into the orchestrator's tab after a restart, (2) an orchestrator that then tells each worker what was lost and starts its waits and timers again from the roadmap, and (3) workers that keep what they need outside `/tmp` and, after a restart, look at what a cut-off step left before they do it again.

**Does the skill need a revision?** Yes. It has no word on a restart: who may act as orchestrator afterwards, what the roadmap must hold so that a resumed session can go on, what the workers are told, and where they keep their files. The plan adds a section "After a restart", three rules for workers, two commands (`roadmap_run.sh`, `item_cleanup.sh`) and one launchd job.

## Findings on the live system

From the restart of the Mac on 2026-12-30 at 11:01, read from herdr's log, the sessions' transcripts and the process list; and from a stop and start of a herdr session of its own.

- herdr's server started again at 11:03:02 when herdr was opened, restored 4 workspaces from `session.json` with the same pane IDs, and resumed 13 agent panes within five seconds: `claude --resume <id>` and `codex --no-daemon resume <id>`, with no other flags. The resumed Claude workers still show "auto mode on", and a session started with `--model haiku` came back on that model.
- herdr's documentation ("Session state and restore"): agents are resumed "after a client attaches"; a pane without a session reference returns as a shell. That fits the two panes that did not come back (Gemini; a Claude session one minute old).
- Claude Code writes three things into a resumed session and starts no turn: for each cut-off call a result "[Tool call interrupted: the session ended before this call's result was recorded, so its outcome is unknown. Check whether it took effect before relying on it]", an answer "No response requested.", and a notice "N background shell command tasks didn't finish before the previous session ended". It also ends the session-only timers ("Stopped scheduled task").
- Both workers that the orchestrator wrote to at 11:06 went on correctly; item 21's worker moved its scratch files to `~/.local/state/…` by itself, item 8's to `~/worktrees/one-price-table/scratch`.
- Trial (`reboot-rehearsal`, 11:23): a session was stopped 60 seconds into `echo step-1-started >> ledger.txt; sleep 420; echo step-1-done >> ledger.txt`, with a background job. After the start it was idle with the same session ID and pane ID. Told "The computer restarted. Go on.", it read the ledger, saw `step-1-started` alone, and ran the whole command again: the ledger has `step-1-started` twice.
- `wait_worker`'s lock survives a restart safely: it is a `flock`, and the record beside it is checked by PID and start time.
- The box: herdr's server starts at boot (PID 1949, parent 1, 11 seconds after the boot), the Mac's herdr attaches by itself (`remote-client-bridge`), `/tmp` is on the root disk and aged out after 10 days. Its `~/projects/agents` is at `d447f53`, its `~/skills` at `e86ce8f`.
- Leftover state of the tools: `~/.local/state/agents/spawn` has 1,315 folders, 5.3 MB; `wait_worker` 96 files, 288 KB.

## Round log

(the plan's review rounds follow)

## Plan, round 1 — gpt-6.3-astra (high), 2026-12-30 11:33

Session `01a2c870-1d7d-7dc2-a829-b10efb38e793`, pane `w40:p2Y` (`22.astra`). **VERDICT: REVISE**, five blockers, four majors, one minor. Each was checked against the code or the live system before it was taken.

1. [blocker] Two processes can own the same run (the session ID as ownership; a take-over while herdr has not yet resumed the holder). **FIXED.** The holder is one process (PID and start time); `claim` by the same session is allowed only when the recorded process is dead and is the first step after a restart; a process whose state is unknown never counts as dead; `--take-over` waits until herdr's own resume can no longer come; `release` only by the holder. Tests for two processes of one session.
2. [blocker] Wake delivery can be duplicated or lost. **FIXED.** A note `sending` with a token is written before the typing; an unclear outcome is settled from the session's transcript; pane, session, process and input line are read again right before the typing; a wake-up that is not followed by a `claim` gets one Discord message, no second line.
3. [blocker] A step cannot be guaranteed to run once by log entries. **ACCEPTED in substance, as a rule and not a mechanism:** no program can make an arbitrary step of a worker run once. Each step that must not happen twice now has a check outside the session, named before the step; after a restart the check decides; what cannot be told is asked about, not repeated. R1 cuts one worker off before the effect and one after it.
4. [blocker] Recursive cleanup can delete protected contents. **FIXED.** The record keeps which object a path is (device, inode) and a changed object is protected; protection reaches the folders around a protected path (a folder is emptied around it, a worktree stays whole); conflicting records are refused.
5. [blocker] An idle process can still need the folder. **FIXED.** Verified in `roadmap-mode.md` ("Work that the user orders in a worker's tab": a new item may stand in the folder of the worker's earlier item). Only the sessions named with `--idle-session` are exempt; a worktree may be shared by two items with a branch each, and one on another branch than recorded stays; a failed `lsof` counts as "used".
6. [major] Remote cleanup needs two commands with different safeguards. **FIXED.** `clean --remote-host` is the one command: the look and the deletions on the host, then `remote_worktree`'s removal as a function, only if the checkout holds nothing protected; one result.
7. [major] Remote restart detection misses a working worker; the wait follows a terminal ID that a restore replaces. **FIXED.** Confirmed in the trial: `w1:p1` had terminal `term_663decbfb5b241` before the stop and `term_663ded9f909671` after it, so such a wait ends with `gone` today. The wait takes the worker's identity at its beginning and finds it again by session ID and folder; a changed process ends it with `restarted`, at work or idle.
8. [major] A missing orchestrator needs the user. **FIXED, narrowly.** `wake` resumes the holder's session itself only in the recorded pane, as a bare shell, with the same command as herdr, once, after the server's log shows that a client has connected (herdr's API has no such state: `herdr api snapshot` was read); anything else stays untouched and gets a Discord message. Rehearsed as R1b.
9. [major] The rehearsals do not establish isolation or exercise the new code. **FIXED in part, REJECTED in part.** Fixed: every rehearsal fixes and prints its herdr session, `AGENTS_STATE_DIR`, `PYTHONPATH` with `agents.__file__`, and the skill's path; the wake-up line has no path of the skill; `wake` runs six times in R1; the unattended proof for the box is the real restart (Q48), before the launchd job is installed. Rejected: a way to name a herdr session on a host for the spawn and the wait. The spawn-worker skill says not to add it on the side, the recovery does not need it, and the box's default session holds no agent.
10. [minor] The naming checks leave gaps. **FIXED in part.** "Next" is checked like "In flight", except for lines that begin with a time; `--shown` on an old block says `old form`, and the skill has the list set again before it is shown. "Finished" stays unchecked: the user asked for the unfinished items.

## Plan, round 2 — gpt-6.3-astra (high), 2026-12-30 11:39

**VERDICT: REVISE**, five blockers and three majors, most of them in what round 1 added. All checked and taken.

1. [blocker] The automatic resume can submit a line that the user has half typed in the shell, and can restart an orchestrator that was ended on purpose. **FIXED.** The resume never types into an existing pane: it makes a new tab, as `spawn_worker` does. It acts only when the server is another one than at the claim (the record keeps when the server's socket was made).
2. [blocker] A backup can disappear before it is registered. **FIXED** by a rule: a backup never lies in a folder that the cleanup empties, so an unreported one is in no recorded folder; `record` refuses the kind `backup` inside a recorded scratch folder or trial copy.
3. [blocker] Protection does not extend down. **FIXED.** Nothing inside a protected folder is deleted, also not a path with a record of its own, in either order.
4. [blocker] The helper exemption can hide real jobs. **FIXED.** Verified in `wait_worker.background_jobs` (lines 399 to 416: same group and "started in the first minute" both pass). The cleanup no longer uses it: a process with a file open in the path is always a user; of those with only their working folder there, only the named agent, its pane's shell and the members of the agent's own process group are passed.
5. [blocker] The remote removal loses the safeguards before the deletion. **FIXED.** `remote_worktree`'s removal takes a guard, and its host script checks it in the run that deletes, with the same host-side functions as the cleanup.
6. [major] A replacement agent can get the restart message. **FIXED.** `restarted` needs the same agent, session ID and folder; anything else ends with `gone`, which says not to send that pane a message.
7. [major] A worker with two open items would be recovered twice. **FIXED.** The recovery goes by worker session: one message that names both items, one wait, a watch on the other log.
8. [major] The rehearsals on the box still use its default session. **FIXED.** A script named `ssh`, first in the rehearsal's `PATH`, puts `HERDR_SESSION=reboot-rehearsal` before every command for the box, so the spawn, the wait, the cleanup and git reach a session of their own there, with no new option. Only the one real restart (Q48) uses the default session, because a real restart brings back no other.

Also added to the plan between the rounds, from the orchestrator's message: the `rm` rule for workers, in the rules and in the entry on `blocked`, and in the skill's own examples; no hook (Q50).

## Plan, round 3 — gpt-6.3-astra (high), 2026-12-30 11:42

**VERDICT: REVISE**, three blockers and one major. All taken.

1. [blocker] The orchestrator's resume of a worker still types into a restored shell. **FIXED.** A worker whose pane came back as a shell is resumed in a new tab, like the orchestrator; rehearsed in R1b with a half-typed line in that shell.
2. [blocker] Refusing the record of a misplaced backup leaves it in a folder that is emptied. **FIXED.** It is recorded and protected first; the result says `misplaced`.
3. [blocker] Membership in the agent's process group still passes possible jobs. **FIXED.** Only a known helper passes, by a list in the module; any other process is a user and is named in the result.
4. [major] A scratch folder can hold a repository with work in it. **FIXED.** A clone or worktree inside a recorded folder is protected unless it has a record of its own; a repository is recorded as disposable only with `--throwaway-repository`.

## Plan, round 4 — gpt-6.3-astra (high), 2026-12-30 11:44

**VERDICT: REVISE**, two blockers, both taken, with one change that answers both.

1. [blocker] `--throwaway-repository` bypasses the git checks: a repository declared disposable can gain work before the deletion. **FIXED.** The option is gone. A repository inside a recorded folder is deleted only with `--confirm <token>`, and the token is made from what the dry run showed of it (files not committed, commits that no remote has); new work makes another token.
2. [blocker] Helpers recognised by `mcp` or `--stdio` in a command admit unrelated processes. **FIXED.** No pattern. A process of the named agent's group that sits in a path is listed by the dry run with PID, start and command, and passes only under the same token.

## Plan, round 5 — gpt-6.3-astra (high), 2026-12-30 11:46

**VERDICT: REVISE**, two blockers, both on the confirmation token of round 4. Both taken; the token is gone.

1. [blocker] A confirmation cannot make unmerged work deletable. **FIXED.** A repository inside a recorded folder goes only when it has no changed or unknown file and every commit of its branches is in the `main` of a repository that the item has recorded. Otherwise it stays, listed with its size and what it holds; no option changes that.
2. [blocker] One token can pass a running task together with a helper. **FIXED.** Helpers are named one by one with `--helper-pid`, each checked at the deletion: the same process, in a named agent's group, with no file open in the path.

## Plan, round 6 — gpt-6.3-astra (high), 2026-12-30 11:47

**VERDICT: REVISE**, one blocker and one major. Both taken.

1. [blocker] The branch check misses a detached `HEAD`, tags, stashes and linked worktrees. **FIXED.** Verified in `remote_worktree.py` (lines 78 to 85 and 238 to 248): a repository inside a recorded folder now gets the same look as a checkout before its removal.
2. [major] A PID alone cannot name the process that the dry run showed. **FIXED.** A helper is named as `<PID>@<start>`, as the dry run prints it.

## Plan, round 7 — gpt-6.3-astra (high), 2026-12-30 11:47

**VERDICT: REVISE**, one blocker. Taken.

1. [blocker] The search for repositories misses a bare repository and a clone among a worktree's ignored files. **FIXED.** Every folder that would be deleted with its contents is walked, also what git ignores under `--discard-ignored`; a bare repository is recognised; no link is followed; a folder on another file system is protected. The remote removal's guard has the same walk.

## Plan, round 8 — gpt-6.3-astra (high), 2026-12-30 11:48

**VERDICT: APPROVE**, no findings. The plan is unchanged since the state that was approved. Astra's pane `w40:p2Y` stays open: the commits go to the same reviewer.


## Built (2026-12-30 12:23)

In `agents`: `orchestration/roadmap_run.py` (30 tests), `orchestration/item_cleanup.py` with `orchestration/item_cleanup_host.py` (49 tests), `wait_worker.py` (reason `restarted`, 10 new tests), `edit_roadmap_lines.py` (the form of "In flight" and "Next", 5 new tests), `remote_worktree.py` (a guard for the removal), `scripts/roadmap_run.sh`, `scripts/item_cleanup.sh`, `scripts/launchd/com.jianfuchen.roadmap-run-wake.plist`, `docs/roadmap-run-wake.md`, `docs/architecture.md`, `CLAUDE.md`. In `skills`: `orchestrate-workers/SKILL.md`, `references/roadmap-mode.md`, `references/roadmap-remote-workers.md`.

Where the code differs from the plan's words, for the reviewer:

- **`record` and "a repository's main checkout or a parent of one".** The command refuses the home folder, `~/projects` and each folder directly in it, `~/skills`, `~/dotfiles`, `~/worktrees`, the state folder, and every folder around one of these; and it refuses to record a repository as `scratch` or `trial-data`. It does not walk a path for repositories at `record`: `clean` does, right before it deletes, which is when it counts.
- **A bug that the tests found before the commit:** a worktree with a file that git ignores was removed without `--discard-ignored`, because the worktree's own record counted as "recorded inside it". Fixed, with a test.
- **The wait is more patient with a pane that is still there without its agent**, or after a host did not answer: up to five minutes before `gone`, because herdr resumes a session only when a client has attached again. A pane that is closed is `gone` after three checks, as before.
- **`remote_worktree.sh remove` has no new option.** Its function takes the guard; only `item_cleanup.sh clean --remote-host` passes one.

## Code, round 1 — gpt-6.3-astra (high), 2026-12-30 12:26

Commit `7c3ffc1` in `agents`, pane `w40:p2Y`. **VERDICT: REVISE**, five blockers and four majors. Each was read in the code and is fixed, with a test.

1. [blocker] Remote cleanup can delete another checkout than the one it judged (`--repo` and `--branch` overrode every checkout's record). **FIXED.** The options are gone: each checkout is removed with its own record's repository and branch; a removal whose path is not the judged one is refused, on the Mac and in the host's script.
2. [blocker] The search for repositories skips folders that are deleted: a checkout under `--discard-ignored`, and the ignored folders of a clean clone. **FIXED.** A clone is looked through among what git ignores in it; a checkout's ignored folders are walked when they may go.
3. [blocker] A protected repository can lose a child with a record of its own (protection found by looking did not reach down). **FIXED.** The look now finds everything that is protected first, for all paths, and then judges each path against all of it; the second look before a deletion is made from the same whole picture.
4. [blocker] Two spellings of one path are two paths on the Mac. **FIXED.** Paths are kept as the file system spells them (`F_GETPATH`), for the cleanup's records and for the run's record; an item's name in another case is refused.
5. [blocker] Two calls at once can lose a record. **FIXED.** Every change of an item's record is made under its lock file.
6. [major] The wake-up line can be typed again when the transcript grew by more than 2 MB. **FIXED.** The transcript is read whole from the byte where it ended when the note was written.
7. [major] The last look before the typing misses a second copy of the session. **FIXED.** It asks for the session in exactly one pane, the same one.
8. [major] A client of the server before can allow the automatic resume. **FIXED.** Only a connection after the socket was made counts.
9. [major] A reused PID or another session in the same process reads as a normal stop. **FIXED.** The start time is asked for at every check, and another agent or session in the same process ends the wait with `gone` and what it saw.

## Skill, round 1 — gpt-6.3-astra (high), 2026-12-30 12:25

Commit `cead4f4` in `skills`, a second pane `w40:p31` (`22.astra-skill`, session `01a2c89f-3ba1-7153-ae8b-724412684b67`). **VERDICT: REVISE**, two blockers and four majors. All taken.

1. [blocker] A copy of the orchestrator's conversation can act without a check. **FIXED.** `check` is the first command of every turn that a typed line starts.
2. [blocker] Remote cleanup with one `--repo` for several checkouts. **FIXED** in the code (above); the skill's command has no `--repo` any more.
3. [major] A take-over without a restart told the workers that their jobs were gone. **FIXED.** `claim` now says whether herdr's server is the same as at the last claim; only after another server do the workers get the restart message.
4. [major] `restarted` on the box was sent through the look at the box's start time, which a restart of herdr alone does not change. **FIXED.** `restarted` settles it by itself.
5. [major] A report that the orchestrator had not read before the restart could be lost. **FIXED.** A new step: read every open item's status before any message.
6. [major] A replacement worker is not told that it takes over cut-off work. **FIXED.** Its first prompt says so, on the Mac and on the box.

## Code, round 2 — gpt-6.3-astra (high), 2026-12-30 12:39

Commit `f6b524c`. **VERDICT: REVISE**, five blockers and two majors. All fixed, each with a test.

1. [blocker] A checkout or worktree that stays can still lose a recorded folder inside it that holds tracked files. **FIXED.** A recorded folder inside a work tree is deleted only if git ignores all of it there; and nothing inside a path that stays is deleted.
2. [blocker] A folder swapped during the look is judged as before. **FIXED.** The recorded object is checked again when the path is judged, and once more right before the deletion.
3. [blocker] A clone inside an ignored cache folder; a recorded folder around a worktree excused its ignored files. **FIXED.** What git ignores is always searched for repositories, caches too; only what is recorded inside the worktree is excused.
4. [blocker] A backup renamed only in its case is deleted with the folder around it. **FIXED.** Every look spells each path as the file system does now.
5. [blocker] The checkout's deletion ran outside the item's lock. **FIXED.** The host's script holds the lock from its last look to the deletion.
6. [major] A failed look at a process reads as a restart. **FIXED.** It raises, and the wait looks again.
7. [major] A new process with the session in two panes reads as restarted. **FIXED.** `gone`, with what it saw.

## Skill, round 2 — gpt-6.3-astra (high), 2026-12-30 12:39

Commit `b96c2f5`. **VERDICT: REVISE**, three majors. All taken.

1. [major] A second claim loses what the first one said of herdr's server. **FIXED.** The take-over's claim is step 1; one claim, and its answer goes into the roadmap at once.
2. [major] Ordinary instructions could reach a worker before the restart message. **FIXED.** Statuses are read and taken into the roadmap first; nothing is sent or started before the restart message.
3. [major] A replacement after `gone` was not told of cut-off work. **FIXED.** "Owning the items", step 3, says it for every replacement.

## R1, trial (2026-12-30 12:39 to 12:52)

A first run of rehearsal R1, on the commits of round 1, to find what the text and the commands get wrong before the run that counts. herdr session `reboot-rehearsal` (its own socket, its own config with non-login shells, its own state folder, `PYTHONPATH` on this worktree); a roadmap with two items of three ledger steps each; orchestrator Claude Opus high, workers Opus medium.

- 12:39:14 the orchestrator starts, claims the run at 12:39:35, spawns both workers.
- 12:41:23 **the cut**: `herdr session stop reboot-rehearsal`, at the moment when worker 1 was in step 1 before its line and worker 2 in step 1 after its line (`item 2 step 1 at 12:41:22`). All step processes were gone. The sessions' folders under `/private/tmp/claude-501/` were deleted.
- 12:45:30 the session is started again; the three sessions are back, idle, with their session IDs and pane IDs.
- 12:45:54 `roadmap_run.sh wake`, in launchd's bare environment (`env -i`, zsh), types the line into the orchestrator's pane. The five calls after it, two minutes apart: "the holder is alive" three times, then no record. The transcript has the line once.
- The orchestrator claimed, read the statuses, sent both workers the restart message and started its waits again. Worker 2 found its line in the ledger and went on with step 2; worker 1 did step 1.
- 12:52 both items are on `origin/main`, the run is released. **The ledger has each of the six steps once.** Nothing was typed by me after the start.

What it showed, and what I did about it:

- **The cleanup kept both worktrees.** An idle Claude worker has six helper processes of its MCP servers in its own process group and a seventh, a watchdog, in a group of its own, all with the worktree as their working folder; the command offered only the six. **Fixed:** it now offers every process that descends from a named idle session's agent, and each is still named one by one.
- The two findings for other items in the status above.

## Code, round 3 — gpt-6.3-astra (high), 2026-12-30 13:00

Commit `ee59387`. **VERDICT: REVISE**, six blockers, all in the cleanup. All fixed, each with a test. The change for a session's helpers (every process that a named idle session's agent started, named one by one) drew no finding.

1. [blocker] A worktree or checkout that stays for something in it can still lose another recorded folder in it. **FIXED.** Such a repository is itself protected, until nothing changes, so nothing in it goes.
2. [blocker] The host's git inspection ran before the lock. **FIXED.** It is repeated under the lock, before the guard and the deletion.
3. [blocker] After a rename that changed only its case, a second record of the path was accepted and decided. **FIXED.** `record` compares by the object and the present spelling; two records that are one path now delete nothing.
4. [blocker] An ignored folder that is a mount point was walked as its own file system. **FIXED.** The file system is that of the recorded work tree.
5. [blocker] A git failure read as "no repository here". **FIXED.** Whether a repository is around a path is seen in the folders above it; where one is and git fails, and where a folder looks like a bare repository that git cannot read, the path stays.
6. [blocker] Another item's `record` could come between a judgment and a deletion. **FIXED.** One lock for the machine, held by `record`, `keep`, `clean`, `finish` and the host's removal of a checkout.

## Skill, round 3 — gpt-6.3-astra (high), 2026-12-30 13:00

Commit `2c9708d`. **VERDICT: REVISE**, one major. Taken.

1. [major] Landing the log once more leaves it changed again (point 6 of the worker's list, and the line about the step's check). **FIXED.** The log's last commit is an exception to both: the worker makes the status final before the commit and writes nothing after the push; the orchestrator sees the commit on `origin/main` and writes it into the roadmap.

## Code, round 4 — gpt-6.3-astra (high), 2026-12-30 13:10

Commit `67d0bd5`. **VERDICT: REVISE**, three blockers and one major. All fixed, each with a test.

1. [blocker] A backup that was moved and recorded again kept its old path on record. **FIXED.** The record follows the object to its new place.
2. [blocker] The guard for a host's checkout named the path, not the object. **FIXED.** It carries device and inode, and the host's last look compares them.
3. [blocker] A stash in a bare repository. **FIXED.** `refs/stash` is asked for in every repository.
4. [major] The item's empty folder was removed without the protections, on the host after the lock. **FIXED.** It stays while any record names it or a process sits in it, and on the host it is removed under the lock.

Two more, from my own read of the deletion code: the sessions and helpers that a cleanup passes over are passed over for the item's folder too (the idle worker still has the removed worktree as its working folder); and a worktree on no branch at all is not handed over.

## Skill, round 4 — gpt-6.3-astra (high), 2026-12-30 13:10

Commit `24f67a8`. **VERDICT: APPROVE. No findings.** Session `01a2c89f-3ba1-7153-ae8b-724412684b67`, pane `w40:p31`; the pane stays open until the merge.

## Code, round 5 — gpt-6.3-astra (high), 2026-12-30 13:20

Commit `ada9eb3`. **VERDICT: REVISE**, two blockers and one major. All fixed, with tests.

1. [blocker] A moved folder recorded again loses what records protect inside its old place. **FIXED, and more widely than asked.** `record` refuses the moved folder while records still name paths inside the old place; and, because those records would be dropped by the next cleanup, a backup's and a kept path's record now names the object: wherever it is moved, alone or with the folder around it, it is protected there, and such a record goes only by `forget` (new) or `keep --no-longer`.
2. [blocker] A temporary access error read as "gone", and the record was dropped. **FIXED.** Only what is certainly not there is gone; anything else is protected and keeps its record.
3. [major] The item's empty folder was compared without its true spelling. **FIXED.**

## R1, the Mac restarts (2026-12-30 13:20 to 13:34) — passed

On the skill at `24f67a8` (the commit that Astra approved) and the commands at `ada9eb3`. Set up and shown first: herdr session `reboot-rehearsal` (socket `~/.config/herdr/sessions/reboot-rehearsal/herdr.sock`, as a pane printed it), its own config with non-login shells, `AGENTS_STATE_DIR=~/worktrees/reboot-recovery/rehearsal/state`, `PYTHONPATH=~/worktrees/reboot-recovery` (the new modules exist only there), the skill's path in the prompt and the roadmap (`rehearsal/r1f/roadmap.md`).

| Time | What |
|---|---|
| 13:20:06 | The orchestrator starts (Claude Opus high, `auto`), claims the run at 13:20:24, spawns two workers (Opus medium) |
| 13:22:02 | **The cut**: `herdr session stop reboot-rehearsal`, with worker 1 in step 1 before its line and worker 2 in step 1 after its line (`item 2 step 1 at 13:22:01`); no step process was left; the three sessions' folders under `/private/tmp/claude-501/` were deleted |
| 13:23:42 | The session is started again: three agents back, idle, same session IDs and pane IDs |
| 13:24:02 | `roadmap_run.sh wake` from launchd's bare environment (`env -i`, zsh): the line is typed into the orchestrator's pane; it claims at 13:24:06 |
| 13:24 to 13:25 | A second session's `check`, `claim` and `claim --take-over`: "another process", refused, refused. A second copy of the orchestrator's own conversation, resumed by hand in another pane: `check` "another process", `claim` refused ("another process of this same session holds the run") |
| 13:26 to 13:34 | Five more calls of `wake`, two minutes apart: "the holder is alive" three times, then no record. The orchestrator's transcript has the wake-up line once |
| 13:31 | Both items on `origin/main` (`items/1.md`, `items/2.md`), the run released, both worktrees, branches and scratch folders removed with `item_cleanup.sh`, the seven helper processes of each idle worker named one by one |

The ledger, each of the six steps once; `item 2 step 1` is the line from before the cut, `item 1 step 1` was done after it:

```
item 2 step 1 at 13:22:01
item 2 step 2 at 13:24:44
item 1 step 1 at 13:25:34
item 2 step 3 at 13:26:05
item 1 step 2 at 13:26:56
item 1 step 3 at 13:28:16
```

From me after the start: nothing into the orchestrator's or the workers' panes. From the user in a real run: opening herdr.

What the rehearsal's orchestrator said the skill got wrong: the restart message has one line about `/tmp` that is false after a restart of herdr alone, and the skill says to send the message unchanged (fixed in the skill, back to its reviewer); each worker needed a second round to land its last log (the landing list's point 6 writes after the push: a finding for the roadmap, not this item's to change); the trust dialog (the finding above).

## Code, round 6 — gpt-6.3-astra (high), 2026-12-30 13:36

Commit `b0ec0d8`. **VERDICT: REVISE**, three blockers, all in the search for moved objects that round 5 added. All fixed, with tests.

1. [blocker] A kept folder that was moved and recorded anew could itself be deleted. **FIXED.** The search looks at the path itself and at each folder above it, not only below.
2. [blocker] Another item's recorded thing, moved into this item's folder, was deleted with it. **FIXED.** The search covers every object that another item has recorded, of any kind.
3. [blocker] A folder or file that cannot be read was skipped. **FIXED.** It stays, with what is in it, in this search and in the search for repositories.

## Code, round 7 — gpt-6.3-astra (high), 2026-12-30 13:48

Commit `cd8ff7c`. **VERDICT: REVISE**, one blocker and one major. Both fixed, with tests.

1. [blocker] A path that is used again loses one of two objects' protection. **FIXED.** A keep names the object, and an earlier keep of another object at the same path stays; a second backup recorded at a path where another backup was recorded gets a record of its own. For the other kinds a path where another object stands now is not recorded again by the routine call: it is refused, and says to `forget` the old record first (`forget` now takes any record out).
2. [major] The item's empty folder was not checked against moved objects. **FIXED.**

## R1b, panes that come back as shells (2026-12-30 13:36 to 13:55) — passed

As R1, on the skill's working tree after `24f67a8` and the commands at `b0ec0d8`. After the cut (13:38:15, worker 1 before its line, worker 2 after it) the session references of the orchestrator's pane and of worker 1's pane were taken out of the rehearsal session's own `session.json`, so that herdr brought both back as plain shells; a half-typed line was put into each.

| Time | What |
|---|---|
| 13:43:38 | `wake` right after the start: "no client yet" (herdr's own resume has not had its minute) |
| 13:44:48 | `wake`: "resumed in a new tab" with `claude --resume <the orchestrator's session>`; nothing typed into the shell that was there |
| 13:45:28 | `wake`: the line is typed into the new tab; the orchestrator claims, reads the statuses, sends worker 2 the restart message, and **resumes worker 1 in a new tab**, not in its old pane |
| 13:52 | Both items on `origin/main`; the ledger has each of the six steps once; both half-typed lines stand untouched in the old shells |

The orchestrator kept worker 1's worktree, because the old shell still sat in it, and made the removal a future item; after that tab was closed, `item_cleanup.sh clean` removed it. Also checked live: an orchestrator that claimed a run and whose tab was then closed, under the same herdr server, is left alone by `wake` ("ended under the same server").

What it showed, and what I changed: a line of "Next" that begins with a future item (`- F1: …`) was refused by `glance --set next` (now allowed); the skill did not say that a shell left by a restart keeps its worktree until its tab is closed (added).

## A fresh reader before the last round (2026-12-30 14:00 to 14:25)

Round 8 is the last under the cap, so before it a subagent with no part in the work read the deletion code against the list of what must stay, and tried its findings in pytest's temporary folders (`scratch/adversarial_fable_test.py`: 13 scenarios in which the cleanup did the wrong thing). Six findings, all taken:

1. **The Mac gives a disk another device number at some of its starts**, so after a restart every record would name "another object": nothing could be cleaned, and a moved backup would not be known. Confirmed here: git's index of `~/projects/agents` has three device numbers for the home volume (16777230, 16777232, 16777233). **Fixed:** an object is known by its inode number and the time when it was made; the device number counts only where that time is not known.
2. A git store that is not named `.git` and is not bare (a renamed `.git`, a git folder kept apart from its work tree) was not seen as a repository. **Fixed.**
3. A kept file or backup that a tool saved anew at its path (a new object) and that was then moved was deleted. **Fixed as far as a search can:** each call that changes a record notes the object that stands at such a path now. **And beyond that:** while a backup or kept path of an item is neither at its place nor found, nothing of that item is deleted.
4. A new backup recorded under a name that differs only in case took over the old backup's record. **Fixed:** a record never loses an identity that it had.
5. Work in a submodule of a clean clone was not looked at. **Fixed:** a clone, a worktree and a checkout are walked whole for repositories.
6. On the box's file system an inode number can be handed out again at once. **Fixed** by the time of making, which GNU `stat` gives there.

After the fixes, 13 of its 16 scenarios fail to do harm; the three that still "pass" are two that turned out safe from the start and the order of calls after a folder with a kept file was moved (take the keep out, record the folder, keep again), which the refusal now says.

## R3 and R4 (simulated), a worker on the box (2026-12-30 14:02 to 14:20) — passed

One run with two items of five ledger steps each: item 1's worker on the Mac, item 2's worker on the box. On the skill after `24f67a8` and the commands at `cd8ff7c`. **Isolation, shown first:** on the box the worker lived in a herdr session of its own, `reboot-rehearsal` (socket `~/.config/herdr/sessions/reboot-rehearsal/herdr.sock`, its client under tmux there), with a state folder of its own (`~/worktrees/reboot-recovery-rehearsal/state`). In the rehearsal the box was named `oci-box-rehearsal`: a script named `ssh` puts the session and the state folder before every command for that name and refuses the name `oci-box`. The box's default session, where item 25's worker lives, had the same four panes before and after (`wA:p1`, `wA:pM`, `wA:pN`, `wA:pP`).

| Time | What |
|---|---|
| 14:02:56 | The orchestrator starts; it makes the checkout on the box (`remote_worktree.sh create`), records it and the scratch folder there, spawns both workers |
| 14:07:20 | **R4, the box's herdr restarts**: the rehearsal's session on the box is stopped with item 2 in step 2 after its line (`item 2 step 2 at 14:07:18`), and started again at 14:07:46. The worker is back idle, in a pane with a new terminal ID, with its session ID |
| 14:08 | The Mac's wait ends with `restarted`; the orchestrator sends the restart message; the worker finds its line in the ledger and goes on with step 3 (14:08:41) |
| 14:09:29 | **R3, the Mac's side restarts**: the Mac's rehearsal session is stopped with item 1 in step 4 before its line; its sessions' folders under `/tmp` are deleted. The box's worker goes on by itself (steps 4 and 5 at 14:09:58 and 14:11:15) |
| 14:10:56 | The Mac's session is started again; 14:11:12 `wake` types the line; the orchestrator claims, reads the statuses, sends the local worker the restart message, and finds the box's worker by its session |
| 14:17 | Both items on `origin/main` (item 2 fetched from the box and landed by the orchestrator); on the box the checkout and the scratch folder are gone by `item_cleanup.sh clean --remote-host`, on the Mac the worktree and the scratch folder; the run is released |

Each of the ten steps is in its ledger once: the Mac's has `item 1 step 4 at 14:12:47` (done after the restart), the box's has `item 2 step 2 at 14:07:18` once. Nothing was typed by me into any pane of the run.

What it showed, and what I did about it:

- **Inside a Claude session the `ssh` wrapper was not first in the path**, though it is in the pane's shell: the rehearsal's orchestrator noticed that `oci-box` was not refused, had used only `box up` and `box status` until then, and put the wrapper first itself. Checked afterwards: the default session on the box was not touched. For the next rehearsal run the prompt says so.
- The first spawn into a workspace on the box leaves an empty first tab in the item's checkout, which keeps the checkout from being cleaned: now in the remote file's "Close".
- The trust dialog again, for the local worker (the finding in the status).

## Code, round 8 — gpt-6.3-astra (high), 2026-12-30 14:43 — the last under the cap, not approved

Commit `8c225bf` (990 tests pass). **VERDICT: REVISE**, four blockers, all in the deletion, three of them in what round 7's fixes and the fresh reader's fixes added. **Not fixed: the cap of eight rounds is reached, and going on is the user's decision** (`NEEDS (2)` in the status). I read the code for each, and each is true.

1. [blocker] **On the box an inode number that is handed out again within the same second passes as the recorded object.** True: `born()` asks GNU `stat -c %W`, which prints whole seconds; and where the time cannot be read now, `same_object()` falls back to device and inode although the record knows the time. Checked on the box, read-only: `stat -c %.9W` prints the fraction (`1783562499.792000000` for the home folder).
2. [blocker] **Finding an older backup hides a missing newer one.** True: a second backup recorded at a path where an earlier one stood becomes a further identity of the same record (through `refresh_identities`), and the check for "not at its place and not found" is satisfied by any one of a record's identities. So: first backup moved into scratch, second one saved anew and moved there between two calls, and the scratch folder is emptied around the first only.
3. [blocker] **That check looks only at the closing item's own records.** True: another item's backup, saved anew and moved into this item's scratch folder between calls, is not known by its inode and is not missed.
4. [blocker] **A submodule that was deinitialized keeps its repository under `.git/modules/`, and the walk skips `.git`.** True: `repositories_below` leaves `.git` out, so branches and stashes that exist only there go with a clean outer clone or checkout. None of the user's repositories has a submodule (looked at `~/projects/*`, `~/skills`, `~/dotfiles` here and `~/projects/*`, `~/skills` on the box).

**Where the eight rounds went** (9, 7, 6, 4, 3, 3, 2, 4 findings): rounds 1 and 2 were across everything; since round 3 every finding is in the deletion, and since round 5 almost every one is in code that the round before had added to follow a backup or kept file that somebody moved or saved anew. Each such fix made the cleanup cleverer and opened the next case. `roadmap_run`, the wait's `restarted`, and the status view's checks have had no finding since round 2.

## Skill, round 5 — gpt-6.3-astra (high), 2026-12-30 14:42

Commit `5cbf4ef`. **VERDICT: REVISE**, one blocker and one major, both about `forget` and both true. Open; the skill's cap leaves three rounds, and the text depends on what `forget` does after the code's decision, so it waits for that.

1. [blocker] **Forgetting one backup can take the protection from another.** The skill says to `forget` when the user confirms that a backup is gone; `forget` takes out every record at that path, also the record of an earlier backup that stood there and was moved into scratch.
2. [major] **"Record it where it is" can leave the cleanup blocked for good.** If the backup was saved anew before it was moved, the new record names another object and the old record still blocks; the test for it does both steps (record the new place, forget the old record), the skill names only the first.

## After round 8: the deleting made narrower (2026-12-30 14:55 to 15:45)

The user's decision on `NEEDS (2)` (Q57): "A, continue More rounds of reviews if necessary". Code commit `a885071`, 1,002 tests pass; skill commit `438b718`. Sent as the code's round 9 and the skill's round 6.

**The four rules, each a refusal in place of a search:**

1. **A backup or kept path that is not at its place stops every deletion on that machine** (`not_settled`): of any item, in the plan, in the second look, in the last look before a host's checkout is deleted, and for the item's empty folder. One record names one object. A call settles it: `record` or `keep` on the thing where it lies (the record follows its object), or `forget` / `keep --no-longer`. Meets findings 2 and 3 of round 8.
2. **`forget` and `keep --no-longer` take out one thing's record per call** (`taken_out`): first the records whose object is neither at the path nor in a recorded folder; never the record of an object that lies in a recorded folder; the record of the object that stands at the path only when the call took out no other. Meets the skill's round-5 findings.
3. **The time when an object was made is read with its fraction on Linux** (`stat -c %.9W`), and "the same object" has three answers: where a recorded time cannot be compared, the path is not deleted, and for a protection it counts as the recorded object. Meets finding 1.
4. **A repository that has or had submodules is never removed** (`submodules`): a `.gitmodules`, or anything in its git folder's `modules`. Meets finding 4.

**Taken out, because rule 1 makes it unnecessary:** `refresh_identities` (taking a new object at a backup's path for the backup), the further identities of a record (`also`), the search for moved backups and kept paths (`protected_objects` now holds only other items' recorded folders), `record`'s refusal of a moved folder with records inside its old place, and the clause in `_finish` that held a record back for that refusal. `item_cleanup_host.py`: 189 lines in, 144 out.

**What it costs:** a backup that the user deletes by hand stops the next cleanup of every item on that machine until `forget` is called for it; the skill says to call it in the turn in which the user says so. A kept file that a tool saves anew needs `keep` again and `keep --no-longer` for the old mark.

**Tests:** the eight tests that asserted the old behaviour are rewritten to the new rule; 19 new ones (round 8's four scenarios, `forget` on a path used twice in both orders, `keep --no-longer`, a host's checkout with another item's backup moved into it and with a leftover `.git/modules`, the fraction, the three answers). Each of the four rules was switched off once: 7, 3, 1 and 2 of the new tests then fail.

**Where this differs from the plan** (`plan.md`, approved in the plan's round 8): the plan had a backup protected "wherever it lies"; the command now protects it at its recorded place and stops when it is not there.

## Code, round 9 — gpt-6.3-astra (high), 2026-12-30 15:22

Commit `a885071`. **VERDICT: REVISE**, four blockers and two majors, all true, all fixed by a refusal, each with a test.

1. [blocker] One `forget` could take out several records at a path. **FIXED.** Where a path has several, the call is refused, lists them with their times and states, and takes the one that the caller names (`--recorded-at`, `--kept-at`). Nothing is chosen for the caller. This is less code than the rule that it replaces.
2. [blocker] A record that follows its moved folder leaves another thing at the old path without protection, inside a folder that is emptied. **FIXED, for all four calls that can do it** (`record`, `forget`, `keep`, `keep --no-longer`; the finding named the first): they are refused until that thing has a record of its own or is moved away.
3. [blocker] On the Mac, a backup that cannot be opened kept its old spelling after a rename of its case. **FIXED.** A spelling that cannot be read ends the call, and nothing is deleted.
4. [blocker] The last check for backups came before the look at git, which takes time. **FIXED.** Every backup and kept path is looked at once more right before each deletion, also on the host. What a `mv` does in the instant after that, no look can see.
5. [major] A kept file moved into another item's folder could be settled by no call. **FIXED.** `keep` accepts a path inside anything that any item has recorded.
6. [major] A merged branch was deleted while the cleanup was stopped. **FIXED.**

From my own read, before sending: two records made in the same second could not be told apart (times now have fractions of a second). **Each of the five rules was switched off once in a copy of the code:** the tests then fail (2, 4, 1, 1 and 2 of them). The first time the recheck before the deletion was held by no test; its test is now stronger.

## Skill, round 6 — gpt-6.3-astra (high), 2026-12-30 15:22

Commit `438b718`. **VERDICT: REVISE**, two blockers and one major, all taken.

1. [blocker] "Take the old record out if the answer does not say that it has moved" could take the mark from another file at the old path. **FIXED.** The skill now settles by what `list` shows: only a record whose state is not `there`.
2. [blocker] One call could take out several records. **FIXED** in the code (its finding 1) and in the text.
3. [major] A kept file outside its item's folders could block for good. **FIXED** in the code (its finding 5) and in the text.

## Code, round 10 — gpt-6.3-astra (high), 2026-12-30 17:48

Commit `8a82aad`. **VERDICT: REVISE**, four blockers and one major. All true by reading; the fourth also tried: git reports a clean repository although a file marked `assume-unchanged` has an edit (no repository of the user has such a mark). **None is fixed: the stop rule holds** (`NEEDS (3)`).

1. [blocker] A backup renamed only in its case during the second look: the last look accepts it, and the emptying goes by the old spelling. In code of round 9.
2. [blocker] A recorded folder inside the scratch folder is replaced by another one during the second look: the last look does not ask for it. In code of round 9.
3. [blocker] After a rename of the outer folder's case, `refuse_to_expose` compares two spellings and lets the record go. In code of round 9.
4. [blocker] Changes that git was told not to report go with a clone or a checkout.
5. [major] A kept file replaced by one whose name differs in case cannot be settled: `--no-longer` spells the path anew before it looks for the mark.

## Skill, round 7 — gpt-6.3-astra (high), 2026-12-30 17:47

Commit `a76de02`. **VERDICT: REVISE**, one major, true: the refusal says "its thing lies at X" also where X is only a folder that could not be read, and the skill tells the agent to record what the refusal names. Open, with `NEEDS (3)`.

## R2, first part: a dry run over this run's real leftovers (2026-12-30 17:47)

Eight paths, seven of the roadmap's "Made outside the worktrees" and item 8's scratch folder, recorded in a state folder of the rehearsal's own (`scratch/leftovers_dry.sh`), then `clean --dry-run`; no real call, nothing changed. Kept: all six backups on the Mac, 5.1 GB (three of `security_metadata`, two of the breadth tables, `classifier_dataset_2026-12-28` with 4.8 GB). It would delete `night_conflicts_trial` (249 MB) and item 8's scratch folder (1.5 MB), because only my trial's records name them: item 8 is open and has no record of its own, which shows that the records have to be made when an item starts. No longer there: `backup_check_neon` and `one_price_table_trial`.

## Plan, the change D2, round 1 — gpt-6.3-astra (high), 2026-12-30 17:53

Commit `78031a7`. **VERDICT: REVISE**, two blockers and one major, all taken.

1. [blocker] Another item's recorded folder that is moved in from another disk is a new object, and no reason would hold it. **TAKEN, and it makes the rule simpler:** everything on record of other items has to stand at its place, not only backups and marks. Then the cleanup needs no search for moved objects at all.
2. [blocker] Work in a repository outside branches, tags and stash: a paused rebase with its own stash, notes. **TAKEN:** every ref but `refs/remotes/`, and no unfinished operation.
3. [major] By its wording, the rule for repositories inside a folder would hold every recorded worktree. **TAKEN:** a recorded worktree or checkout keeps its own checks.

## Plan, the change D2, round 2 — gpt-6.3-astra (high), 2026-12-30 17:55

Commit `cf170c6`. **VERDICT: REVISE**, one blocker, taken: a clone's remote-tracking ref can be the last copy of a branch that its source has no more. **TAKEN:** such a ref keeps the clone unless a ref of the item's repository still contains the commit.

## Plan, the change D2, round 3 — gpt-6.3-astra (high), 2026-12-30 17:55

**VERDICT: REVISE**, one blocker, taken: the copies of branches that the Mac sent to a checkout can also become the last ones. **TAKEN:** no exception; the Mac asks for every ref of the checkout against its own refs, and the host's look asks for none.

## Plan, the change D2, round 4 — gpt-6.3-astra (high), 2026-12-30 17:57

**VERDICT: APPROVE. No findings.**

## The code for D2 (2026-12-30 evening)

Code `bd9a963`, skill `16f0056`. `orchestration/`: 308 lines in, 409 out. The tests that asserted the old rule (48 functions) are replaced by tests ordered by the seven reasons; the cases of rounds 8 to 10 are among them, now with "the folder stays whole". 1,026 pass. Each reason was switched off once in a copy of the code (12 switches): every time at least one test fails. The suite runs in eight parts at the same time now, in one minute (`scratch/suite.sh`), and the switches in half a minute (`scratch/mutate.py`).

## Code, round 11 — gpt-6.3-astra (high), 2026-12-30 18:12

Commit `bd9a963`, the first round on the code for D2. **VERDICT: REVISE**, five blockers and one major, all true, each met by a refusal, with a test.

1. [blocker] A path that could not be told at the first question skipped the slow ones, and a second answer let it go. In code for D2. **FIXED:** the first uncertain answer stays a reason.
2. [blocker] Where neither side has the time of making, device and inode sufficed. Older code. **FIXED:** it cannot be told then, so nothing is deleted; and `record` refuses such a thing, so that no record exists that can never be settled. The device number is no part of the identity any more.
3. [blocker] A misplaced backup could be forgotten at its recorded place, and went with the scratch folder. In code for D2. **FIXED:** while a backup lies in a recorded folder its record is not taken out. A mark of `keep` is still taken back at its place, which is what that call is for; the plan's wording is corrected.
4. [blocker] A disk mounted inside a git store was not seen. Older code. **FIXED:** one plain walk through every folder that would go, stores included; the other walks no longer ask.
5. [blocker] On a host, a stash without its reflog was not seen. Older code. **FIXED:** its ref is asked for.
6. [major] A recorded single file made every `forget` say that something could not be read. In code for D2. **FIXED.**

## Skill, round 8 — gpt-6.3-astra (high), 2026-12-30 18:11

Commit `16f0056`. **VERDICT: REVISE**, two majors, both taken: "moving out what must stay" could be read as an order to push or merge work that nobody had reviewed, and to put a result where something live reads it. **FIXED:** moving out is never a push, a merge or a publication; what waits for a review or an approval stays where it is, marked, and its folder with it.

## Skill, round 9 — gpt-6.3-astra (high), 2026-12-30 18:16

Commit `fd55a3c`. **VERDICT: APPROVE. No findings.** Session `01a2c89f-3ba1-7153-ae8b-724412684b67`, pane `w40:p31`; the pane stays open until the merge.

## Code, round 12 — gpt-6.3-astra (high), 2026-12-30 18:17

Commit `e3868a8`. **VERDICT: REVISE**, two blockers and one major, true by reading. **None is fixed: the stop rule holds** (`NEEDS (5)`).

1. [blocker] `lies_now` asks `os.path.isdir`, which turns an error into "no": one failed answer lets `forget` skip the scratch folder that the backup lies in. In code of round 11.
2. [blocker] A clone with work of its own inside another repository's git store (a bare one, or a `.git` folder) is not found: the search for repositories stops at the first. Older code.
3. [major] The search for repositories lost its handling of errors when round 11 moved that to a walk of its own, so it skips a folder that fails only then. In code of round 11.

## After round 12: one walk (2026-12-30 evening)

By `NEEDS (5)`, A. `everything_in` is the only walk for a question of safety: every folder that a deletion would go into, git stores included; the first thing that cannot be read, that went away, or that lies on another disk ends the look. `type_of` and `real` are the only questions for what a path is and where it is; an error ends the look too. Repositories are looked for by that walk, so one inside another's store, or in a folder that another ignores, is found where it lies (finding 2), an error in it is not passed over (3), and `forget` uses the same walk (1). From my own read, two more hidden answers, closed: a `.git` folder that is none, below a real repository, was answered for by that repository; and a caller's `GIT_DIR` would have made every answer that of another repository. The calls that still turn an error into "no" are in places where a "no" keeps the thing, or that only print.

**A test that failed once** in this run, of the wait for a worker on a host: it restarted its stand-in after a fixed two seconds, and with twelve parts at once the wait had not looked by then. It waits for the first looks now; 36 runs under load pass.

1,041 tests pass; 15 rules switched off once each, every one makes a test fail.

## Code, round 13 — gpt-6.3-astra (high), 2026-12-30 18:30

Commit `67c2832`, the module read as a whole. **VERDICT: REVISE**, three blockers and three majors, all true. None is against the design (the rule, what counts as something to keep, the records): each is a single wrong or hidden answer, so they are repaired without a stop, by `NEEDS (5)`. Each has a test, and each repair was switched off once.

1. [blocker] A trial clone in the scratch folder, of which a worktree had been recorded, answered for its own commits. **FIXED:** only a repository outside of everything recorded counts.
2. [blocker] The removal of a checkout inherited the caller's git variables. **FIXED** on both machines.
3. [blocker] After a rename that changed only the case, git did not find its own tracked files. **FIXED:** git is asked for the path in any spelling.
4. [major] `lsof` writes other characters than plain ASCII in a way of its own, so an open file was not recognized. **FIXED by a refusal:** a recorded path with such characters stays until it is renamed.
5. [major] A checkout's repository was recorded as given, also when relative. **FIXED:** recorded whole, and refused if it is not a repository of the checkout's name.
6. [major] A single file that may not be read went with the folder. **FIXED.**

From my own read, two more of the kind: a repository whose settings name another folder for its files, and git's replacement refs, which can make a commit look merged. Both closed.

## Code, round 14 — gpt-6.3-astra (high), 2026-12-30 18:39

Commit `80a86e5`. **VERDICT: REVISE**, four blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A link where the item's repository was let a clone in the scratch folder answer for itself. **FIXED:** only a repository that stands at its recorded path itself counts; also none that borrows its objects from a folder that goes (my addition).
2. [blocker] `a/link/../b` was taken for `a/b`. **FIXED:** a path with `..` is refused in every call.
3. [blocker] On the Mac, a `.git` or a store whose names were changed in their case was not seen. **FIXED:** it is seen, and kept as not judged.
4. [blocker] A checkout's repository that lost its `.git` was answered for by one around it. **FIXED:** the check of the other command now stands in the removal itself.
5. [major] A worktree or checkout inside another work tree was not asked about that one. **FIXED:** reason 6 for every kind.
6. [major] On Linux a single recorded file that may not be read went. **FIXED.**

From my own read: git's old file of grafts can make a commit look merged, like replacement refs; closed on both machines.

## Code, round 15 — gpt-6.3-astra (high), 2026-12-30 18:47

Commit `cb4132b`. **VERDICT: REVISE**, three blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A repository can borrow from a clone in the scratch folder over a third one. **FIXED by a refusal:** a repository that borrows objects at all does not count as another place for a commit. None of the user's does.
2. [blocker] A repository between hid the one further up that tracks the files. **FIXED:** every work tree around a path is asked.
3. [blocker] A bare repository can hold staged work in an index. **FIXED:** a bare one with an index stays; its unfinished operations are asked for too.
4. [major] `lsof` reports a process that it could not look into as an odd file name. **FIXED:** such a process keeps every path. Looked at on both machines first: on the Mac there is none among 576; on the box always `sshd`, `(sd-pam)` and `gnome-keyring-d`, services of a login that hide themselves and work in no folder. Those are left out by name (`HIDDEN_SERVICES`), or no cleanup there could ever run.
5. [major] The Mac's branch went with a checkout on the box although a backup on the Mac was missing. **FIXED:** the Mac's own records are asked first, and once more before the branch.

## Code, round 16 — gpt-6.3-astra (high), 2026-12-30 18:52

Commit `d747e21`. **VERDICT: REVISE**, one blocker and four majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A repository whose object store is a link into the scratch folder answered for commits that go with it. **FIXED:** it counts as borrowing.
2. [major] The Mac's branch could move while the host deleted, and `git branch -d` took it if only the present `HEAD` had it. **FIXED:** a branch goes only as the commit of which `main` was asked a moment before, at all three places.
3. [major] `ssh-agent` can listen in a scratch folder. **FIXED by refusals:** the list has only the three services that were seen on the box, and a socket in a folder keeps it, whoever listens.
4. [major] After a rename of its case, a shared worktree's record stayed although the answer said that it was dropped. **FIXED.**
5. [major] A folder that may not be changed, or a locked file, would stop a deletion halfway. **FIXED:** asked for beforehand; and if a deletion stops all the same, the answer says that what is left is not whole.

**A mistake of mine, found by a test that failed once in a run and not alone:** one of the new tests had no state folder of its own for "this machine", so between 18:49 and 18:58 it wrote, for moments, a made-up item `dates` into the real `~/.local/state/agents/item_cleanup/`, which my tests had made there. Nothing live reads that folder: the command is not on `main`. I removed exactly the two files that stood there (an empty record and the lock file) and the empty folder. Every test of the file has a state folder of its own now, and one that reaches the real one fails.

## Code, round 17 — gpt-6.3-astra (high), 2026-12-30 19:03

Commit `c180bf3`. **VERDICT: REVISE**, three blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A worktree recorded on the main branch: the main branch itself was deleted. In code of round 16. **FIXED:** refused by its name, in any spelling.
2. [blocker] A branch that only points to another one led the deletion to that one. In code of round 16. **FIXED:** refused.
3. [blocker] A single object that is a link into the scratch folder. **FIXED:** any link anywhere in the store counts as borrowing.
4. [major] The lower-level call of round 16 lost git's own protection for a branch that is being rebased. **FIXED by going back to `git branch -d`**, with my question right before it. The lesson is the design's own: refuse in front of git's command, don't rebuild it.
5. [major] On Linux a locked file, and a thing of another user, would stop a deletion halfway. **FIXED**, on the Mac also for access lists; tried on the box with `chattr` in my own folder there (removed again). No entry of 30,734 in the Mac's worktrees and `data/stocks` has an access list, so nothing is held needlessly.

## Code, round 18 — gpt-6.3-astra (high), 2026-12-30 19:08

Commit `ce852a5`. **VERDICT: REVISE**, two blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A repository whose store names another one's as its own (`commondir`) answered with that one's commits. **FIXED:** it does not count.
2. [blocker] A main branch that only points to the item's branch lost its target. **FIXED:** refused.
3. [major] A locked folder above the recorded one lets the deletion begin and stops its end. **FIXED:** it is asked for.
4. [major] On the Mac, "no access list" and "could not look" gave the same answer. In code of round 17. **FIXED:** the second ends the look.

## Code, round 19 — gpt-6.3-astra (high), 2026-12-30 19:13

Commit `f9c689c`. **VERDICT: REVISE**, two blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] The check of round 18 for a store that leads to another one's was missing in the removal of a checkout. **FIXED:** the removal asks the same question (`is_repository`).
2. [blocker] It was also missing for a clone inside a folder that goes. **FIXED:** one function (`another_store`) for all three places.
3. [major] Recording a checkout again with a corrected `--repo` changed nothing and said so. **FIXED:** the repository is taken over.
4. [major] The last look on the host did not notice that the record named another repository by then. **FIXED:** the guard carries repository and branch.

## Code, round 20 — gpt-6.3-astra (high), 2026-12-30 19:18

Commit `d064457`. **VERDICT: REVISE**, two blockers and two majors, all true, none against the design. Each has a test, and each repair was switched off once. Their common cause: the removal on a host had a small copy of its own of the cleanup's questions.

1. [blocker] A checkout on the host whose store leads to another one's hid its own work. **FIXED:** the host's look asks the cleanup's own function.
2. [blocker] On the host a file monitor of git could answer that nothing had changed. **FIXED:** git looks at the files itself there too.
3. [major] A branch was handed over also when a stranger stood at the worktree's or at the repository's recorded place. **FIXED:** only the recorded folder itself, as a worktree of just that repository.
4. [major] The Mac's repository was not asked again after the long deletion on the host. **FIXED in the deletion of the branch itself**, so for every caller.

## Code, round 21 — gpt-6.3-astra (high), 2026-12-30 19:24

Commit `b7c344b`. **VERDICT: REVISE**, one blocker and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] On Linux a live folder can be mounted a second time inside the scratch folder, with the same device number, and its backup would go through that second path. **FIXED:** the system is asked what is mounted, and anything mounted in a folder keeps it. Tried on the box with a real `mount --bind` in my own folder there (undone).
2. [major] Another repository could have come to the recorded place while the host deleted. **FIXED:** the branch goes only in the very store that was judged.
3. [major] A backup moved during an earlier, long deletion did not stop a branch that came later. **FIXED:** asked right before each branch, in the one function that deletes branches.

## Code, round 22 — gpt-6.3-astra (high), 2026-12-30 19:29

Commit `dd3a2b2`. **VERDICT: REVISE**, two blockers and one major, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] The other direction of a second mount: a folder inside scratch is mounted somewhere else too, and a backup was recorded there. **FIXED by a refusal:** nothing is recorded through a second place, and a record that is reached through one by now is not settled, which stops everything.
2. [blocker] A rare kind of space in a mounted path shifted the reading of the list. In code of round 21. **FIXED**, and every other place that splits a program's output was gone through: names are read by the plain line end and the plain space only.
3. [major] The Mac's repository could be replaced while the host was looked at, before the deletion. **FIXED:** asked again right before the host is told to delete.

From my own read: a file name that is not text could have made the command fail while it printed its answer, after a deletion. Closed.

## Code, round 23 — gpt-6.3-astra (high), 2026-12-30 19:35

Commit `51e02c2`. **VERDICT: REVISE**, one blocker and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A clone from the scratch folder, mounted over the place of the item's repository, answered for itself. **FIXED:** a repository in a second place does not count.
2. [major] A process that uses the scratch folder through its second place was not seen. **FIXED by a refusal:** a process that uses anything through a second place counts as a user of every path. The box has no such mount now, so this holds nothing back today.
3. [major] A clone was judged differently by the order of the records, and a call after the worktree was gone could never clear it. **FIXED:** the item's record remembers the repositories of its worktrees that are gone. This would have been met in ordinary use: any scratch folder with a trial clone that something else held back once.

## Code, round 24 — gpt-6.3-astra (high), 2026-12-30 19:45

Commit `0f95bf5`. **VERDICT: REVISE**, one blocker and two majors, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] Only the store of the item's repository can be mounted there from the scratch folder's clone. **FIXED:** such a repository does not count.
2. [major] A whole disk can be mounted twice too, and a process that uses the second place was not seen. **FIXED:** the first place of a disk is its own, each later one a second place.
3. [major] On a host the order of two checkouts decided whether one with a clone of the other could go. **FIXED by a rule of order:** a checkout goes after every other recorded path that holds a repository. It is the one exception to "each path by itself", and the plan says so now.

## Code, round 25 — gpt-6.3-astra (high), 2026-12-30 19:52

Commit `e8d7636`. **VERDICT: REVISE**, one blocker and two majors, all true, all in the rule of round 24 that a checkout goes last. The rule stands; it stood in the wrong place. Each has a test, and each repair was switched off once.

1. [blocker] The question what else holds a repository took its time after the last quick questions. **FIXED:** it is one of the slow questions of the look now, before the quick ones.
2. [major] A clone made in the scratch folder itself was not seen. **FIXED.**
3. [major] The dry run did not know the rule. **FIXED:** the plan applies it, and tests compare the dry run with the real call for two checkouts.

## Code, round 26 — gpt-6.3-astra (high), 2026-12-30 19:59

Commit `c6639d3`. **VERDICT: REVISE**, one blocker, true, not against the design: the look's last question ("is everything on record at its place?") could say no after a path had been judged for deletion, and both users of the answer read only the judgment. **FIXED:** then no judgment of that look is a deletion. With a test for the plan, the second look and the host's guard, and switched off once.

## Code, round 27 — gpt-6.3-astra (high), 2026-12-30 20:03

Commit `b684a6e`. **VERDICT: REVISE**, two blockers, both true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] Not only a repository's objects, also its branches can be a link into the scratch folder's clone. **FIXED:** a link anywhere in the store counts as borrowing, the hooks left out, where links are usual and hold no history. No repository of the user on either machine has another link.
2. [blocker] A path that git prints was stripped, so a folder whose name ends with a space passed for the one without. **FIXED** at every place where a path comes from git, on both machines.

## Code, round 28 — gpt-6.3-astra (high), 2026-12-30 20:08

Commit `9c3c2e0`. **VERDICT: REVISE**, two blockers and one major, all true, none against the design. Each has a test, and each repair was switched off once.

1. [blocker] A name that ends with a carriage return still became another one, in Python's own reading of a program's text. **FIXED** for every program that is asked, on both machines: the answers are taken as they are.
2. [blocker] Through branches that are a link, a deletion reached another repository's branch. **FIXED:** "a repository of its own" now includes that nothing in it is borrowed, for every caller. The check takes at most 0.35 seconds on the user's 23 repositories, and none is refused.
3. [major] A branch whose name ends with a rare space passed for the one without. **FIXED** at every place: what git answers loses the line's end and nothing else.

## Code, round 29 — gpt-6.3-astra (high), 2026-12-30 20:15

Commit `def1879`. **VERDICT: REVISE**, one blocker, true, not against the design, and made by my own speed-up in round 28: on the Mac a recorded folder that is itself a mounted disk would have been emptied. **FIXED:** the folder is compared with the one that it is in. With a test, switched off once.

## Code, round 30 — gpt-6.3-astra (high), 2026-12-30 20:18

Commit `4c553f4`, the module read as a whole. **VERDICT: APPROVE. No findings.** Session `01a2c870-1d7d-7dc2-a829-b10efb38e793`, pane `w40:p2Y`; the pane stays open until the merge.

Rounds 13 to 29 had 61 findings, none against the design of D2. `item_cleanup_host.py` is longer than before D2, by the questions, and no longer has the parts that searched, emptied folders around things, and followed what was moved.

## R2, the cleanup on real folders (2026-12-30 20:19 to 20:21) — passed

At `4c553f4`. Throwaway repositories and items, each finished item beside an open one, each with a worktree or checkout, a scratch folder, a trial copy of data and a backup; records in state folders of the rehearsal's own.

**On the Mac** (`scratch/r2_run.py`, 18 checks, all as expected). First each reason by itself, on the finished item: a backup inside the scratch folder; work that is not committed; a process that sits in the folder; a file marked as needed; a clone with a commit of its own; a record inside another (refused); another thing at a recorded path; and on the open item its branch that is not merged. A backup moved into the trial copy stopped a real cleanup of either item, with every file unchanged, and `forget` refused and said where the backup lies. Then what must stay was moved out, as the worker does it: the misplaced backup beside its data (its record followed), the needed file, the clone's commit into `main`. Then the real call: worktree, branch, scratch folder, trial copy and the item's folder were gone, both backups and the needed file unchanged, **and the open item unchanged, byte for byte.**

**On the box** (`scratch/r2_box.py`, 24 checks, all as expected), from the Mac with one command and through the rehearsal's wrapper: the checkout stayed while the Mac did not have its commit; a backup that was not at its place stopped everything, the checkout too; after the fetch and the merge the checkout, the scratch folder, the trial copy, the item's folder and the Mac's branch were gone, the backup stayed, and the open item beside it was unchanged, byte for byte. The box's default herdr session and its real state folder were not touched.

The open items were then merged in their throwaway repositories and cleaned with the same command on both machines. Not shown on real folders: an idle agent that is not named with `--idle-session` (R1 named them; tests cover the refusal).

## The Codex work merged in (2026-12-30 20:44 to 21:03)

`skills` `f7731c5` and `agents` `f7a0d12` merged into both branches. Solved by hand: one conflict in each repository, both by keeping both sides (`docs/architecture.md`: the new paragraph on Codex beside this branch's on `wait_worker`; `roadmap-remote-workers.md`, "When the box has stopped": the paragraph on a log watch beside those on a restart). The files of `codex_wake` are exactly as on `main`.

**R5, a Codex session as a run's holder** (20:48 to 20:50, in my own herdr session): `claim` and `check` work inside it. After a stop and start of that session the wake-up typed nothing and had the right message for the user, twice the same.

- **Code, round 31** (20:52, `79eef22`) — REVISE, two majors: a notice named the tab of the claim, not where the session is now; and a Codex session at a dialog got a notice that did not help. Fixed for every agent.
- **Code, round 32** (20:59, `8007749`) — REVISE, one major: the notice about two copies still named the old tab. Fixed.
- **Code, round 33** (21:01, `56a36e2`) — REVISE, one major: an old test failed. **My mistake:** I had sent the message "the suite passes" in one chain with the run, before I had its result. The test is corrected, and the next message went out after the result.
- **Code, round 34** (21:03, `040ba02`) — **APPROVE. No findings.**
- **Skill, round 10** (20:51, `fe379fd`) — REVISE, two majors: in Codex the saved reports of old waits have to be read before anything is sent; and an old wait whose process is dead cannot be cancelled. **Round 11** (20:52, `bdda0eb`) — REVISE, one major: end the old waits first, then look what they did. **Round 12** (20:59, `3e29d50`) — REVISE, two majors: a cancelled wait's report shows only in `list --all`; and the process that sends is another one than the wait's own. All fixed; the process patterns and the answer of `cancel` were tried.
- **Skill, round 13** (21:01, `c091c10`) — **APPROVE. No findings.**

For the Codex helper, not mine to change: `cancel` of a wait whose process died with a restart can never finish, so the ID stays in `list` as `interrupted`.
