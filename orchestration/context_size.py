"""Say how many tokens a Claude Code session has in its context.

An agent cannot see the size of its own context, and the user has to run ``/context``
to look it up.  Claude Code writes the token counts of every request into the
session's transcript, so the size is read from there: the request of the last
answer, which is the whole context at that moment, plus that answer.

Two kinds of entry would give a wrong size and are left out.  After an API error
Claude Code writes an answer of its own with all counts at zero, also when the
context was full.  And a compaction makes every count before it untrue: until the
session has answered once more, there is no count, and the command says so.  The
compaction's own figure is not used: it leaves out the system prompt and the tools.

The session is found through herdr, from a pane ID or agent name; without one, the
pane that the caller runs in.  Only Claude Code sessions are read: other agents keep
their transcripts elsewhere and in other forms.  The size of the model's window is
not in the transcript, so only the tokens in use are given.

``reminder`` is for other commands that an orchestrator runs anyway: above ``LIMIT`` it
gives them one line that says so, because nobody looks up a size that nobody mentions.

Read-only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher


PROJECTS_DIR = Path.home() / ".claude/projects"
LIMIT = 500_000  # above this many tokens a session is reminded to compact itself
INPUT_FIELDS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def session_of(binary: str, handle: str) -> dict[str, Any]:
    """Return the agent record of a pane, with its session ID."""
    agent = handoff_launcher._herdr_result([binary, "agent", "get", handle])["agent"]  # noqa: SLF001
    session = (agent.get("agent_session") or {}).get("value")
    if agent.get("agent") != "claude" or not session:
        raise handoff.HandoffError(
            f"{handle} runs {agent.get('agent') or 'no agent'}"
            f"{'' if session else ' without a session ID'}: only Claude Code sessions can be read", 2,
        )
    return agent


def transcript_of(session: str) -> Path:
    """Find the transcript of a session; it lies in the folder of the project that the session started in."""
    found = sorted(PROJECTS_DIR.glob(f"*/{session}.jsonl"))
    if not found:
        raise handoff.HandoffError(f"no transcript {session}.jsonl under {PROJECTS_DIR}", 2)
    return found[0]


def _tokens(usage: Any) -> int | None:
    """Return the tokens of one answer's request and reply, or None if the counts are not a real measurement."""
    if not isinstance(usage, dict):
        return None
    counts = [usage.get(field, 0) for field in (*INPUT_FIELDS, "output_tokens")]
    if any(isinstance(count, bool) or not isinstance(count, int) or count < 0 for count in counts):
        return None
    return sum(counts) if sum(counts[:-1]) > 0 else None  # a real request is never empty


def last_usage(transcript: Path) -> dict[str, Any] | None:
    """Return the model and tokens of the session's last real answer since its last compaction.

    Answers of subagents are left out: they have contexts of their own.
    """
    last = None
    try:
        with transcript.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"usage"' not in line and '"compact_boundary"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("isSidechain"):
                    continue
                if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
                    last = None
                    continue
                message = entry.get("message")
                if entry.get("type") != "assistant" or entry.get("isApiErrorMessage") or not isinstance(message, dict):
                    continue
                tokens = _tokens(message.get("usage"))
                if message.get("model") != "<synthetic>" and tokens is not None:
                    last = {"model": message.get("model"), "tokens": tokens}
    except OSError as exc:
        raise handoff.HandoffError(f"cannot read the transcript {transcript}: {exc}", 2) from exc
    return last


def count_compactions(transcript: Path, offset: int = 0) -> tuple[int, int]:
    """Count the compactions that a transcript records from a byte offset on.

    Return the count and the offset after the last whole line, to go on from later:
    a session's transcript only grows, and a large one need not be read twice.
    """
    count = 0
    try:
        with transcript.open("rb") as lines:
            lines.seek(offset)
            for line in lines:
                if not line.endswith(b"\n"):
                    break  # still being written
                offset += len(line)
                if b'"compact_boundary"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(entry, dict) and not entry.get("isSidechain")
                    and entry.get("type") == "system" and entry.get("subtype") == "compact_boundary"
                ):
                    count += 1
    except OSError as exc:
        raise handoff.HandoffError(f"cannot read the transcript {transcript}: {exc}", 2) from exc
    return count, offset


def context_size(binary: str, handle: str) -> dict[str, Any]:
    agent = session_of(binary, handle)
    session = agent["agent_session"]["value"]
    transcript = transcript_of(session)
    answer = last_usage(transcript)
    if answer is None:
        raise handoff.HandoffError(
            f"no answer with token counts yet, or none since the last compaction, in {transcript}: "
            "the size is known again after the session's next answer", 2,
        )
    return {
        "handle": agent["pane_id"], "title": agent.get("terminal_title_stripped"), "session": session,
        "model": answer["model"], "context_tokens": answer["tokens"], "transcript": str(transcript),
    }


def as_text(result: dict[str, Any]) -> str:
    return (
        f"context: about {round(result['context_tokens'] / 1000)}k tokens in use"
        f" ({result['model'] or 'model unknown'}; {result['handle']} {result['title'] or ''})".replace(" )", ")")
    )


def reminder(binary: str = handoff_launcher.HERDR_DEFAULT) -> str | None:
    """Return a line for the calling session if its context is above the limit, else None.

    The calling session is the one that Claude Code names in the command's environment, and only
    its transcript is read: which session is measured is never asked of herdr, whose pane may
    hold another one a moment later.  But the variable can be inherited, and a conversation that
    was resumed in a second pane writes into the same transcript, where the last answer may be
    the other pane's.  So the size counts only if herdr, asked after the reading, has this very
    session in the caller's pane and in no other.

    The command that asks has done its own work by now: whatever keeps the size from being
    read, also a fault of this module, must not make that work look failed.
    """
    handle, session = os.environ.get("HERDR_PANE_ID"), os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not handle or not session:
        return None
    try:
        answer = last_usage(transcript_of(session))
        if answer is None or answer["tokens"] <= LIMIT:
            return None
        agents = handoff_launcher._herdr_result([binary, "agent", "list"])["agents"]  # noqa: SLF001
        panes = [agent["pane_id"] for agent in agents if (agent.get("agent_session") or {}).get("value") == session]
    except Exception:  # noqa: BLE001  (see above)
        return None
    if panes != [handle]:
        return None
    return (
        f"context: about {answer['tokens'] // 1000:,}k tokens in use, above the limit of {LIMIT // 1000:,}k: "
        "compact this session at the next natural break. First write down what only this conversation has; then start "
        "compact_session.sh in the background, as the last command of the turn (its --help has the form)"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="context_size.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Print how many tokens a Claude Code session in a herdr pane has in its context, as one JSON object.\n"
            "The count is read from the session's transcript: the request of its last answer plus that answer.\n"
            "Right after a compaction there is no count until the session has answered once more.\n"
            "The size of the model's window is not known here; compare with it yourself."
        ),
        epilog=(
            "fields: handle, title, session, model, context_tokens, transcript\n"
            "\nexit status: 0 with a result; 2 for a pane without a Claude Code session, without a transcript that\n"
            "can be read, or without a count since the last compaction; 6 if herdr fails.\n"
            "\nexamples:\n"
            "  context_size.sh --text          the session that runs this command\n"
            "  context_size.sh w5:p9           a worker\n"
        ),
    )
    parser.add_argument(
        "handle", nargs="?", default=None,
        help="pane ID or agent name; default: the pane this runs in (HERDR_PANE_ID)",
    )
    parser.add_argument("--text", action="store_true", help="print one plain line instead of JSON")
    parser.add_argument("--herdr-binary", default=handoff_launcher.HERDR_DEFAULT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handle = args.handle or os.environ.get("HERDR_PANE_ID")
    try:
        if not handle:
            raise handoff.HandoffError("give a pane ID or agent name: this does not run inside a herdr pane", 2)
        result = context_size(args.herdr_binary, handle)
    except handoff.HandoffError as exc:
        print(f"context_size: {exc}", file=sys.stderr)
        return exc.exit_code
    print(as_text(result) if args.text else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
