"""Close one roadmap item. The archive is both the readable record and the undo log."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agents.orchestration import archive_roadmap_parts as archive
from agents.orchestration import handoff


NUMBER = r"[0-9]+[a-z]?"
SECTION = re.compile(rf"^({NUMBER})\.(?:\s|$)")
CLOSED = re.compile(r"^(?:\d{4}-\d\d-\d\d(?: \d\d:\d\d)?[: ]+)?(?:closed|finished|done)\b(?!\s+when)", re.I)
FINISHED = "- **Finished:**"
MARK = "<!-- roadmap-item-v1 "
OLD_EDIT = re.compile(r"^(?:Replaced|Dropped) on \d{4}-\d\d-\d\d at \d\d:\d\d:")
REFERENCE = re.compile(
    rf"\b(?:items?|jobs?|workers?|watch(?:es)?(?: on)?|for item)\s+"
    rf"(?P<ids>#?{NUMBER}\b(?:\s*(?:,|and|&)\s*#?{NUMBER}\b)*)", re.I,
)


def refuse(message: str) -> handoff.HandoffError:
    return handoff.HandoffError("nothing was changed: " + message, 2)


def plain(text: str) -> str:
    return text.strip().strip("*_'`").casefold()


def fields(line: str) -> list[str]:
    return [cell.strip() for cell in archive.cells(line) or []]


@dataclass
class Row:
    index: int
    name: str
    status: str
    table: int

    @property
    def light(self) -> bool:
        return bool(re.match(r"^light job\b", plain(self.name)))


class Roadmap:
    """Index the status and worker tables separately from references to their items."""

    def __init__(self, lines: list[str]):
        self.lines = lines
        self.heads = archive.headings(lines)
        self.code = {i for a, b in archive.fenced_blocks(lines) for i in range(a, b)}
        self.sections: dict[str, list[int]] = {}
        self.rows: dict[str, list[Row]] = {}
        self.workers: dict[str, list[Row]] = {}
        self.finished = []
        self.titles = {}
        self.tables = {}
        self.table_at = {}
        title = ""
        register = ""
        table = -1
        for i, line in enumerate(lines):
            if i in self.code:
                continue
            if i in self.heads:
                level, title = self.heads[i]
                if level == 2 and (match := SECTION.match(title)):
                    self.sections.setdefault(match[1], []).append(i)
                title = title.casefold()
                if level <= 2:
                    register = title
            self.titles[i] = register
            if title == "at a glance" and line.startswith(FINISHED):
                self.finished.append(i)
            cells = fields(line)
            if not cells:
                table = -1
                continue
            if i + 1 < len(lines) and archive.TABLE_RULE.match(lines[i + 1]):
                table = i
                self.tables[i] = [plain(c) for c in cells]
                continue
            if table >= 0:
                self.table_at[i] = self.tables[table]
            if table < 0 or not (number := re.fullmatch(rf"({NUMBER})(?:\s+\(.+\))?", cells[0])):
                continue
            names = self.tables[table]
            if names[0] not in ("#", "item", "id", "number", "no.") or register.startswith(
                ("open with", "open question", "waiting for you", "questions", "timer", "steps owed",
                 "owed steps", "watch", "follow-up", "future item")
            ):
                continue
            state = next((k for k in ("status", "state") if k in names), None)
            worker = not state and ("pane" in names or "worker" in names)
            if not state and not worker:
                continue
            label = next((k for k in ("name", "item", "job", "task") if k in names[1:]), None)
            name = cells[names.index(label)] if label and names.index(label) < len(cells) else cells[0]
            status = cells[names.index(state)] if state and len(cells) == len(names) else ""
            target = self.workers if worker else self.rows
            target.setdefault(number[1], []).append(Row(i, name, status, table))

    def end(self, start: int) -> int:
        return next((i for i, (level, _) in self.heads.items() if i > start and level <= 2), len(self.lines))

    def finished_line(self) -> int:
        if len(self.finished) != 1:
            raise refuse('expected one "- **Finished:**" under "## At a glance"')
        return self.finished[0]

    def blockers(self, number: str) -> list[str]:
        """Read the live registers. A date, session, question or F number is not an item ID."""
        faults = []
        exact = rf"(?<![\w.:-]){number}(?![\w-])"
        for i, title in self.titles.items():
            line = self.lines[i]
            clean = line.replace("*", "").replace("`", "")
            cells = fields(clean)
            first = cells[0] if cells else re.sub(r"^[-+]\s+", "", clean.strip())
            explicit = any(re.search(exact, m["ids"]) for m in REFERENCE.finditer(clean))
            named = re.search(rf"{exact}(?:\s+\([\w-]+\)|\.[a-z][\w-]*)", clean)
            direct = re.match(rf"^#?{number}\b(?![-:]\d)", first)
            columns = self.table_at.get(i, [])
            assigned = any(key in ("item", "job", "for") and re.search(exact, value)
                           for key, value in zip(columns, cells))
            refers = explicit or named or direct or assigned
            reason = None
            if title.startswith(("follow-up", "future item")) and re.match(r"^F\d+\b", first, re.I):
                source = cells[1] if len(cells) > 1 else clean
                status = cells[-1] if cells else clean.split(":")[-1]
                if "status" in columns and len(cells) == len(columns):
                    status = cells[columns.index("status")]
                if (re.search(exact, source) or explicit or assigned) and not re.match(
                    r"^(done|closed|finished|dropped|cancelled|canceled|completed)\b", plain(status)
                ):
                    reason = "future item"
            elif title.startswith(("open with", "open question", "waiting for you", "questions")):
                question = cells or "?" in clean or re.match(r"^[- ]*(?:Q\d+|item|job)\b", clean, re.I) or direct
                if question and refers and not re.search(r"\b(?:is|are) answered\b|^[- ]*Q\d+\s*[:(]?\s*answered\b", clean, re.I):
                    reason = "open question"
            elif title.startswith("timer") and refers:
                reason = "timer"
            elif title.startswith(("steps owed", "owed steps")) and refers:
                reason = "step owed"
            elif title.startswith(("watch", "waits")) or re.search(r"\bwatch(?:es|ing)?\b", clean, re.I):
                if refers and (title.startswith(("watch", "waits", "workers")) or
                               re.match(r"^[- ]*watch", clean, re.I) or
                               any(r.index == i for r in self.rows.get(number, [])) or
                               any(w.index == i for w in self.workers.get(number, []))):
                    reason = "watch"
            if reason:
                faults.append(f"{reason} at line {i + 1}: {archive.shown(line)}")
        return faults


def reminder(lines: list[str], archived: set[str]) -> str | None:
    page = Roadmap(lines)
    due = {n for n, rows in page.rows.items() if any(CLOSED.match(plain(r.status)) for r in rows)}
    for n, starts in page.sections.items():
        if n in archived:
            due.add(n)
        elif n not in page.rows:
            for i in starts:
                if re.search(r"\bclosed\b", page.heads[i][1], re.I) or any(
                    CLOSED.match(plain(lines[j].lstrip("- "))) for j in range(i + 1, page.end(i)) if j not in page.code
                ):
                    due.add(n)
    if due:
        return "archive: closed items still in roadmap: " + ", ".join(sorted(due, key=lambda n: (int(re.match(r'\d+', n)[0]), n))) + " (use close)"
    return None


def check_reminder(roadmap: Path) -> str | None:
    """An unreadable archive must never change a run ownership result."""
    try:
        lines = archive.split_lines(archive.read_whole(roadmap), "roadmap")[0]
        path = roadmap.with_name(archive.ARCHIVE_NAME)
        closed = records(archive.split_lines(archive.read_whole(path), "archive")[0], roadmap.name)[0] if path.is_file() else {}
        return reminder(lines, set(closed))
    except (OSError, UnicodeError, handoff.HandoffError):
        return None


def digest(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def records(lines: list[str], roadmap_name: str) -> tuple[dict[str, dict], dict[str, dict]]:
    """Replay append-only events in file order. Only the last close without an undo counts."""
    closed, latest = {}, {}
    for i, line in enumerate(lines):
        if not line.startswith(MARK) or i < 3 or not lines[i - 1].startswith(archive.MOVED_MARK):
            continue
        try:
            event = json.loads(line[len(MARK):-4])
            if event["roadmap"] != roadmap_name:
                continue
            number = event["number"]
            if event["action"] == "close":
                for part in event["parts"]:
                    start = i + part["offset"]
                    part["lines"] = lines[start:start + part["count"]]
                    if digest(part["lines"]) != part["digest"]:
                        raise ValueError("archived lines changed")
                closed[number] = event
            else:
                if event["action"] != "undo-close":
                    raise ValueError("unknown action")
                event["original"] = closed.pop(number)
            latest[number] = event
        except (KeyError, ValueError, TypeError) as exc:
            raise refuse(f"invalid closure at archive line {i + 1}: {exc}") from exc
    return closed, latest


def summary(closed: dict[str, dict]) -> str:
    last = [f"{n} {e['name']}" for n, e in list(closed.items())[-3:][::-1]]
    return f"{FINISHED} {len(closed)} closed" + (". Latest: " + " · ".join(last) if last else ".")


def lookup(lines: list[str], action: dict, roadmap_name: str, live: list[str]) -> dict:
    do = action["do"]
    result = {"action": do, "changed": False}
    if do == "search-archive":
        query = action["query"].strip().casefold()
        if not query:
            raise refuse("give a nonempty search string")
        skip = set()
        if not action.get("history"):
            for title, (a, b) in archive.archive_entries(lines).items():
                if OLD_EDIT.match(title):
                    skip.update(range(a, b))
        matches = [{"line": i + 1, "text": line} for i, line in enumerate(lines)
                   if i not in skip and not line.startswith(MARK) and query in line.casefold()]
        return dict(result, matches=matches[:50], total=len(matches))
    closed, latest = records(lines, roadmap_name)
    # A crash after the first rename leaves the source unchanged. Report the
    # live state until the retry publishes the matching roadmap.
    source = digest(live)
    for n, event in latest.items():
        if event["source"] == source:
            if event["action"] == "close":
                closed.pop(n)
            else:
                closed[n] = event["original"]
    if do == "list-closed":
        return dict(result, items=[{k: event[k] for k in ("number", "name", "result", "proof")} for event in closed.values()])
    number = action["number"]
    if number not in closed:
        raise refuse(f"no closed item {number} in the archive; see list-closed")
    event = closed[number]
    return dict(result, number=number, name=event["name"], result=event["result"], proof=event["proof"],
                text="\n".join(line for part in event["parts"] for line in part["lines"]))


def row_key(line: str) -> str:
    cells = fields(line)
    return cells[0] if cells else ""


def light_row(page: Roadmap, row: Row, event: dict, sessions: list[str], date: str) -> str:
    """Only this short row survives a light job. Undo restores this same row."""
    if not event.get("name") or not sessions:
        raise refuse("a light job needs --name and --session for each worker, plus --proof")
    if any(not archive.one_line_of_text(s) or not s.strip() for s in sessions):
        raise refuse("each --session needs a worker session ID")
    number = event["number"]
    if number in page.sections or number in page.workers:
        raise refuse("a light job has only one row; resolve its separate section or worker rows first")
    headers = page.tables[row.table]
    cells = [""] * len(headers)
    cells[0] = number
    cells[next(i for i, h in enumerate(headers) if i and h in ("name", "item", "job", "task"))] = "Light job, " + event["name"]
    status = headers.index("status" if "status" in headers else "state")
    cells[status] = f"Closed {date}. Sessions {', '.join(sessions)}. {event['proof']}"
    line = "| " + " | ".join(cells) + " |"
    if len(fields(line)) != len(headers):
        raise refuse("escape pipes in the name, sessions and proof with a backslash")
    event.update(sessions=sessions, result="Light job", date=date)
    return line


def capture(page: Roadmap, number: str, event: dict, sessions: list[str], date: str) -> list[str]:
    rows = page.rows.get(number, [])
    sections = page.sections.get(number, [])
    if len(rows) != 1 or len(sections) > 1:
        raise refuse(f"item {number} needs one status row and at most one section; found rows "
                     f"{[r.index + 1 for r in rows]} and sections {[i + 1 for i in sections]}")
    lines = page.lines
    row = rows[0]
    compact = None
    if row.light and not CLOSED.match(plain(row.status)):
        compact = light_row(page, row, event, sessions, date)
    elif sessions:
        raise refuse("--session is only for an unfinished 'Light job' row; closed legacy rows move verbatim")
    elif not event.get("result"):
        raise refuse("give the short outcome with --result")
    event["name"] = event.get("name") or row.name
    if not event["name"] or event["name"] == number:
        raise refuse("give the item's short name with --name")
    if len(event["name"]) > 60:
        raise refuse("give a short --name (up to 60 characters) for Finished")
    parts = event["parts"] = []
    body = []

    def save(start: int, end: int, **anchors: Any) -> None:
        block = [compact] if compact else lines[start:end]
        if not compact:
            body.extend(["", f"> **From lines {start + 1}–{end}.**", ""])
            if "table" in anchors:
                body.extend(anchors["table"])
        parts.append(dict(start=start, count=len(block), offset=len(body) + 1, digest=digest(block), **anchors))
        body.extend(block)

    workers = page.workers.get(number, [])
    if len({r.table for r in workers}) < len(workers):
        raise refuse(f"combine the worker rows for item {number} before closing it")
    for target in [row, *workers]:
        i, top = target.index, target.table
        if len(fields(lines[i])) != len(page.tables[top]):
            raise refuse(f"malformed row at line {i + 1}")
        save(i, i + 1, table=lines[top:top + 2], before=row_key(lines[i - 1]),
             after=row_key(lines[i + 1]) if i + 1 < len(lines) else "")
    if sections:
        start = sections[0]
        end = page.end(start)
        if any(start <= r.index < end for tables in (page.rows, page.workers) for group in tables.values() for r in group):
            raise refuse(f"the section at line {start + 1} overlaps a status or worker table")
        previous = [i for i, (level, _) in page.heads.items() if level <= 2 and i < start]
        save(start, end, before=lines[previous[-1]] if previous else "", after=lines[end] if end < len(lines) else "")
    return body


def insertion(page: Roadmap, part: dict) -> int:
    """Resolve anchors by table and row identity, or by section headings, never by stale offsets."""
    lines = page.lines
    if "table" in part:
        tables = [top for top in page.tables if lines[top:top + 2] == part["table"]]
        if len(tables) != 1:
            raise refuse("the original table has changed or is ambiguous")
        top = tables[0]
        end = next((i for i in range(top + 2, len(lines)) if not fields(lines[i])), len(lines))
        keys = {i: row_key(lines[i]) for i in range(top + 1, end)}
    else:
        keys = {i: lines[i] for i, (level, _) in page.heads.items() if level <= 2}
    before = [i for i in keys if keys[i] == part["before"]]
    after = [i for i in keys if keys[i] == part["after"]]
    if len(before) > 1 or len(after) > 1 or (before and after and before[0] >= after[0]):
        raise refuse("the item's neighbours are ambiguous or reordered")
    if after:
        return after[0]
    if before:
        return before[0] + 1 if "table" in part else page.end(before[0])
    raise refuse("cannot find the item's original neighbours")


def plan(lines: list[str], newline: str, ended: bool, archive_text: str | None, history: list[str],
         archive_newline: str, action: dict, roadmap_name: str, when: str) -> dict:
    page = Roadmap(lines)
    closed, latest = records(history, roadmap_name)
    do, number = action["do"], action["number"]
    if not re.fullmatch(NUMBER, number):
        raise refuse("expected an exact number, optionally followed by one lowercase letter")
    prior = latest.get(number)
    present = number in page.rows or number in page.sections or number in page.workers
    retry = prior and prior["action"] == do
    result = dict(action=do, number=number, changed=False)
    if retry and present == (do == "undo-close"):
        return {"result": result}
    source = digest(lines)
    if retry and prior["source"] != source:
        raise refuse(f"item {number} conflicts with the archive; the roadmap has changed since the interrupted move")
    for n, last in latest.items():
        if last["source"] == source and not (n == number and retry):
            raise refuse(f"an interrupted {last['action']} {n} must finish first; repeat that call")
    at = page.finished_line()
    event = dict(action=do, number=number, source=source, roadmap=roadmap_name)
    changes = []
    if do == "close":
        for key in ("name", "result", "proof"):
            value = action.get(key)
            if key in ("name", "result") and value is None:
                continue
            if not archive.one_line_of_text(value) or not value.strip():
                raise refuse(f"--{key} must be a nonempty line")
            event[key] = value.strip()
        if faults := page.blockers(number):
            raise refuse(f"item {number} still has work:\n" + "\n".join(faults))
        body = capture(page, number, event, action.get("session") or [], (prior if retry else {}).get("date", when[:10]))
        if retry and any(prior.get(k) != event.get(k) for k in ("name", "result", "proof", "sessions")):
            raise refuse("repeat the interrupted close with the original name, result, sessions and proof")
        closed[number] = event
        for part in event["parts"]:
            changes.append((part["start"], part["count"], []))
        note = f"{event['result']} — {event['proof']}"
        title = f"Closed item {number}: {event['name']}"
        if "sessions" in event:
            note, title = "", f"Closed light job {number}"
            result["light_job"] = True
    else:
        original = prior["original"] if retry else closed.get(number)
        if not original or present:
            raise refuse(f"item {number} must be closed and absent from the roadmap to undo it")
        closed[number] = original
        if not retry and lines[at] != summary(closed):
            raise refuse("Finished has been edited since close; preserve that edit before undoing")
        del closed[number]
        for part in original["parts"]:
            changes.append((insertion(page, part), 0, part["lines"]))
        title, note, body = f"Undo close of item {number}", "Restored to the roadmap.", []
    finished = summary(closed)
    changes.append((at, 1, [finished]))
    kept = lines.copy()
    for start, count, replacement in sorted(changes, reverse=True):
        kept[start:start + count] = replacement
    new_archive = archive_text
    if not retry:
        mark = MARK + json.dumps(event, ensure_ascii=False, separators=(",", ":")) + " -->"
        added = ["", *archive.entry_lines(f"{title} ({len(history) + 1})", roadmap_name, when, note, [mark, *body])]
        added.extend(["", *archive.entry_lines(f"Replaced on {when}: Finished ({len(history) + 1})", roadmap_name,
                                                when, "", ["", lines[at]])])
        new_archive = archive.archive_with(archive_text, added, roadmap_name, archive_newline)
    new_history = archive.split_lines(new_archive, "archive")[0]
    required = Counter(lines)
    if result.get("light_job"):
        required.subtract([lines[page.rows[number][0].index]])
    if not new_archive.startswith(archive_text or "") or required - Counter(kept + new_history):
        raise handoff.HandoffError("the archive or roadmap would lose lines", 1)
    if do == "close" and not retry:
        records(new_history, roadmap_name)
    result.update(changed=True, every_line_kept=not result.get("light_job"), finished=finished, finished_earlier_move=bool(retry))
    return {"roadmap": newline.join(kept) + (newline if ended else ""), "archive": new_archive, "result": result}
