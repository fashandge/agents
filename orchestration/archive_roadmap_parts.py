"""Move parts of a roadmap file into the archive beside it, word for word.

A roadmap that an orchestrator follows for days grows with the history of its closed
items, and the orchestrator reads it whole after every compaction and timer.  History
that nothing is due from can live in a second file, as long as none of it is lost or
reworded on the way.  An agent that moves text with edits has to write every moved
line twice, and may change one; so the move is done here, by line.

A part is one line, a section, or a range of lines, each named by how its first line
starts.  Every part of a call must be found exactly once before anything is written.
The parts leave the roadmap and are added at the end of the archive, under a heading
of their own, each with the place where it stood and a note of the caller.  A part can
leave a new line in its place, such as the one line of a status table that stays.

The roadmap is often committed nowhere, so nothing else has the text:

- Before it writes, the command checks that every line of the roadmap as it was is in
  the new roadmap or in the archive, as often as before.
- The archive only gains text at its end; what it has stays as it is, byte for byte.
  Lines that stay in the roadmap are not touched either, nor are the line endings.
- The archive is written first: a run that dies between the two files leaves text
  twice, never nowhere.  The same call again then finishes the move: it finds the entry
  in the archive, sees that it is the text that the roadmap still has, and only takes
  that out of the roadmap.
- One move at a time on a file, by a lock, and both files are read once more right
  before they are replaced: an editor that saved meanwhile stops the run.

Sections end where Markdown's headings say, with fenced code blocks left out.  Other
ways to hide a ``#`` line (an HTML block, a deeply indented block) are not known here,
so the result names the last line of every part of several lines.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from agents.orchestration import handoff


ARCHIVE_NAME = "archive.md"
LOCK_DIR = Path.home() / ".local/state/agents/archive_roadmap_parts"
KINDS = ("line", "section", "range")
ENTRY_FIELDS = ("title", "note", "parts")
PART_FIELDS = (*KINDS, "leave", "note")
SAYS_OPEN_LIMIT = 20
SHOWN = 110
MOVED_MARK = "> **Moved from "
MOVED_WHEN = re.compile(r" on \d{4}-\d{2}-\d{2} at \d{2}:\d{2}\.\*\*")

SPEC_HELP = """\
spec: one JSON object, or a list of them. Each becomes one entry of the archive.
  title   string, required: the entry's heading in the archive, new there ("Item 1: recovered companies")
  note    string, optional: one line about the whole entry
  parts   list, required, not empty. Each part is an object with exactly one of:
            line     string: how the one line starts that moves (a row of a table, a paragraph)
            section  string: the heading line, whole ("## 1. Recovered companies"); it moves with
                     everything up to the next heading of its level or above
            range    [string, string]: how the first and the last line start; both move, and all between
          and optionally:
            leave    string: what the roadmap gets in the part's place
            note     string: one line for the archive, such as how you checked that a follow-up is done
A start must fit exactly one line of the roadmap: make it longer until it does. Parts must not overlap."""

HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(\S.*)$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
TABLE_RULE = re.compile(r"^\|\s*:?-{3,}")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
OPEN_WORD = re.compile(r"\bopen\b", re.IGNORECASE)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d at %H:%M")


def one_line_of_text(value: Any) -> bool:
    return isinstance(value, str) and "\n" not in value and "\r" not in value


def leave_lines(leave: str) -> list[str]:
    """Return the lines that a part leaves behind, without their line ends."""
    return leave.replace("\r\n", "\n").split("\n")


def shown(line: str) -> str:
    line = line.rstrip()
    return line if len(line) <= SHOWN else line[:SHOWN] + "…"


def split_lines(text: str, what: str, nothing: str = "nothing was moved") -> tuple[list[str], str, bool]:
    """Return a text's lines, its line ending, and whether its last line is ended.

    Joining the lines with the ending, and adding it once more if the last line was
    ended, gives the text back byte for byte.  ``nothing`` begins the message of a refusal.
    """
    with_return, all_ends = text.count("\r\n"), text.count("\n")
    if text.count("\r") > with_return:
        raise handoff.HandoffError(
            f"{nothing}: the {what} has carriage returns that are not part of a CRLF line end "
            f"({text.count(chr(13)) - with_return}): its lines cannot be told apart. Give all its lines one ending first", 2,
        )
    if 0 < with_return < all_ends:
        raise handoff.HandoffError(
            f"{nothing}: the {what} has mixed line endings, {with_return} lines end with CRLF and "
            f"{all_ends - with_return} with LF. Give all its lines one ending first", 2,
        )
    newline = "\r\n" if with_return else "\n"
    ended = text.endswith(newline)
    body = text[:-len(newline)] if ended else text
    return (body.split(newline) if body else []), newline, ended


def fenced_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """Return the half-open range of each fenced code block, its fences included. One that is never closed runs to the end."""
    blocks: list[tuple[int, int]] = []
    fence: tuple[str, int, int] | None = None  # the fence's sign, its length, and the index of its line
    for index, line in enumerate(lines):
        mark = FENCE.match(line)
        if fence is not None:
            # A block is closed by a fence of its own sign, at least as long, with nothing after it.
            if mark and mark.group(1)[0] == fence[0] and len(mark.group(1)) >= fence[1] and not mark.group(2).strip():
                blocks.append((fence[2], index + 1))
                fence = None
        elif mark and not (mark.group(1)[0] == "`" and "`" in mark.group(2)):
            fence = (mark.group(1)[0], len(mark.group(1)), index)
    if fence is not None:
        blocks.append((fence[2], len(lines)))
    return blocks


def headings(lines: list[str]) -> dict[int, tuple[int, str]]:
    """Map the index of each heading line to its level and text, leaving out fenced code blocks."""
    code = {index for start, end in fenced_blocks(lines) for index in range(start, end)}
    found: dict[int, tuple[int, str]] = {}
    for index, line in enumerate(lines):
        match = None if index in code else HEADING.match(line)
        if match:
            found[index] = (len(match.group(1)), match.group(2).strip())
    return found


def archive_entries(lines: list[str]) -> dict[str, tuple[int, int]]:
    """Map the title of each entry of an archive to the half-open range of its lines.

    An entry is known by what the mover wrote, a ``# `` line with its "Moved from" line
    below, not by Markdown: moved text may hold a code block that is never closed.
    """
    starts = []
    for index, line in enumerate(lines):
        if line.startswith("# "):
            below = next((other for other in lines[index + 1:index + 4] if other.strip()), "")
            if below.startswith(MOVED_MARK):
                starts.append(index)
    return {
        lines[start][2:].strip(): (start, starts[number + 1] if number + 1 < len(starts) else len(lines))
        for number, start in enumerate(starts)
    }


def one_line(lines: list[str], start: Any, what: str, errors: list[str], gone: list[str]) -> int | None:
    """Return the index of the one line that starts with ``start``, or record why there is none.

    ``gone`` gets an entry only when no line starts so: a start that fits several lines is another fault.
    """
    if not isinstance(start, str) or not start.strip():
        errors.append(f"{what}: must be a string that is not empty, got {json.dumps(start)}")
        return None
    found = [index for index, line in enumerate(lines) if line.startswith(start)]
    if len(found) == 1:
        return found[0]
    if not found:
        errors.append(f"{what}: no line of the roadmap starts with {json.dumps(start, ensure_ascii=False)}")
        gone.append(what)
        return None
    listed = "; ".join(f"line {index + 1}: {shown(lines[index])}" for index in found[:5])
    errors.append(f"{what}: {len(found)} lines start with {json.dumps(start, ensure_ascii=False)}, make it longer ({listed})")
    return None


def cells(line: str) -> list[str] | None:
    """Return the raw cells of a table row, or None if the line is not one."""
    pieces = UNESCAPED_PIPE.split(line)
    if len(pieces) < 3 or pieces[0].strip() or pieces[-1].strip():
        return None
    return pieces[1:-1]


def table_head(lines: list[str], start: int) -> list[str]:
    """Return the two head lines of the table that a moved row stood in, if it leaves them behind."""
    if not lines[start].startswith("|"):
        return []
    top = start
    while top > 0 and lines[top - 1].startswith("|"):
        top -= 1
    if start - top >= 2 and TABLE_RULE.match(lines[top + 1]):
        return lines[top:top + 2]
    return []


def resolve_part(
    lines: list[str], heads: dict[int, tuple[int, str]], part: Any, what: str, errors: list[str], gone: list[str],
) -> dict[str, Any] | None:
    """Find one part's lines. ``start`` to ``end`` is the half-open range that leaves the roadmap.

    ``gone`` gets one entry for each start of the part that fits no line at all.
    """
    before = len(errors)
    if not isinstance(part, dict):
        errors.append(f"{what}: must be an object with one of {', '.join(KINDS)}, got {json.dumps(part)}")
        return None
    unknown = sorted(set(part) - set(PART_FIELDS))
    if unknown:
        errors.append(f"{what}: unknown fields {unknown}; the fields are {', '.join(PART_FIELDS)}")
    kinds = [kind for kind in KINDS if kind in part]
    if len(kinds) != 1:
        errors.append(f"{what}: needs exactly one of {', '.join(KINDS)}, has {kinds or 'none'}")
    if "note" in part and not one_line_of_text(part["note"]):
        errors.append(f"{what}: note must be one line of text")
    if "leave" in part and (not isinstance(part["leave"], str) or "\r" in part["leave"].replace("\r\n", "\n")):
        errors.append(f"{what}: leave must be a string, with no carriage return except in a CRLF line end")
    if len(kinds) != 1:
        return None
    kind = kinds[0]
    start = end = None
    if kind == "line":
        start = one_line(lines, part["line"], f"{what}, line", errors, gone)
        end = None if start is None else start + 1
    elif kind == "range":
        ends = part["range"]
        if not isinstance(ends, list) or len(ends) != 2:
            errors.append(f"{what}, range: must be a list of two strings, the starts of the first and the last line")
        else:
            start = one_line(lines, ends[0], f"{what}, range, first line", errors, gone)
            last = one_line(lines, ends[1], f"{what}, range, last line", errors, gone)
            if start is not None and last is not None:
                if last < start:
                    errors.append(f"{what}, range: the last line (line {last + 1}) stands above the first (line {start + 1})")
                end = last + 1
    else:
        heading = part["section"]
        if not isinstance(heading, str) or not heading.strip():
            errors.append(f"{what}, section: must be the heading line, got {json.dumps(heading)}")
        else:
            found = [index for index in heads if lines[index].strip() == heading.strip()]
            if len(found) != 1:
                have = "; ".join(lines[index].strip() for index in sorted(heads))
                errors.append(
                    f"{what}, section: {len(found)} headings are exactly {json.dumps(heading, ensure_ascii=False)}; "
                    f"the roadmap's headings: {have}"
                )
                if not found:
                    gone.append(what)
            else:
                start = found[0]
                level = heads[start][0]
                end = next((index for index in sorted(heads) if index > start and heads[index][0] <= level), len(lines))
    if len(errors) > before or start is None or end is None:
        return None
    above = [index for index in heads if index < start]
    if kind == "section":
        place = f'The section "{heads[start][1]}", whole.'
    elif above:
        place = f'From "{heads[max(above)][1]}".'
    else:
        place = "From the top of the file."
    return {
        "what": what, "start": start, "end": end, "place": place,
        "note": part.get("note", "").strip(), "leave": part.get("leave"),
        "head": table_head(lines, start) if kind != "section" else [],
        "kind": kind, "starts": [part[kind]] if kind != "range" else list(part[kind]),
    }


def resolve(lines: list[str], archived: dict[str, tuple[int, int]], spec: Any) -> list[dict[str, Any]]:
    """Check the whole spec against both files, and return the entries with their parts found."""
    entries = spec if isinstance(spec, list) else [spec]
    errors: list[str] = []
    if not entries:
        errors.append("the spec has no entry")
    heads = headings(lines)
    resolved: list[dict[str, Any]] = []
    taken: list[tuple[int, int, str]] = []
    titles: set[str] = set()
    for number, entry in enumerate(entries, 1):
        what = f"entry {number}"
        if not isinstance(entry, dict):
            errors.append(f"{what}: must be an object with {', '.join(ENTRY_FIELDS)}, got {json.dumps(entry)}")
            continue
        unknown = sorted(set(entry) - set(ENTRY_FIELDS))
        if unknown:
            errors.append(f"{what}: unknown fields {unknown}; the fields are {', '.join(ENTRY_FIELDS)}")
        title = entry.get("title")
        if not one_line_of_text(title) or not title.strip():
            errors.append(f"{what}: title must be one line of text, got {json.dumps(title)}")
            title = ""
        elif title.strip() in titles:
            errors.append(f"{what}: the title \"{title.strip()}\" stands twice in this spec")
        title = title.strip()
        titles.add(title)
        if not one_line_of_text(entry.get("note", "")):
            errors.append(f"{what}: note must be one line of text")
        parts = entry.get("parts")
        if not isinstance(parts, list) or not parts:
            errors.append(f"{what}: parts must be a list that is not empty")
            continue
        part_errors: list[str] = []
        found_parts = []
        all_gone = True  # every start of every part fits no line, and nothing else is wrong with the parts
        for part_number, part in enumerate(parts, 1):
            part_what = f"{what}, part {part_number}"
            faults, gone = len(part_errors), []
            found = resolve_part(lines, heads, part, part_what, part_errors, gone)
            starts = 2 if isinstance(part, dict) and "range" in part else 1
            all_gone = all_gone and found is None and len(gone) == starts == len(part_errors) - faults
            if found is None:
                continue
            for start, end, other in taken:
                if found["start"] < end and start < found["end"]:
                    part_errors.append(f"{part_what}: overlaps {other} (lines {max(start, found['start']) + 1} to {min(end, found['end'])})")
            taken.append((found["start"], found["end"], part_what))
            found_parts.append(found)
        if title in archived and all_gone:
            # Its parts have left the roadmap: one line says more than one for each part.
            errors.append(
                f"{what}: the archive already has an entry \"{title}\", and the roadmap has none of its parts. "
                "If this call is a second try, the move is done; otherwise give the entry another title, such as one "
                "with the date"
            )
            continue
        if title in archived and part_errors:
            errors.append(
                f"{what}: the archive already has an entry \"{title}\", but not all of its parts have left the roadmap "
                "(below). The move is not known to be done: compare the entry with the roadmap, and move what is "
                "still there under another title"
            )
        errors += part_errors
        resolved.append({
            "what": what, "title": title, "note": str(entry.get("note", "")).strip(), "parts": found_parts,
            "archived": archived.get(title),
        })
    # After the move no part may be found again: that is how a second try knows that the move is done.
    left = [line for entry in resolved for part in entry["parts"] if part["leave"] is not None for line in leave_lines(part["leave"])]
    for entry in resolved:
        for part in entry["parts"]:
            for start in part["starts"]:
                fits = [line for line in left if (line.strip() == start.strip() if part["kind"] == "section" else line.startswith(start))]
                if fits:
                    errors.append(
                        f"{part['what']}: {json.dumps(start, ensure_ascii=False)} also fits a line that a `leave` puts into "
                        f"the roadmap ({shown(fits[0])}). Make the start longer or word the new line differently, so "
                        "that a second try finds the part gone"
                    )
    if errors:
        raise handoff.HandoffError("nothing was moved:\n- " + "\n- ".join(errors) + "\n\n" + SPEC_HELP, 2)
    return resolved


def without_blank_ends(block: list[str]) -> list[str]:
    first, last = 0, len(block)
    while first < last and not block[first].strip():
        first += 1
    while last > first and not block[last - 1].strip():
        last -= 1
    return block[first:last]


def archive_head(roadmap_name: str) -> list[str]:
    return [
        f"# Archive of {roadmap_name}",
        "",
        f"History of closed items, and wording that an edit replaced, moved out of [{roadmap_name}]({roadmap_name}) "
        "word for word. Nothing here is open or due: that stands in the roadmap. Each entry was added at the end by "
        "`archive_roadmap_parts.sh` or `edit_roadmap_lines.sh` and is not changed afterwards. The lines that begin "
        "with `> **` are the mover's: when an entry was moved, where a part stood, and a note of whoever moved it. A "
        "table's two head lines are repeated above a row that left its table.",
    ]


def part_lines(place: str, note: str, head: list[str], block: list[str]) -> list[str]:
    """Return one part as the archive holds it: where it stood, a note, and its lines."""
    return ["", " ".join(filter(None, [f"> **{place}**", note])), "", *head, *block]


def entry_lines(title: str, roadmap_name: str, when: str, note: str, body: list[str]) -> list[str]:
    """Return one entry as the archive holds it: its heading, when it was moved, and its parts."""
    return [f"# {title}", "", " ".join(filter(None, [f"{MOVED_MARK}{roadmap_name} on {when}.**", note])), *body]


def archive_with(archive_text: str | None, added: list[str], roadmap_name: str, newline: str) -> str:
    """Return the archive with ``added`` at its end, and with its head if it is new."""
    if archive_text is None or not archive_text.strip():
        base = (archive_text or "") + newline.join(archive_head(roadmap_name)) + newline
    else:
        base = archive_text if archive_text.endswith(newline) else archive_text + newline
    return base + newline.join(added) + newline


def plan(roadmap_text: str, archive_text: str | None, spec: Any, roadmap_name: str, when: str) -> dict[str, Any]:
    """Return both files as they will be, with what the move amounts to. Writes nothing."""
    lines, newline, ended = split_lines(roadmap_text, "roadmap")
    archive_lines, archive_newline, _ = split_lines(archive_text, "archive") if archive_text else ([], newline, True)
    entries = resolve(lines, archive_entries(archive_lines), spec)

    added: list[str] = []      # what the archive gains
    there: list[str] = []      # what it has already, from a move that stopped between the two files
    finished: list[str] = []
    says_open: list[dict[str, str]] = []
    for entry in entries:
        body: list[str] = []
        for part in entry["parts"]:
            block = without_blank_ends(lines[part["start"]:part["end"]])
            body += part_lines(part["place"], part["note"], part["head"], block)
            says_open += [{"part": part["what"], "line": shown(line)} for line in block if OPEN_WORD.search(line)]
        whole = entry_lines(entry["title"], roadmap_name, when, entry["note"], body)
        if entry["archived"] is None:
            added += ["", *whole]
            continue
        # The archive has the title. It is this move, stopped before the roadmap was written, only if the entry
        # is exactly what this call would write, apart from the time: the same file, notes and lines.
        start, end = entry["archived"]
        has = without_blank_ends(archive_lines[start:end])
        if len(has) > 2 and has[2].startswith(MOVED_MARK):
            has = [*has[:2], MOVED_WHEN.sub(" on WHEN.**", has[2], count=1), *has[3:]]
        if has != [*whole[:2], MOVED_WHEN.sub(" on WHEN.**", whole[2], count=1), *whole[3:]]:
            raise handoff.HandoffError(
                f"nothing was moved: {entry['what']}: the archive already has an entry \"{entry['title']}\", and it is "
                "not what this call would write (another file, note or text). Give the entry another title, such as "
                "one with the date", 2,
            )
        there += body
        finished.append(entry["title"])

    parts = sorted((part for entry in entries for part in entry["parts"]), key=lambda part: part["start"])
    kept: list[str] = []
    position = 0
    for part in parts:
        kept += lines[position:part["start"]]
        position = part["end"]
        if part["leave"] is not None:
            kept += leave_lines(part["leave"])
        elif position < len(lines) and not lines[position].strip() and (not kept or not kept[-1].strip()):
            position += 1  # one blank line where the part stood, not two
    kept += lines[position:]
    if parts and parts[-1]["end"] == len(lines) and parts[-1]["leave"] is None:
        while kept and not kept[-1].strip():
            kept.pop()  # the file ends with its last line, not with the blank line above the part
    new_roadmap = newline.join(kept) + (newline if ended and kept else "")

    new_archive = archive_with(archive_text, added, roadmap_name, archive_newline) if added else archive_text

    need = Counter(line.rstrip() for line in lines if line.strip())
    have = Counter(line.rstrip() for line in [*kept, *added, *there] if line.strip())
    lost = [line for line, count in need.items() if have[line] < count]
    if lost:  # a fault of this module, not of the caller: say so and stop before anything is written
        listed = "\n- ".join(shown(line) for line in lost[:10])
        raise handoff.HandoffError(f"nothing was moved: {len(lost)} lines of the roadmap would be in neither file:\n- {listed}", 1)
    if archive_text and not (new_archive or "").startswith(archive_text):
        raise handoff.HandoffError("nothing was moved: the archive would lose text that it has", 1)

    return {
        "roadmap": new_roadmap, "archive": new_archive,
        "result": {
            "entries": [entry["title"] for entry in entries],
            "finished_earlier_move": finished,
            "parts_moved": len(parts),
            "lines_moved": sum(part["end"] - part["start"] for part in parts),
            "roadmap_bytes_before": len(roadmap_text.encode()), "roadmap_bytes": len(new_roadmap.encode()),
            "archive_bytes_before": len((archive_text or "").encode()), "archive_bytes": len((new_archive or "").encode()),
            "every_line_kept": True,
            "long_parts": [
                {"part": part["what"], "lines": f"{part['start'] + 1}-{part['end']}",
                 "last_line": shown(without_blank_ends(lines[part["start"]:part["end"]])[-1])}
                for entry in entries for part in entry["parts"] if part["end"] - part["start"] > 1
            ],
            "says_open_count": len(says_open), "says_open": says_open[:SAYS_OPEN_LIMIT],
        },
    }


def read_whole(path: Path) -> str:
    """Read a file without changing its line endings."""
    return path.read_bytes().decode("utf-8")


class Changed(Exception):
    """A file is no longer what the move was planned on."""


def write_whole(path: Path, text: str, mode: int, unchanged: Callable[[], bool]) -> None:
    """Replace a file in one step, so that a reader never sees half of it, and keep its permissions.

    ``unchanged`` is asked when the new file is ready, right before it takes the old one's
    place: writing it takes time, in which an editor may save.
    """
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".archive_roadmap_parts.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(text.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.chmod(name, mode)
        if not unchanged():
            raise Changed(str(path))
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def locked(paths: list[Path]) -> list[Any]:
    """Take one lock for each file, in a fixed order, and wait for a move that runs on it."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    locks = []
    names = set()
    for path in paths:  # the folder's identity and the name without its case: one file has many spellings
        folder = path.parent.stat()
        name = unicodedata.normalize("NFC", path.name).casefold()
        names.add(hashlib.sha256(f"{folder.st_dev}:{folder.st_ino}:{name}".encode()).hexdigest()[:24])
    for name in sorted(names):
        lock = open(LOCK_DIR / f"{name}.lock", "a", encoding="utf-8")
        fcntl.flock(lock, fcntl.LOCK_EX)
        locks.append(lock)
    return locks


def both_files(roadmap: Path, archive: Path) -> tuple[Path, Path]:
    """Return the two paths with links followed, or say why they cannot be a roadmap and its archive."""
    roadmap, archive = roadmap.resolve(), archive.resolve()  # a link is followed, not replaced by a file
    if not roadmap.is_file():
        raise handoff.HandoffError(f"the roadmap {roadmap} is not a file", 2)
    if not one_line_of_text(roadmap.name):  # the name goes into the archive, in a line of its own
        raise handoff.HandoffError(f"the roadmap's file name has a line end in it: {roadmap.name!r}", 2)
    if archive.exists() and (not archive.is_file() or archive.samefile(roadmap)):
        raise handoff.HandoffError(f"the archive {archive} must be a file, and another one than the roadmap", 2)
    if not archive.parent.is_dir():
        raise handoff.HandoffError(f"the archive's folder {archive.parent} does not exist", 2)
    return roadmap, archive


def replace_both(
    roadmap: Path, archive: Path, roadmap_text: str, archive_text: str | None,
    new_roadmap: str, new_archive: str | None, nothing: str, half_done: str,
) -> None:
    """Write the new archive, then the new roadmap, each only while both files are what was read.

    The archive comes first: the roadmap's lines may leave only while the archive holds them.
    ``nothing`` and ``half_done`` are the messages for a run that wrote neither file, and for
    one that wrote the archive and not the roadmap; each has a ``{why}``.
    """
    mode = roadmap.stat().st_mode & 0o7777

    def now_archive() -> str | None:
        return read_whole(archive) if archive.exists() else None

    def unchanged() -> bool:  # asked before the archive is replaced: the file that is replaced is read last
        return read_whole(roadmap) == roadmap_text and now_archive() == archive_text

    archive_written = new_archive != archive_text
    if archive_written:
        try:
            write_whole(archive, new_archive, archive.stat().st_mode & 0o7777 if archive.exists() else mode, unchanged)
        except Changed as exc:
            raise handoff.HandoffError(nothing.format(why="the roadmap or the archive changed while this ran"), 1) from exc
        except OSError as exc:
            raise handoff.HandoffError(nothing.format(why=f"the archive could not be written ({exc})"), 1) from exc
    try:
        # Look at both once more: the archive first and the roadmap last, so that the least time passes
        # before it is replaced.
        write_whole(roadmap, new_roadmap, mode, lambda: now_archive() == new_archive and read_whole(roadmap) == roadmap_text)
    except Changed as exc:
        if not archive_written:
            raise handoff.HandoffError(nothing.format(why="the roadmap or the archive changed while this ran"), 1) from exc
        raise handoff.HandoffError(half_done.format(why="or the archive changed while this ran, and the roadmap was left as it is"), 1) from exc
    except OSError as exc:
        if not archive_written:
            raise handoff.HandoffError(nothing.format(why=f"the roadmap could not be written ({exc})"), 1) from exc
        raise handoff.HandoffError(half_done.format(why=f"could not be written ({exc})"), 1) from exc


def archive_parts(roadmap: Path, archive: Path, spec: Any, *, dry_run: bool = False) -> dict[str, Any]:
    roadmap, archive = both_files(roadmap, archive)
    locks = locked([roadmap, archive])
    try:
        try:
            roadmap_text = read_whole(roadmap)
            archive_text = read_whole(archive) if archive.exists() else None
        except (OSError, UnicodeDecodeError) as exc:
            raise handoff.HandoffError(f"cannot read the roadmap or the archive as UTF-8 text: {exc}", 2) from exc
        planned = plan(roadmap_text, archive_text, spec, roadmap.name, now_text())
        result = {"roadmap": str(roadmap), "archive": str(archive), "dry_run": dry_run, **planned["result"]}
        if dry_run:
            return result
        replace_both(
            roadmap, archive, roadmap_text, archive_text, planned["roadmap"], planned["archive"],
            nothing="nothing was moved: {why}; run it again",
            half_done=(
                "the move is half done: the archive has the entries, but the roadmap {why}, so the moved text is in both "
                "files and none is lost. Run the same call again, with the same spec: it finds the entries in the archive "
                "and takes the text out of the roadmap"
            ),
        )
        return result
    finally:
        for lock in locks:
            lock.close()


def as_text(result: dict[str, Any]) -> str:
    lines = [
        f"moved: parts {result['parts_moved']}, lines {result['lines_moved']}" + (" (dry run: nothing written)" if result["dry_run"] else ""),
        f"entries: {'; '.join(result['entries'])}",
        f"roadmap: {result['roadmap_bytes_before']:,} -> {result['roadmap_bytes']:,} bytes ({result['roadmap']})",
        f"archive: {result['archive_bytes_before']:,} -> {result['archive_bytes']:,} bytes ({result['archive']})",
        f"every_line_kept: {'yes' if result['every_line_kept'] else 'no'}",
    ]
    if result["finished_earlier_move"]:
        lines.append(f"finished_earlier_move: {'; '.join(result['finished_earlier_move'])} (the archive had them; only the roadmap changed)")
    lines.append(f"long_parts: {len(result['long_parts'])}" + (", each with its last line: does it end where you meant?" if result["long_parts"] else ""))
    lines += [f"  {part['part']}, lines {part['lines']}: {part['last_line']}" for part in result["long_parts"]]
    lines.append(f"says_open: {result['says_open_count']}")
    if result["says_open"]:
        lines[-1] += " moved lines have the word \"open\": is each done, or in the roadmap as well?"
    lines += [f"  {found['part']}: {found['line']}" for found in result["says_open"]]
    if result["says_open_count"] > len(result["says_open"]):
        lines.append(f"  and {result['says_open_count'] - len(result['says_open'])} more")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="archive_roadmap_parts.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Move parts of a roadmap file into the archive beside it, word for word, and print one JSON object.\n"
            "Every part must be found exactly once, or nothing is written. Before it writes, the command checks\n"
            "that every line of the roadmap is in the new roadmap or in the archive. The archive only gains text at\n"
            "its end. One move at a time runs on a file."
        ),
        epilog=(
            SPEC_HELP + "\n"
            "\nfields: roadmap, archive, dry_run, entries, parts_moved, lines_moved, roadmap_bytes_before, roadmap_bytes,\n"
            "archive_bytes_before, archive_bytes, every_line_kept; long_parts (each part of several lines with its line\n"
            "numbers and its last line: see that it ends where you meant); says_open_count, says_open (moved lines with\n"
            f"the word \"open\", at most {SAYS_OPEN_LIMIT}: see that each is done or stands in the roadmap too);\n"
            "finished_earlier_move (entries that the archive had from a run that stopped before it wrote the roadmap)\n"
            "\nexit status: 0 moved, or would move with --dry-run; 2 for a spec that does not fit the files, with every\n"
            "fault listed, and nothing written; 1 if a file changed during the run or could not be written: the\n"
            "message says whether nothing was moved or the move is half done, and the same call again finishes it.\n"
            "\nexample:\n"
            "  archive_roadmap_parts.sh docs/roadmap.md --text --dry-run --spec - <<'EOF'\n"
            '  {"title": "Item 1: recovered companies", "parts": [\n'
            '    {"line": "| 1 | Finish the review", "leave": "| 1 | Recovered companies | closed | `c4719ba`, [log](x.md) |"},\n'
            '    {"section": "## 1. Recovered companies"},\n'
            '    {"range": ["**Run by hand on 2026-12-28**", "4. Next:"], "note": "Its last check passed 12-29."}]}\n'
            "  EOF\n"
        ),
    )
    parser.add_argument("roadmap", type=Path, help="the roadmap file")
    parser.add_argument("--spec", required=True, metavar="FILE", help="JSON file that names the parts, or - for standard input")
    parser.add_argument("--archive", type=Path, default=None, help=f"the archive file; default: {ARCHIVE_NAME} beside the roadmap")
    parser.add_argument("--dry-run", action="store_true", help="check the spec and print what would move; write nothing")
    parser.add_argument("--text", action="store_true", help="print plain lines instead of JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        try:
            spec = json.loads(sys.stdin.read() if args.spec == "-" else Path(args.spec).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise handoff.HandoffError(f"cannot read the spec as JSON: {exc}\n\n{SPEC_HELP}", 2) from exc
        archive = args.archive or args.roadmap.with_name(ARCHIVE_NAME)
        result = archive_parts(args.roadmap, archive, spec, dry_run=args.dry_run)
    except handoff.HandoffError as exc:
        print(f"archive_roadmap_parts: {exc}", file=sys.stderr)
        return exc.exit_code
    print(as_text(result) if args.text else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
