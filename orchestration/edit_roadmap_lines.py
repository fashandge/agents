"""Make the routine edits of a roadmap file from the new text alone, and print one line.

An orchestrator that follows a roadmap for days edits it at every event: a decision, a
question, a timer, an item's state.  An edit that names the old text makes it write that
text once more, and a state of a thousand characters fills the screen of whoever watches
the session.  Here an entry is named by how its first line starts, a cell by its row and
its column, and a place by its heading, so that only the new text is written.

An entry is a row of a table, a list item with the indented lines below it, or else one
line.  Every start must fit exactly one line, or nothing is written.  Lines of fenced
code are examples, not entries: no start fits one, and nothing is put among them.  A
fenced block that a list item takes along goes with it whole.

The roadmap is often committed nowhere, so nothing else has the text:

- What an edit takes out of the roadmap, the wording that it replaces or drops, is added
  at the end of the archive beside it, word for word, in the form of
  ``archive_roadmap_parts``.  A wrong start therefore loses nothing.
- Before it writes, the command checks that every line of the roadmap as it was is in the
  new roadmap or in the archive, as often as before.
- The archive is written first, and both files are read once more right before they are
  replaced, under the lock of ``archive_roadmap_parts``: an editor that saved meanwhile
  stops the run.

The times of the block "At a glance" come from the clock, not from the caller.

Claude Code shows the user the lines of every file that a shell command changed, also in
a file that git does not track, so each edit here would still put the roadmap's old and
new line and the archive's new entry on the screen.  It leaves out what git ignores, as
the rules stand when a session starts: ``exclude-from-git`` adds the roadmap's files to
the local exclude list of their repository.

``glance`` also reminds a session whose context is above the limit of ``context_size`` to
compact itself: an orchestrator runs it at every event.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from agents.orchestration import archive_roadmap_parts
from agents.orchestration import context_size
from agents.orchestration import handoff
from agents.orchestration import roadmap_closures


NOTHING = "nothing was changed"
LONG_ENTRY = 600
NOW_MARK = "{now}"
GLANCE_HEADING = "At a glance"
GLANCE_LISTS = {"finished": "Finished", "in-flight": "In flight", "next": "Next"}
GLANCE_TIMES = "As of 2026-12-29 08:24. Last shown: 2026-12-29 08:24."
TIME = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}"
# Only the two times change in this line, so it may hold nothing else: what stood behind them would be lost.
STAMP = re.compile(rf"^(\s*As of )({TIME})(\. Last shown: )({TIME})(\.\s*)$")
STAMP_LIKE = re.compile(r"^\s*As of .*Last shown:")
LIST_ITEM = re.compile(r"^([ \t]*)(?:[-*+]|\d+[.)])[ \t]+\S")
BULLET = re.compile(r"^[ \t]*[-*+][ \t]+\S")
# The lists of the items that are not finished name each item with its short name, so that the user knows which is which.
GLANCE_NAMED = ("in-flight", "next")
ITEM_LINE = re.compile(r"^- \d+[a-z]? \([^()\s][^()]*\): \S")
DATE_LINE = re.compile(r"^- (?:\d{4}-)?\d{2}-\d{2}(?: \d{2}:\d{2})?[:, ] ?\S")
FUTURE_LINE = re.compile(r"^- F\d+: \S")  # a future item has a number of its own and no label
ITEM_WITHOUT_NAME = re.compile(r"\bitem (\d+[a-z]?)\b(?! \()")
NO_ITEMS = re.compile(r"^nothing\b", re.IGNORECASE)
ITEM_FORM = '"- 8 (one-table): step 2 in review"'
UNESCAPED_PIPE = archive_roadmap_parts.UNESCAPED_PIPE
TITLE_START = 60
BELOW_SHOWN = 60
TITLE_WHEN = re.compile(r" on \d{4}-\d{2}-\d{2} at \d{2}:\d{2}:")
GIT_EXCLUDE_NOTE = "# Files of a roadmap, left out by `edit_roadmap_lines.sh exclude-from-git`: git status and Claude Code do not show their changes"
VERBS = {"replace": "Replaced", "set-cell": "Replaced", "drop": "Dropped", "glance": "Replaced"}


def clock_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def refuse(faults: list[str] | str) -> handoff.HandoffError:
    if isinstance(faults, str):
        return handoff.HandoffError(f"{NOTHING}: {faults}", 2)
    return handoff.HandoffError(f"{NOTHING}:\n- " + "\n- ".join(faults), 2)


def quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def given_lines(text: str | None) -> list[str]:
    """Return the caller's text as lines, without blank lines at its ends, the mark for the time still in it."""
    if text is None or not text.strip():
        raise refuse("this action needs the new text on standard input, and got none")
    lines = text.replace("\r\n", "\n").split("\n")
    if any("\r" in line for line in lines):
        raise refuse("the new text has a carriage return that is not part of a CRLF line end")
    return [line.rstrip() for line in archive_roadmap_parts.without_blank_ends(lines)]


def with_time(given: list[str], clock: str) -> list[str]:
    return [line.replace(NOW_MARK, clock) for line in given]


def says_the_same(given: list[str], have: list[str]) -> bool:
    """Tell whether lines of the roadmap are the caller's text, with any time where the text has the mark.

    The same call a minute later is then still the same call: a second try changes nothing.
    """
    if len(given) != len(have):
        return False
    return all(
        re.fullmatch(re.escape(line).replace(re.escape(NOW_MARK), TIME), other) for line, other in zip(given, have)
    )


def heading_above(heads: dict[int, tuple[int, str]], index: int) -> str:
    above = [at for at in heads if at <= index]
    return heads[max(above)][1] if above else ""


def place_of(heads: dict[int, tuple[int, str]], index: int) -> str:
    above = heading_above(heads, index)
    return f'From "{above}".' if above else "From the top of the file."


def section(lines: list[str], heads: dict[int, tuple[int, str]], heading: str) -> tuple[int, int]:
    """Return the half-open range of the section with this heading line, up to the next heading of its level or above."""
    have = "; ".join(lines[index].strip() for index in sorted(heads))
    if not heading.strip():  # an empty shell variable must not turn "in this section" into "anywhere"
        raise refuse(f"--under must not be empty: it is a heading line, whole; the roadmap's headings: {have}")
    found = [index for index in heads if lines[index].strip() == heading.strip()]
    if len(found) != 1:
        raise refuse(f"{len(found)} headings are exactly {quoted(heading)}; the roadmap's headings: {have}")
    return section_at(lines, heads, found[0])


def section_at(lines: list[str], heads: dict[int, tuple[int, str]], start: int) -> tuple[int, int]:
    level = heads[start][0]
    return start, next((index for index in sorted(heads) if index > start and heads[index][0] <= level), len(lines))


def scope_of(lines: list[str], heads: dict[int, tuple[int, str]], under: str | None) -> tuple[int, int]:
    return (0, len(lines)) if under is None else section(lines, heads, under)


def code_ends(lines: list[str]) -> dict[int, int]:
    """Map the index of each line of fenced code to the end of its block."""
    return {index: end for start, end in archive_roadmap_parts.fenced_blocks(lines) for index in range(start, end)}


def one_start(lines: list[str], code: dict[int, int], start: str, scope: tuple[int, int], under: str | None, option: str) -> int:
    """Return the index of the one line in the scope, outside fenced code, that starts with ``start``."""
    if not start.strip():
        raise refuse(f"{option} must not be empty: it is how the line starts")
    found = [index for index in range(*scope) if index not in code and lines[index].startswith(start)]
    if len(found) == 1:
        return found[0]
    where = "in the roadmap" if under is None else f"under {quoted(under)}"
    if not found:
        in_code = sum(1 for index in range(*scope) if index in code and lines[index].startswith(start))
        raise refuse(
            f"{option}: no line {where} starts with {quoted(start)}"
            + (f", outside fenced code ({in_code} inside, which are examples)" if in_code else "")
            + ". A start is the line's first characters, as they are in the file"
            + ("; `show` prints the headings, `show --under` a section" if under is None else "")
        )
    listed = "; ".join(f"line {index + 1}: {archive_roadmap_parts.shown(lines[index])}" for index in found[:5])
    narrow = ", or name its section with --under" if under is None else ""
    raise refuse(f"{option}: {len(found)} lines {where} start with {quoted(start)}; make it longer{narrow} ({listed})")


def entry_end(lines: list[str], heads: dict[int, tuple[int, str]], code: dict[int, int], start: int) -> int:
    """Return where the entry that begins at ``start`` ends: a list item takes the deeper lines below it along.

    It ends before the next heading at the latest, also one that is indented: sections end there too.  A fenced
    block whose first line belongs to the item goes with it whole, however its other lines are indented.
    """
    item = LIST_ITEM.match(lines[start])
    if not item:
        return start + 1
    depth = len(item.group(1))
    end = index = start + 1
    while index < len(lines):
        if not lines[index].strip():
            index += 1
        elif index in heads or indent(lines[index]) <= depth:
            break
        else:
            end = index = code.get(index, index + 1)
    return end


cells = archive_roadmap_parts.cells


def columns(lines: list[str], row: int) -> list[str] | None:
    """Return the column names of the table that a row stands in, or None if it has no head above it."""
    head = archive_roadmap_parts.table_head(lines, row)
    found = cells(head[0]) if head else None
    return None if found is None else [cell.strip() for cell in found]


def row_faults(rows: list[str], names: list[str] | None) -> list[str]:
    """Say what keeps new lines from being rows of a table with these columns."""
    faults = []
    for row in rows:
        found = cells(row)
        if found is None:
            faults.append(f"the new line is not a row of a table, which begins and ends with |: {archive_roadmap_parts.shown(row)}")
        elif names is not None and len(found) != len(names):
            faults.append(
                f"the new row has {len(found)} cells and the table has {len(names)} columns ({' | '.join(names)}); "
                f"a | inside a cell is written \\|: {archive_roadmap_parts.shown(row)}"
            )
    return faults


def place_for_new(
    lines: list[str], heads: dict[int, tuple[int, str]], code: dict[int, int], under: str | None, after: str | None, text: list[str],
) -> tuple[int, list[str], int | None]:
    """Return where new lines go, the lines with the blank lines that the place needs, and the entry that they follow."""
    scope = scope_of(lines, heads, under)
    is_rows = all(line.startswith("|") for line in text) and not any(archive_roadmap_parts.TABLE_RULE.match(line) for line in text)
    if after is not None:
        anchor = one_start(lines, code, after, scope, under, "--after")
        if lines[anchor].startswith("|"):
            names = columns(lines, anchor)
            if names is None:  # below a head line the new row would stand between the table's two head lines
                raise refuse(
                    f"--after: line {anchor + 1} is not a row below a table's two head lines "
                    f"({archive_roadmap_parts.shown(lines[anchor])}). Name a row, or give --under alone: the new row "
                    "then goes below the last row of the section's first table"
                )
            faults = row_faults(text, names)
            if faults:
                raise refuse(faults)
            return anchor + 1, text, anchor
        if LIST_ITEM.match(lines[anchor]):
            return entry_end(lines, heads, code, anchor), text, anchor
        return anchor + 1, ["", *text], anchor
    if under is None:
        raise refuse("add needs --under with a heading line, --after with the start of a line, or both")
    top = scope[0]
    body_end = next((index for index in sorted(heads) if index > top), len(lines))  # its own text, before a heading below it
    if is_rows:
        first = next(
            (index for index in range(top + 1, body_end - 1)
             if index not in code and lines[index].startswith("|") and archive_roadmap_parts.TABLE_RULE.match(lines[index + 1])), None,
        )
        if first is None:
            raise refuse(
                f"the new text is a row of a table, and {quoted(under)} has no table before its next heading, "
                "outside fenced code. "
                "Name the row that it follows with --after, or give the table's two head lines with the row"
            )
        last = first + 1
        while last + 1 < body_end and lines[last + 1].startswith("|"):
            last += 1
        head = cells(lines[first])
        faults = row_faults(text, None if head is None else [cell.strip() for cell in head])
        if faults:
            raise refuse(faults)
        return last + 1, text, None
    if LIST_ITEM.match(text[0]) and indent(text[0]) == 0:
        first = next(
            (index for index in range(top + 1, body_end)
             if index not in code and LIST_ITEM.match(lines[index]) and indent(lines[index]) == 0), None,
        )
        if first is not None:
            last, index = first, first + 1
            while index < body_end:
                if not lines[index].strip():
                    index += 1
                elif index in code and lines[index][0] in " \t":  # code of an item: the list goes on behind the whole block
                    index = code[index]
                    last = index - 1
                elif index not in code and (LIST_ITEM.match(lines[index]) or lines[index][0] in " \t"):
                    last, index = index, index + 1
                else:
                    break
            return last + 1, text, None
    last = max(index for index in range(top, body_end) if lines[index].strip())
    below = last + 1 < len(lines) and bool(lines[last + 1].strip())
    return last + 1, ["", *text, *([""] if below else [])], None


def already_there(
    lines: list[str], code: dict[int, int], given: list[str], scope: tuple[int, int], at: int, blank_above: bool, anchor: int | None,
) -> int | None:
    """Return where the same call put these lines before, or None: a second try adds nothing.

    Only the places where that call would have put them count, inside the scope and outside fenced
    examples. Below an entry that is right behind it, or as the entry's last lines, which lines that are
    indented more than a list item became; with a blank line between if the entry is a paragraph. Under a
    heading alone it is the section's own text above the place, where later lines may stand between.
    """
    size = len(given)
    if anchor is None:
        places = list(range(scope[0] + 1, at - size + 1))
    elif blank_above:
        places = [at + 1] if at < len(lines) and not lines[at].strip() else []
    else:
        places = [at, at - size] if at - size > anchor else [at]
    for place in places:
        inside_an_example = place in code and place - 1 in code and code[place - 1] == code[place]
        if scope[0] <= place and place + size <= scope[1] and not inside_an_example and says_the_same(given, lines[place:place + size]):
            return place
    return None


def glance(lines: list[str], heads: dict[int, tuple[int, str]]) -> tuple[tuple[int, int], int]:
    """Return the range of the section "At a glance" and the index of its line with the two times."""
    found = [index for index, (_, title) in heads.items() if title.casefold() == GLANCE_HEADING.casefold()]
    if len(found) != 1:
        have = "; ".join(lines[index].strip() for index in sorted(heads))
        raise refuse(f'{len(found)} headings are "{GLANCE_HEADING}"; the roadmap\'s headings: {have}')
    scope = section_at(lines, heads, found[0])
    code = code_ends(lines)
    stamps = [index for index in range(*scope) if index not in code and STAMP.match(lines[index])]
    if not stamps:
        near = [index for index in range(*scope) if index not in code and STAMP_LIKE.match(lines[index])]
        if near:
            raise refuse(
                f"line {near[0] + 1} has the two times but is not exactly like \"{GLANCE_TIMES}\" "
                f"({archive_roadmap_parts.shown(lines[near[0]])}). Only the times of that line are kept: give each "
                "the form 2026-12-29 08:24, and move what else stands in the line to a line of its own"
            )
        raise refuse(f'under "{GLANCE_HEADING}" no line reads like "{GLANCE_TIMES}"; add that line first, with any two times')
    return scope, stamps[0]


def glance_block(lines: list[str], heads: dict[int, tuple[int, str]], scope: tuple[int, int], stamp: int) -> list[str]:
    """Return the block as it is shown: the line with the times and the three lists."""
    code = code_ends(lines)
    end = stamp + 1
    for label in GLANCE_LISTS.values():
        found = [index for index in range(*scope) if index not in code and lines[index].startswith(f"- **{label}:**")]
        if found:
            end = max(end, entry_end(lines, heads, code, found[0]))
    return lines[stamp:end]


def glance_faults(which: str, text: list[str]) -> list[str]:
    """Say what in a list of unfinished items does not name its items as the user reads them.

    Each item has a line that begins with its number and its short name; in "Next" a line may begin with a date
    instead.  Another item is mentioned with its short name too.  A list without items is the one word "Nothing.".
    """
    label = GLANCE_LISTS[which]
    if len([line for line in text if line.strip()]) == 1 and NO_ITEMS.match(text[0].strip()):
        return []
    margin = min(indent(line) for line in text if line.strip())
    items = [line[margin:] for line in text if line.strip() and indent(line) == margin]
    dated = ", with a date, \"- 12-31 07:33: the check of the nightly run\", or with a future item, \"- F12: the old view goes\"" if which == "next" else ""
    wrong = [line for line in items if not (ITEM_LINE.match(line) or (which == "next" and (DATE_LINE.match(line) or FUTURE_LINE.match(line))))]
    faults = []
    if wrong:
        faults.append(
            f'the list "{label}" has one line for each item, which begins with the item\'s number and its short name, '
            f"{ITEM_FORM}{dated}; the short name is the item's label without its number. These lines do not: "
            + "; ".join(archive_roadmap_parts.shown(line) for line in wrong)
        )
    bare = sorted({found for line in text for found in ITEM_WITHOUT_NAME.findall(line)})
    if bare:
        faults.append(
            f'the list "{label}" mentions an item without its short name: item {", item ".join(bare)}. '
            'Write "item 8 (one-table)"'
        )
    return faults


def old_form(lines: list[str], heads: dict[int, tuple[int, str]], scope: tuple[int, int]) -> list[str]:
    """Return the labels of the lists of unfinished items that a roadmap still has in the form before the short names."""
    code = code_ends(lines)
    found = []
    for which in GLANCE_NAMED:
        label = GLANCE_LISTS[which]
        starts = [index for index in range(*scope) if index not in code and lines[index].startswith(f"- **{label}:**")]
        if len(starts) != 1:
            continue
        first = lines[starts[0]][len(f"- **{label}:**"):].strip()
        below = lines[starts[0] + 1:entry_end(lines, heads, code, starts[0])]
        text = ([f"- {first}"] if first and not NO_ITEMS.match(first) else [first] if first else []) + below
        if text and glance_faults(which, text):
            found.append(label)
    return found


def unique_title(title: str, taken: dict[str, tuple[int, int]]) -> str:
    found, number = title, 1
    while found in taken:
        number += 1
        found = f"{title} ({number})"
    return found


def plan(roadmap_text: str, archive_text: str | None, action: dict[str, Any], roadmap_name: str, when: str, clock: str) -> dict[str, Any]:
    """Return both files as they will be, with what the edit amounts to. Writes nothing."""
    lines, newline, ended = archive_roadmap_parts.split_lines(roadmap_text, "roadmap", NOTHING)
    archive_lines, archive_newline, _ = (
        archive_roadmap_parts.split_lines(archive_text, "archive", NOTHING) if archive_text else ([], newline, True)
    )
    do, under = action["do"], action.get("under")
    if do in ("close", "undo-close"):
        return roadmap_closures.plan(lines, newline, ended, archive_text, archive_lines, archive_newline,
                                     action, roadmap_name, when)
    if do in ("list-closed", "show-closed", "search-archive"):
        return {"result": roadmap_closures.lookup(archive_lines, action, roadmap_name, lines)}
    heads = archive_roadmap_parts.headings(lines)
    code = code_ends(lines)
    result: dict[str, Any] = {"action": do, "changed": True}
    # Each change is a half-open range of lines and what takes its place; `taken` is what leaves, for the archive.
    changes: list[tuple[int, int, list[str]]] = []
    taken: list[dict[str, Any]] = []
    restamped: list[str] = []
    omitted: list[str] = []

    def take(start: int, end: int, note: str) -> None:
        if end == start + 1 and lines[start].startswith("|"):
            page = roadmap_closures.Roadmap(lines)
            if any(r.index == start and r.light for group in page.rows.values() for r in group):
                omitted.append(lines[start])
                result["light_job"] = True
                return
        taken.append({
            "place": place_of(heads, start), "note": note,
            "head": archive_roadmap_parts.table_head(lines, start), "block": lines[start:end], "first": lines[start],
        })

    def lines_text(start: int, count: int) -> str:
        return str(start + 1) if count <= 1 else f"{start + 1}-{start + count}"

    if do == "add":
        given = given_lines(action.get("text"))
        text = with_time(given, clock)
        at, placed, anchor = place_for_new(lines, heads, code, under, action.get("after"), text)
        first = at + (1 if placed[0] == "" else 0)
        there = already_there(lines, code, given, scope_of(lines, heads, under), at, placed[0] == "", anchor)
        if there is not None:
            result.update(changed=False, lines=lines_text(there, len(text)), under=heading_above(heads, there))
        else:
            changes.append((at, at, placed))
            result.update(
                lines=lines_text(first, len(text)), under=heading_above(heads, at - 1),
                after=archive_roadmap_parts.shown(lines[at - 1]) if at else "", chars=sum(map(len, text)),
            )
    elif do in ("replace", "drop"):
        start = one_start(lines, code, action["entry"], scope_of(lines, heads, under), under, "--entry")
        end = entry_end(lines, heads, code, start)
        result.update(lines=lines_text(start, end - start), under=heading_above(heads, start), chars_before=sum(map(len, lines[start:end])))
        if do == "drop":
            take(start, end, "Dropped by `edit_roadmap_lines.sh`.")
            # One blank line where the entry stood, not two.
            both_blank = end < len(lines) and not lines[end].strip() and (start == 0 or not lines[start - 1].strip())
            changes.append((start, end + (1 if both_blank else 0), []))
        else:
            given = given_lines(action.get("text"))
            text = with_time(given, clock)
            if lines[start].startswith("|"):
                faults = row_faults(text, columns(lines, start))
                if faults:
                    raise refuse(faults)
            result["chars"] = sum(map(len, text))
            if says_the_same(given, lines[start:end]):
                result["changed"] = False
            else:
                take(start, end, "The wording before `edit_roadmap_lines.sh` replaced it.")
                changes.append((start, end, text))
    elif do == "set-cell":
        start = one_start(lines, code, action["row"], scope_of(lines, heads, under), under, "--row")
        names, found = columns(lines, start), cells(lines[start])
        given = given_lines(action.get("text"))
        text = with_time(given, clock)
        faults = []
        if found is None or names is None:
            faults.append(f"line {start + 1} is not a row of a table with two head lines above it: {archive_roadmap_parts.shown(lines[start])}")
        elif len(found) != len(names):
            faults.append(
                f"the row at line {start + 1} has {len(found)} cells and its table has {len(names)} columns "
                f"({' | '.join(names)}): a cell of it may hold a | that is not written \\|. Replace the whole row with `replace`"
            )
        if len(text) != 1:
            faults.append(f"a cell is one line of text, and the new text has {len(text)}")
        elif UNESCAPED_PIPE.search(text[0]):
            faults.append("the new text has a | that would start another cell: write it \\|")
        column = action["column"]
        at = None
        if names is not None:
            fits = [index for index, name in enumerate(names) if name.casefold() == column.strip().casefold()]
            if len(fits) == 1:
                at = fits[0]
            elif column.strip().isdigit() and 1 <= int(column) <= len(names):
                at = int(column) - 1
            else:
                faults.append(f"--column: {len(fits)} columns are named {quoted(column)}; the table's columns, which a number from 1 names too: {' | '.join(names)}")
        if faults:
            raise refuse(faults)
        old = found[at]
        stripped = old.strip()
        lead = old[:len(old) - len(old.lstrip())] if stripped else " "
        trail = old[len(old.rstrip()):] if stripped else " "
        pieces = UNESCAPED_PIPE.split(lines[start])  # what stands before the first | and after the last stays too
        pieces[at + 1] = lead + text[0] + trail
        row = "|".join(pieces)
        again = cells(row)
        if again is None or len(again) != len(names) or again[at].strip() != text[0]:
            raise refuse(
                f"with the new text the row would no longer have its {len(names)} cells: a \\ at the end of the text "
                "takes the | behind it into the cell. End the text otherwise"
            )
        result.update(lines=lines_text(start, 1), under=heading_above(heads, start), column=names[at], chars_before=len(stripped), chars=len(text[0]))
        if says_the_same(given, [stripped]):
            result["changed"] = False
        else:
            take(start, start + 1, f'The row before `edit_roadmap_lines.sh` set its cell "{names[at]}".')
            changes.append((start, start + 1, [row]))
    elif do == "glance":
        scope, stamp = glance(lines, heads)
        parts = STAMP.match(lines[stamp])
        as_of, last_shown = parts.group(2), parts.group(4)
        which = action.get("set")
        if which is not None:
            label = GLANCE_LISTS[which]
            text = with_time(given_lines(action.get("text")), clock)
            if which in GLANCE_NAMED:
                faults = glance_faults(which, text)
                if faults:
                    raise refuse(faults)
            start = one_start(lines, code, f"- **{label}:**", scope, lines[scope[0]].strip(), f"--set {which}")
            end = entry_end(lines, heads, code, start)
            if BULLET.match(text[0]):  # one item on each line: the label stands alone, and the items below it
                margin = min(indent(line) for line in text if line.strip())
                new = [f"- **{label}:**", *("  " + line[margin:] if line.strip() else "" for line in text)]
            else:
                new = [f"- **{label}:** {text[0].lstrip()}", *(line if line[:1] in " \t" else "  " + line for line in text[1:])]
            result.update(set=label, lines=lines_text(start, end - start), chars_before=sum(map(len, lines[start:end])), chars=sum(map(len, new)))
            if new != lines[start:end]:
                take(start, end, f'The list "{label}" before `edit_roadmap_lines.sh` replaced it.')
                changes.append((start, end, new))
        if which is not None or action.get("as_of"):
            as_of = clock
        if action.get("shown"):
            last_shown = clock
        stamped = f"{parts.group(1)}{as_of}{parts.group(3)}{last_shown}{parts.group(5)}"
        if stamped != lines[stamp]:
            restamped.append(lines[stamp])
            changes.append((stamp, stamp + 1, [stamped]))
        result.update(under=heading_above(heads, stamp), as_of=as_of, last_shown=last_shown, changed=bool(changes))
    else:  # a fault of the caller of this function, not of the command line
        raise ValueError(f"unknown action {do!r}")

    kept = list(lines)
    for start, end, new in sorted(changes, reverse=True):
        kept[start:end] = new
    new_roadmap = newline.join(kept) + (newline if ended and kept else "")

    added: list[str] = []
    if taken:
        first = taken[0]["first"].strip()
        start_of_it = first if len(first) <= TITLE_START else first[:TITLE_START] + "…"
        entries = archive_roadmap_parts.archive_entries(archive_lines)
        body = [line for part in taken for line in archive_roadmap_parts.part_lines(part["place"], part["note"], part["head"], part["block"])]
        # A run that wrote the archive and then could not write the roadmap left this wording as the archive's last
        # entry. A second try finds it there and does not add it again; the text is in the archive either way.
        last = max(entries.items(), key=lambda entry: entry[1][0], default=None)
        has = [] if last is None else archive_roadmap_parts.without_blank_ends(archive_lines[last[1][0]:last[1][1]])
        # ... if it is what this call would write but for the time: this roadmap, this action, these lines.
        would = archive_roadmap_parts.entry_lines(f"{VERBS[do]} on WHEN: {start_of_it}", roadmap_name, "WHEN", "", body)
        if len(has) > 2 and [TITLE_WHEN.sub(" on WHEN:", has[0], count=1), has[1], archive_roadmap_parts.MOVED_WHEN.sub(" on WHEN.**", has[2], count=1), *has[3:]] == would:
            result["archived"] = last[0]
        else:
            title = unique_title(f"{VERBS[do]} on {when}: {start_of_it}", entries)
            added = ["", *archive_roadmap_parts.entry_lines(title, roadmap_name, when, "", body)]
            result["archived"] = title
    new_archive = archive_roadmap_parts.archive_with(archive_text, added, roadmap_name, archive_newline) if added else archive_text

    need = Counter(line.rstrip() for line in lines if line.strip())
    need.subtract(line.rstrip() for line in restamped)  # the two times are the clock's, and are not kept
    need.subtract(line.rstrip() for line in omitted)
    in_archive = [line for part in taken for line in part["block"]]  # added now, or there from a run that stopped
    have = Counter(line.rstrip() for line in [*kept, *in_archive] if line.strip())
    lost = [line for line, count in need.items() if have[line] < count]
    if lost:  # a fault of this module, not of the caller: say so and stop before anything is written
        listed = "\n- ".join(archive_roadmap_parts.shown(line) for line in lost[:10])
        raise handoff.HandoffError(f"{NOTHING}: {len(lost)} lines of the roadmap would be in neither file:\n- {listed}", 1)
    if archive_text and not (new_archive or "").startswith(archive_text):
        raise handoff.HandoffError(f"{NOTHING}: the archive would lose text that it has", 1)

    if do == "glance":
        if message := roadmap_closures.reminder(kept, set(roadmap_closures.records(archive_lines, roadmap_name)[0])):
            result["archive_reminder"] = message
    if do == "glance" and action.get("shown"):
        new_heads = archive_roadmap_parts.headings(kept)
        result["block"] = "\n".join(glance_block(kept, new_heads, *glance(kept, new_heads)))
        stale = old_form(kept, new_heads, glance(kept, new_heads)[0])
        if stale:
            result["old_form"] = stale
    if result.get("chars", 0) > LONG_ENTRY and result["changed"]:
        result["long"] = f"{result['chars']:,} characters in one entry"
    result.update(roadmap_bytes_before=len(roadmap_text.encode()), roadmap_bytes=len(new_roadmap.encode()))
    return {"roadmap": new_roadmap, "archive": new_archive, "result": result}


def edit(roadmap: Path, archive: Path, action: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
    roadmap, archive = archive_roadmap_parts.both_files(roadmap, archive)
    locks = archive_roadmap_parts.locked([roadmap, archive])
    try:
        try:
            roadmap_text = archive_roadmap_parts.read_whole(roadmap)
            archive_text = archive_roadmap_parts.read_whole(archive) if archive.exists() else None
        except (OSError, UnicodeDecodeError) as exc:
            raise handoff.HandoffError(f"cannot read the roadmap or the archive as UTF-8 text: {exc}", 2) from exc
        planned = plan(roadmap_text, archive_text, action, roadmap.name, archive_roadmap_parts.now_text(), clock_text())
        result = {"roadmap": str(roadmap), "archive": str(archive), "dry_run": dry_run, **planned["result"]}
        if dry_run or not result["changed"]:
            return result
        archive_roadmap_parts.replace_both(
            roadmap, archive, roadmap_text, archive_text, planned["roadmap"], planned["archive"],
            nothing=NOTHING + ": {why}; run it again",
            half_done=(
                "the roadmap was not changed: it {why}. The archive got an entry with the wording that the edit would "
                "have taken out; that wording is still in the roadmap too, so none is lost. Run the command again"
            ),
        )
        return result
    finally:
        for lock in locks:
            lock.close()


def show(roadmap: Path, under: str | None, entry: str | None) -> dict[str, Any]:
    """Return a section, an entry, or with neither the roadmap's headings with the size of each section."""
    roadmap = roadmap.resolve()
    if not roadmap.is_file():
        raise handoff.HandoffError(f"the roadmap {roadmap} is not a file", 2)
    try:
        text = archive_roadmap_parts.read_whole(roadmap)
    except (OSError, UnicodeDecodeError) as exc:
        raise handoff.HandoffError(f"cannot read the roadmap as UTF-8 text: {exc}", 2) from exc
    lines, _, _ = archive_roadmap_parts.split_lines(text, "roadmap", "nothing is shown")
    heads = archive_roadmap_parts.headings(lines)
    code = code_ends(lines)
    result: dict[str, Any] = {"action": "show", "roadmap": str(roadmap)}
    if entry is not None:
        start = one_start(lines, code, entry, scope_of(lines, heads, under), under, "--entry")
        end = entry_end(lines, heads, code, start)
    elif under is not None:
        start, end = section(lines, heads, under)
    else:
        outline = []
        for index in sorted(heads):
            _, end = section_at(lines, heads, index)
            body = lines[index:end]
            outline.append({
                "line": index + 1, "heading": lines[index].strip(), "chars": sum(map(len, body)),
                "longest_line": max(map(len, body)),
            })
        result.update(chars=len(text), headings=outline)
        return result
    result.update(lines=f"{start + 1}-{end}", text="\n".join(lines[start:end]))
    return result


def git(folder: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, text=True, check=False)
    except OSError as exc:
        raise handoff.HandoffError(f"cannot run git: {exc}", 1) from exc


def exclude_line(relative: Path, is_folder: bool) -> str:
    """Return the line of an exclude file that fits this one path below the top of the repository."""
    escaped = re.sub(r"([\\*?\[\]])", r"\\\1", relative.as_posix())
    if escaped.endswith(" "):
        escaped = escaped[:-1] + "\\ "
    return "/" + escaped + ("/" if is_folder else "")


def write_exclude_list(exclude_file: Path, whole: str) -> None:
    try:
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        handle, partial = tempfile.mkstemp(dir=exclude_file.parent, prefix="exclude.", text=True)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(whole)
        os.replace(partial, exclude_file)
    except OSError as exc:
        raise handoff.HandoffError(f"cannot write the exclude list {exclude_file}: {exc}", 1) from exc


def exclude_from_git(
    roadmap: Path, archive: Path, *, folder: bool = False, undo: bool = False, dry_run: bool = False,
) -> dict[str, Any]:
    """Add the roadmap and its archive, or the roadmap's folder, to the local exclude list of their repository.

    The list is the repository's own ``info/exclude``: no tracked file changes for it, and a
    linked worktree shares it.  A file that git tracks cannot be left out this way; it is named
    in the result and gets no line.  With ``undo`` the lines that this function writes for the
    two files and for the folder are taken out again.
    """
    roadmap, archive = roadmap.resolve(), archive.resolve()
    if not roadmap.is_file():
        raise handoff.HandoffError(f"the roadmap {roadmap} is not a file", 2)
    result: dict[str, Any] = {
        "action": "exclude-from-git", "roadmap": str(roadmap), "dry_run": dry_run, "undo": undo, "changed": False,
        "repository": None, "exclude_file": None, "added": [], "already_excluded": [], "tracked": [], "outside": [],
        "removed": [], "still_ignored": [],
    }
    found = git(roadmap.parent, "rev-parse", "--show-toplevel", "--git-path", "info/exclude")
    if found.returncode != 0 or len(found.stdout.splitlines()) < 2:
        return result  # no repository, or no working tree: nothing shows the files as changed
    top_text, exclude_text = found.stdout.splitlines()[:2]
    top, exclude_file = Path(top_text).resolve(), (roadmap.parent / exclude_text).resolve()
    result.update(repository=str(top), exclude_file=str(exclude_file))
    try:
        have = exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
    except (OSError, UnicodeDecodeError) as exc:
        raise handoff.HandoffError(f"cannot read the exclude list {exclude_file}: {exc}", 1) from exc
    if folder and not undo and roadmap.parent == top:
        raise refuse(f"the roadmap is at the top of its repository ({top}), and --folder would exclude every file there; leave --folder out")
    targets = [(roadmap.parent, True)] if folder else [(roadmap, False)]
    if not (folder and archive.is_relative_to(roadmap.parent)):
        targets.append((archive, False))

    def ignored(name: str) -> bool:
        asked = git(top, "check-ignore", "-q", "--no-index", "--", name)
        if asked.returncode not in (0, 1):  # 0 ignored, 1 not ignored, anything else a fault of the call
            raise handoff.HandoffError(f"git could not say whether it ignores {name}: {asked.stderr.strip()}", 1)
        return asked.returncode == 0

    if undo:  # whatever a call for this roadmap may have written: the two files and the folder
        written = [(roadmap, False), (archive, False), *([(roadmap.parent, True)] if roadmap.parent != top else [])]
        inside = [(path.relative_to(top), is_folder) for path, is_folder in written if path.is_relative_to(top)]
        ours = {exclude_line(relative, is_folder) for relative, is_folder in inside}
        result.update(removed=[line for line in have.split("\n") if line in ours])
        result.update(changed=bool(result["removed"]))
        if result["removed"] and not dry_run:
            write_exclude_list(exclude_file, "\n".join(line for line in have.split("\n") if line not in ours))
        if not dry_run:  # a rule elsewhere, such as a .gitignore, may hide the files as well
            result.update(still_ignored=[relative.as_posix() for relative, is_folder in inside if not is_folder and ignored(relative.as_posix())])
        return result

    new: list[tuple[str, str]] = []
    for path, is_folder in targets:
        if not path.is_relative_to(top):
            result["outside"].append(str(path))
            continue
        relative = path.relative_to(top)
        name = relative.as_posix() + ("/" if is_folder else "")
        tracked = [listed for listed in git(top, "--literal-pathspecs", "ls-files", "-z", "--", relative.as_posix()).stdout.split("\0") if listed]
        result["tracked"].extend(tracked)
        if tracked and not is_folder:
            continue
        if ignored(name):
            result["already_excluded"].append(name)
        else:
            new.append((name, exclude_line(relative, is_folder)))
    result.update(added=[line for _, line in new], changed=bool(new))
    if dry_run or not new:
        return result
    note = [] if GIT_EXCLUDE_NOTE in have.splitlines() else [GIT_EXCLUDE_NOTE]
    write_exclude_list(exclude_file, have + ("" if not have or have.endswith("\n") else "\n") + "\n".join([*note, *result["added"]]) + "\n")
    still = [name for name, _ in new if not ignored(name)]
    if still:
        raise handoff.HandoffError(
            f"added {', '.join(result['added'])} to {exclude_file}, but git still does not ignore {', '.join(still)}: another rule takes "
            f"it back in. `git -C {top} check-ignore -v --no-index -- <path>` names that rule", 1,
        )
    return result


def as_text(result: dict[str, Any]) -> str:
    do = result["action"]
    if do in ("close", "undo-close"):
        if not result["changed"]:
            return f"unchanged: {do} {result['number']} already done"
        dry = " (dry run: nothing written)" if result["dry_run"] else ""
        return f"{do} {result['number']}{dry}\n{result['finished']}"
    if do == "list-closed":
        return "\n".join(f"{r['number']} {r['name']} — {r['result']} ({r['proof']})" for r in result["items"])
    if do == "show-closed":
        return f"{result['number']} {result['name']} — {result['result']} ({result['proof']})\n{result['text']}"
    if do == "search-archive":
        matches = [f"{r['line']}: {r['text']}" for r in result["matches"]]
        if result["total"] > len(matches):
            matches.append(f"First 50 of {result['total']} matches. Narrow the search.")
        return "\n".join(matches)
    if do == "exclude-from-git":
        if result["repository"] is None:
            return "unchanged: the roadmap is in no working tree of a git repository, so nothing shows its files as changed"
        told = []
        if result["undo"]:
            if result["removed"]:
                told.append(
                    f"included again: took {', '.join(result['removed'])} out of {result['exclude_file']}"
                    + (" (dry run: nothing written)" if result["dry_run"] else "")
                    + "; git status lists the files again, and Claude Code shows their changes from a session's next start"
                )
            else:
                told.append("unchanged: the exclude list has no line of this roadmap")
            if result["still_ignored"]:
                told.append(
                    f"git still ignores {', '.join(result['still_ignored'])}: another rule does, which "
                    f"`git -C {result['repository']} check-ignore -v --no-index -- <path>` names"
                )
            return "; ".join(told)
        if result["added"]:
            told.append(
                f"excluded: {', '.join(result['added'])} in {result['exclude_file']}"
                + (" (dry run: nothing written)" if result["dry_run"] else "")
                + "; git status and Claude Code leave their changes out, a Claude Code session from its next start"
            )
        elif result["already_excluded"]:
            told.append(f"unchanged: git ignores {', '.join(result['already_excluded'])} already")
        else:
            told.append("unchanged: no file to exclude")
        if result["tracked"]:
            listed = ", ".join(result["tracked"][:5]) + (f" and {len(result['tracked']) - 5} more" if len(result["tracked"]) > 5 else "")
            told.append(f"tracked by git, so their changes are still shown: {listed}")
        if result["outside"]:
            told.append(f"outside the repository: {', '.join(result['outside'])}")
        return "; ".join(told)
    if do == "show":
        if "text" in result:
            return result["text"]
        rows = [f"{row['line']:>5}  {row['chars']:>7,}  {row['longest_line']:>7,}  {row['heading']}" for row in result["headings"]]
        return "\n".join([f"{result['chars']:,} characters. Each heading with its line, its section's characters and its longest line:", *rows])
    where = f"line{'s' if '-' in str(result.get('lines', '')) else ''} {result.get('lines')} under \"{result.get('under', '')}\""
    # The entry's title is in the JSON; a line for a reader says only where the old wording went.
    before = f"; old wording: {Path(result['archive']).name}" if result.get("archived") else ""
    sizes = f"{result.get('chars_before', 0):,} -> {result.get('chars', 0):,} characters"
    if do == "glance":
        told = [f"As of {result['as_of']}, Last shown {result['last_shown']}"]
        if result.get("set"):
            told.append(f"list \"{result['set']}\" {sizes}{before}")
        if result.get("old_form"):
            told.append(
                f"old form: {', '.join(result['old_form'])}: set that list again before you show the block, each item as "
                f"{ITEM_FORM}"
            )
        line = "glance: " + "; ".join(told) if result["changed"] or result.get("old_form") else "unchanged: the block has these times already"
    elif not result["changed"]:
        line = f"unchanged: the roadmap already has this, {where}"
    elif do == "add":
        above = result["after"] if len(result["after"]) <= BELOW_SHOWN else result["after"][:BELOW_SHOWN] + "…"
        line = f"added: {where}, {result['chars']:,} characters, below: {above}"
    elif do == "replace":
        line = f"replaced: {where}, {sizes}{before}"
    elif do == "set-cell":
        line = f"set: cell \"{result['column']}\" of {where}, {sizes}{before}"
    else:
        line = f"dropped: {where}, {result['chars_before']:,} characters{before}"
    if result.get("long"):
        line += f"; long: {result['long']}"
    if result.get("light_job"):
        line += "; light job: old wording not retained"
    if result["dry_run"] and result["changed"]:
        line += " (dry run: nothing written)"
    # The block comes last and whole: it is shown to the user word for word, and the reminder is not for them.
    return "\n".join([line, *(result[key] for key in ("context_reminder", "archive_reminder", "block") if result.get(key))])


ENTRY_HELP = (
    "An entry is a row of a table, a list item with the indented lines below it, or else one line. It is named by\n"
    "how its first line starts: the first characters, as they are in the file. A start must fit exactly one line;\n"
    "--under HEADING looks only in that section, and takes the heading line whole (\"## Decisions\"). Lines of\n"
    "fenced code are examples: no start fits one, and nothing is added among them."
)
NEW_TEXT_HELP = (
    f"The new text comes on standard input. {NOW_MARK} in it becomes the clock's time, as 2026-12-29 08:24.\n"
    f"A result says `long` when the new text of one entry has more than {LONG_ENTRY} characters."
)
KEPT_HELP = (
    "The editor appends replaced or dropped wording to the archive and reports its entry as `archived`.\n"
    "Exception: it discards prior versions of status rows whose Item starts with 'Light job'."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edit_roadmap_lines.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Make one routine edit of a roadmap file from the new text alone, and print one JSON object, or one\n"
            "line with --text. The old text is never written out: an entry is named by how it starts.\n\n"
            + ENTRY_HELP + "\n" + NEW_TEXT_HELP + "\n" + KEPT_HELP
        ),
        epilog=(
            f"fields: action, changed (false if the roadmap already says it, with any time for {NOW_MARK}: a second try\n"
            "changes nothing), dry_run, lines,\n"
            "under (the heading above), chars_before, chars, archived, long, roadmap, archive, roadmap_bytes_before,\n"
            "roadmap_bytes; add: after (the line above the new one); set-cell: column; glance: as_of, last_shown, set,\n"
            "block (with --shown), context_reminder (only if the context of the Claude Code session that runs this is above\n"
            f"{context_size.LIMIT:,} tokens: what to do about it; with --text a line of its own, above the block);\n"
            "show: text, or chars and headings (line, heading, chars, longest_line);\n"
            "exclude-from-git: repository, exclude_file, added, already_excluded, tracked, outside; with --undo: removed,\n"
            "still_ignored.\n"
            "\nexit status: 0 changed, or nothing to change; 2 for a call that does not fit the file, with every fault\n"
            "listed and nothing written; 1 if a file changed during the run or could not be written: run it again.\n"
            "\nexamples:\n"
            "  edit_roadmap_lines.sh docs/roadmap.md add --under '## Decisions' --text <<'EOF'\n"
            "  | {now} | The user: \"Q4: yes\". Item 9 is merged and goes live. |\n"
            "  EOF\n"
            "  edit_roadmap_lines.sh docs/roadmap.md set-cell --under '## Workers' --row '| 9 |' --column 'Waits for' --text <<'EOF'\n"
            "  {now}: merged (`e0f3b98`); waits for the check of the evening job. Rest: its log.\n"
            "  EOF\n"
            "  edit_roadmap_lines.sh docs/roadmap.md drop --entry '- **Q4**' --text\n"
            "  edit_roadmap_lines.sh docs/roadmap.md glance --shown --text\n"
        ),
    )
    parser.add_argument("roadmap", type=Path, help="the roadmap file")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--text", action="store_true", help="print one plain line instead of JSON")
    writes = argparse.ArgumentParser(add_help=False)
    writes.add_argument("--archive", type=Path, default=None, help=f"the archive file; default: {archive_roadmap_parts.ARCHIVE_NAME} beside the roadmap")
    writes.add_argument("--dry-run", action="store_true", help="check the call and print what would change; write nothing")
    under = argparse.ArgumentParser(add_help=False)
    under.add_argument("--under", metavar="HEADING", default=None, help="the heading line of the section, whole")
    actions = parser.add_subparsers(dest="do", required=True, metavar="ACTION")

    def action(name: str, summary: str, details: str, parents: list[argparse.ArgumentParser], example: str) -> argparse.ArgumentParser:
        return actions.add_parser(
            name, help=summary, description=summary + "\n\n" + details, parents=[*parents, shared],
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="example:\n" + "\n".join("  " + line for line in example.split("\n")),
        )

    read_archive = argparse.ArgumentParser(add_help=False)
    read_archive.set_defaults(dry_run=False)
    read_archive.add_argument("--archive", type=Path, help="default: archive.md beside the roadmap")
    close = action(
        "close", "Archive a finished item or light job and update Finished.",
        "Moves the status row (# | Item | Status), worker rows and optional ## N. section verbatim.\n"
        "Keep session IDs, folders and logs in those rows. Supply --result and --proof.\n"
        "For an open row whose Item starts with 'Light job', supply --name, --session (repeat per worker)\n"
        "and --proof instead. Only a dated short row survives, including on undo. Already closed rows move as is.\n"
        "Resolve the reported questions, timers, owed steps, watches and unfinished follow-ups first.\n"
        "After an interruption repeat the same call. Use undo-close to restore it.", [writes],
        "edit_roadmap_lines.sh plan.md close 4b --name export --result 'Report delivered' --proof answers/report.md",
    )
    close.add_argument("--name", help="short name for Finished, up to 60 characters (default: item's name cell)")
    close.add_argument("--result", help="short outcome (omitted for new light jobs)")
    close.add_argument("--session", action="append", help="one worker session ID for a new light job, repeatable")
    close.add_argument("--proof", required=True, help="log, commit or answer file")
    undo = action(
        "undo-close", "Put a closed item back at its original place.",
        "Uses table and heading neighbours. Refuses conflicting edits. Leaves the archive intact.\n"
        "For a light job only the archived short row can be restored.", [writes],
        "edit_roadmap_lines.sh plan.md undo-close 4b --dry-run",
    )
    show_closed = action(
        "show-closed", "Read one closed item from the archive.", "Includes the result, proof and moved text.",
        [read_archive], "edit_roadmap_lines.sh plan.md show-closed 4b --text",
    )
    for command in (close, undo, show_closed):
        command.add_argument("number", help="exact item number, optionally ending in one lowercase letter")
    action("list-closed", "List all closed items in closing order.", "Undone moves are omitted.", [read_archive],
           "edit_roadmap_lines.sh plan.md list-closed --text")
    search = action("search-archive", "Find literal text in the archive, ignoring case.",
                    "Returns up to 50 matching lines with line numbers. Narrow the query for more.", [read_archive],
                    "edit_roadmap_lines.sh plan.md search-archive report --text")
    search.add_argument("query", help="text to find, such as a session ID or folder")
    search.add_argument("--history", action="store_true", help="also search replaced and dropped wording")
    add = action(
        "add", "Add new lines from standard input.",
        "With --under alone the place follows from the text: a row goes below the last row of the section's first\n"
        "table, a list item below the last item of its first list, anything else to the end of the section's own\n"
        "text. With --after the lines go below that entry. The result names the line above the new one.\n"
        f"If the same lines stand there already, with any time for {NOW_MARK}, nothing is added: below that entry\n"
        "with --after, otherwise in the section's own text.\n\n" + ENTRY_HELP + "\n" + NEW_TEXT_HELP,
        [under, writes],
        "edit_roadmap_lines.sh docs/roadmap.md add --under '## Decisions' --text <<'EOF'\n"
        '| {now} | The user: "Q4: yes". Item 9 is merged and goes live. |\n'
        "EOF\n"
        'added: line 198 under "Decisions", 62 characters, below: | 2026-12-29 08:04 | The user: "Q3: no" |',
    )
    add.add_argument("--after", metavar="START", default=None, help="how the entry starts that the new lines follow")
    replace = action(
        "replace", "Replace one entry with the lines from standard input.",
        ENTRY_HELP + "\n" + NEW_TEXT_HELP + "\n" + KEPT_HELP, [under, writes],
        "edit_roadmap_lines.sh docs/roadmap.md replace --entry '- **Q6**' --text <<'EOF'\n"
        "- **Q6**, item 9 (asked 2026-12-29 08:04): I went on with the smaller scope. Say so if you want the larger one.\n"
        "EOF\n"
        'replaced: line 214 under "Open with the user", 271 -> 112 characters; old wording: archive.md',
    )
    replace.add_argument("--entry", metavar="START", required=True, help="how the entry's first line starts")
    set_cell = action(
        "set-cell", "Give one cell of a table's row the text from standard input, one line.",
        "The other cells stay as they are. A | inside the new text is written \\|.\n\n" + ENTRY_HELP + "\n" + NEW_TEXT_HELP + "\n" + KEPT_HELP,
        [under, writes],
        "edit_roadmap_lines.sh docs/roadmap.md set-cell --under '## Workers' --row '| 9 |' --column 'Waits for' --text <<'EOF'\n"
        "{now}: merged (`e0f3b98`); waits for the check of the evening job. Log: `docs/review.md`.\n"
        "EOF\n"
        'set: cell "Waits for" of line 104 under "Workers", 1,448 -> 96 characters; old wording: archive.md',
    )
    set_cell.add_argument("--row", metavar="START", required=True, help="how the row starts")
    set_cell.add_argument("--column", required=True, help="the column's name in the table's head line, or its number from 1")
    drop = action(
        "drop", "Take one entry out of the roadmap.", ENTRY_HELP + "\n" + KEPT_HELP, [under, writes],
        "edit_roadmap_lines.sh docs/roadmap.md drop --under '## Timers' --entry '| `8a4cf616`' --text\n"
        'dropped: line 119 under "Timers", 705 characters; old wording: archive.md',
    )
    drop.add_argument("--entry", metavar="START", required=True, help="how the entry's first line starts")
    at_a_glance = action(
        "glance", f'Keep the block under "{GLANCE_HEADING}": its three lists and its two times, which come from the clock.',
        f'The block is a line exactly like "{GLANCE_TIMES}", which holds\n'
        'nothing but the two times, and the lists that begin "- **Finished:**", "- **In flight:**" and "- **Next:**".\n'
        'Text for --set whose lines begin with "- " becomes a list below the label, one item on each line; other\n'
        "text stays in the label's line.\n"
        f'For "in-flight" and "next" each item has a line that begins with its number and its short name, {ITEM_FORM};\n'
        'a line of "next" may begin with a date instead, "- 12-31 07:33: the check of the nightly run", or with a future\n'
        'item\'s number, "- F12: the old view goes"; another item is\n'
        'mentioned as "item 8 (one-table)"; a list without items is the one word "Nothing.". Anything else is refused.\n'
        "--shown also prints a block that was written before this rule, and then says \"old form\" and which list.\n"
        "At least one of --set, --as-of and --shown is needed.\n\n" + NEW_TEXT_HELP + "\n" + KEPT_HELP,
        [writes],
        "edit_roadmap_lines.sh docs/roadmap.md glance --set in-flight --text <<'EOF'\n"
        "- 9 (earnings-dates): live, check 12-30 07:33\n"
        "- 8 (one-table): step 2 in review\n"
        "EOF\n"
        'glance: As of 2026-12-29 08:42, Last shown 2026-12-29 07:35; list "In flight" 1,114 -> 104 characters; old wording: archive.md',
    )
    at_a_glance.add_argument("--set", choices=sorted(GLANCE_LISTS), default=None, help='replace this list with the text from standard input, without its label, and set "As of" to now')
    at_a_glance.add_argument("--as-of", action="store_true", help='set "As of" to now: the block is true as it stands')
    at_a_glance.add_argument("--shown", action="store_true", help='set "Last shown" to now and print the block, to show it word for word')
    exclude = action(
        "exclude-from-git", "Add the roadmap and its archive to the local exclude list of their git repository.",
        "Claude Code shows the user the lines of each file that a shell command changed, also in a file that git\n"
        "does not track: every edit of a roadmap then puts its old and its new line and the archive's new entry on\n"
        "the screen. Claude Code leaves out what git ignores, as the rules stand when a session starts. This action\n"
        "adds one line for each file to the repository's own .git/info/exclude, which changes no tracked file; then\n"
        "`git status` does not list the files either. Run it once, when a roadmap is new; a session that is running\n"
        "leaves the files out after it has been started again (`claude --resume`).\n"
        "A file that git tracks cannot be left out this way: it gets no line and is named as `tracked`. A second\n"
        "call adds nothing. Outside a git repository there is nothing to do, and the call says so.\n"
        "--undo takes the lines out again, those of the two files and that of the folder: `git status` lists the\n"
        "files again, and Claude Code shows their changes from a session's next start.",
        [writes],
        "edit_roadmap_lines.sh docs/plans/run/roadmap.md exclude-from-git --text\n"
        "excluded: /docs/plans/run/roadmap.md, /docs/plans/run/archive.md in /repo/.git/info/exclude; git status and "
        "Claude Code leave their changes out, a Claude Code session from its next start",
    )
    exclude.add_argument("--undo", action="store_true", help="take this roadmap's lines out of the exclude list again")
    exclude.add_argument("--folder", action="store_true", help="exclude the roadmap's whole folder instead of the two files: when the folder holds only this run's files")
    shows = action(
        "show", "Print one section or one entry; with neither, the headings with the size of each section.",
        "Writes nothing. To read a part of a roadmap instead of the whole file.\n\n" + ENTRY_HELP, [under],
        "edit_roadmap_lines.sh docs/roadmap.md show --under '## Open with the user' --text",
    )
    shows.add_argument("--entry", metavar="START", default=None, help="how the entry's first line starts")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.do == "show":
            result = show(args.roadmap, args.under, args.entry)
        elif args.do == "exclude-from-git":
            archive = args.archive or args.roadmap.with_name(archive_roadmap_parts.ARCHIVE_NAME)
            result = exclude_from_git(args.roadmap, archive, folder=args.folder, undo=args.undo, dry_run=args.dry_run)
        else:
            if args.do == "glance" and not (args.set or args.as_of or args.shown):
                raise refuse("glance needs at least one of --set finished|in-flight|next, --as-of, --shown")
            needs_text = args.do in ("add", "replace", "set-cell") or (args.do == "glance" and args.set is not None)
            if needs_text and sys.stdin.isatty():
                raise refuse("this action needs the new text on standard input, such as a here-document")
            action = {
                "do": args.do, "text": sys.stdin.read() if needs_text else None,
                **{key: getattr(args, key) for key in ("under", "after", "entry", "row", "column", "set", "as_of", "shown",
                                                       "number", "name", "result", "proof", "session", "query", "history") if hasattr(args, key)},
            }
            archive = args.archive or args.roadmap.with_name(archive_roadmap_parts.ARCHIVE_NAME)
            result = edit(args.roadmap, archive, action, dry_run=args.dry_run)
            if args.do == "glance" and (reminder := context_size.reminder()):
                result["context_reminder"] = reminder
    except handoff.HandoffError as exc:
        print(f"edit_roadmap_lines: {exc}", file=sys.stderr)
        return exc.exit_code
    print(as_text(result) if args.text else json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
