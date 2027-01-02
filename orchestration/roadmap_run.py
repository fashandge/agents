"""Keep one orchestrator for a roadmap run, and wake it when its session was resumed in a new process.

A roadmap run has one session that orchestrates it, in a herdr pane.  When the computer or herdr restarts, herdr
resumes that session in a new process: its conversation is there, its background commands and timers are not, and
nothing starts a turn in it.  This command keeps a record of who holds a run, and ``wake`` types one line into the
holder's pane when it finds the holder's session in a process other than the recorded one.

**The holder is one process**, not a session ID: the session's ID, its pane, and the agent's process as PID and
start time.  Two processes that resumed the same conversation are two candidates, and only one can hold the run.
Whether the recorded process still exists is asked by PID and start time; when that cannot be told, it is never
taken for dead.  Any agent in herdr can hold a run; ``wake`` types into a Claude Code session only.

A record is one JSON file for each run under ``<state>/roadmap_run``, where ``<state>`` is ``~/.local/state/agents``
or what ``AGENTS_STATE_DIR`` names.  Every change is made under a lock file and written by rename.

``wake`` is made to be run by a timer, every few minutes, and to do nothing most of the time.  What it types, it
types once: a note ``sending`` with a token is written before the line, and an outcome that is not clear (the
command died, herdr answered with a timeout) is settled from the session's transcript, which has the token or has
it not.  It types only into an agent that is idle with an empty input line, both read again right before the
typing.  Where the holder's session is in no pane, it resumes it once, in a tab that it makes itself, and only
when the server is another one than at the claim and herdr's own resume has had its chance: a shell that is there
may hold a line that the user has half typed, and a session that the user ended is not started again.  Whatever
it cannot settle it leaves alone, and one message through Discord tells the user.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from agents.orchestration import compact_session
from agents.orchestration import context_size
from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import roadmap_closures
from agents.orchestration import handoff_watcher
from agents.orchestration import item_cleanup_host
from agents.orchestration import wait_worker


STATE_ENV = "AGENTS_STATE_DIR"
FOLDER = "roadmap_run"
VERSION = 1
LINE_LIMIT = compact_session.LINE_LIMIT
TAKE_OVER_SECONDS = 300  # a server this old has resumed what it was going to resume
CLIENT_SECONDS = 60  # herdr resumes its agents when a client attaches; this long after, it has
RESUME_SECONDS = 300  # a session that this command resumed is in a pane by then, or it failed
UNCLAIMED_SECONDS = 900  # a session that was woken has claimed its run by then, or the user is told
DRAFT_SECONDS = 600  # a draft in the input line is the user's; after this long the user is told
LOG_TAIL = 2_000_000
CLIENT_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z\s.*\bclient connected\b")
RESUME_COMMANDS = {"claude": "claude --resume {session}"}
HOLDERS = {
    "you": "this process holds the run",
    "you, resumed": (
        "this session held the run in a process that is gone: it was resumed, and its background commands and timers "
        "are gone. Claim the run before anything else, then do \"After a restart\""
    ),
    "another process": "another process holds the run: do nothing as its orchestrator, and tell the user its tab",
    "nobody": "no session holds this run: claim it",
}
ACTIONS = {
    "nothing: the holder is alive": "the recorded process exists",
    "nothing: the holder's state is unknown": "whether the recorded process exists could not be told; never taken for dead",
    "nothing: another server": "the record belongs to another herdr server than the one this command talks to",
    "nothing: woken already": "the wake-up line is in the session; it has not claimed the run yet",
    "nothing: the session works": "it is in a turn; the next call looks again",
    "nothing: no client yet": "herdr resumes its agents when it is opened; nobody has opened it since the server started",
    "nothing: ended under the same server": "the holder's session is in no pane and herdr was not restarted: the user ended it",
    "nothing: resumed, not there yet": "this command resumed the session a moment ago; the next call looks again",
    "nothing: a draft in the input line": "text that was not sent stands in the session's input line; nothing is typed over it",
    "nothing: the pane changed": "between the note and the typing the pane held another session, process or text",
    "woken": "the wake-up line was typed into the holder's pane",
    "typed, not confirmed": "the line was typed and herdr saw no turn start; the next call reads the transcript",
    "resumed in a new tab": "the holder's session was in no pane after a restart of herdr; it was resumed once, in a new tab",
    "told the user": "something that this command does not settle; one Discord message was sent",
    "nothing: the user was told": "something that this command does not settle; its one message went out earlier",
    "would tell the user": "something that this command does not settle; with --no-notify or --dry-run no message is sent",
}


def refuse(message: str) -> handoff.HandoffError:
    return handoff.HandoffError(message, 2)


def state_dir() -> Path:
    return Path(os.environ.get(STATE_ENV) or Path.home() / ".local/state/agents") / FOLDER


def record_path(roadmap: Path) -> Path:
    """One record for each roadmap file, named so that a person can find it."""
    whole = str(roadmap)
    return state_dir() / f"{roadmap.parent.name}-{hashlib.sha256(whole.encode()).hexdigest()[:8]}.json"


def resolved(roadmap: str) -> Path:
    """The roadmap's path as the file system spells it: two spellings of one file must not make two records."""
    path = Path(roadmap).expanduser().resolve()
    if not path.is_file():
        raise refuse(f"no roadmap file at {path}: give the path of the run's roadmap")
    try:
        return Path(item_cleanup_host.canonical(str(path)))
    except item_cleanup_host.Unknown as exc:
        raise refuse(str(exc)) from exc


def stamp(seconds: float) -> str:
    return datetime.datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")


def boot_time() -> float | None:
    """When this computer started, or None if it cannot be told."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
            found = re.search(r"\bsec\s*=\s*(\d+)", out)
            return float(found[1]) if found else None
        for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def process_started(owner: dict[str, Any]) -> float | None:
    """The start of a process as a time, from the text that ``ps`` gave for it."""
    try:
        return time.mktime(time.strptime(" ".join(str(owner["started_at"]).split()), "%a %b %d %H:%M:%S %Y"))
    except (KeyError, ValueError, OverflowError):
        return None


@dataclasses.dataclass
class World:
    """Everything that the command asks of herdr, the processes, the files and Discord; a test gives its own."""

    binary: str = handoff_launcher.HERDR_DEFAULT
    now: Callable[[], float] = time.time

    @property
    def machine(self) -> wait_worker.Machine:
        return wait_worker.Machine(self.binary)

    def server(self) -> dict[str, Any] | None:
        """The socket of the herdr server that this command talks to, and when it was made; None if none runs."""
        result = self.machine.run([self.binary, "status", "server"], check=False)
        fields = dict(line.strip().split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
        if fields.get("status") != "running" or not fields.get("socket"):
            return None
        try:
            return {"socket": fields["socket"], "socket_made": os.stat(fields["socket"]).st_mtime}
        except OSError:
            return None

    def agents(self) -> list[dict[str, Any]]:
        return wait_worker.list_agents(self.machine)

    def process_of(self, pane_id: str) -> dict[str, Any]:
        """The agent's process in a pane, as PID and start time."""
        return handoff_watcher.capture_owner_process(wait_worker.agent_pid(self.machine, pane_id))

    def process_status(self, owner: dict[str, Any]) -> str:
        return handoff_watcher.owner_process_status(owner)

    def ancestors(self) -> list[int]:
        """The PIDs above this command, nearest first."""
        processes = wait_worker.list_processes(self.machine)
        found, pid = [], os.getppid()
        while pid > 1 and pid not in found:
            found.append(pid)
            pid = processes.get(pid, {}).get("parent", 0)
        return found

    def tab_label(self, tab_id: str) -> str | None:
        try:
            return (self.machine.herdr("tab", "get", tab_id).get("tab") or {}).get("label")
        except handoff_launcher.AdapterError:
            return None

    def screen(self, pane_id: str) -> list[str]:
        return wait_worker.read_screen(self.machine, pane_id)

    def send(self, pane_id: str, text: str) -> str | None:
        return wait_worker.send_message(self.machine, pane_id, text)

    def client_connected(self, server: dict[str, Any]) -> float | None:
        """When a client first connected to this server, from the server's log beside its socket; None if none has.

        Raises OSError if the log cannot be read: then nobody knows whether herdr has resumed its agents.
        """
        log = Path(server["socket"]).parent / "herdr-server.log"
        with log.open("rb") as lines:
            lines.seek(max(0, log.stat().st_size - LOG_TAIL))
            text = lines.read().decode("utf-8", "replace")
        for line in text.splitlines():
            found = CLIENT_LINE.match(line)
            if found:
                at = datetime.datetime.fromisoformat(found[1]).replace(tzinfo=datetime.timezone.utc).timestamp()
                # Only a client of this server counts: one that connected before this socket was made was the last server's.
                if at >= server["socket_made"]:
                    return at
        return None

    def transcript_size(self, session: str) -> int:
        """How long the session's transcript is now.  Raises HandoffError without a transcript."""
        return context_size.transcript_of(session).stat().st_size

    def transcript_has(self, session: str, token: str, since: int = 0) -> bool:
        """Whether the session's transcript has the token of a wake-up line, anywhere after the byte ``since``.

        All of it is read from there on, however much the session has written since: a line that arrived must
        never be taken for one that did not.  Raises HandoffError without a transcript.
        """
        transcript = context_size.transcript_of(session)
        wanted, tail = token.encode(), b""
        with transcript.open("rb") as lines:
            lines.seek(max(0, since - len(wanted)))
            while True:
                block = lines.read(1 << 20)
                if not block:
                    return False
                if wanted in tail + block:
                    return True
                tail = block[-len(wanted):]

    def new_tab(self, label: str, cwd: str, workspace: str, command: str) -> str:
        return handoff_launcher.HerdrAdapter(self.binary).launch(label, Path(cwd), command, workspace)

    def notify(self, message: str) -> None:
        from agents import openclaw  # noqa: PLC0415  (only a message needs it, and it reads a login)

        openclaw.send_discord(message)


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold the lock of one record while it is read and written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read(path: Path) -> dict[str, Any] | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise handoff.HandoffError(f"the record {path} cannot be read: {exc}. Nothing was changed", 6) from exc
    if not isinstance(record, dict) or record.get("version") != VERSION or "holder" not in record:
        raise handoff.HandoffError(f"the record {path} is not one of this command's (version {VERSION}). Nothing was changed", 6)
    return record


def write(path: Path, record: dict[str, Any]) -> None:
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def caller(world: World) -> dict[str, Any]:
    """Say which agent process runs this command: the session in this pane, if this command runs below it."""
    pane_id = os.environ.get("HERDR_PANE_ID")
    if not pane_id:
        raise refuse("this does not run inside a herdr pane (HERDR_PANE_ID is not set): only the run's own session claims, checks or releases it")
    server = world.server()
    if server is None:
        raise handoff.HandoffError("herdr's server does not answer (herdr status server): nothing was changed", 6)
    agent = next((a for a in world.agents() if a.get("pane_id") == pane_id), None)
    session = ((agent or {}).get("agent_session") or {}).get("value")
    if agent is None or not session:
        raise refuse(
            f"herdr knows no agent session in {pane_id}: a session has an ID after its first turn. "
            "Run this from inside the session that orchestrates"
        )
    process = world.process_of(pane_id)
    if process["pid"] not in world.ancestors():
        raise refuse(
            f"this command does not run below the agent in {pane_id} (PID {process['pid']}): "
            "only the session itself claims, checks or releases its run"
        )
    return {
        "session": session, "agent": agent.get("agent"), "pane_id": pane_id, "terminal_id": agent.get("terminal_id"),
        "tab_id": agent.get("tab_id"), "tab_label": world.tab_label(agent.get("tab_id") or ""),
        "workspace_id": agent.get("workspace_id"), "cwd": agent.get("cwd"), "process": process, "server": server,
    }


def same_process(one: dict[str, Any], other: dict[str, Any]) -> bool:
    return one.get("pid") == other.get("pid") and one.get("started_at") == other.get("started_at")


def where(holder: dict[str, Any]) -> str:
    return f"tab {holder.get('tab_label') or holder.get('tab_id')} (pane {holder.get('pane_id')}, session {holder.get('session')})"


def holding(me: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in me.items() if key != "server"}


def claim(roadmap: Path, *, take_over: bool = False, world: World | None = None) -> dict[str, Any]:
    """Make the calling process the run's holder, or refuse and say who holds it."""
    world = world or World()
    me = caller(world)
    path = record_path(roadmap)
    with locked(path):
        record = read(path)
        if record is None:
            how = "claimed"
            earlier: list[dict[str, Any]] = []
        else:
            holder = record["holder"]
            status = world.process_status(holder["process"])
            earlier = [*record.get("earlier", []), {**holder, "until": stamp(world.now())}]
            if same_process(holder["process"], me["process"]):
                how, earlier = "already yours", record.get("earlier", [])
            elif holder["session"] == me["session"] and status == "dead" and not take_over:
                how = "taken up again after a resume"
            elif holder["session"] == me["session"]:
                raise refuse(
                    f"another process of this same session holds the run in {where(holder)}, and it is {status}: "
                    "a conversation that was resumed twice has one holder. Do nothing as orchestrator here"
                )
            elif not take_over:
                raise refuse(
                    f"the run is held by {where(holder)}, whose process is {status}. Do nothing as its orchestrator, and "
                    "tell the user that tab. Only if the user has told you to take the run over: claim --take-over"
                )
            else:
                faults = []
                if status != "dead":
                    faults.append(f"the holder's process is {status}, not dead")
                if record["server"]["socket"] != me["server"]["socket"]:
                    faults.append(f"the holder lives in another herdr server ({record['server']['socket']})")
                elif any(((a.get("agent_session") or {}).get("value")) == holder["session"] for a in world.agents()):
                    faults.append("the holder's session is in a pane again: it was resumed")
                elif me["pane_id"] != holder["pane_id"] and world.now() - me["server"]["socket_made"] < TAKE_OVER_SECONDS:
                    wait = int(TAKE_OVER_SECONDS - (world.now() - me["server"]["socket_made"]))
                    faults.append(
                        f"herdr's server started less than {TAKE_OVER_SECONDS // 60} minutes ago and may still resume the "
                        f"holder's session: try again in {wait} seconds"
                    )
                if faults:
                    raise refuse(
                        f"the run is not taken over from {where(holder)}: " + "; ".join(faults)
                        + ". If the holder is there, the user talks to it in its tab, or closes it first"
                    )
                how = "taken over"
        new = {
            "version": VERSION, "roadmap": str(roadmap), "holder": holding(me), "server": me["server"],
            "claimed_at": stamp(world.now()), "earlier": earlier,
        }
        write(path, new)
    result = {"done": how, "roadmap": str(roadmap), "holder": holding(me), "record": str(path)}
    if record is not None:
        # Whether the other sessions of this herdr restarted too: a new server resumed every one of them.
        before = record["server"]
        if before["socket"] != me["server"]["socket"]:
            result["herdr_server"] = f"another server ({me['server']['socket']}): the run was held in {before['socket']}"
        elif me["server"]["socket_made"] > before["socket_made"]:
            result["herdr_server"] = (
                f"another one: herdr's server started again at {stamp(me['server']['socket_made'])}, so every session in it "
                "was resumed in a new process: the workers get the restart message"
            )
        else:
            result["herdr_server"] = "the same: the other sessions in it did not restart, and their jobs still run: no restart message"
    return result


def check(roadmap: Path, *, world: World | None = None) -> dict[str, Any]:
    """Say whether the calling process holds the run; change nothing."""
    world = world or World()
    me = caller(world)
    record = read(record_path(roadmap))
    if record is None:
        return {"holder": "nobody", "meaning": HOLDERS["nobody"], "roadmap": str(roadmap)}
    holder = record["holder"]
    status = world.process_status(holder["process"])
    if same_process(holder["process"], me["process"]):
        kind = "you"
    elif holder["session"] == me["session"] and status == "dead":
        kind = "you, resumed"
    else:
        kind = "another process"
    return {
        "holder": kind, "meaning": HOLDERS[kind], "roadmap": str(roadmap), "tab": holder.get("tab_label"),
        "pane": holder.get("pane_id"), "session": holder.get("session"), "process": status,
        "claimed_at": record.get("claimed_at"),
    }


def release(roadmap: Path, *, world: World | None = None) -> dict[str, Any]:
    """End the run's record.  Only its holder may."""
    world = world or World()
    me = caller(world)
    path = record_path(roadmap)
    with locked(path):
        record = read(path)
        if record is None:
            return {"done": "nothing: no session holds this run", "roadmap": str(roadmap)}
        if not same_process(record["holder"]["process"], me["process"]):
            raise refuse(f"only the holder releases a run, and that is {where(record['holder'])}; claim it first if it is yours")
        path.unlink()
    return {"done": "released", "roadmap": str(roadmap)}


def wake_line(record: dict[str, Any], token: str, process: dict[str, Any]) -> str:
    resumed = process_started(process)
    booted = boot_time()
    line = (
        f"[roadmap_run wake {token}, typed by a program] This session was resumed in a new process"
        f"{' at ' + stamp(resumed) if resumed else ''}"
        f"{' (the computer started at ' + stamp(booted) + ')' if booted else ''}: its background commands and timers "
        f"are gone. Roadmap {record['roadmap']}: do \"After a restart\" of the skill's roadmap-mode.md now, "
        "beginning with roadmap_run.sh claim."
    )
    if len(line) > LINE_LIMIT:
        raise handoff.HandoffError(
            f"the wake-up line would have {len(line)} characters, and Claude Code takes more than {LINE_LIMIT} as a paste: "
            f"the roadmap's path is too long ({record['roadmap']})", 2,
        )
    return line


def wake_one(path: Path, world: World, *, dry_run: bool, notify: bool) -> dict[str, Any]:
    """Look at one run and do at most one thing for it.  The caller holds the record's lock."""
    record = read(path)
    assert record is not None
    holder = record["holder"]
    result: dict[str, Any] = {"roadmap": record["roadmap"], "tab": holder.get("tab_label"), "session": holder["session"]}

    def done(action: str, **more: Any) -> dict[str, Any]:
        return {**result, "action": action, "meaning": ACTIONS[action], **more}

    def save() -> None:
        if not dry_run:
            write(path, record)

    def tell(key: str, message: str) -> dict[str, Any]:
        """Tell the user once for this state: the note is written before the message is sent."""
        notices = record.setdefault("notices", {})
        if key in notices:
            return done("nothing: the user was told", told_at=notices[key], about=message)
        if dry_run or not notify:
            return done("would tell the user", message=message)
        notices[key] = stamp(world.now())
        save()
        try:
            world.notify(message)
        except Exception as exc:  # noqa: BLE001  (a message that fails must not stop the other runs)
            return done("told the user", message=message, send_failed=str(exc))
        return done("told the user", message=message)

    def place(agent: dict[str, Any]) -> str:
        return f"{world.tab_label(agent.get('tab_id') or '') or agent.get('tab_id')} (pane {agent['pane_id']})"

    name = Path(record["roadmap"]).parent.name
    server = world.server()
    if server is None or server["socket"] != record["server"]["socket"]:
        return done("nothing: another server")
    status = world.process_status(holder["process"])
    if status == "alive":
        return done("nothing: the holder is alive")
    if status != "dead":
        return done("nothing: the holder's state is unknown")

    found = [a for a in world.agents() if ((a.get("agent_session") or {}).get("value")) == holder["session"]]
    if len(found) > 1:
        panes = ", ".join(a["pane_id"] for a in found)
        places = " and ".join(place(a) for a in found)
        return tell(
            f"two panes:{panes}",
            f"Roadmap run {name}: its orchestrator's session is in {len(found)} panes, tab {places}, so nothing was typed. "
            "Close all but one, then type any line into the one that you keep.",
        )
    if not found:
        return _resume(record, server, world, done, tell, save, dry_run=dry_run)

    agent = found[0]
    pane = agent["pane_id"]
    # Where the session is now, which need not be the tab of the claim.
    tab = place(agent)
    process = world.process_of(pane)
    if holder.get("agent") not in RESUME_COMMANDS:
        # Codex and others: neither their input line nor their transcript can be read here, so that a line was typed
        # once, and into an empty line, could not be shown.  The user starts the turn; a dialog has a notice of its
        # own, so that the one about the line still comes when the dialog is gone.
        if agent.get("agent_status") == "blocked":
            return tell(
                f"blocked:{process['pid']}:{process['started_at']}",
                f"Roadmap run {name}: its orchestrator was resumed after a restart and stands at a dialog. Answer it in tab "
                f"{tab}; then type any line there, such as \"herdr was restarted, recover the run\".",
            )
        if agent.get("agent_status") not in ("idle", "done"):
            return done("nothing: the session works")
        return tell(
            f"not typed into:{process['pid']}:{process['started_at']}",
            f"Roadmap run {name}: its orchestrator was resumed after a restart. It runs on {holder.get('agent')}, into which "
            f"nothing is typed: type any line into tab {tab}, such as \"herdr was restarted, recover the run\".",
        )
    wake = record.get("wake") or {}
    if not same_process(wake.get("process") or {}, process):
        wake = {}
    if wake.get("state") == "sent":
        if world.now() - wake["at"] >= UNCLAIMED_SECONDS and agent.get("agent_status") in ("idle", "done"):
            return tell(
                f"unclaimed:{process['pid']}:{process['started_at']}",
                f"Roadmap run {name}: its orchestrator was woken after a restart and has not taken the run up. "
                f"Look at tab {tab}.",
            )
        return done("nothing: woken already", since=stamp(wake["at"]))
    if wake.get("state") == "sending":
        try:
            arrived = world.transcript_has(holder["session"], wake["token"], wake.get("transcript_size", 0))
        except (OSError, handoff.HandoffError) as exc:
            return tell(
                f"no transcript:{process['pid']}",
                f"Roadmap run {name}: whether its orchestrator got the wake-up line cannot be read ({exc}). Look at tab {tab}.",
            )
        if arrived:
            record["wake"] = {**wake, "state": "sent", "at": world.now()}
            save()
            return done("woken", settled_from="the transcript")
    if agent.get("agent_status") == "blocked":
        return tell(
            f"blocked:{process['pid']}:{process['started_at']}",
            f"Roadmap run {name}: its orchestrator was resumed after a restart and stands at a dialog. Answer it in tab {tab}.",
        )
    if agent.get("agent_status") not in ("idle", "done"):
        return done("nothing: the session works")
    text = compact_session.input_text(world.screen(pane))
    if text != "":
        since = wake.get("draft_since") or world.now()
        if not wake.get("draft_since"):
            record["wake"] = {**wake, "process": process, "draft_since": since}
            save()
        if world.now() - since >= DRAFT_SECONDS:
            return tell(
                f"draft:{process['pid']}:{process['started_at']}",
                f"Roadmap run {name}: its orchestrator was resumed after a restart, and its input line is not empty, so "
                f"nothing was typed. Send or clear that line in tab {tab}, then type any line.",
            )
        return done("nothing: a draft in the input line")
    token = wake.get("token") or secrets.token_hex(4)
    line = wake_line(record, token, process)
    if dry_run:
        return done("woken", dry_run=True, line=line)
    try:
        # A later call looks for the token from here on, so that nothing the session writes meanwhile can hide it.
        size = wake.get("transcript_size") if wake.get("token") else world.transcript_size(holder["session"])
    except (OSError, handoff.HandoffError):
        size = 0
    record["wake"] = {"state": "sending", "token": token, "process": process, "pane": pane, "at": world.now(), "transcript_size": size or 0}
    save()
    # Nothing stands between this second look and the typing: the session is in this pane alone, the same process,
    # idle, with an empty input line.
    again = [a for a in world.agents() if ((a.get("agent_session") or {}).get("value")) == holder["session"]]
    if (
        len(again) != 1 or again[0].get("pane_id") != pane
        or again[0].get("agent_status") not in ("idle", "done") or not same_process(world.process_of(pane), process)
        or compact_session.input_text(world.screen(pane)) != ""
    ):
        return done("nothing: the pane changed")
    send_error = world.send(pane, line)
    if send_error is not None:
        return done("typed, not confirmed", send_error=send_error)
    record["wake"] = {**record["wake"], "state": "sent", "at": world.now()}
    save()
    return done("woken", pane=pane)


def _resume(
    record: dict[str, Any], server: dict[str, Any], world: World, done: Callable[..., dict[str, Any]],
    tell: Callable[[str, str], dict[str, Any]], save: Callable[[], None], *, dry_run: bool,
) -> dict[str, Any]:
    """The holder's session is in no pane: resume it once in a new tab, if herdr was restarted and did not."""
    holder = record["holder"]
    name = Path(record["roadmap"]).parent.name
    tab = holder.get("tab_label") or holder.get("pane_id")
    command = RESUME_COMMANDS.get(holder.get("agent") or "", "").format(session=holder["session"])
    by_hand = f"Open a tab in {holder.get('cwd')} and run: {command or 'the agent with this session, ' + holder['session']}"
    if server["socket_made"] <= record["server"]["socket_made"]:
        return done("nothing: ended under the same server")
    made = server["socket_made"]
    resume = record.get("resume") or {}
    if resume.get("server_made") == made:
        if world.now() - resume["at"] < RESUME_SECONDS:
            return done("nothing: resumed, not there yet", pane=resume.get("pane"))
        return tell(
            f"resume failed:{made}",
            f"Roadmap run {name}: its orchestrator's session did not come back after a restart, also not when it was "
            f"resumed in a new tab ({tab}). {by_hand}",
        )
    try:
        connected = world.client_connected(server)
    except OSError as exc:
        return tell(
            f"no log:{made}",
            f"Roadmap run {name}: its orchestrator's session is in no pane after a restart, and herdr's log cannot be "
            f"read ({exc}), so nothing was started. {by_hand}",
        )
    if connected is None or world.now() - connected < CLIENT_SECONDS:
        return done("nothing: no client yet")
    if not command or not holder.get("workspace_id") or not holder.get("cwd") or not Path(holder["cwd"]).is_dir():
        return tell(
            f"cannot resume:{made}",
            f"Roadmap run {name}: its orchestrator's session is in no pane after a restart, and this command cannot "
            f"resume it (agent {holder.get('agent')}, folder {holder.get('cwd')}). {by_hand}",
        )
    if dry_run:
        return done("resumed in a new tab", dry_run=True, command=command)
    record["resume"] = {"server_made": made, "at": world.now()}
    save()
    try:
        pane = world.new_tab(tab, holder["cwd"], holder["workspace_id"], command)
    except (handoff_launcher.AdapterError, handoff.HandoffError) as exc:
        return tell(
            f"resume failed:{made}",
            f"Roadmap run {name}: its orchestrator's session is in no pane after a restart, and a new tab for it could "
            f"not be made ({exc}). {by_hand}",
        )
    record["resume"]["pane"] = pane
    save()
    return done("resumed in a new tab", pane=pane, command=command)


def wake(*, dry_run: bool = False, notify: bool = True, world: World | None = None) -> dict[str, Any]:
    """Go through every record once."""
    world = world or World()
    runs = []
    for path in sorted(state_dir().glob("*.json")):
        try:
            with locked(path):
                runs.append(wake_one(path, world, dry_run=dry_run, notify=notify))
        except (handoff.HandoffError, handoff_launcher.AdapterError, OSError) as exc:
            runs.append({"record": str(path), "action": "failed", "meaning": str(exc)})
    return {"runs": runs}


def listed() -> dict[str, Any]:
    """Every record as it stands, for a person or a session that looks for a run."""
    runs = []
    for path in sorted(state_dir().glob("*.json")):
        record = read(path)
        if record is not None:
            holder = record["holder"]
            runs.append({
                "roadmap": record["roadmap"], "tab": holder.get("tab_label"), "pane": holder.get("pane_id"),
                "session": holder["session"], "claimed_at": record.get("claimed_at"), "record": str(path),
            })
    return {"runs": runs}


def as_text(result: dict[str, Any]) -> str:
    if "runs" in result:
        if not result["runs"]:
            return "no roadmap run has a record"
        lines = []
        for run in result["runs"]:
            head = run.get("action") or f"held by tab {run.get('tab')} (pane {run.get('pane')}, session {run.get('session')}) since {run.get('claimed_at')}"
            lines.append(f"{run.get('roadmap') or run.get('record')}: {head}")
            lines += [f"  {key}: {run[key]}" for key in ("meaning", "message", "about", "told_at", "line", "command", "pane", "send_error", "send_failed", "since") if run.get(key) and "action" in run]
        return "\n".join(lines)
    if "holder" in result and "done" not in result:
        lines = [f"holder: {result['holder']} ({result['meaning']})"]
        lines += [f"{key}: {result[key]}" for key in ("tab", "pane", "session", "process", "claimed_at") if result.get(key)]
        if result.get("context_reminder"):
            lines.append(result["context_reminder"])
        if result.get("archive_reminder"):
            lines.append(result["archive_reminder"])
        return "\n".join(lines)
    lines = [f"{result['done']}: {result['roadmap']}"]
    if result.get("herdr_server"):
        lines.append(f"herdr_server: {result['herdr_server']}")
    if "holder" in result:
        holder = result["holder"]
        lines.append(f"holder: {where(holder)}, process {holder['process']['pid']} started {holder['process']['started_at']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="roadmap_run.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Keep one orchestrator for a roadmap run, and wake it when herdr resumed its session in a new process.\n"
            "Each action prints one JSON object, or plain lines with --text."
        ),
        epilog=(
            "The holder of a run is one process: a session ID, its pane, and the agent's PID with its start time.\n"
            f"A record lies under ~/.local/state/agents/{FOLDER}, or under ${STATE_ENV}/{FOLDER}.\n"
            "\nholder, as check prints it:\n"
            + "\n".join(f"  {kind:<16} {meaning}" for kind, meaning in HOLDERS.items())
            + "\n\naction, as wake prints it for each run:\n"
            + "\n".join(f"  {action}: {meaning}" for action, meaning in ACTIONS.items())
            + "\n\nexit status: 0 with a result; 2 for a refusal or a wrong argument, with the reason on standard error;\n"
            "6 if herdr or a record cannot be read.\n"
            "\nexamples:\n"
            "  roadmap_run.sh claim docs/plans/run/roadmap.md --text     at the beginning of a run, and first after a restart\n"
            "  roadmap_run.sh check docs/plans/run/roadmap.md --text     before acting as orchestrator after a compaction or a timer\n"
            "  roadmap_run.sh wake --dry-run --text                      what a timer's call would do now\n"
        ),
    )
    actions = parser.add_subparsers(dest="do", required=True, metavar="{claim,check,release,wake,list}")

    def action(name: str, text: str, roadmap: bool = True) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text, description=text, formatter_class=argparse.RawDescriptionHelpFormatter)
        if roadmap:
            sub.add_argument("roadmap", help="the run's roadmap file")
        sub.add_argument("--text", action="store_true", help="print plain lines instead of JSON")
        sub.add_argument("--herdr-binary", default=handoff_launcher.HERDR_DEFAULT)
        return sub

    claimed = action(
        "claim",
        "Make the session that runs this the run's holder. Allowed with no record, for the holder itself, and for the\n"
        "holder's session in a new process when the recorded one is gone (after a restart: the first thing to do).\n"
        "Everything else is refused, and the refusal names the holder's tab.\n"
        "fields: done (claimed | already yours | taken up again after a resume | taken over), roadmap, holder, record;\n"
        "with an earlier record also herdr_server: whether herdr's server is the same as at the last claim, or another one,\n"
        "which means that every session in it was resumed in a new process",
    )
    claimed.add_argument(
        "--take-over", action="store_true",
        help=(
            "take the run from another session, at the user's word. Only when its process is gone, its session is in no "
            f"pane, and either this session sits in its pane or herdr's server is {TAKE_OVER_SECONDS // 60} minutes old"
        ),
    )
    action(
        "check",
        "Say whether the session that runs this holds the run. Changes nothing.\n"
        "fields: holder, meaning, roadmap; with a record also tab, pane, session, process (alive | dead | unknown), claimed_at;\n"
        f"context_reminder only if the context of the Claude Code session that runs this is above {context_size.LIMIT:,} tokens:\n"
        "what to do about it",
    )
    action("release", "The run has ended: remove its record. Only the holder may.\nfields: done, roadmap")
    woken = action(
        "wake",
        "For a timer: go through every record, and where a holder's session runs in a new process, idle, with an empty\n"
        "input line, type one line into its pane, once. A session in no pane after a restart of herdr is resumed once,\n"
        "in a new tab. What cannot be settled is left alone, and one Discord message tells the user.\n"
        "fields: runs, each with roadmap, tab, session, action, meaning, and what the action names",
        roadmap=False,
    )
    woken.add_argument("--dry-run", action="store_true", help="type, start, note and send nothing; print what a call would do")
    woken.add_argument("--no-notify", action="store_true", help="send no Discord message; print it instead (for a rehearsal)")
    action("list", "Print every record: roadmap, tab, pane, session, claimed_at, record.", roadmap=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    world = World(args.herdr_binary)
    try:
        if args.do == "wake":
            result = wake(dry_run=args.dry_run, notify=not args.no_notify, world=world)
        elif args.do == "list":
            result = listed()
        elif args.do == "claim":
            result = claim(resolved(args.roadmap), take_over=args.take_over, world=world)
        elif args.do == "check":
            result = check(resolved(args.roadmap), world=world)
            if result["holder"] == "you" and (message := roadmap_closures.check_reminder(Path(result["roadmap"]))):
                result["archive_reminder"] = message
            if reminder := context_size.reminder(args.herdr_binary):
                result["context_reminder"] = reminder
        else:
            result = release(resolved(args.roadmap), world=world)
    except handoff.HandoffError as exc:
        print(f"roadmap_run: {exc}", file=sys.stderr)
        return exc.exit_code
    except handoff_launcher.AdapterError as exc:
        print(f"roadmap_run: herdr failed: {exc}", file=sys.stderr)
        return 6
    print(as_text(result) if args.text else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
