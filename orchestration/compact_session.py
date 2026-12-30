"""Have a Claude Code session in a herdr pane compact itself, and say whether it did.

An agent cannot run ``/compact``: only what is typed into its pane can.  This types it
there through herdr, for the caller's own session by default, so that a session can
compact itself at a moment of its own choice.  Started in the background during a turn,
it waits until that turn has ended.

Typing into a pane can go wrong in three ways, and each has a check here.

herdr replaces text that somebody typed in the input line and did not send.  So the
input line is read right before the command is typed, and nothing is typed while
anything stands in it.

Claude Code runs a text as the command only if it is one short line; a longer text
arrives as a paste and becomes an ordinary message (tested with Claude Code 2.1.358:
790 characters ran as the command, 900 did not).  So the line is checked before
anything else happens.

That the text was typed does not show that the session compacted.  So the session's
transcript is watched for the entry that Claude Code writes when a compaction ends.

The command goes only to the session that was in the pane at the start: a pane can
hold another session by the time its turn has ended.  One run at a time is allowed
for a session, and a compaction that somebody else started meanwhile is not followed
by a second.  What stands in the input line is never printed, also not as part of a
screen: it is text that the user has not sent.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

from agents.orchestration import context_size
from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import wait_worker


COMMAND = "/compact"
LINE_LIMIT = 700
PROMPT_SIGNS = ("❯", ">")
IDLE_CHECKS = 2
SCREEN_LINES = 15
LOCK_DIR = Path.home() / ".local/state/agents/compact_session"
REASONS = {
    "compacted": "a new compaction is in the session's transcript",
    "already_compacted": (
        "the session was compacted while this waited for it to be idle, by somebody else; nothing was typed"
    ),
    "already_running": "another run for this session has not ended, and will report; nothing was typed",
    "input_not_empty": (
        "text that was not sent stands in the session's input line, and herdr would replace it; nothing was typed"
    ),
    "input_not_found": "no empty input line was recognized on the session's screen; nothing was typed",
    "blocked": "a dialog or question is open in the pane; nothing was typed",
    "still_working": "the session did not stop working within --idle-timeout-minutes; nothing was typed",
    "session_changed": "another session runs in the pane now; nothing was typed",
    "gone": "the pane has closed or its agent has exited",
    "not_confirmed": (
        "the command was typed, but no compaction is in the transcript after --compaction-timeout-minutes: "
        "look at the screen before you run this again, the command may still wait behind a turn"
    ),
}


def command_line(instructions: str | None) -> str:
    """Return the line to type, or refuse a text that Claude Code would not run as the command."""
    text = (instructions or "").strip()
    if text.startswith(COMMAND):
        text = text[len(COMMAND):].strip()
    line = f"{COMMAND} {text}".strip()
    problems = []
    if "\n" in line or "\r" in line:
        problems.append(f"it has {len(line.splitlines())} lines and must be one line")
    if len(line) > LINE_LIMIT:
        problems.append(f"it has {len(line)} characters with '{COMMAND} ' and may have at most {LINE_LIMIT}")
    if problems:
        raise handoff.HandoffError(
            "Claude Code would take this text as a pasted message, not as the command: "
            + "; ".join(problems) + ". Nothing was typed", 2,
        )
    return line


def _input_box(lines: list[str]) -> tuple[int, int] | None:
    """Return the rows of the two rules around the input line, or None unless the screen has exactly that layout.

    Claude Code draws a rule from the first column, the prompt sign and the text below it, the
    further lines of a draft indented, and a rule again.  Anything else is taken for no input
    line at all, so that a draft is never mistaken for an empty line or for the screen above
    it: a rule or a prompt sign that the user typed or pasted into a draft stands indented.
    """
    rules = [index for index, line in enumerate(lines) if line.startswith(wait_worker.INPUT_BOX) and set(line) == {"─"}]
    if len(rules) < 2:
        return None
    top, bottom = rules[-2], rules[-1]
    inside = lines[top + 1:bottom]
    if not inside or not inside[0].startswith(PROMPT_SIGNS) or any(not line.startswith(" ") for line in inside[1:]):
        return None
    return top, bottom


def input_text(lines: list[str]) -> str | None:
    """Return what stands in the input line of Claude Code's screen: '' if nothing, None if no input line is found."""
    box = _input_box(lines)
    if box is None:
        return None
    text = " ".join(line.replace("\xa0", " ").strip() for line in lines[box[0] + 1:box[1]]).strip()
    sign = next(sign for sign in PROMPT_SIGNS if text.startswith(sign))
    return text[len(sign):].strip()


def screen_above_input(lines: list[str]) -> list[str]:
    """Return the end of the screen above the input line; nothing if no input line is found.

    What stands in the input line was not sent, so it is not shown; and where the input line
    cannot be told from the rest, as in a dialog with a field to type in, nothing is.
    """
    box = _input_box(lines)
    return [] if box is None else lines[:box[0]][-SCREEN_LINES:]


def read_instructions(source: str) -> str:
    try:
        return sys.stdin.read() if source == "-" else Path(source).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise handoff.HandoffError(
            f"cannot read the instructions: {exc}. --instructions-file takes a file path, or - for standard input", 2,
        ) from exc


def compact(
    handle: str, line: str, *, binary: str = handoff_launcher.HERDR_DEFAULT, poll_seconds: float = 2,
    idle_timeout_seconds: float = 600, compaction_timeout_seconds: float = 1800,
    clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Wait until the session is idle, type the command if its input line is empty, and wait for the compaction."""
    session = context_size.session_of(binary, handle)
    machine = wait_worker.Machine(binary)
    session_id = session["agent_session"]["value"]
    transcript = context_size.transcript_of(session_id)
    started = clock()

    def outcome(reason: str, **more: Any) -> dict[str, Any]:
        return {
            "handle": session["pane_id"], "reason": reason, "meaning": REASONS[reason],
            "title": session.get("terminal_title_stripped"), "waited_seconds": round(clock() - started), **more,
        }

    def screen() -> list[str]:
        return wait_worker.read_screen(machine, session["pane_id"])

    def shown() -> dict[str, Any]:
        above = screen_above_input(screen())
        return {"screen": above} if above else {}

    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_DIR / f"{session_id}.lock", "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return outcome("already_running")
        # Read the transcript once, before the wait: only what is written after this point is read later.
        _, offset = context_size.count_compactions(transcript)
        idle = missing = 0
        while idle < IDLE_CHECKS:
            found = wait_worker.find_agent(wait_worker.list_agents(machine), handle, session.get("terminal_id"))
            if found is None:
                missing += 1
                if missing >= wait_worker.MISSING_CHECKS:
                    return outcome("gone")
            elif (found.get("agent_session") or {}).get("value") != session_id:
                return outcome("session_changed")
            else:
                session, missing = found, 0
                if session.get("agent_status") == "blocked":
                    return outcome("blocked", **shown())
                idle = idle + 1 if session.get("agent_status") in ("idle", "done") else 0
            if idle < IDLE_CHECKS:
                if clock() - started >= idle_timeout_seconds:
                    return outcome("still_working")
                sleep(poll_seconds)

        count, offset = context_size.count_compactions(transcript, offset)
        if count:
            return outcome("already_compacted")
        # Nothing stands between this look at the input line and the typing.
        text = input_text(screen())
        if text is None:
            return outcome("input_not_found")
        if text:
            return outcome("input_not_empty")
        send_error = wait_worker.send_message(machine, session["pane_id"], line)
        if send_error == "agent_blocked":
            return outcome("blocked", **shown())
        typed = clock()
        while True:
            count, offset = context_size.count_compactions(transcript, offset)
            if count:
                return outcome("compacted")
            if clock() - typed >= compaction_timeout_seconds:
                return outcome("not_confirmed", **shown(), **({"send_error": send_error} if send_error else {}))
            sleep(poll_seconds)


def as_text(result: dict[str, Any]) -> str:
    lines = [
        f"reason: {result['reason']} ({result['meaning']})",
        f"session: {result['handle']} {result.get('title') or ''}".rstrip(),
    ]
    for key in ("waited_seconds", "send_error"):
        if result.get(key) is not None:
            lines.append(f"{key}: {result[key]}")
    if result.get("screen"):
        lines += ["screen:", *result["screen"]]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="compact_session.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Have a Claude Code session in a herdr pane compact itself, and print one JSON object that says whether\n"
            "it did. It waits until the session is idle, types /compact with the instructions into its pane if the\n"
            "input line is empty, and waits until the compaction is in the session's transcript. For its own\n"
            "session, an agent starts it in the background as the last command of a turn: it then types after that\n"
            "turn, and the notice that it has ended starts the next turn, after the compaction."
        ),
        epilog=(
            "reason in the output:\n"
            + "\n".join(f"  {reason:<18} {meaning}" for reason, meaning in REASONS.items())
            + "\n\nother fields: handle, title, waited_seconds; with blocked and not_confirmed, screen: the last "
            f"{SCREEN_LINES} lines above\nthe input line, left out where no input line is found; send_error with "
            "not_confirmed if herdr saw no turn\nstart. The text in the input line is never printed: the user has "
            "not sent it.\n"
            f"\nThe line that is typed is '{COMMAND} ' and the instructions: one line of at most {LINE_LIMIT} "
            "characters, because\nClaude Code takes a longer text or one of several lines as a pasted message.\n"
            "A command typed while a turn runs waits behind that turn and runs when it ends.\n"
            "The command goes only to the session that was in the pane when this started.\n"
            "\nexit status: 0 for every reason; 2 for a wrong argument, instructions that are too long or have\n"
            "several lines, or a pane without a Claude Code session and its transcript; 6 if herdr fails.\n"
            "\nexample, for the session that runs it:\n"
            "  compact_session.sh --text --instructions-file - <<'EOF'\n"
            "  Keep: I orchestrate docs/roadmap.md and read it again before I act; the user's decisions; the timers.\n"
            "  EOF\n"
        ),
    )
    parser.add_argument(
        "handle", nargs="?", default=None,
        help="pane ID or agent name; default: the pane this runs in (HERDR_PANE_ID)",
    )
    parser.add_argument(
        "--instructions-file", metavar="FILE",
        help="what the summary must keep, typed after /compact (- reads standard input); without it, /compact alone",
    )
    parser.add_argument(
        "--idle-timeout-minutes", type=wait_worker._positive, default=10,  # noqa: SLF001
        help="give up as still_working if the session works for this long (default: 10)",
    )
    parser.add_argument(
        "--compaction-timeout-minutes", type=wait_worker._positive, default=30,  # noqa: SLF001
        help="give up as not_confirmed this long after the command was typed (default: 30)",
    )
    parser.add_argument(
        "--poll-seconds", type=wait_worker._positive, default=2,  # noqa: SLF001
        help="time between checks (default: 2)",
    )
    parser.add_argument("--text", action="store_true", help="print plain lines instead of JSON")
    parser.add_argument("--herdr-binary", default=handoff_launcher.HERDR_DEFAULT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handle = args.handle or os.environ.get("HERDR_PANE_ID")
    try:
        if not handle:
            raise handoff.HandoffError("give a pane ID or agent name: this does not run inside a herdr pane", 2)
        line = command_line(read_instructions(args.instructions_file) if args.instructions_file else None)
        result = compact(
            handle, line, binary=args.herdr_binary, poll_seconds=args.poll_seconds,
            idle_timeout_seconds=args.idle_timeout_minutes * 60,
            compaction_timeout_seconds=args.compaction_timeout_minutes * 60,
        )
    except handoff.HandoffError as exc:
        print(f"compact_session: {exc}", file=sys.stderr)
        return exc.exit_code
    print(as_text(result) if args.text else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
