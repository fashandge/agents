# Plan: a roadmap run that survives a restart, and cleans up after its workers

Item 22 of `~/projects/investment/docs/plans/2026-12-27_complete-history-roadmap/roadmap.md` (section "22."). Branch
`reboot-recovery` in two worktrees: `~/worktrees/reboot-recovery/skills` (the skill `orchestrate-workers`) and
`~/worktrees/reboot-recovery/agents` (its scripts). Log: `review.md` beside this file.

## Goal

1. **After a restart of the computer, a roadmap run goes on by itself**: the orchestrator and its workers, on the Mac
   and on the OCI box, with no step done twice and never two orchestrators at once. From the user: log in and open
   herdr, as on any day; nothing else.
2. **The same when the box restarts or stops** while its workers are not done.
3. **When an item is closed, what its worker made for the work goes by one command**, on the Mac and on the box:
   worktrees, scratch folders, trial copies of data. Only what the item is recorded to have made, never a backup of
   live data, never uncommitted or unmerged work, never what something else still needs. What stays is listed with
   its size.
4. **The status view names items as `- 8 (one-table): …`**, and every mention of an item to the user carries its short
   name, `item 8 (one-table)`.

Not goals: plain (unattended) and on-call runs, where no session owns the workers after the spawn; changing herdr or
Claude Code; changing the review skills; restarting the Mac.

## What a restart does (measured, 2026-12-30)

From the real restart of the Mac at 11:01 (herdr's log, the sessions' transcripts, the process list) and from a
stop and start of a herdr session of its own (`reboot-rehearsal`, under tmux), which behaves the same:

| | Kept | Lost |
|---|---|---|
| herdr | Tabs, labels, layout and pane IDs (`session.json`). Each Claude and Codex pane is resumed with `claude --resume <id>` or `codex resume <id>`, once a client is attached; a Claude session keeps its model and its `auto` permission mode | A pane without a session reference comes back as a shell: Gemini, and a session started seconds before |
| Claude Code | The conversation. On resume it writes into the session, for each call that was cut off, "Tool call interrupted … its outcome is unknown. Check whether it took effect", and one notice that N background commands did not finish | Every background command, the session-only timers (`CronCreate`), and **the turn: nothing starts one** |
| Files | Commits, uncommitted files, everything outside `/tmp`; `wait_worker`'s notes in `~/.local/state` | `/private/tmp` on the Mac: each session's scratch folder, temporary worktrees. On the box `/tmp` stays (aged out after 10 days) |
| Box | Its herdr server starts at boot by itself, and the Mac's herdr attaches to it through its saved machine, so its agents are resumed too | As above, and the box also stops itself when idle |

Three observations decide the design:

- **Only a turn is missing.** A session that came back and was told "the Mac restarted, go on" did recover (items 8
  and 21, 2026-12-30). So recovery needs one message into the orchestrator, and the orchestrator's messages to its
  workers.
- **A session told to go on may repeat a step that was half done.** In the trial a session whose command
  `echo started >> ledger; sleep 420; echo done >> ledger` was cut off looked at the ledger first and then ran the
  whole command again: two `started` lines. The message must say: look at what the step left, and do only what is
  missing.
- **herdr resumes agents only after a client attaches** (its documentation, "Native agent session restore"). A job at
  login cannot bring the sessions back without herdr being opened, so opening herdr stays the user's one act.

## Design

### A. One orchestrator, and a wake-up for it: `roadmap_run.sh`

New module `orchestration/roadmap_run.py`, script `scripts/roadmap_run.sh`, tests `tests/test_roadmap_run.py`. It
keeps one record for each run, `<state>/roadmap_run/<folder of the roadmap>-<8 hex of its path>.json`, where `<state>`
is `~/.local/state/agents` or what `AGENTS_STATE_DIR` names (the tests and the rehearsals use folders of their own).
The record has: the roadmap's path; the holder; the socket of the herdr server that the holder lives in; when it was
claimed, and when that server's socket was made (a server that starts makes it anew, so a later time is another
server); the state of a wake-up; the earlier holders. Every change is made under a lock file and written by rename.

**The holder is one process, not a session ID**: the session's ID, its pane with tab label and folder, and the
agent's process as PID and start time (`handoff_watcher.capture_owner_process`), read from `herdr agent list` and
`herdr pane process-info` for the pane that the command runs in (`HERDR_PANE_ID`), on the server whose socket
`herdr status server` prints. Two processes that resumed the same conversation are two candidates, and only one of
them is the holder. Whether the recorded process is alive is asked as `handoff_watcher.owner_process_status` does:
`alive`, `dead` or `unknown`, and `unknown` never counts as dead.

- `claim <roadmap>`: the calling process becomes the run's holder. Allowed when there is no record; when the caller
  is the recorded process; or when the caller has the recorded session ID and the recorded process is `dead`: that is
  the resumed session, which takes its run up again, and it is the first step after a restart, so that a second
  resume of the same conversation is refused from then on. Everything else is refused, and the refusal names the
  holder's tab and what is known of its process.
- `claim <roadmap> --take-over`: another session takes the run. Only when all of this holds: the recorded process is
  `dead`; the recorded session ID is in no pane of that server; and either the caller sits in the recorded pane, or
  the server's sockets are at least five minutes old, so that herdr's own resume of that session can no longer
  come. Otherwise it is refused: a holder that is alive or resumed is named with its tab, and the user is to talk to
  it there or close it.
- `check <roadmap>`: prints, changing nothing: `holder: you` (the caller is the recorded process), `you, resumed`
  (the recorded session in another process, the recorded one dead: claim before anything else), `another process`
  (with its tab; the caller does nothing as orchestrator), or `nobody`. Exit 0.
- `release <roadmap>`: the run has ended. Only the holder may; the record is removed.
- `wake [--dry-run]`: for each record of the server that the command talks to. It goes through the cases in this
  order and does at most one thing for a record in one call:
  1. The recorded process is `alive` or `unknown`: nothing.
  2. The recorded session is in a pane, in a new process. If a wake-up for that process is noted as `sent`: nothing,
     except that after 15 minutes without a `claim` from it, with the session idle, one Discord message says that it
     was woken and has not taken the run up; no second line is typed. If one is noted as `sending` (a call died
     between the note and the typing, or herdr answered with a timeout): the session's transcript decides
     (`context_size.transcript_of`): if it has the wake-up's token, the note becomes `sent`; if not, the line is
     typed again with the same token, under the conditions that follow.
  3. Typing: only into an agent that is `idle` or `done` with an empty input line (as `compact_session.input_text`
     reads it). First the note `sending` is written, with a new token and the process; then pane, session ID, process,
     status and input line are read once more, right before `herdr agent prompt`; then the note becomes `sent`. A
     session that is `working` is left for the next call. One that is `blocked`, or whose input line holds a draft for
     more than ten minutes, gets one Discord message and no typing.
  4. The recorded session is in no pane. That alone means nothing: the user may have ended the session on purpose.
     The command acts only if **the server is another one than at the claim** (its socket is newer), and only after
     herdr's own resume has had its chance: the server's log, beside its socket, shows a client connected after the
     server's start, at least a minute ago. Then it resumes the session once, **in a new tab and never in an existing
     pane**: an existing shell may hold a line that the user has half typed, and `herdr pane run` cannot see that
     (herdr's socket documentation). The new tab is made as `spawn_worker` makes one, through the launcher's herdr
     adapter, in the recorded workspace and folder, with the recorded label, and runs `claude --resume <session ID>`,
     the command that herdr itself uses. A note is written before it. The next calls find the session in its new
     pane and wake it as in 2. If the log cannot be read, or the session is not there five minutes after the
     resume, nothing more is tried: one Discord message names the run, the tab and the command for the user.

  The line, under 700 characters so that Claude Code takes it as one message; it has no path of the skill, because a
  run follows the copy of the skill that its roadmap names:
  `[roadmap_run wake <token>, typed by a program] This session was resumed in a new process at <time> (the computer started at <boot time>): its background commands and timers are gone. Roadmap <path>: do "After a restart" of the skill's roadmap-mode.md now, beginning with roadmap_run.sh claim.`

  With no record the command ends before it starts Python (the shell script looks at the folder). Discord messages
  go through `agents.openclaw` and say nothing but the run's name, the tab's label and what to do; each is sent once
  for a state, which the record notes before the send.

- **The launchd job** `com.jianfuchen.roadmap-run-wake` runs `roadmap_run.sh wake --text` when it is loaded and every
  two minutes, with its output in `~/Library/Logs/roadmap-run-wake.log`. The plist lies in the repo,
  `scripts/launchd/com.jianfuchen.roadmap-run-wake.plist`, and is installed only as "Going live" in the log says, with
  the user's yes (Q47) and the write slot. Two minutes rather than only at login, because herdr is opened some time
  after the login, and because a restart of herdr alone loses the same things.
- **Without the job** the same command can be run by hand, or the user types any line into the orchestrator's tab:
  the skill has the orchestrator recognise the restart from Claude Code's notice and from `check`.

Why not a hook of Claude Code (`SessionStart`, on resume): a hook adds text to a session and starts no turn. Why not a
job that starts herdr's server: agents are resumed only when a client attaches. Why not have the job wake the workers
too: only the orchestrator knows which panes are the run's and what each is to do now, and its message starts the wait.

### B. What the skill says about a restart (`roadmap-mode.md`, `roadmap-remote-workers.md`, `SKILL.md`)

A new section **"After a restart"** in `roadmap-mode.md`, in three parts.

*What survives* — the table above, shortened.

*What the roadmap and the logs must hold for it* (added to "The roadmap file" and "Workers"):

- who orchestrates: the session's ID, tab and folder, kept with `roadmap_run.sh claim` at the beginning of the run and
  written into the roadmap; a session that takes over claims first
- for each open item's worker, from its first report on and not only when the item is closed: its session ID, its
  folder, its agent and the flags that bring it back (`claude --resume <id> --permission-mode auto`)
- what each item made outside its worktree, with its kind: in the status table as today, and recorded for the
  cleanup (D)
- the waits and watches that run, and the timers (both there already)
- rules for workers, new:
  - files that a later step or turn needs are kept in the item's scratch folder, `~/worktrees/<item>/scratch/`, never
    under `/tmp` or in the session's own scratch folder: review prompts, test scripts, results. No git worktree under
    `/tmp`
  - **a step that must not happen twice** (a push, a write to live data, a message, a job that adds rows) has a
    check: something outside the session that shows whether it happened, such as the commit on `origin/main`, the row
    with its key, the line in the pane. Before the step the worker writes into its log what the step is and what
    its check is; afterwards, that the check held. A log entry alone decides nothing: a session can be cut off after
    the effect and before the entry. A step for which the worker finds no such check is made repeatable first, or goes
    to the orchestrator as a `NEEDS (n)` before it is begun
  - **after a restart**: for each call that the harness marked as cut off, each job that was running and each step
    that the log has as begun, run its check. It happened: write that down and go on. It did not: do it. It happened
    in part: do only what is missing. **It cannot be told: do nothing of it, and ask with a `NEEDS (n)`.** Then look
    at each reviewer's pane, give a cut-off round again, start again a reviewer that did not come back; start again
    the jobs and waits still needed; update the status

*What the orchestrator does*, when the wake-up line comes, when a turn of its own begins with the harness's notice of
unfinished background commands, or when `check` says `you, resumed`; a fresh session that the user tells to take the run
over does the same after `claim --take-over`:

1. `roadmap_run.sh claim`. If it is refused, another process holds the run: do nothing as orchestrator and tell the
   user its tab. Write into the roadmap that the recovery from the restart of that time has begun: a compaction in
   the middle then finds it.
2. Read the roadmap whole. Look at your own cut-off calls before anything else, by the same rule as the workers: a
   merge, a push or a message that was on its way is checked against git and the worker's pane, and what cannot be
   told goes to the user.
3. For each open item, find its worker in `herdr agent list` by session ID and folder. If it is there, send it the
   restart message with `wait_worker.sh --send-file`, which starts its wait. If its pane came back as a shell, resume it **in a new tab, never in that pane**: the shell may hold a line
   that the user has half typed, and nobody can see that from outside
   (`herdr tab create --cwd <folder> --label <label>`, then `herdr pane run <the new pane> "claude --resume <id>
   --permission-mode auto"`, for Codex `codex resume <id>`). The new handle goes into the status table, the old pane
   stays for the user to close, and then the message. If it has no session to
   resume, it is "gone": a new worker with the branch and the log ("Owning the items", step 3). Every worker of an
   open item gets the message, also one that only waited: its timers and waits are gone too. **A worker with two
   open items gets one message that names both**, with the wait on the log of the item that it works on and a watch
   on the other log, as "Workers" has it for such a worker: the items are gone through by worker session, not by row.
4. An item on the box: "When the box has stopped" in `roadmap-remote-workers.md`, from its step 1.
5. Start the watches again, and set the timers again from the roadmap's list; what is past due is due now.
6. Write the new waits into the roadmap, and that the recovery is done; tell the user in the reply when the
   restart was, what was cut off, what did not come back and what runs again.

The restart message is a block in the skill, sent as it is (about eight lines; its content is the rule "after a restart" above,
with the time of the restart and "I am the orchestrator; the roadmap and its decisions stand").

**The `rm` rule** (the user's question of 2026-12-30, after a worker's `rm -f $S/$L.self-test.plist` inside a long
command raised Claude Code's safety prompt): an `rm` has its path written out, or every variable in it guarded so
that an empty one stops the command, `rm -f "${S:?}/${L:?}.plist"`, and stands in a short command of its own or in a
script file. It goes into the rules for workers in `roadmap-mode.md` and into its entry on `blocked`; the skill's own
commands and examples are brought in line (the watch's loop, the remote file's clean-up of the test folder); and the
cleanup deletes from Python and runs no `rm` at all. No hook is built: that is the user's open question (Q50).

`roadmap-remote-workers.md`: "When the box has stopped" gets the restart message for its steps 5 and 6, the new reason
`restarted` (below), and the case of a restart of the Mac; the rules for workers there get the scratch folder, the kinds for
what they make outside their checkout, and the rules above. `SKILL.md`: one sentence under "Roadmap" in "Modes", because a compaction brings back
`SKILL.md` only. The paragraphs "Tested" in both references say what the rehearsals below tried and what stays untried.

**`wait_worker`: a reason `restarted`.** A wait on a worker of another machine outlives that machine's restart. herdr
gives every pane a new terminal ID when it restores (seen in the trial), and the wait follows the terminal, so today
such a wait ends with `gone`, which reads as "start a new worker"; where the terminal stayed, a resumed and idle
worker reads as `stopped`. The wait now takes the worker's identity when it begins: session ID, folder, and the
agent's process with its start time. Then:

- the terminal is gone, and the same session ID is in a pane with the same folder: `restarted`, with the new handle.
  If the session ID is in two panes, or in another folder, the wait ends with `gone` and says what it saw: nothing is
  guessed
- the terminal is there and the agent's process is another one, whether the worker is idle or at work, **and the
  agent, the session ID and the folder are the worker's**: `restarted`. The process is asked for at each check, which
  the wait does already while the worker is idle; while it works, this is one more call of herdr in a check
- in both cases, another agent, another session, or a worker whose session ID the wait never knew (a Codex worker
  before its first turn) is not `restarted`: the wait ends with `gone`, says what it saw, and its meaning says not to
  send that pane a message: somebody may have started another agent there
- a worker that was never resumed, as after a restart of the Mac alone with a job that survived on the box, has its
  old process and is reported as before

`restarted` tells the caller to send the restart message; the meaning in `--help` and the skill's list of reasons say
so. Tests: a restart before the first idle check, a restart while the worker is at work, the session in two panes, and
a worker on a host.

### C. The status view and the names of items

- In "At a glance", an item's line in "In flight" and "Next" begins `- 8 (one-table): `. The short name is the item's
  label without its number (`8.one-table`); the status table has it. "Finished" stays one line.
- Every mention of an item to the user carries the short name, `item 8 (one-table)`: replies, the block
  `## Waiting for you`, Discord messages, the status view. The skill's own examples follow.
- `edit_roadmap_lines.sh glance --set in-flight` refuses a list in which a line does not begin
  `- <number> (<short name>): `. `--set next` asks the same of each line, except one that begins with a time
  (`- 12-31 07:33: …`). Both refuse a text that says `item <number>` without a name in brackets after it. Each refusal
  lists the lines and shows the form. "Finished" stays one line of numbers with names, as the user asked for the
  unfinished items only, and is not checked.
- `glance --shown` still prints a block that was written before this, so that a running roadmap is not stopped; its
  one line of result then says `old form: In flight`, and the skill has the orchestrator set that list again, in the
  new form, before it shows the block.

### D. Cleanup of what an item made: `item_cleanup.sh`

New module `orchestration/item_cleanup.py`, script `scripts/item_cleanup.sh`, tests `tests/test_item_cleanup.py`.
An item is named by its folder under `~/worktrees/`, as everywhere in roadmap mode. Its record is
`<state>/item_cleanup/<item>.json` on the machine where the things are. The part that looks and deletes uses only the
standard library and is sent to a host through `ssh <host> python3 -`, as `remote_worktree.py` sends its own script,
so it does not depend on the box's copy of the repo; every action takes `--remote-host`.

**The orchestrator keeps the record, as it keeps the roadmap.** It records an item's worktree and its scratch folder
when it creates them, and every other thing when a worker's status names it: a worker already reports what it made
outside its worktree, and now adds the kind. So the workers get no new command, and one session owns the record.

- `record <item> <path> --kind worktree|checkout|scratch|trial-data|backup [--repo <repo> --branch <branch>] [--note <text>]`.
  `checkout` is an item's repository of its own on a host (`remote_worktree.sh create`). The record keeps the path
  and **which object it is** (device and inode, and whether it is a folder). Refused: a path that does not exist, is
  reached through a link, is `/`, the home folder, a repository's main checkout or a parent of one, or lies inside a
  `.git`; a path that another item has recorded, except a worktree that two items share, each with its own branch
  (work that the user ordered in a worker's tab can stand in the folder of the worker's earlier item); a path that
  the same item has with another kind. The same call a second time changes nothing.
- `keep <item> <path> --because <text>`: something still needs this, such as a future item; `clean` leaves it and says
  why. The path may lie inside a recorded one. `keep --no-longer` takes that back.
- `list [<item>] [--sizes]`: what is recorded, whether it exists and is still the same object, how large it is.
- `clean <item> --idle-session <ID>… [--dry-run] [--discard-ignored] [--remote-host <host>]`: run by the orchestrator
  when it closes the item, in place of the three commands in "Worktrees" and of step 2 in the remote file's "Close".
  It looks at everything, then deletes, and prints one result: `deleted` and `kept`, each with path, kind and size,
  and for `kept` the reason; and the bytes freed.

  **A path is protected** when one of these holds, and a protected path is never deleted:
  - its kind is `backup`: the user's to delete
  - it is marked with `keep`
  - it is not the object that was recorded, or is reached through a link now: somebody put something else there
  - another item's record names it and that item is not cleaned
  - **something uses it**: a process has its working folder or an open file in it. Asked with `lsof` for all of the
    user's processes; if that fails or cannot see a process, the path counts as used. **A process with a file open
    in the path is a user, whatever it is.** Of the processes that only have their working folder there, three kinds
    are not counted, and nothing else: the agent process of a session named with `--idle-session`, checked in herdr
    to be `idle` or `done` with that session ID; the shell of its pane; and a process of that agent's own group
    that the caller has named as its helper (below). Any other process there is a user: the path stays, and the result names
    the process with its PID and command. `wait_worker.background_jobs` is not used here: it also passes commands
    that started in an agent's first minute, which is right for a wait and too loose for a deletion. A closed item's worker stays in
    its tab, so its session is named; an agent that is not named, also an idle one, is a user
  - a `worktree` with changes that are not committed or files that git does not know; or whose branch is not merged
    into the repository's `main`; or that is on another branch than recorded (then only the recorded branch is
    deleted, if it is merged, and the folder stays); or that holds files that git ignores, other than caches and
    recorded paths, unless `--discard-ignored` is given

  **Protection covers everything below a protected path and reaches the folders around it.** Nothing inside a
  protected folder is deleted, also not a path there that has a record of its own, in whichever order the paths are
  taken. A recorded folder that contains a protected path, recorded or kept, by this item or another, is not removed
  as a whole: what else is in it is deleted file by file, and the protected path with the folders that lead to it
  stays. A worktree or a checkout that contains one stays whole, because git removes a worktree only whole;
  `--discard-ignored` changes nothing about that.

  **A backup of live data never lies in a folder that the cleanup empties** (a new rule for workers): not in the
  scratch folder, a trial copy or the worktree, but beside the data that it backs up, as this run's backups do. So a
  backup that a worker made and could not report before it was cut off is in no recorded folder, and stays. A
  backup that is reported inside a recorded scratch folder or trial copy all the same is **recorded and protected
  first**, like any backup; the result of `record` then says `misplaced`, and that it is to be moved beside the data
  and recorded again. A refusal would leave it inside a folder that is emptied.

  **A repository inside anything that is deleted goes only if it holds no work of its own.** Every folder that the
  command would delete with what is in it is walked first: a scratch folder, a trial copy, and what git ignores in
  a worktree or a checkout when `--discard-ignored` is given. A repository is found there in each of its forms: a
  folder with a `.git` entry (a clone, or a worktree of another repository), and a bare repository, which has none
  and is known by its `HEAD`, `objects` and `refs` (git is asked: `rev-parse --is-bare-repository`). The walk follows
  no link, and a link is removed as a link; a folder that lies on another file system than the recorded path is
  protected. A repository found this way goes with the folder only when it holds nothing of its own, by the same look that `remote_worktree.py` takes
  before it removes a checkout (its `inspect`, and the faults that `remove` lists): no file that is changed or
  unknown to git; no stash; no worktree that belongs to it, and it is itself no worktree of another repository; and
  `HEAD`, also a detached one, every branch and every tag is a commit in the `main` of a repository of which the
  item has a recorded worktree or checkout (asked of that repository: the commit exists there and `main` contains
  it). Otherwise it is protected, like any protected path, and listed with its size and what it holds: files not
  committed, stashes, worktrees, and the names that are in no `main`. No option changes that: work that is not committed or not merged is never deleted by this command,
  also when a worker called the repository a throwaway. The user, or a session at the user's word, deletes such a
  repository by hand.

  **A session's helpers are named one by one.** The processes of a named idle agent's own group that sit in a path
  without a file open there are usually that session's helpers, such as its MCP servers; but nobody's pattern says
  so. `clean --dry-run` lists each with its command and with one word for the process, its PID and its start time
  together (`4711@2026-12-30T11:03:06`). The real call passes one only if it is named with that word,
  `--helper <PID>@<start>`, and a process with that PID and that start time is, at the deletion, in the group of a
  named agent and without a file open in the path. A PID alone is not accepted: by the real call it may be another
  process. A process that is not named is a user, and its folder stays.

  Right before each deletion the path is looked at once more; if anything about it changed, it is kept. A worktree
  goes with `git worktree remove` and `git branch -d`, never with force. The item's folder goes only when it is
  empty; what lies in it without a record is listed as `not recorded`, with its size, and stays. Nothing is deleted
  that no `record` named: no pattern, no age.
- **On a host, the same one command.** `clean <item> --remote-host oci-box --repo <repo> --branch <branch>` runs the
  look and the deletions there, and then, if the checkout is neither protected nor contains a protected path,
  removes it with the code of `remote_worktree.sh remove`, called as a function, with its own check that everything
  is in the Mac's `main`. **The last look before the checkout is deleted has the cleanup's protections too**:
  `remote_worktree`'s removal takes a guard (the recorded object, the protected paths, the sessions that may sit
  there), and its script on the host checks it in the same run that deletes, right before the deletion, with the
  same host-side functions as the cleanup, the walk for repositories among them; those functions are one piece of
  source that both scripts send. A
  process that opens the checkout between the two stages therefore stops the deletion. One result names what both
  parts deleted and kept, with sizes. The remote file's "Close" names this command alone.

Not covered, and said so in the skill: the session's own scratch folder under `/tmp` (the system empties it), and the
small files that `spawn_worker` and `wait_worker` keep (5 MB in five months).

### D2. The deletion made narrower (2026-12-30, after round 10 of the code's review)

This replaces what section D says about emptying a folder around what stays, about records inside other records' folders, and about finding a backup that was moved. Decided by the user (Q57: narrower, as many rounds as it takes) and the orchestrator (`NEEDS (3)`: a folder goes whole or stays whole). The reason: rounds 8 to 10 found most of their cases in the code for exactly those three things.

**The rule.** A recorded path is deleted whole, or it stays whole and is listed with its size and every reason. Nothing is deleted out of a folder. What a folder holds that nobody recorded or marked goes with it: that is what recording a folder as scratch or trial data means.

**A recorded scratch folder, trial copy, worktree or checkout stays when one of these holds.** They are asked for each path by itself; no path's answer depends on another's, with one exception (round 24 of the code's review): a checkout on a host answers for the clones there, so it goes after every other recorded path of the item that holds a repository.

1. **The machine is not settled:** a backup or a marked path of any item, or any recorded path of another item, does not stand at its recorded place as the recorded object. Then every path stays, and no branch is deleted. The reason names each such record; a call settles it (below). Nobody searches for the missing thing: moved, also to another disk, saved anew or deleted, it stops the cleanup in the same way. The closed item's own scratch folder, trial copy, worktree or checkout does not count here: gone, its record is dropped; replaced, that path stays (2).
2. **It is not, for certain, the recorded object** (inode number and time of making; what cannot be compared counts as no).
3. **Another record or mark names it, something in it, or a folder around it**, of any item. Since everything on record stands at its place (1), this is asked from the paths on record: from each of them upwards, and from this path upwards, comparing the objects, so that no spelling matters. A shared worktree (two items, each with its branch) is the same case; the closed item's merged branch goes and its record is dropped, as before.
4. **Something in it cannot be read, or lies on another file system.**
5. **A repository in it has work of its own**, as in section D, and more strictly: every ref is asked for, so that notes and refs of other names count: each has its commit in `main` of a repository of the item. For a remote-tracking ref (`refs/remotes/`) it is enough that any ref of such a repository still contains the commit: a clone has all branches of its source, and they are not lost with the clone as long as the source has them; one that the source has no more keeps the clone; and a repository stays if an operation in it is not finished (merge, rebase, cherry-pick, revert, bisect, `am`), if it has or had submodules, or if it was told not to report changes to a file (`assume-unchanged`, `skip-worktree`). What only a reflog still knows was given up by whoever moved the branch, and is not work.
   **A recorded worktree or checkout itself is asked by its own checks of section D** (nothing uncommitted, on the item's branch, the branch in `main`, ignored files only when told; for a checkout every branch, tag and stash), not by the rule for a repository found inside a folder: that it is a worktree of another repository is no fault, and other branches of that repository are not its business. Added to those checks are only: an unfinished operation, submodules, files whose changes are not reported, and for a checkout every other ref. A checkout's refs are judged by the machine that made it, against its own repository, as its branches are today: a branch, a tag or a ref of another name is in its `main`; a remote-tracking ref, also a copy that the Mac once sent (`refs/remotes/mac/`), is contained in any ref that the Mac still has.
6. **It lies inside a work tree that does not ignore all of it** (as in section D).
7. **A process uses it** (as in section D: the named idle agent, its shell and its named helpers are passed over).

**When it is asked.** Once for the plan, which is what a dry run prints, and once more for each path right before that path is deleted. In that second time the slow questions come first (4 to 7) and 1, 2 and 3 last, so that nothing slow stands between them and the deletion. For a checkout on a host the second time is there, under the lock there, in the run that deletes.

**`record` keeps the records apart:** it refuses a path that lies inside or around another recorded path, of any item. A trial copy inside the item's own worktree gets no record: it goes with the worktree (`--discard-ignored`). A backup inside a recorded folder is recorded all the same, with the answer `misplaced`: until it is moved out, the folder stays. If another item's recorded folder is later moved into this one, reason 1 stops the cleanup. If one of the item's own is moved into another of its own, it goes with that one: it was the item's to delete; a worktree or clone with work in it still keeps the folder (5).

**How a record is settled.** The thing lies somewhere: `record` or `keep` on it there; if it is still the recorded object the record follows it, if not (saved anew, moved to another disk) it gets a new record and the old one is taken out. The thing is gone: its record is taken out, on the word of a person or of that item's worker. **`forget` and `keep --no-longer`** take out one record. It is named by its path exactly as `list` prints it, and where that path has several, by its time as well. One look guards against a wrong word: while a backup lies in a recorded folder, also at its recorded place, its record is not taken out: the backup is moved out first, or, if the user no longer wants it, deleted. A mark is taken back from a thing at its place, which is what the call is for; if the thing is not there and is found in a recorded folder, the call is refused, with the place; where a recorded folder could not be read, the refusal says that, and that the thing may be in there: a place that was not seen is never given as the place where the thing is. So every state has its call.

**Whose task the moving out is** (the skill): the item's worker, before it reports that it is finished. What must outlive the item goes out of the scratch folder and the trial copies to where it belongs, a backup beside its data; then it is recorded there, or its mark is taken back.

**The limit** (in the documentation, the skill and the command's help): the cleanup guards against what was moved before it looks. It does not guard against somebody who changes something inside the folder in the second in which it is deleted.

**What goes out of the code:** the search for moved objects in a cleanup (`moved_here`, `protected_objects`), `empty_around`, the action `empty`, the plan's step that repeats until nothing changes, `refuse_to_expose`, `last_moment_faults` (its questions are the last of the second look), and the rules for records inside records. When a record follows its moved object, what stands at the old path now is no longer a question of its own: it cannot lie in another record's folder, except where a backup or a kept thing was inside one; there the other thing is what the folder holds, and nobody marked it.

**Tests:** each of the seven reasons once on its own, each switched off once to see a test fail; the cases of rounds 8 to 10 again, now with "the folder stays whole"; `record`'s refusals (inside, around, another item, a trial copy in the worktree); a mark on a name that differs only in case; and R2 on real folders, where the closed item's folders first stay whole for what is in them, then go after it was moved out, while the open item beside it is unchanged byte for byte.

## Steps

1. `roadmap_run.py` with tests: claim, each refusal, two processes of one session, a holder whose state is unknown,
   take-over and its three conditions, check, release by another, and every case of `wake` (herdr faked as in
   `test_compact_session.py`): a call that dies between the note and the typing, a timeout of herdr after the typing,
   a pane that holds another session by the time of the second look, a draft in the input line, the session in no
   pane after a new server (one resume, in a new tab), the same after the user ended it under the same server
   (nothing), a log without a client; the record's lock and rename.
2. `wait_worker.py`: the reason `restarted`, with the tests named above.
3. `edit_roadmap_lines.py`: the checks of `glance --set` and the note of `--shown`, with tests; the help's example in
   the new form.
4. `item_cleanup.py` with tests in temporary repositories. **A test for each thing that must stay**: a backup; a
   backup inside a recorded scratch folder; a kept file inside a worktree, with and without `--discard-ignored`; a
   path replaced by another folder and by a link; a path used by a process (working folder, open file); `lsof`
   failing; an idle agent that is not named; a named agent with a job; another item's path inside and around; a
   shared worktree on another branch; uncommitted, untracked and unmerged work; a change between the look and the
   deletion; a recorded path inside a kept folder, a backup folder and another item's folder, in both orders; a
   process with only its working folder there: in the named agent's group, not named and named with
   `--helper`, a second one beside a named one, one named that has a file open, a PID that another process has
   by the real call, and one in a group of its own; a backup reported inside the scratch folder (recorded, protected, `misplaced`); inside a scratch folder, a
   clone with a changed file, with a commit that is in no `main`, with a commit pushed only to a branch of a
   remote, with a detached `HEAD`, a tag or a stash that is in no `main`, with a worktree of its own, a worktree of
   another repository, a bare repository with a commit that is in no `main`, a clone with such a commit among the
   ignored files of a worktree under `--discard-ignored`, a link to a folder outside (the link goes, the folder
   stays), and a clone that holds nothing of its own (which goes); a file that nobody
   recorded, beside the recorded folders; a process that opens the checkout between the two stages, with the real
   removal function. And for what must go: the plain case, the dry run, the remote part run locally through `python3 -`,
   and the one command for a host with `remote_worktree`'s removal faked.
5. The skill: `roadmap-mode.md`, `roadmap-remote-workers.md`, `SKILL.md`; the plist and the script's launchd test
   (`env -i`, as `~/.claude/docs/launchd-cron-environment.md` says).
6. Commit in both worktrees; the commits go to the reviewer (`/code-review-with-agent` for `agents`,
   `/skill-review-with-agent` for the skill); fixes are commits of their own.
7. The rehearsals below, R4's real restart last; what they show goes into the log and, where the skill or the code
   was wrong, into a commit that goes back to the reviewer.
8. "Going live" in the log; `NEEDS (n)` for the write slot; install the launchd job; land both branches by the
   roadmap's list for workers.

## Rehearsals

All in herdr sessions of their own; the Mac is not restarted, and herdr's running server is neither stopped nor
changed. Throwaway repositories and items under `~/worktrees/reboot-recovery/rehearsal/`.

**What every rehearsal fixes and shows first**, in its log: the herdr session (`HERDR_SESSION`, and the socket that
`herdr status server` prints inside a pane); `AGENTS_STATE_DIR`, a folder of the rehearsal's own, so that no record of
a real run is read or written; `PYTHONPATH=~/worktrees/reboot-recovery`, with `agents.__file__` printed by each script
that the rehearsal's sessions use, because the shell wrappers otherwise import the main checkout; and the skill's path
in the worktree, given to the rehearsal's orchestrator in its prompt and written into its roadmap as the copy it
follows. On the box nothing of the new code is installed: what runs there is sent with each call, and the box's own
copy of `agents` is used only for the unchanged spawn.

- **R1, the Mac restarts** (herdr session `reboot-rehearsal` under tmux). A small roadmap with two items in a
  throwaway repository; each item is a few steps that append a line to a ledger through a slow script, so a step done
  twice shows as two lines. The script writes its line in the middle of its run. A rehearsal orchestrator (Claude
  Opus high, `auto`) runs it in roadmap mode and spawns two workers. **Both workers are cut off in the middle of a
  step, one before its line is written and one after it**, and the orchestrator while its waits run: stop the session
  (`herdr session stop reboot-rehearsal`: every pane's process dies), delete those sessions' folders under
  `/private/tmp/claude-501/`, start the session again, and run `roadmap_run.sh wake` in the environment that launchd
  gives, **six times, two minutes apart**. Nothing else is typed. Passes if both items reach their "Finished when", the
  ledger has each step once, the orchestrator's transcript has the wake-up line once, the record shows one holder
  throughout, and during the run both a second session's `claim` and a second process of the orchestrator's own
  session (resumed by hand in another pane) are refused.
- **R1b, the orchestrator's pane comes back as a shell.** As R1, but before the session is started again the
  orchestrator's session reference is taken out of the rehearsal session's own `session.json`. Passes if `wake`
  resumes it once in a new tab, types nothing into the pane that came back as a shell, wakes it, and the run goes
  on; that the orchestrator, for a worker whose pane came back as a shell with a half-typed line in it, makes a
  new tab too and leaves that line alone; and that it does nothing when the orchestrator was ended by hand and the server is the same one.
- **R2, the cleanup.** A closed throwaway item with a worktree, a scratch folder with a backup inside it, a trial copy
  of data and a second backup, beside an open item with the same; `clean` on the Mac and, for an item on the box,
  with `--remote-host oci-box`, that one command. Passes if the closed item's things are gone except the two
  backups, which are listed with their sizes, and the open item has everything. **Each refusal is shown once on real
  folders**, as the orchestrator asked: uncommitted work, an unmerged branch, a path in use, a path of another open
  item, a kept path, a replaced object, an agent that is idle but not named. Also a dry run over records, kept in a
  folder of their own, of this run's real leftovers ("Made outside the worktrees" in the roadmap): its output goes
  into the log, nothing is deleted.
- **The box's part runs in a herdr session of its own there too**, `reboot-rehearsal` on the box, under tmux with a
  client attached. No command gets a new option for that: in the rehearsal's panes on the Mac, a script named `ssh`
  stands first in `PATH` and puts `HERDR_SESSION=reboot-rehearsal` before every command that it sends to the box.
  The spawn's receiver, the wait, the cleanup and git's push all call `ssh` by name, so all of them reach that
  session. Shown first: `herdr status server` through the wrapper prints the named session's socket, and the box's
  default session has the same panes before and after.
- **R3, the Mac restarts while a worker runs on the box.** As R1, with one item's worker on the box, in that
  session. Passes if the orchestrator finds the box's worker again after the simulated restart of the Mac's side and
  the item is finished and fetched.
- **R4, the box restarts.** Simulated, through the run's own path: a rehearsal orchestrator's wait runs on a box
  worker in the middle of a step, and the box's rehearsal session is stopped and started (`herdr session stop
  reboot-rehearsal` there, then its tmux client again). Passes if the wait ends with `restarted`, the orchestrator
  recovers the worker by "When the box has stopped" with nothing typed by me, and the ledger has each step once.
  **Then once for real**, with the user's yes (Q48) and the write slot, before the launchd job is installed: the same
  with `box stop` and `box up`. A real restart brings back only the box's default session, so this one run uses
  it, by the user's decision, with nothing else on the box: what runs there goes into the status first, and the look
  is repeated right before the stop. Passes as the simulated one, with `unreachable` or `restarted`. Over by 23:30,
  the box as found (stopped, no checkout, no record, no session left).

## Risks, and what holds them

- **A program types into a session, and once starts one.** It types only into the session whose ID a `claim`
  recorded, only when the recorded process is dead and the session runs in a new one, idle, with an empty input
  line; the note is written before the typing, and an unclear outcome is settled from the transcript, so the line
  comes once. It resumes a session only when the server is a new one, after herdr's own resume has passed, once, and
  in a tab that it makes itself, never by typing into a shell that is there. The line says that a program typed it. The job is unloaded with one command, and with no record it does
  nothing.
- **Two orchestrators.** The holder is one process. A second process, of another session or of the same one, is
  refused by `claim` while the holder is alive or its state is unknown, and a take-over waits until herdr's own
  resume can no longer come. What a command cannot stop is a session that acts without asking: the skill has every
  session `claim` or `check` before it acts as orchestrator after a restart, a compaction or a timer.
- **A deletion of the wrong thing.** Only recorded paths, and only the object that was recorded; the refusals of
  `record`; the protections, which reach the folders around a protected path; a dry run; the second look before
  each deletion; git's own refusals, never forced. One thing no check can see: a backup that was recorded with the
  kind `trial-data`. So the orchestrator records a thing with the kind that the worker's status gives it, a status
  that names a copy of live data without saying which of the two it is gets the kind `backup`, and the orchestrator
  runs `clean --dry-run` before every real call and reads it.
- **A step done twice after a restart.** No program can guarantee this for steps that a worker invents. What the plan
  gives: each such step has a check outside the session, named before the step; after a restart the check decides,
  and a step whose outcome cannot be told is not repeated but asked about. R1 cuts a worker off on each side of the
  effect, and R4 once more on the box.
- **Rollback.** Both branches are documents and new commands; nothing live changes at the merge. The launchd job is
  removed with `launchctl bootout` and by deleting its plist; a record with `release`.

## Alternatives considered

- **A hook of Claude Code or a plugin of herdr that acts on resume**: no turn starts from a hook, and a setting of
  herdr would mean reloading the running server's configuration.
- **Durable timers (`CronCreate` with `durable`) as the wake-up**: they are kept for a project folder, not for a
  session, and would fire in whichever session opens there.
- **The wake-up job resumes every session that did not come back, or starts new ones**: it resumes only the
  orchestrator, in a tab of its own, after herdr's resume has passed; a worker that did not come back is the
  orchestrator's to bring back, and a new session is never started by a program.
- **A new option that names a herdr session on a host** for the spawn and the wait: the spawn-worker skill says to
  settle that with its launcher first. The rehearsals get the same with a wrapper around `ssh` in their own `PATH`.
- **Cleanup by convention** (delete the item's whole folder): simple, but it would delete by a name what nobody
  recorded, and it cannot tell a backup or a trial copy that lies in the main checkout.
