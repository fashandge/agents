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

A worker that stopped because its context is full looks idle like any other.  Its
screen says so, and that is reported as a reason of its own.  Only Claude Code's
message is known here.

One wait per worker: a second one for the same worker reports ``already_waiting``
and ends, unless it is told to replace the first.  Two waits end at the same moment
and wake their caller twice.  The lock is a file per worker under
``~/.local/state/agents/wait_worker``, held while the wait runs, with a record beside
it that says which process holds it.

What a worker needs from its caller has a fixed place: the first line of its status
section, ``NEEDS: nothing`` or ``NEEDS (n): ...``, n a number that goes up with each
new request.  That line is printed as a field of its own above the status, so that a
caller who reads only the beginning of a report still meets it; if the section begins
with anything else, the field says so.

A worker that is idle with a job may need its caller before the job ends.  Its stop
does not end the wait, so the same line does: ``NEEDS (n)`` (also in its older form,
``NEEDS YOU NOW (n)``) as the first line of the status.  The wait then
ends with a reason of its own, once for each such line: which lines it has reported
is kept in a file per status file in the same folder, so that a later wait, or one
that takes over, does not report a request again that still stands there.  A line
counts as reported only when a wait prints it with a reason that has the caller act
on the status, and only once that wait can no longer be replaced: a wait that is
asked to leave, or one that ends on a full context or a dialog, uses no request up.

A caller that waits for the same worker many times would read the same status many
times, and is then tempted to cut the report short.  So the status is printed whole
only the first time.  After that, the plain lines of ``--text`` have its entries that
are new, changed or moved since the last report and the beginnings of those that are
gone, or say that nothing changed; ``--full-status`` prints all of it.  The status of
the last report is kept in a second file per status file, under the same conditions
as the requests: only a report whose reason has the caller act on the status moves it.

Nothing counts as reported that was not printed.  So no status is cut, neither the
whole one nor the changes, and the requests and the status are noted only after the
report has been written out, while the wait still holds its lock.

A worker may live on another machine, in the herdr of a host that SSH reaches (``--remote-host``).  The wait still
runs here and asks the host at every check: a connection that breaks costs one check and not the report, and what
was reported is noted in one place.  A host that does not answer for a while ends the wait with a reason of its
own, because its workers are not gone.  Pane IDs of two herdr servers can be the same, so the lock and the notes are
kept by host, and with ``--send-file`` a status file that cannot be read stops the message: a caller who forgot the
host names a file that is not here.

Without ``--send-file`` it sends nothing to the worker.  With it, this wait takes the
place of one that runs: that one may already have seen the worker idle, and would
report the turn before the message as the answer.  A wait that is asked to leave
while it sends finishes sending first, and its result says whether the message went out.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import fcntl
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import handoff_watcher


REASONS = {
    "stopped": "idle, with no background job",
    "context_full": "idle because its context is full, as its screen says; it goes on after /compact",
    "blocked": "a dialog or question is open in its pane",
    "gone": (
        "the pane has closed or its agent has exited; or, with saw, the pane holds another agent or session now, "
        "or the worker's session is in several panes or another folder: then send no message there before you have looked"
    ),
    "restarted": (
        "the worker's session runs in a new process, in the handle given here: its machine or herdr restarted and "
        "resumed it, and its background jobs, waits and timers are gone. Send it the restart message with --send-file"
    ),
    "reviewers_idle": "idle with background jobs, but none of its reviewers has worked for --reviewers-idle-minutes",
    "waiting_too_long": "idle for --max-idle-minutes, but its background jobs still run",
    "needs_you_now": (
        "idle with background jobs, and the first line of its status asks for the caller (request); "
        "reported once for each such line"
    ),
    "unreachable": (
        "the --remote-host does not answer: it has stopped, or the network is down; the worker is not gone, "
        "but nothing is known about it, and with a message nothing was sent unless sent says so"
    ),
    "already_waiting": "another wait for this worker still runs and will report (other_wait); this one did not wait, and sent nothing",
    "takeover_failed": (
        "the wait that runs was asked to leave and did not in time, but may leave yet; this one sent nothing and "
        "did not wait, so no wait may be left: run the command again"
    ),
    "replaced": "a newer wait for this worker took over, with --replace or --send-file; sent says if this one's message went out",
    "send_failed": "the message of --send-file started no turn (send_error); nothing was waited for",
}
SEND_ERRORS = {
    "agent_blocked": "a dialog is open in the pane and nothing was typed: answer the dialog, then send again",
    "agent_prompt_stalled": "the message was typed but no turn started: look at the screen before sending again",
    "timeout": "no turn was seen within the time allowed: look at the screen before sending again",
    "host_unreachable": "the connection broke while the message was sent, so it may have arrived: look at the screen before sending again",
}
# Claude Code's message.  It wraps the message itself in a narrow pane, so the rows are joined before the search.
CONTEXT_START = re.compile(r"^\s*(?:⎿\s*)?Context limit\b")
CONTEXT_FULL = re.compile(r"Context limit reached · /compact")
CONTEXT_LINES = 40
INPUT_BOX = "─" * 10
LOCK_DIR = Path.home() / ".local/state/agents/wait_worker"
REPLACE_SECONDS = 45  # longer than a wait that is asked to leave may take to finish sending its message
RECORD_SECONDS = 1
SEND_WAIT_MILLISECONDS = 10000
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
SSH_FAILED = 255  # ssh's own exit status; any other is that of the command on the host
SSH_SECONDS = 40  # longer than connecting and sending a message take together
POLL_SECONDS, REMOTE_POLL_SECONDS = 15, 30
REPORT_TRIES, REPORT_RETRY_SECONDS = 3, 10
SCREEN_LINES = 15
SCREEN_REASONS = ("blocked", "context_full", "send_failed")
MISSING_CHECKS = 3
RESTORE_SECONDS = 300  # after a restart, herdr resumes a session only once a client has attached to it again
FAILED_CHECKS = 20
HELPER_START_SECONDS = 60
HELPERS = ("codex", "codex-code-mode-host", "node_repl", "caffeinate")
SHELL_COMMAND = re.compile(r"^(?:\S*/)?(?:ba|z|da)?sh\s+-\w*c\b")
STATUS_HEADING = re.compile(r"^#{1,3}\s+Status\s*$", re.IGNORECASE)
NEXT_HEADING = re.compile(r"^#{1,3}\s")
REQUEST_MARK = "NEEDS"
# The first line of a status says what the worker needs.  It may stand behind list or emphasis marks.
NEEDS_LINE = re.compile(rf"^[\s>*_`-]*{REQUEST_MARK}\b")
# A request has a number.  "NEEDS YOU NOW (n)" is the older form of "NEEDS (n)" and is read the same.
REQUEST_LINE = re.compile(rf"^[\s>*_`-]*{REQUEST_MARK}[\s*_`]*(?:YOU\s+NOW[\s*_`]*)?\(\s*\d+\s*\)")
REQUESTS_KEPT = 50
# With these reasons the caller acts on the status that is printed, so what it shows has reached the caller.
REQUEST_REASONS = ("stopped", "needs_you_now")
NOT_STATED = "not stated: the status has no NEEDS line at its top, so what the worker asks is somewhere in the status below"
# An entry of a status: a list item, a table row, a line of a code block, a heading, or a paragraph.
ENTRY_START = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|\||#)")
GONE_CHARACTERS = 160
UNDER = "[under] "
Entry = tuple[tuple[str, ...], str]  # what an entry of a status stands under, the nearest last, and its text
# An item's folder on a host, as remote_worktree makes it.
ITEM_FOLDER = re.compile(r"(.*?/worktrees/[^/]+)/")
# Runs on the host with its own python3.  The age is by the host's clock.
READ_FILE = r"""
import json, os, sys, time
path = os.path.realpath(os.path.expanduser(sys.argv[1]))
try:
    with open(path, encoding="utf-8") as file:
        print(json.dumps({"path": path, "age": time.time() - os.stat(path).st_mtime, "text": file.read()}))
except (OSError, UnicodeDecodeError) as exc:
    print(json.dumps({"path": path, "error": str(exc)}))
"""


class HostUnreachable(handoff_launcher.AdapterError):
    """The remote host did not answer; that says nothing about the worker."""


@dataclasses.dataclass(frozen=True)
class Machine:
    """The machine whose herdr has the worker: this one, or a host that SSH reaches."""

    binary: str = handoff_launcher.HERDR_DEFAULT
    host: str | None = None

    def run(self, argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
        if self.host is None:
            return handoff_launcher._run(argv, check=check)  # noqa: SLF001
        try:
            result = subprocess.run(
                [*SSH, self.host, shlex.join(argv)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                env=handoff_launcher._process_env(), timeout=SSH_SECONDS,  # noqa: SLF001
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HostUnreachable(f"{self.host} does not answer: {exc}") from exc
        if result.returncode == SSH_FAILED:
            raise HostUnreachable(f"{self.host} does not answer: {result.stderr.strip()}")
        if check and result.returncode != 0:
            raise handoff_launcher.AdapterError(
                f"{' '.join(argv[:2])} failed on {self.host} ({result.returncode}): {result.stderr.strip()}",
            )
        return result

    def herdr(self, *arguments: str) -> dict[str, Any]:
        """Run a herdr command and return its result."""
        return handoff_launcher._herdr_result([self.binary, *arguments], run=self.run)  # noqa: SLF001


class HostFile:
    """A status file on a remote host.  It is read like a Path; its real path and its age are known after that."""

    def __init__(self, machine: Machine, path: str) -> None:
        self.machine, self.path, self.age = machine, path, 0.0

    def __str__(self) -> str:
        return f"{self.machine.host}:{self.path}"

    def read_text(self, encoding: str = "utf-8") -> str:
        result = self.machine.run(["python3", "-c", READ_FILE, self.path], check=False)
        try:
            read = json.loads(result.stdout)
        except ValueError as exc:
            raise OSError((result.stderr or result.stdout).strip() or "python3 on the host printed nothing") from exc
        if "error" in read:
            home = f"{Path.home()}/"
            hint = f"; {home} is this machine's home: quote a path that begins with ~/" if self.path.startswith(home) else ""
            raise OSError(read["error"] + hint)
        self.path, self.age = read["path"], read["age"]
        return read["text"]


StatusFile = Path | HostFile


def _age(status_file: StatusFile) -> float:
    return status_file.age if isinstance(status_file, HostFile) else time.time() - status_file.stat().st_mtime


def _note_path(kind: str, status_file: StatusFile) -> Path:
    """Return where a note about this status file is kept; the name has the host of a remote one."""
    name = str(status_file if isinstance(status_file, HostFile) else status_file.resolve())
    return LOCK_DIR / f"{kind}-{hashlib.sha256(name.encode()).hexdigest()[:16]}.json"


def list_agents(machine: Machine) -> list[dict[str, Any]]:
    """Return the agents of that machine's herdr; those of a remote host say which host it is."""
    agents = machine.herdr("agent", "list")["agents"]
    return [{**agent, "host": machine.host} for agent in agents] if machine.host else agents


def read_screen(machine: Machine, pane_id: str, source: str = "visible") -> list[str]:
    """Return the pane's non-empty lines, or [] if it cannot be read.

    ``visible`` is what the pane shows now, wrapped at its width.  ``recent-unwrapped``
    joins wrapped lines again, which a search for a message needs in a narrow pane.
    """
    result = machine.run([machine.binary, "agent", "read", pane_id, "--source", source], check=False)
    if result.returncode != 0:
        return []
    return [line.rstrip() for line in result.stdout.splitlines() if line.strip()]


def context_is_full(lines: list[str]) -> bool:
    """Say whether a stopped worker's last output is the agent's message that its context is full.

    The message counts only where nothing follows it but the input box: after a later
    prompt or answer, such as ``/compact``, it is still on the screen but no longer true.
    A row that only quotes the message does not start with it.
    """
    window = lines[-CONTEXT_LINES:]
    starts = [index for index, line in enumerate(window) if CONTEXT_START.match(line)]
    if not starts:
        return False
    rest = window[starts[-1]:]
    end = next((index for index, line in enumerate(rest) if line.lstrip().startswith(INPUT_BOX)), len(rest))
    message = " ".join(" ".join(rest[:end]).split())
    went_on = any(line.lstrip().startswith(("⏺", "❯")) for line in rest[1:end])
    return bool(CONTEXT_FULL.search(message)) and not went_on


class Replaced(Exception):
    """Another wait for the same worker asked this one to leave."""


def _signal_to_leave(pid: int) -> None:
    if pid != os.getpid():
        try:
            os.kill(pid, signal.SIGUSR1)
        except OSError:
            pass


def _holder(record_path: Path) -> dict[str, Any] | None:
    """Return the record of the wait that holds a lock, if the process that wrote it is still that process.

    Only a wait writes such a record, and a process ID alone may belong to another program by now.
    """
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        owner = {"pid": record["pid"], "started_at": record["started_at"]}
        return record if handoff_watcher.owner_process_status(owner) == "alive" else None
    except (OSError, ValueError, KeyError, TypeError, handoff.HandoffError):
        return None


def take_lock(
    worker: dict[str, Any], options: list[str], *, replace: bool = False,
    signal_to_leave: Callable[[int], None] = _signal_to_leave,
) -> tuple[Any, dict[str, Any] | None]:
    """Take the lock of this worker's one wait.

    Return the open lock file, to be kept until the wait ends, and None; or None and
    the record of the wait that holds the lock ({} if it has not written one in time).
    With ``replace`` that wait is asked to leave first; if it has not left in time, its
    record says ``asked_to_leave``, because it may leave after the caller has given up.
    The lock is on the terminal, which a worker keeps when its pane moves, and on its host.
    """
    terminal = worker.get("terminal_id") or worker["pane_id"]
    key = re.sub(r"[^\w.-]", "_", f"{worker['host']}-{terminal}" if worker.get("host") else terminal)
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    record_path = LOCK_DIR / f"{key}.json"
    lock = open(LOCK_DIR / f"{key}.lock", "a", encoding="utf-8")  # noqa: SIM115
    deadline = time.monotonic() + (REPLACE_SECONDS if replace else RECORD_SECONDS)
    asked: set[tuple[int, str]] = set()
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            holder = _holder(record_path)
            # A holder that has just taken the lock writes its record a moment later: look again until then.
            if (holder and not replace) or time.monotonic() >= deadline:
                lock.close()
                return None, {**(holder or {}), **({"asked_to_leave": True} if asked else {})}
            if holder and (holder["pid"], holder["started_at"]) not in asked:
                asked.add((holder["pid"], holder["started_at"]))
                signal_to_leave(holder["pid"])
            time.sleep(0.2)
    record = {
        **handoff_watcher.capture_owner_process(os.getpid()),
        "since": time.strftime("%Y-%m-%d %H:%M:%S"), "handle": worker["pane_id"], "options": " ".join(options),
    }
    temporary = record_path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(record), encoding="utf-8")
    os.replace(temporary, record_path)
    return lock, None


def send_message(machine: Machine, pane_id: str, text: str) -> str | None:
    """Send a message to the worker and wait until it works on it; return herdr's error code if it does not.

    A worker that is working already takes the message after its current turn.
    """
    try:
        result = machine.run(
            [machine.binary, "agent", "prompt", pane_id, text, "--wait", "--until", "working",
             "--timeout", str(SEND_WAIT_MILLISECONDS)],
            check=False,
        )
    except HostUnreachable:
        return "host_unreachable"
    if result.returncode == 0:
        return None
    for output in (result.stderr, result.stdout):
        try:
            return str(json.loads(output)["error"]["code"])
        except (ValueError, KeyError, TypeError):
            continue
    return (result.stderr or result.stdout).strip() or f"herdr exit status {result.returncode}"


def _seconds(elapsed: str) -> int:
    """Convert the elapsed time of ps, ``[[days-]hours:]minutes:seconds``."""
    days, _, rest = elapsed.rpartition("-")
    total = 0
    for part in rest.split(":"):
        total = total * 60 + int(part)
    return int(days or 0) * 86400 + total


def list_processes(machine: Machine) -> dict[int, dict[str, Any]]:
    result = machine.run(["ps", "-Ao", "pid=,ppid=,pgid=,etime=,command="])
    processes = {}
    for line in result.stdout.splitlines():
        fields = line.split(None, 4)
        if len(fields) == 5:
            pid, parent, group = map(int, fields[:3])
            processes[pid] = {
                "parent": parent, "group": group, "age": _seconds(fields[3]), "command": fields[4],
            }
    return processes


def agent_pid(machine: Machine, pane_id: str) -> int:
    info = machine.herdr("pane", "process-info", "--pane", pane_id)
    return info["process_info"]["foreground_process_group_id"]


def process_start(machine: Machine, pid: int) -> str:
    """Return the start time of a process on that machine as ``ps`` prints it; with the PID it names one process.

    A look that fails says nothing: it raises, and the wait looks again, where an empty answer would read as another
    process and so as a restart.
    """
    result = machine.run(["ps", "-o", "lstart=", "-p", str(pid)], check=False)
    started = " ".join(result.stdout.split())
    if result.returncode != 0 or not started:
        raise handoff_launcher.AdapterError(f"ps did not say when process {pid} started: {result.stderr.strip() or 'no such process'}")
    return started


def pane_exists(machine: Machine, pane_id: str) -> bool:
    """Say whether herdr still has the pane, with or without an agent in it."""
    return any(pane.get("pane_id") == pane_id for pane in machine.herdr("pane", "list").get("panes", []))


def _session(record: dict[str, Any] | None) -> str | None:
    return ((record or {}).get("agent_session") or {}).get("value")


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
    """Find the worker by pane ID or name; once its terminal is known, by that alone.

    A worker keeps its terminal when its pane moves, and its old pane ID may then name another agent.
    """
    if terminal_id:
        return next((a for a in agents if a.get("terminal_id") == terminal_id), None)
    return next((a for a in agents if handle in (a.get("pane_id"), a.get("name"))), None)


def reviewers_of(agent: dict[str, Any], agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the agents that this worker probably started: those in its tab or folder.

    From other tabs in the same folder, a Claude is usually an unrelated session, and
    an agent that shares a tab with a Claude is that session's reviewer.
    """
    claude_tabs = {a.get("tab_id") for a in agents if a.get("agent") == "claude"}
    # The caller's own pane is no reviewer.  On another host the same ID is another agent's.
    caller = None if agent.get("host") else os.environ.get("HERDR_PANE_ID")
    return [
        other for other in agents
        if other["pane_id"] not in (agent["pane_id"], caller)
        and (
            other.get("tab_id") == agent.get("tab_id")
            or (other.get("cwd") == agent.get("cwd") and other.get("tab_id") not in claude_tabs)
        )
    ]


def waits_for(agent: dict[str, Any], machine: Machine) -> str | None:
    """Say what an idle worker is waiting for, or None if it has stopped."""
    jobs = background_jobs(agent_pid(machine, agent["pane_id"]), list_processes(machine))
    if not jobs:
        return None
    return f"{len(jobs)} background job(s), the oldest for {max(job['age'] for job in jobs) // 60} minutes"


def _fence(line: str) -> tuple[str, int, str] | None:
    """Return the character of the code fence that this line begins with, its length, and what follows it."""
    stripped = line.lstrip()
    for character in "`~":
        if stripped.startswith(character * 3):
            length = len(stripped) - len(stripped.lstrip(character))
            return character, length, stripped[length:].strip()
    return None


def _after(open_fence: tuple[str, int] | None, line: str) -> tuple[tuple[str, int] | None, bool]:
    """Follow fenced code blocks line by line: return the fence that is open after this line, and whether the line is code.

    A block ends only at a fence of the same character that is at least as long and has nothing behind it, so
    a block of tildes can hold an example with backticks.
    """
    fence = _fence(line)
    if open_fence is None:
        return (fence[:2] if fence else None), fence is not None
    closes = fence is not None and fence[:1] == open_fence[:1] and fence[1] >= open_fence[1] and not fence[2]
    return (None if closes else open_fence), True


def _section_end(lines: list[str]) -> int:
    """Return where a section ends: at the next heading that is not a line of a code block.

    A comment in a fenced shell block looks like a heading.  If a fence is never closed, the first
    heading after it counts, so that an open fence does not make the rest of the file part of the section.
    """
    open_fence, heading_in_block = None, None
    for index, line in enumerate(lines):
        open_fence, code = _after(open_fence, line)
        if open_fence is None:
            heading_in_block = None
        if NEXT_HEADING.match(line):
            if not code:
                return index
            heading_in_block = index if heading_in_block is None else heading_in_block
    return heading_in_block if heading_in_block is not None else len(lines)


def read_status(path: StatusFile) -> tuple[str | None, str | None]:
    """Return the file's ``## Status`` section, whole, and, if there is none, the reason.

    It is not cut: what a report shows is noted as reported, so all of it must be shown.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read {path}: {exc}"
    start = next((i for i, line in enumerate(lines) if STATUS_HEADING.match(line)), None)
    if start is None:
        return None, f"no '## Status' heading in {path}"
    rest = lines[start + 1:]
    text = "\n".join(rest[:_section_end(rest)]).strip()
    if not text:
        return None, f"the '## Status' section in {path} is empty"
    return text, None


def needs_in(status: str | None) -> str | None:
    """Return the first line of this status section if it is the line that says what the worker needs."""
    first = status.splitlines()[0].strip() if status else ""
    return first if NEEDS_LINE.match(first) else None


def request_in(status: str | None) -> str | None:
    """Return the first line of this status section if it asks for the caller: a NEEDS line with a number."""
    first = needs_in(status)
    return first if first and REQUEST_LINE.match(first) else None


def _indent(entry: str) -> int:
    return len(entry) - len(entry.lstrip())


def status_entries(section: str) -> list[Entry]:
    """Split a status section into its entries, each with what it stands under; blank lines are left out.

    An entry begins after a blank line, at a list item, a table row or a heading, and at every line of a
    code block.  Any other line continues the entry before it: a sentence that was wrapped.  A row of a
    table stands under the table's first row, and a table ends at a blank line.  Any other entry stands
    under the entries above it that are indented less, the nearest last; lines of code neither stand
    under anything nor have anything under them.
    """
    texts: list[str] = []
    kinds: list[str] = []
    after_blanks: list[bool] = []
    open_fence, after_blank = None, True
    for line in section.splitlines():
        if not line.strip():
            after_blank = True
            continue
        open_fence, code = _after(open_fence, line)
        if code or after_blank or ENTRY_START.match(line) or kinds[-1] == "code":
            texts.append(line.rstrip())
            kinds.append("code" if code else "table" if line.lstrip().startswith("|") else "text")
            after_blanks.append(after_blank)
        else:
            texts[-1] += "\n" + line.rstrip()
        after_blank = False
    entries = []
    for index, entry in enumerate(texts):
        under: list[str] = []
        if kinds[index] == "table":
            first = index
            while first > 0 and kinds[first - 1] == "table" and not after_blanks[first]:
                first -= 1
            under = [texts[first]] if first != index else []
        elif kinds[index] == "text":
            level = _indent(entry)
            for other in range(index - 1, -1, -1):
                if level == 0:
                    break
                if kinds[other] == "text" and _indent(texts[other]) < level:
                    under.insert(0, texts[other])
                    level = _indent(texts[other])
        entries.append((tuple(under), entry))
    return entries


def compare_entries(before: list[Entry], now: list[Entry]) -> tuple[list[Entry], list[Entry]]:
    """Compare two lists of entries in their order: return those of ``now`` that are new, and those of ``before`` that are gone.

    An entry is its text together with what it stands under.  One that went from under "Pending" to
    under "Done" reads the same in both statuses, and only its place says what happened: it is in both
    lists.  So is an entry that kept its place among its like and only moved up or down.
    """
    new: list[Entry] = []
    gone: list[Entry] = []
    for kind, i1, i2, j1, j2 in difflib.SequenceMatcher(a=before, b=now, autojunk=False).get_opcodes():
        if kind != "equal":
            gone += before[i1:i2]
            new += now[j1:j2]
    return new, gone


def _status_path(status_file: StatusFile) -> Path:
    return _note_path("status", status_file)


def reported_status(status_file: StatusFile) -> dict[str, Any] | None:
    """Return when the status of this file was last reported, and its entries then."""
    try:
        kept = json.loads(_status_path(status_file).read_text(encoding="utf-8"))
        entries = [(tuple(under), entry) for under, entry in kept["entries"]]
        if isinstance(kept["at"], str) and all(
            isinstance(entry, str) and all(isinstance(above, str) for above in under) for under, entry in entries
        ):
            return {"at": kept["at"], "entries": entries}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def remember_status(status_file: StatusFile, section: str) -> None:
    """Note the status that was reported.

    If the note cannot be written, the older note goes: the next report then has the status whole.
    An older note that stayed would be compared with a status that the caller has seen in a later
    form, and an entry that was added and taken out in between would count as unchanged.
    """
    note = {"at": time.strftime("%Y-%m-%d %H:%M"), "entries": status_entries(section)}
    path = _status_path(status_file)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        LOCK_DIR.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(note, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        except OSError:
            print(
                f"wait_worker: the status that was reported could not be noted ({exc}), and the older note "
                f"{path} could not be removed: add --full-status to the next wait for this worker",
                file=sys.stderr,
            )


def status_changes(status_file: StatusFile, section: str) -> dict[str, Any] | None:
    """Compare the status section with the one last reported; None if none was reported yet."""
    before = reported_status(status_file)
    if before is None:
        return None
    entries = status_entries(section)
    new, gone = compare_entries(before["entries"], entries)
    return {
        "since": before["at"], "entries": len(entries), "file": str(status_file),
        "new_or_changed": [{"entry": entry, "under": list(under)} for under, entry in new],
        "gone": [{"entry": entry, "under": list(under)} for under, entry in gone],
    }


def _requests_path(status_file: StatusFile) -> Path:
    return _note_path("requests", status_file)


def reported_requests(status_file: StatusFile) -> list[str]:
    """Return the request lines of this status file that a wait has reported."""
    try:
        kept = json.loads(_requests_path(status_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [line for line in kept if isinstance(line, str)] if isinstance(kept, list) else []


def remember_request(status_file: StatusFile, line: str) -> None:
    """Note that this request line was reported.  A note that cannot be written costs one more report."""
    kept = [other for other in reported_requests(status_file) if other != line]
    try:
        LOCK_DIR.mkdir(parents=True, exist_ok=True)
        _requests_path(status_file).write_text(json.dumps([*kept, line][-REQUESTS_KEPT:], ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def note_requests(result: dict[str, Any], status_file: StatusFile | None) -> None:
    """Note the requests that this result shows its caller, if its reason has the caller act on the status.

    They are taken from the result itself, the line that ended the wait and the status as it is printed, not
    from the file once more: the file may have changed since.  To be called when the wait can no longer be
    replaced, still holds its lock and has written the result out: a wait that leaves prints no request, and
    must use none up, and neither must one whose output failed.
    """
    if status_file is None or result["reason"] not in REQUEST_REASONS:
        return
    for request in dict.fromkeys(filter(None, (request_in(result.get("request")), request_in(result.get("status"))))):
        remember_request(status_file, request)


def note_status(result: dict[str, Any], status_file: StatusFile | None, section: str | None) -> None:
    """Note the status section that this result shows its caller, as the one that the next report compares with.

    Under the conditions of ``note_requests``, and with the section as it was read for the result.
    """
    if status_file is not None and section is not None and result["reason"] in REQUEST_REASONS:
        remember_status(status_file, section)


def no_agent(handle: str, agents: list[dict[str, Any]]) -> handoff.HandoffError:
    live = ", ".join(f"{a['pane_id']} ({a.get('terminal_title_stripped') or a.get('agent')})" for a in agents)
    host = next((f" on {a['host']}" for a in agents if a.get("host")), "")
    return handoff.HandoffError(f"no agent in {handle}{host}; live agents: {live or 'none'}", 2)


def check_same_session(before: dict[str, Any], now: dict[str, Any]) -> None:
    """Refuse a terminal in which another agent or session has started since it was looked up.

    A session that was known and is not any more counts as another one: a new agent has none at first.
    """
    old, new = ((record.get("agent"), (record.get("agent_session") or {}).get("value")) for record in (before, now))
    if old[0] != new[0] or (old[1] and old[1] != new[1]):
        raise handoff.HandoffError(
            f"nothing was sent: {now['pane_id']} had {old[0]} with session {old[1]}, and has {new[0]} with session {new[1]} now", 2,
        )


def check_same_item(worker: dict[str, Any], status_file: HostFile) -> None:
    """Refuse a worker on a host whose folder is not in the item's folder that has the status file.

    A host that has started again may have given the pane ID to another agent.
    """
    item = ITEM_FOLDER.match(status_file.path)
    folder = worker.get("cwd") or ""
    if item and not f"{folder}/".startswith(f"{item[1]}/"):
        raise handoff.HandoffError(
            f"the agent in {worker['pane_id']} on {worker['host']} works in {folder or 'an unknown folder'}, and the status "
            f"file is in {item[1]}: is it the item's worker? Nothing was sent; `ssh {worker['host']} herdr agent list` has the agents", 2,
        )


def describe(worker: dict[str, Any], reason: str) -> dict[str, Any]:
    """Begin a result.  A worker on a host has its host and its session, by which it is found again after a restart."""
    remote = {"host": worker["host"]} if worker.get("host") else {}
    if worker.get("host") or reason == "restarted":
        remote["session"] = _session(worker)
    return {
        "handle": worker["pane_id"], **remote, "reason": reason, "meaning": REASONS[reason],
        "title": worker.get("terminal_title_stripped"),
    }


def wait(
    handle: str, *, machine: Machine = Machine(), poll_seconds: float = POLL_SECONDS,
    settle_seconds: float = 45, max_idle_seconds: float = 5400,
    reviewers_idle_seconds: float = 600, unreachable_seconds: float = 300,
    worker: dict[str, Any] | None = None, status_file: StatusFile | None = None,
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Block until the worker stops; return the reason and its last agent record.

    ``worker`` is its agent record if the caller has found it already: the wait then
    follows that terminal, and a worker that has disappeared since is ``gone``.  With
    ``status_file``, a worker that is idle with a job ends the wait when the first line
    of its status asks for the caller, as ``NEEDS (n)``, and no wait has reported that line.  The
    caller notes the line as reported once it is sure to print it (``note_requests``).

    The wait knows the worker as it was at the beginning: its agent, session ID, folder and process.  herdr
    gives a pane a new terminal when it restores it, and resumes the session in a new process.  So a worker
    whose terminal is gone is looked for by its session, and a worker whose process is another one is
    ``restarted``, if agent, session and folder are still the same.  Anything else that changed is ``gone``,
    with what was seen: somebody may have started another agent there.
    """
    started = clock()
    waiting_for: str | None = None
    idle_since = stopped_since = reviewers_idle_since = unreachable_since = missing_since = None
    reviewers: list[dict[str, Any]] = []
    missing = failed = 0
    was_unreachable = False
    # What the worker was when the wait began; its process is taken at the first check that finds it.
    known = None if worker is None else {
        "agent": worker.get("agent"), "session": _session(worker), "cwd": worker.get("cwd"), "process": None,
    }

    def outcome(reason: str) -> dict[str, Any]:
        assert worker is not None
        result = {
            **describe(worker, reason),
            "waiting_for": waiting_for if reason in ("reviewers_idle", "waiting_too_long", "needs_you_now") else None,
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
            # All that is read from the worker's machine is read here, so that a machine that fails is met in one place.
            agents = list_agents(machine)
            found = find_agent(agents, handle, worker and worker.get("terminal_id"))
            process = pane_there = None
            if found is not None:
                # The start time is asked for at every check: a PID alone can be another process by now.
                pid = agent_pid(machine, found["pane_id"])
                process = {"pid": pid, "started_at": process_start(machine, pid)}
            elif worker is not None:
                pane_there = pane_exists(machine, worker["pane_id"])
            idle = found is not None and found.get("agent_status") in ("idle", "done")
            job = waits_for(found, machine) if idle else None
            settled = idle and job is None and stopped_since is not None and clock() - stopped_since >= settle_seconds
            end_of_screen = (
                read_screen(machine, found["pane_id"], "recent-unwrapped") or read_screen(machine, found["pane_id"])
            ) if settled else []
            request = request_in(read_status(status_file)[0]) if job is not None and status_file is not None else None
            failed, unreachable_since = 0, None
        except HostUnreachable:
            if worker is None:
                raise
            unreachable_since = clock() if unreachable_since is None else unreachable_since
            was_unreachable = True
            if clock() - unreachable_since >= unreachable_seconds:
                return outcome("unreachable")
            stopped_since = None  # nobody saw whether it worked meanwhile
            sleep(poll_seconds)
            continue
        except handoff_launcher.AdapterError:
            # A herdr hiccup says nothing about the worker, so keep waiting for a while.
            failed += 1
            if worker is None or failed >= FAILED_CHECKS:
                raise
            sleep(poll_seconds)
            continue
        if found is None:
            if worker is None:
                raise no_agent(handle, agents)
            assert known is not None
            elsewhere = [a for a in agents if known["session"] and _session(a) == known["session"]]
            if len(elsewhere) == 1 and elsewhere[0].get("cwd") == known["cwd"] and elsewhere[0].get("agent") == known["agent"]:
                worker = elsewhere[0]
                return outcome("restarted")
            if elsewhere:
                panes = ", ".join(f"{a['pane_id']} ({a.get('agent')}, {a.get('cwd')})" for a in elsewhere)
                return {**outcome("gone"), "saw": f"the worker's terminal is gone, and its session {known['session']} is in {panes}"}
            missing += 1
            missing_since = clock() if missing_since is None else missing_since
            # A pane that is still there without its agent, or a machine that did not answer for a while, may be in a
            # restore: herdr resumes the session when a client has attached again.
            patient = known["session"] is not None and (was_unreachable or pane_there)
            if missing >= MISSING_CHECKS and (not patient or clock() - missing_since >= RESTORE_SECONDS):
                return outcome("gone")
            sleep(poll_seconds)
            continue
        if known is None:
            known = {"agent": found.get("agent"), "session": _session(found), "cwd": found.get("cwd"), "process": process}
        elif known["process"] is None:
            known["process"] = process
        elif process != known["process"]:
            worker = found
            same = known["session"] and (found.get("agent"), _session(found), found.get("cwd")) == (known["agent"], known["session"], known["cwd"])
            copies = [a["pane_id"] for a in agents if known["session"] and _session(a) == known["session"]]
            if same and len(copies) > 1:
                return {**outcome("gone"), "saw": f"the pane has another process now, and the worker's session {known['session']} is in several panes: {', '.join(copies)}"}
            if same:
                return outcome("restarted")
            return {
                **outcome("gone"),
                "saw": f"the pane has another process now: {found.get('agent')} with session {_session(found)} in "
                       f"{found.get('cwd')}; the worker was {known['agent']} with session {known['session']} in {known['cwd']}",
            }
        elif known["session"] and (found.get("agent"), _session(found)) != (known["agent"], known["session"]):
            # The same process, and another agent or conversation in it: after /clear, say.  Not the worker any more.
            worker = found
            return {
                **outcome("gone"),
                "saw": f"the pane's process is the same, but it holds {found.get('agent')} with session {_session(found)} now; "
                       f"the worker was {known['agent']} with session {known['session']}",
            }
        if known["session"] is None:
            known["session"] = _session(found)  # a new agent has none until its first turn
        worker, missing, missing_since, now = found, 0, None, clock()
        if worker.get("agent_status") == "blocked":
            return outcome("blocked")
        if idle:
            idle_since = now if idle_since is None else idle_since
            waiting_for = job
            if waiting_for is None:
                # Between a finished job and the turn it starts, a worker looks stopped.
                stopped_since = now if stopped_since is None else stopped_since
                if settled:
                    return outcome("context_full" if context_is_full(end_of_screen) else "stopped")
            else:
                stopped_since = None
                if request is not None and request not in reported_requests(status_file):
                    return {**outcome("needs_you_now"), "request": request}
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


def report_and_section(
    result: dict[str, Any], status_file: StatusFile | None, machine: Machine,
) -> tuple[dict[str, Any], str | None]:
    """Add the worker's own status, and its screen where the status is not enough; return the whole section too.

    The file is read once: the status that is printed, the line that says what the worker needs, and
    what changed since the last report all come from that one read, and so does what ``note_status`` keeps.
    """
    section = None
    if status_file is not None:
        section, error = read_status(status_file)
        result["status"] = section
        if error:
            result["status_error"] = error
        else:
            result["status_file_age_seconds"] = round(_age(status_file))
            # The line that ended the wait stays; the file may have changed since.
            result["request"] = result.get("request") or needs_in(section)
            changes = status_changes(status_file, section)
            if changes is not None:
                result["status_changes"] = changes
    if result["reason"] != "gone" and (section is None or result["reason"] in SCREEN_REASONS):
        result["screen"] = read_screen(machine, result["handle"])[-SCREEN_LINES:]
    return result, section


def report(result: dict[str, Any], status_file: StatusFile | None, machine: Machine) -> dict[str, Any]:
    """Add the worker's own status, and its screen where the status is not enough."""
    return report_and_section(result, status_file, machine)[0]


def report_or_unreachable(
    result: dict[str, Any], status_file: StatusFile | None, machine: Machine, sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, Any], str | None]:
    """Make the report; if the host has dropped since the wait ended, and stays away, say that instead.

    A result without the status that it promises would read as a worker with nothing to say.
    """
    for tries_left in reversed(range(REPORT_TRIES)):
        try:
            return report_and_section(dict(result), status_file, machine)
        except HostUnreachable as exc:
            if not tries_left:
                gone = {**result, "reason": "unreachable", "meaning": REASONS["unreachable"], "status_error": str(exc)}
                gone.pop("request", None)
                return gone, None
            sleep(REPORT_RETRY_SECONDS)
    raise AssertionError("unreachable code")


def _changes_as_text(changes: dict[str, Any]) -> list[str]:
    """Lay out what changed in a status since the last report: new entries whole, the beginnings of those gone.

    The new entries are not cut, however many they are: they are noted as reported.
    """
    new, gone = changes["new_or_changed"], changes["gone"]
    whole = f"{changes['entries']} entries in {changes['file']}; --full-status prints them"
    if not new and not gone:
        return [f"status: unchanged since the report of {changes['since']} ({whole})"]
    lines = [
        f"status: {len(new)} entries new, changed or moved and {len(gone)} gone since the report of {changes['since']}; "
        f"the rest is as it was ({whole})"
    ]
    if new:
        lines.append(f"new, changed or moved ({UNDER}marks what the entries below it stand under):")
        open_path: list[str] = []  # what the entry printed last stands under, and that entry
        for item in new:
            under = item["under"]
            common = next((n for n, (a, b) in enumerate(zip(under, open_path)) if a != b), min(len(under), len(open_path)))
            lines += [UNDER + above for above in under[common:]]
            lines.append(item["entry"])
            open_path = [*under, item["entry"]]
    if gone:
        cut = [" ".join(item["entry"].split()) for item in gone]
        lines += [
            f"gone or reworded (the first {GONE_CHARACTERS} characters of each):",
            *(entry if len(entry) <= GONE_CHARACTERS else entry[:GONE_CHARACTERS] + " …" for entry in cut),
        ]
    return lines


def as_text(result: dict[str, Any], *, full_status: bool = False) -> str:
    """Lay the result out as plain lines, with the status and the screen as they are.

    What the worker needs comes third, before everything else.  A status that was reported before is
    printed as what changed since, unless ``full_status`` is set.
    """
    lines = [
        f"reason: {result['reason']} ({result['meaning']})",
        f"worker: {result['host'] + ' ' if result.get('host') else ''}{result['handle']} {result.get('title') or ''}".rstrip(),
    ]
    if result.get("status"):
        lines.append(f"request: {result.get('request') or NOT_STATED}")
    elif result.get("request"):
        lines.append(f"request: {result['request']}")
    for key in ("session", "saw", "sent", "queued", "send_error", "waited_seconds", "waiting_for", "status_file_age_seconds", "status_error"):
        if result.get(key) is not None:
            lines.append(f"{key}: {result[key]}")
    if result.get("reviewers"):
        lines.append("reviewers: " + "; ".join(f"{r['handle']} {r['agent']} {r['status']}" for r in result["reviewers"]))
    if result.get("other_wait"):
        lines.append("other_wait: " + ", ".join(f"{key} {value}" for key, value in result["other_wait"].items()))
    if result.get("status") and result.get("status_changes") and not full_status:
        lines += _changes_as_text(result["status_changes"])
    elif result.get("status"):
        lines += ["status:", result["status"]]
    if result.get("screen"):
        lines += ["screen:", *result["screen"]]
    return "\n".join(lines)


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
            "background jobs, such as a wait on its own reviewers. Run it in the background.\n"
            "One wait per worker: while one runs, a second reports already_waiting and ends."
        ),
        epilog=(
            "reason in the output:\n"
            + "".join(f"  {name:<17} {meaning}\n" for name, meaning in REASONS.items())
            + "\nsend_error with send_failed:\n"
            + "".join(f"  {name:<21} {meaning}\n" for name, meaning in SEND_ERRORS.items())
            + "\nother fields: handle, title, waited_seconds, waiting_for (if jobs still run),\n"
            "reviewers (reviewers_idle only: handle, agent and status of each);\n"
            "with --remote-host: host, and session, the ID of the agent's session, which finds the worker again after the\n"
            "host has started anew; keep it. With --send-file the worker's folder must be in the ~/worktrees/<item>/ that has\n"
            "the status file, if that has one, or nothing is sent (exit status 2);\n"
            "other_wait (already_waiting and takeover_failed: pid, since, handle and options of the wait that runs);\n"
            "with --send-file: sent (also with replaced and gone); send_error with send_failed; queued if the worker was in a turn when the\n"
            "message was sent: the message then waits behind that turn, herdr cannot tell when its own turn\n"
            "starts, and the status may be from the turn before it;\n"
            "with --status-file: status, and status_file_age_seconds or status_error;\n"
            f"request: the first line of the status if it begins with {REQUEST_MARK}, which is where a worker says\n"
            "what it needs from its caller; with needs_you_now the line that ended the wait. --text prints it\n"
            "third, and says so if the status has no such line: then what the worker asks stands somewhere in it;\n"
            "status_changes, once a status of that file was reported: since (the time of that report),\n"
            "new_or_changed and gone (each with entry, and under: the entries above it that it is nested in, or its\n"
            "table's first row), both in the order of the status. An entry is compared together with what it\n"
            "stands under, so one that moved is in both. entries and file. An entry is a list item, a table row,\n"
            "a line of a code block or a paragraph. --text then\n"
            f"prints these in place of the status, the gone ones cut to {GONE_CHARACTERS} characters, or\n"
            "'status: unchanged since ...'; --full-status prints the whole status as the first report did.\n"
            f"Only a report with the reason {' or '.join(REQUEST_REASONS)} counts as the last report: with the others the\n"
            "caller does not act on the status, so the next report shows the same changes again. Requests and\n"
            "status are noted as reported only after the report was written to standard output;\n"
            f"screen (last {SCREEN_LINES} lines) if {', '.join(SCREEN_REASONS)}, or if there is no status.\n"
            "\nexit status: 0 for every reason, 2 for a wrong handle or argument, 6 if herdr fails\n"
            "(a --remote-host that does not answer is a reason, not a failure).\n"
            "\nexamples:\n"
            "  wait_worker.sh w5:p9 --status-file ~/worktrees/item/docs/log.md --text\n"
            "  wait_worker.sh w5:p9 --status-file ~/worktrees/item/docs/log.md --text --send-file - <<'EOF'\n"
            "  Item 2 is merged. Bring your branch up to main and go on.\n"
            "  EOF\n"
            "  wait_worker.sh w5:p9 --remote-host oci-box --status-file '~/worktrees/item/repo/docs/log.md' --text\n"
        ),
    )
    parser.add_argument("handle", help="the worker's pane ID (as spawn_worker.sh prints it) or agent name")
    parser.add_argument(
        "--remote-host", default=None, metavar="HOST",
        help=(
            "SSH host or alias whose herdr has the worker (as with spawn_worker.sh); handle and --status-file are then "
            "that machine's. It is asked at every check and never started or kept awake"
        ),
    )
    parser.add_argument(
        "--unreachable-minutes", type=_positive, default=5,
        help="with --remote-host: return unreachable when the host has not answered for this long (default: 5)",
    )
    parser.add_argument(
        "--status-file", default=None,
        help=(
            "file with a '## Status' section kept by the worker; it is printed whole, "
            "and from the second report on only what changed (see status_changes below). "
            f"The worker says what it needs in the section's first line: '{REQUEST_MARK}: nothing', or "
            f"'{REQUEST_MARK} (n): <what>', n a number that goes up with each new request; it is printed as request. "
            f"While the worker is idle with a job, a first line '{REQUEST_MARK} (n)' ends the wait with "
            f"needs_you_now, once for each such line ('{REQUEST_MARK} YOU NOW (n)', the older form, is read the same). "
            "With --remote-host an absolute path there, or a quoted one that begins with ~/. With --send-file it must be "
            "readable, or nothing is sent"
        ),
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
    parser.add_argument(
        "--poll-seconds", type=_positive, default=None,
        help=f"time between checks (default: {POLL_SECONDS}, with --remote-host {REMOTE_POLL_SECONDS})",
    )
    parser.add_argument(
        "--send-file", default=None, metavar="FILE",
        help=(
            "first send the worker the message in FILE (- reads standard input) and make sure it works on it, "
            "then wait; takes over from a wait that still runs for this worker, like --replace; "
            "herdr replaces text that somebody typed in the worker's input line and did not send"
        ),
    )
    parser.add_argument(
        "--replace", action="store_true",
        help="take over from a wait that still runs for this worker, for example to wait with other limits",
    )
    parser.add_argument("--text", action="store_true", help="print plain lines instead of JSON: the status as it is, or what changed in it since the last report")
    parser.add_argument(
        "--full-status", action="store_true",
        help=(
            "with --text: print the status whole, also when it was reported before. Use it when you no longer "
            "hold the last report, as in a new session or after a compaction"
        ),
    )
    parser.add_argument("--herdr-binary", default=handoff_launcher.HERDR_DEFAULT)
    return parser


def read_message(source: str) -> str:
    """Read the message of --send-file before anything is sent."""
    try:
        text = sys.stdin.read() if source == "-" else Path(source).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise handoff.HandoffError(
            f"cannot read the message: {exc}. --send-file takes a file path, or - for standard input", 2,
        ) from exc
    if not text.strip():
        raise handoff.HandoffError("the message of --send-file is empty; nothing was sent", 2)
    return text.strip()


def main(argv: list[str] | None = None) -> int:
    options = sys.argv[1:] if argv is None else argv
    args = build_parser().parse_args(argv)
    machine = Machine(args.herdr_binary, args.remote_host)
    status_file: StatusFile | None = None
    if args.status_file:
        status_file = HostFile(machine, args.status_file) if machine.host else Path(args.status_file).expanduser()
    poll_seconds = args.poll_seconds or (REMOTE_POLL_SECONDS if machine.host else POLL_SECONDS)

    def finish(result: dict[str, Any], *, with_report: bool = True) -> int:
        if with_report:
            try:
                result = report(result, status_file, machine)
            except HostUnreachable as exc:
                result = {**result, "status_error": str(exc)}
        print(as_text(result, full_status=args.full_status) if args.text else json.dumps(result, ensure_ascii=False))
        sys.stdout.flush()  # so that a report that cannot be written fails here, before anything is noted
        return 0

    # Until its message is out, a wait that is asked to leave only notes it: the message must not be lost half-sent.
    leaving = {"later": True, "asked": False}

    def leave(signum: int, frame: Any) -> None:
        if not leaving["later"]:
            raise Replaced
        leaving["asked"] = True

    signal.signal(signal.SIGUSR1, leave)
    worker = None
    sent: dict[str, Any] = {}
    try:
        if machine.host is not None:
            handoff_launcher._remote_host(machine.host)  # noqa: SLF001
        message = read_message(args.send_file) if args.send_file else None
        if message is not None and status_file is not None:
            # Before the lock, so that a refusal does not end a wait that runs.
            try:
                status_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise handoff.HandoffError(
                    f"nothing was sent, because the status file {status_file} cannot be read: {exc}. If the worker is on another "
                    "machine, name it with --remote-host; if it has no status file yet, leave --status-file out", 2,
                ) from exc
        agents = list_agents(machine)
        worker = find_agent(agents, args.handle, None)
        if worker is None:
            raise no_agent(args.handle, agents)
        if message is not None and isinstance(status_file, HostFile):
            check_same_item(worker, status_file)
        # A wait that runs may have seen the worker idle already, so a message is sent only by the wait that goes on.
        lock, other = take_lock(worker, options, replace=args.replace or message is not None)
        if lock is None:
            if message is not None:
                sent = {"sent": False}
            # A wait that was asked to leave may do so after this one has given up: then nobody waits.
            reason = "takeover_failed" if other.get("asked_to_leave") else "already_waiting"
            return finish({**describe(worker, reason), **sent, "other_wait": other}, with_report=False)
        with lock:
            if message is not None:
                # Taking the lock took time.  The pane ID from before may name another agent by now, so the
                # message goes only to the terminal that was found, where it is now.
                now = find_agent(list_agents(machine), args.handle, worker.get("terminal_id"))
                if now is None:
                    return finish({**describe(worker, "gone"), "sent": False}, with_report=False)
                check_same_session(worker, now)
                if isinstance(status_file, HostFile):
                    check_same_item(now, status_file)
                error = send_message(machine, now["pane_id"], message)
                if error:
                    return finish({**describe(now, "send_failed"), "sent": False, "send_error": error})
                sent = {"sent": True, **({"queued": True} if now.get("agent_status") == "working" else {})}
            leaving["later"] = False
            if leaving["asked"]:
                raise Replaced
            result = wait(
                args.handle, machine=machine, poll_seconds=poll_seconds,
                settle_seconds=args.settle_seconds, max_idle_seconds=args.max_idle_minutes * 60,
                reviewers_idle_seconds=args.reviewers_idle_minutes * 60,
                unreachable_seconds=args.unreachable_minutes * 60, worker=worker, status_file=status_file,
            )
            # From here on this wait reports what it saw; a wait that replaces it gets the lock when it ends.
            signal.signal(signal.SIGUSR1, signal.SIG_IGN)
            # So the report is made and written out, and its requests and its status are noted, before the lock
            # goes to the next wait.  A report that cannot be written notes nothing: the next wait shows it again.
            result, section = {**result, **sent}, None
            if result["reason"] != "unreachable":
                result, section = report_or_unreachable(result, status_file, machine)
            finish(result, with_report=False)
            note_requests(result, status_file)
            note_status(result, status_file, section)
        return 0
    except HostUnreachable as exc:
        found = worker or {"pane_id": args.handle, "host": machine.host}
        asked = {"sent": False} if args.send_file and not sent else sent
        return finish({**describe(found, "unreachable"), **asked, "status_error": str(exc)}, with_report=False)
    except Replaced:
        return finish({**describe(worker, "replaced"), **sent}, with_report=False) if worker else 0
    except handoff.HandoffError as exc:
        print(f"wait_worker: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
