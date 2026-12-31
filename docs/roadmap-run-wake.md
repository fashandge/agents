# The wake-up job for roadmap runs

After a restart of the computer or of herdr, herdr resumes every Claude and Codex session in its pane, and none of
them starts a turn. A roadmap run then stands still until somebody types into its orchestrator's tab. The launchd job
`com.jianfuchen.roadmap-run-wake` does that typing: every two minutes it runs `scripts/roadmap_run.sh wake`, which
types one line into the pane of a run's orchestrator when that session was resumed in a new process, once. The
orchestrator then recovers its run, as the orchestrate-workers skill says under "After a restart", and tells its
workers.

What it needs: herdr must be open, because herdr resumes its sessions only when a client attaches; and a run must
have a record, which its orchestrator makes with `scripts/roadmap_run.sh claim <roadmap>`. With no record the job
does nothing and starts no Python.

What it does and does not do is in `scripts/roadmap_run.sh wake --help`. In short: it types only into the session
that claimed a run, only if that is a Claude Code session (for one of another agent, such as Codex, it tells the user
instead), only when that session's process is a new one, idle, with an empty input line; it resumes that
session in a new tab once if herdr was restarted and did not bring it back; and what it cannot settle it leaves
alone, with one Discord message through `agents.openclaw`.

## Install

The plist in the repository is a template; the copy in `~/Library/LaunchAgents` is what launchd runs.

```bash
cp ~/projects/agents/scripts/launchd/com.jianfuchen.roadmap-run-wake.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jianfuchen.roadmap-run-wake.plist
launchctl print gui/$(id -u)/com.jianfuchen.roadmap-run-wake | grep -E "state|last exit|runs"
```

It runs `~/projects/agents/scripts/roadmap_run.sh`, so the main checkout's code. Its output, one block for each
call that had a record to look at, is in `~/Library/Logs/roadmap-run-wake.log`.

Try it in launchd's own environment before the install, and at any time: this types and changes nothing.

```bash
env -i HOME="$HOME" /bin/zsh -c 'exec "$HOME/projects/agents/scripts/roadmap_run.sh" wake --dry-run --text'
```

## Stop and remove

```bash
launchctl bootout gui/$(id -u)/com.jianfuchen.roadmap-run-wake
rm ~/Library/LaunchAgents/com.jianfuchen.roadmap-run-wake.plist
```

To stop it for one run only, release the run's record instead: `scripts/roadmap_run.sh release <roadmap>`, from the
orchestrator's session. `scripts/roadmap_run.sh list --text` shows the records.
