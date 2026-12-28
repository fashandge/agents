"""Wait until a herdr worker has really stopped, then say why and what it reports.

``herdr agent wait`` returns as soon as a worker is idle.  A worker is also idle
while its own background jobs run, typically a wait on the reviewers it started.
Claude and Gemini go on by themselves when such a job ends; Codex does not, and
needs a message then.  This command treats a running job as waiting, not stopping.

Jobs are found the same way for every agent: as child processes of the agent.  The
agents' screens are no help: Gemini shows nothing, and narrow panes cut off Claude's
"N shells".  An agent's helpers (MCP servers and the like) are children too; they
share its process group, or start together with it.

A worker's own wait can miss that its reviewers have finished, and its job then
runs on for nothing.  So jobs stop counting as waiting once the worker has reviewers
and none of them has worked for a while.  Which agents are its reviewers is a guess
from tab and folder; a long job after a finished review looks the same.

It polls instead of waiting for herdr's events, because the end of a job is no herdr
event.  One check takes some hundredths of a second.

Read-only: it sends nothing to the worker and writes no files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher


REASONS = {
    "stopped": "idle, with no background job",
    "blocked": "a dialog or question is open in its pane",
    "gone": "the pane has closed or its agent has exited",
    "reviewers_idle": "idle with background jobs, but none of its reviewers has worked for --reviewers-idle-minutes",
    "waiting_too_long": "idle for --max-idle-minutes, but its background jobs still run",
}
SCREEN_LINES = 15
STATUS_LINES = 30
MISSING_CHECKS = 3
FAILED_CHECKS = 20
HELPER_START_SECONDS = 60
HELPERS = ("codex", "codex-code-mode-host", "node_repl", "caffeinate")
SHELL_COMMAND = re.compile(r"^(?:\S*/)?(?:ba|z|da)?sh\s+-\w*c\b")
STATUS_HEADING = re.compile(r"^#{1,3}\s+Status\s*$", re.IGNORECASE)


def list_agents(binary: str) -> list[dict[str, Any]]:
    return handoff_launcher._herdr_result([binary, "agent", "list"])["agents"]  # noqa: SLF001


def read_screen(binary: str, pane_id: str) -> list[str]:
    """Return the non-empty lines now visible in the pane, or [] if it cannot be read."""
    result = handoff_launcher._run(  # noqa: SLF001
        [binary, "agent", "read", pane_id, "--source", "visible"], check=False,
    )
    if result.returncode != 0:
        return []
    return [line.rstrip() for line in result.stdout.splitlines() if line.strip()]


def _seconds(elapsed: str) -> int:
    """Convert the elapsed time of ps, ``[[days-]hours:]minutes:seconds``."""
    days, _, rest = elapsed.rpartition("-")
    total = 0
    for part in rest.split(":"):
        total = total * 60 + int(part)
    return int(days or 0) * 86400 + total


def list_processes() -> dict[int, dict[str, Any]]:
    result = handoff_launcher._run(["ps", "-Ao", "pid=,ppid=,pgid=,etime=,command="])  # noqa: SLF001
    processes = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 4)
        if len(fields) == 5:
            pid, parent, group = map(int, fields[:3])
            processes[pid] = {
                "parent": parent, "group": group, "age": _seconds(fields[3]), "command": fields[4],
            }
    return processes


def agent_pid(binary: str, pane_id: str) -> int:
    info = handoff_launcher._herdr_result([binary, "pane", "process-info", "--pane", pane_id])  # noqa: SLF001
    return info["process_info"]["foreground_process_group_id"]


def background_jobs(pid: int, processes: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the commands an agent has running, without its helper processes.

    ``sh -c "one command"`` is replaced by that command, so a job need not look like a shell.
    """
    leader = processes.get(pid)
    if leader is None:
        return []
    jobs = []
    for process in processes.values():
        if process["parent"] != pid or process["group"] == leader["group"]:
            continue
        name = process["command"].split()[0].rsplit("/", 1)[-1]
        started_with_agent = leader["age"] - process["age"] < HELPER_START_SECONDS
        if name in HELPERS or (started_with_agent and not SHELL_COMMAND.match(process["command"])):
            continue
        jobs.append(process)
    return jobs


def find_agent(agents: list[dict[str, Any]], handle: str, terminal_id: str | None) -> dict[str, Any] | None:
    """Find the worker by pane ID or name, or by terminal once its pane has moved."""
    for agent in agents:
        if handle in (agent.get("pane_id"), agent.get("name")):
            return agent
    return next((a for a in agents if terminal_id and a.get("terminal_id") == terminal_id), None)


def reviewers_of(agent: dict[str, Any], agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the agents that this worker probably started: those in its tab or folder.

    From other tabs in the same folder, a Claude is usually an unrelated session, and
    an agent that shares a tab with a Claude is that session's reviewer.
    """
    claude_tabs = {a.get("tab_id") for a in agents if a.get("agent") == "claude"}
    return [
        other for other in agents
        if other["pane_id"] not in (agent["pane_id"], os.environ.get("HERDR_PANE_ID"))
        and (
            other.get("tab_id") == agent.get("tab_id")
            or (other.get("cwd") == agent.get("cwd") and other.get("tab_id") not in claude_tabs)
        )
    ]


def waits_for(agent: dict[str, Any], binary: str) -> str | None:
    """Say what an idle worker is waiting for, or None if it has stopped."""
    jobs = background_jobs(agent_pid(binary, agent["pane_id"]), list_processes())
    if not jobs:
        return None
    return f"{len(jobs)} background job(s), the oldest for {max(job['age'] for job in jobs) // 60} minutes"


def read_status(path: Path) -> tuple[str | None, str | None]:
    """Return the file's ``## Status`` section and, if there is none, the reason."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read {path}: {exc}"
    start = next((i for i, line in enumerate(lines) if STATUS_HEADING.match(line)), None)
    if start is None:
        return None, f"no '## Status' heading in {path}"
    section: list[str] = []
    for line in lines[start + 1:]:
        if re.match(r"^#{1,3}\s", line):
            break
        section.append(line)
    text = "\n".join(section).strip()
    if not text:
        return None, f"the '## Status' section in {path} is empty"
    kept = text.splitlines()
    if len(kept) > STATUS_LINES:
        kept = [*kept[:STATUS_LINES], f"[{len(kept) - STATUS_LINES} more lines in {path}]"]
    return "\n".join(kept), None


def wait(
    handle: str, *, binary: str = handoff_launcher.HERDR_DEFAULT, poll_seconds: float = 15,
    settle_seconds: float = 45, max_idle_seconds: float = 5400,
    reviewers_idle_seconds: float = 600,
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Block until the worker stops; return the reason and its last agent record."""
    started = clock()
    worker: dict[str, Any] | None = None
    waiting_for: str | None = None
    idle_since = stopped_since = reviewers_idle_since = None
    reviewers: list[dict[str, Any]] = []
    missing = failed = 0

    def outcome(reason: str) -> dict[str, Any]:
        assert worker is not None
        result = {
            "handle": worker["pane_id"], "reason": reason, "meaning": REASONS[reason],
            "title": worker.get("terminal_title_stripped"),
            "waiting_for": waiting_for if reason in ("reviewers_idle", "waiting_too_long") else None,
            "waited_seconds": round(clock() - started),
        }
        if reason == "reviewers_idle":
            result["reviewers"] = [
                {"handle": a["pane_id"], "agent": a.get("agent"), "status": a.get("agent_status")}
                for a in reviewers
            ]
        return result

    while True:
        try:
            agents = list_agents(binary)
            found = find_agent(agents, handle, worker and worker.get("terminal_id"))
            idle = found is not None and found.get("agent_status") in ("idle", "done")
            job = waits_for(found, binary) if idle else None
            failed = 0
        except handoff_launcher.AdapterError:
            # A herdr hiccup says nothing about the worker, so keep waiting for a while.
            failed += 1
            if worker is None or failed >= FAILED_CHECKS:
                raise
            sleep(poll_seconds)
            continue
        if found is None:
            if worker is None:
                live = ", ".join(
                    f"{a['pane_id']} ({a.get('terminal_title_stripped') or a.get('agent')})" for a in agents
                )
                raise handoff.HandoffError(f"no agent in {handle}; live agents: {live or 'none'}", 2)
            missing += 1
            if missing >= MISSING_CHECKS:
                return outcome("gone")
            sleep(poll_seconds)
            continue
        worker, missing, now = found, 0, clock()
        if worker.get("agent_status") == "blocked":
            return outcome("blocked")
        if idle:
            idle_since = now if idle_since is None else idle_since
            waiting_for = job
            if waiting_for is None:
                # Between a finished job and the turn it starts, a worker looks stopped.
                stopped_since = now if stopped_since is None else stopped_since
                if now - stopped_since >= settle_seconds:
                    return outcome("stopped")
            else:
                stopped_since = None
                reviewers = reviewers_of(worker, agents)
                if not reviewers or any(a.get("agent_status") == "working" for a in reviewers):
                    reviewers_idle_since = None
                elif reviewers_idle_since is None:
                    reviewers_idle_since = now
                if reviewers_idle_since is not None and now - reviewers_idle_since >= reviewers_idle_seconds:
                    return outcome("reviewers_idle")
                if now - idle_since >= max_idle_seconds:
                    return outcome("waiting_too_long")
        else:
            idle_since = stopped_since = reviewers_idle_since = None
        sleep(poll_seconds)


def report(result: dict[str, Any], status_file: Path | None, binary: str) -> dict[str, Any]:
    """Add the worker's own status, and its screen where the status is not enough."""
    status = None
    if status_file is not None:
        status, error = read_status(status_file)
        result["status"] = status
        if error:
            result["status_error"] = error
        else:
            result["status_file_age_seconds"] = round(time.time() - status_file.stat().st_mtime)
    if result["reason"] != "gone" and (status is None or result["reason"] == "blocked"):
        result["screen"] = read_screen(binary, result["handle"])[-SCREEN_LINES:]
    return result


def _positive(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wait_worker.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Wait until a herdr worker has really stopped, and print one JSON object.\n"
            "Unlike `herdr agent wait`, it goes on waiting while an idle worker still has\n"
            "background jobs, such as a wait on its own reviewers. Run it in the background."
        ),
        epilog=(
            "reason in the output:\n"
            + "".join(f"  {name:<17} {meaning}\n" for name, meaning in REASONS.items())
            + "\nother fields: handle, title, waited_seconds, waiting_for (if jobs still run),\n"
            "reviewers (reviewers_idle only: handle, agent and status of each);\n"
            "with --status-file: status, and status_file_age_seconds or status_error;\n"
            f"screen (last {SCREEN_LINES} lines) if blocked or if there is no status.\n"
            "\nexit status: 0 for every reason, 2 for a wrong handle or argument, 6 if herdr fails.\n"
            "\nexample:\n  wait_worker.sh w5:p9 --status-file ~/worktrees/item/docs/log.md\n"
        ),
    )
    parser.add_argument("handle", help="the worker's pane ID (as spawn_worker.sh prints it) or agent name")
    parser.add_argument(
        "--status-file", type=Path, default=None,
        help=f"file with a '## Status' section kept by the worker; its first {STATUS_LINES} lines are printed",
    )
    parser.add_argument(
        "--max-idle-minutes", type=_positive, default=90,
        help="return waiting_too_long after this long idle with a job still running (default: 90)",
    )
    parser.add_argument(
        "--reviewers-idle-minutes", type=_positive, default=10,
        help=(
            "return reviewers_idle when jobs still run but no agent in the worker's tab or folder "
            "has worked for this long (default: 10); raise it for a long job after a finished review"
        ),
    )
    parser.add_argument(
        "--settle-seconds", type=_positive, default=45,
        help="how long it must look stopped before that counts (default: 45)",
    )
    parser.add_argument("--poll-seconds", type=_positive, default=15, help="time between checks (default: 15)")
    parser.add_argument("--herdr-binary", default=handoff_launcher.HERDR_DEFAULT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = wait(
            args.handle, binary=args.herdr_binary, poll_seconds=args.poll_seconds,
            settle_seconds=args.settle_seconds, max_idle_seconds=args.max_idle_minutes * 60,
            reviewers_idle_seconds=args.reviewers_idle_minutes * 60,
        )
        status_file = args.status_file.expanduser() if args.status_file else None
        print(json.dumps(report(result, status_file, args.herdr_binary), ensure_ascii=False))
        return 0
    except handoff.HandoffError as exc:
        print(f"wait_worker: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
