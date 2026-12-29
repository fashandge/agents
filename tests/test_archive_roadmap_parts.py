import io
import json
import os
from pathlib import Path
from collections import Counter

import pytest

from agents.orchestration import archive_roadmap_parts
from agents.orchestration import handoff


ROADMAP = """\
# Roadmap

Intro of the roadmap.

## At a glance

| # | Item | Status |
|---|---|---|
| 1 | First item | Finished, pushed (`abc1234`), a long story |
| 2 | Second item | In review |

## 1. First item

What the first item is.

### Left after going live

| What | Status |
|---|---|
| Delete the trial folder | Open |

```bash
# not a heading
```

## 2. Second item

What the second item is.

## Follow-ups

| From | What | Status |
|---|---|---|
| 1 | Add the caveat | Given to its tab |
| 2 | A small thing | Open |

**Run by hand** in this order:

1. first step
2. second step

Backups stay.
"""


@pytest.fixture
def files(monkeypatch, tmp_path):
    monkeypatch.setattr(archive_roadmap_parts, "now_text", lambda: "2026-01-02 at 03:04")
    monkeypatch.setattr(archive_roadmap_parts, "LOCK_DIR", tmp_path / "locks")
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text(ROADMAP)
    return roadmap, tmp_path / "archive.md"


def kept_lines(*texts):
    return Counter(line.rstrip() for text in texts for line in text.split("\n") if line.strip())


def move(files, spec, **options):
    roadmap, archive = files
    return archive_roadmap_parts.archive_parts(roadmap, archive, spec, **options)


def test_a_row_leaves_one_line_and_takes_its_table_head_along(files):
    roadmap, archive = files
    result = move(files, {"title": "Item 1", "note": "Closed.", "parts": [
        {"line": "| 1 | First item | Finished", "leave": "| 1 | First item | Closed, `abc1234` |", "note": "The long row."},
    ]})

    assert result["parts_moved"] == 1 and result["every_line_kept"] is True
    assert "| 1 | First item | Closed, `abc1234` |\n| 2 | Second item | In review |" in roadmap.read_text()
    assert "a long story" not in roadmap.read_text()
    assert archive.read_text().endswith(
        "# Item 1\n\n> **Moved from roadmap.md on 2026-01-02 at 03:04.** Closed.\n\n"
        '> **From "At a glance".** The long row.\n\n'
        "| # | Item | Status |\n|---|---|---|\n| 1 | First item | Finished, pushed (`abc1234`), a long story |\n"
    )
    assert archive.read_text().startswith("# Archive of roadmap.md\n\nHistory of closed items")


def test_a_section_moves_up_to_the_next_heading_of_its_level(files):
    roadmap, archive = files
    result = move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})

    left = roadmap.read_text()
    assert "## 1. First item" not in left and "# not a heading" not in left and "Left after going live" not in left
    assert "## At a glance" in left and "| 2 | Second item | In review |\n\n## 2. Second item\n" in left
    assert "\n\n\n" not in left
    moved = archive.read_text()
    assert '> **The section "1. First item", whole.**\n\n## 1. First item\n\nWhat the first item is.' in moved
    assert moved.endswith("# not a heading\n```\n")
    assert result["says_open_count"] == 1
    assert result["says_open"] == [{"part": "entry 1, part 1", "line": "| Delete the trial folder | Open |"}]


def test_a_range_moves_both_ends_and_all_between(files):
    roadmap, archive = files
    move(files, {"title": "The run by hand", "parts": [{"range": ["**Run by hand**", "2. second"]}]})

    assert roadmap.read_text().endswith("| 2 | A small thing | Open |\n\nBackups stay.\n")
    assert archive.read_text().endswith('> **From "Follow-ups".**\n\n**Run by hand** in this order:\n\n1. first step\n2. second step\n')


def test_every_line_is_in_one_of_the_two_files_afterwards(files):
    roadmap, archive = files
    move(files, [
        {"title": "Item 1", "parts": [{"line": "| 1 | First", "leave": "| 1 | closed |"}, {"section": "## 1. First item"}]},
        {"title": "Follow-ups done", "parts": [{"line": "| 1 | Add the caveat", "note": "Done: on `main`."}]},
    ])

    after = kept_lines(roadmap.read_text(), archive.read_text())
    assert not [line for line, count in kept_lines(ROADMAP).items() if after[line] < count]


def test_a_second_entry_is_added_below_what_the_archive_has(files):
    roadmap, archive = files
    move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})
    first = archive.read_text()
    move(files, {"title": "Follow-ups done", "parts": [{"line": "| 1 | Add the caveat"}]})

    assert archive.read_text().startswith(first)
    assert "\n# Item 1\n" in first and "\n# Follow-ups done\n" in archive.read_text()[len(first):]


def test_a_spec_that_does_not_fit_names_every_fault_and_writes_nothing(files):
    roadmap, archive = files
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [
            {"line": "| "},
            {"line": "no such line"},
            {"section": "## 1. First"},
            {"range": ["2. second", "1. first"]},
            {"line": "Backups", "section": "## Follow-ups"},
            {"line": "Backups", "keep": "x"},
            {"section": "## Follow-ups"},
            {"line": "| 2 | A small thing"},
        ]})

    message = str(caught.value)
    assert caught.value.exit_code == 2
    assert "part 1, line: 8 lines start with" in message and "line 7: | # | Item | Status |" in message
    assert 'part 2, line: no line of the roadmap starts with "no such line"' in message
    assert "part 3, section: 0 headings are exactly" in message and "## 1. First item; ### Left after going live" in message
    assert "part 4, range: the last line (line 39) stands above the first (line 40)" in message
    assert "part 5: needs exactly one of line, section, range, has ['line', 'section']" in message
    assert "part 6: unknown fields ['keep']" in message
    assert "part 8: overlaps entry 1, part 7" in message
    assert "spec: one JSON object" in message
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_a_second_try_says_that_the_move_is_done(files):
    roadmap, archive = files
    spec = {"title": "Item 1", "parts": [{"section": "## 1. First item"}, {"line": "| 1 | First item"}]}
    move(files, spec)
    after = roadmap.read_text(), archive.read_text()

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)

    assert 'the archive already has an entry "Item 1"' in str(caught.value)
    assert "no line of the roadmap" not in str(caught.value)
    assert (roadmap.read_text(), archive.read_text()) == after


def test_a_dry_run_writes_nothing(files):
    roadmap, archive = files
    result = move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]}, dry_run=True)

    assert result["dry_run"] is True and result["lines_moved"] == 14
    assert result["roadmap_bytes"] < result["roadmap_bytes_before"]
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_the_command_reads_the_spec_from_standard_input(files, monkeypatch, capsys):
    roadmap, archive = files
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"title": "Item 1", "parts": [{"section": "## 1. First item"}]})))

    assert archive_roadmap_parts.main([str(roadmap), "--spec", "-", "--text"]) == 0

    printed = capsys.readouterr().out
    assert "moved: parts 1, lines 14\n" in printed and "every_line_kept: yes" in printed
    assert 'says_open: 1 moved lines have the word "open"' in printed and "  entry 1, part 1: | Delete the trial folder | Open |" in printed
    assert archive.exists()


def test_the_command_refuses_a_spec_that_is_not_json(files, monkeypatch, capsys):
    roadmap, archive = files
    monkeypatch.setattr("sys.stdin", io.StringIO("{not json"))

    assert archive_roadmap_parts.main([str(roadmap), "--spec", "-"]) == 2

    assert "cannot read the spec as JSON" in capsys.readouterr().err
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_line_endings_and_the_lines_that_stay_are_not_touched(files):
    roadmap, archive = files
    roadmap.write_bytes(ROADMAP.replace("\n", "\r\n").encode())
    archive.write_bytes(b"# Archive of roadmap.md\r\n\r\nKept as it is.  \r\n\r\n\r\n")

    move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}, {"line": "| 1 | First", "leave": "| 1 | closed |"}]})

    left = roadmap.read_bytes().decode()
    assert left.count("\r\n") == left.count("\n") and "| 1 | closed |\r\n| 2 | Second item | In review |\r\n" in left
    assert left.endswith("Backups stay.\r\n")
    moved = archive.read_bytes().decode()
    assert moved.startswith("# Archive of roadmap.md\r\n\r\nKept as it is.  \r\n\r\n\r\n\r\n# Item 1\r\n")
    assert moved.count("\r\n") == moved.count("\n")


def test_a_last_section_leaves_the_file_ended_as_it_was(files):
    roadmap, archive = files
    move(files, {"title": "Follow-ups", "parts": [{"section": "## Follow-ups"}]})
    assert roadmap.read_text().endswith("What the second item is.\n")

    roadmap.write_text("# Roadmap\n\nStays.\n\n## Last\n\nGoes, and has no line end")
    move(files, {"title": "Last", "parts": [{"section": "## Last"}]})
    assert roadmap.read_text() == "# Roadmap\n\nStays."
    assert archive.read_text().endswith("## Last\n\nGoes, and has no line end\n")


def test_an_empty_archive_takes_one_move_after_another(files):
    roadmap, archive = files
    archive.write_text("")
    move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})
    first = archive.read_text()
    move(files, {"title": "Item 2", "parts": [{"section": "## 2. Second item"}]})

    assert first.startswith("# Archive of roadmap.md\n") and archive.read_text().startswith(first)
    assert archive.read_text().endswith("## 2. Second item\n\nWhat the second item is.\n")


def test_a_longer_fence_holds_a_shorter_one_and_an_indented_heading_counts(files):
    roadmap, archive = files
    roadmap.write_text(
        "# Roadmap\n\n## Done\n\n````markdown\n```bash\n## not a heading\n```\n````\n\n   ## Pending\n\nStill open here.\n"
    )
    move(files, {"title": "Done", "parts": [{"section": "## Done"}]})

    assert roadmap.read_text() == "# Roadmap\n\n   ## Pending\n\nStill open here.\n"
    assert archive.read_text().endswith("## not a heading\n```\n````\n")


def test_the_archive_may_not_be_the_roadmap_itself(files):
    roadmap, archive = files
    archive.symlink_to(roadmap)

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})

    assert "another one than the roadmap" in str(caught.value) and roadmap.read_text() == ROADMAP


def test_a_linked_roadmap_stays_a_link_and_permissions_stay(files, tmp_path):
    roadmap, archive = files
    os.chmod(roadmap, 0o600)
    link = tmp_path / "elsewhere" / "roadmap.md"
    link.parent.mkdir()
    link.symlink_to(roadmap)

    archive_roadmap_parts.archive_parts(link, archive, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})

    assert link.is_symlink() and "## 1. First item" not in roadmap.read_text()
    assert roadmap.stat().st_mode & 0o777 == 0o600 and archive.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in tmp_path.iterdir() if path.is_file()) == ["archive.md", "roadmap.md"]


def test_the_same_call_finishes_a_move_that_stopped_between_the_files(files, monkeypatch):
    roadmap, archive = files
    spec = [
        {"title": "Item 1", "note": "Closed.", "parts": [{"section": "## 1. First item"}, {"line": "| 1 | First", "leave": "| 1 | closed |"}]},
        {"title": "Follow-ups done", "parts": [{"line": "| 1 | Add the caveat", "note": "Done."}]},
    ]
    write = archive_roadmap_parts.write_whole

    def fails_on_the_roadmap(path, text, mode, unchanged):
        if path.name == "roadmap.md":
            raise OSError("disk full")
        write(path, text, mode, unchanged)

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", fails_on_the_roadmap)
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)
    assert caught.value.exit_code == 1 and "half done" in str(caught.value) and "same call again" in str(caught.value)
    assert roadmap.read_text() == ROADMAP
    half = archive.read_text()
    assert "\n# Item 1\n" in half and "\n# Follow-ups done\n" in half

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", write)
    monkeypatch.setattr(archive_roadmap_parts, "now_text", lambda: "2026-01-02 at 03:09")
    result = move(files, spec)

    assert result["finished_earlier_move"] == ["Item 1", "Follow-ups done"] and result["every_line_kept"] is True
    assert archive.read_text() == half
    left = roadmap.read_text()
    assert "## 1. First item" not in left and "Add the caveat" not in left and "| 1 | closed |" in left
    after = kept_lines(left, half)
    assert not [line for line, count in kept_lines(ROADMAP).items() if after[line] < count]


def test_a_title_that_the_archive_has_with_other_text_is_refused(files):
    roadmap, archive = files
    move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})
    after = roadmap.read_text(), archive.read_text()

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"section": "## 2. Second item"}]})

    assert 'already has an entry "Item 1", and it is not what this call would write' in str(caught.value) and caught.value.exit_code == 2
    assert (roadmap.read_text(), archive.read_text()) == after


def test_a_code_block_that_is_never_closed_does_not_hide_an_entry(files):
    roadmap, archive = files
    roadmap.write_text("# Roadmap\n\n## First\n\nText.\n\n## Last\n\n```\nnever closed\n")
    move(files, {"title": "Half a block", "parts": [{"section": "## Last"}]})
    move(files, {"title": "First", "parts": [{"section": "## First"}]})
    after = roadmap.read_text(), archive.read_text()

    for title in ("Half a block", "First"):
        with pytest.raises(handoff.HandoffError) as caught:
            move(files, {"title": title, "parts": [{"line": "no such line"}]})
        assert f'the archive already has an entry "{title}", and the roadmap has none of its parts' in str(caught.value)
    assert (roadmap.read_text(), archive.read_text()) == after


def test_a_file_that_changes_during_the_run_stops_it(files, monkeypatch):
    roadmap, archive = files
    plan = archive_roadmap_parts.plan

    def plan_while_an_editor_saves(*arguments):
        planned = plan(*arguments)
        roadmap.write_text(ROADMAP + "\nA line that the user added.\n")
        return planned

    monkeypatch.setattr(archive_roadmap_parts, "plan", plan_while_an_editor_saves)
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})

    assert caught.value.exit_code == 1 and "changed while this ran" in str(caught.value)
    assert roadmap.read_text().endswith("A line that the user added.\n") and not archive.exists()


def test_the_result_names_the_last_line_of_every_long_part(files):
    result = move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}, {"line": "| 1 | First"}]}, dry_run=True)

    assert result["long_parts"] == [{"part": "entry 1, part 1", "lines": "12-25", "last_line": "```"}]


def test_a_start_that_fits_the_line_left_in_its_place_is_refused(files):
    roadmap, archive = files
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"line": "| 1 | First item", "leave": "| 1 | First item | closed |\n| 1b | more |"}]})

    assert 'part 1: "| 1 | First item" also fits a line that a `leave` puts into the roadmap' in str(caught.value)
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_the_same_call_after_a_finished_move_with_a_leave_changes_nothing(files):
    roadmap, archive = files
    spec = {"title": "Item 1", "parts": [{"line": "| 1 | First item | Finished", "leave": "| 1 | First item | closed |\n| 1b | more |"}]}
    move(files, spec)
    after = roadmap.read_text(), archive.read_text()

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)

    assert "the move is done" in str(caught.value) and (roadmap.read_text(), archive.read_text()) == after


def test_an_earlier_move_is_finished_only_for_exactly_the_same_entry(files, monkeypatch):
    roadmap, archive = files
    spec = {"title": "Follow-ups done", "note": "Checked.", "parts": [{"line": "| 1 | Add the caveat", "note": "Done: on `main`."}]}
    planned = archive_roadmap_parts.plan(ROADMAP, None, spec, "roadmap.md", "2026-01-02 at 03:04")
    archive.write_text(planned["archive"])  # as after a run that stopped before the roadmap

    for other in (
        {**spec, "note": "Another note."},
        {**spec, "parts": [{"line": "| 1 | Add the caveat", "note": "Other evidence."}]},
    ):
        with pytest.raises(handoff.HandoffError) as caught:
            move(files, other)
        assert "not what this call would write" in str(caught.value)
    elsewhere = roadmap.with_name("plan.md")
    elsewhere.write_text(ROADMAP)
    with pytest.raises(handoff.HandoffError) as caught:
        archive_roadmap_parts.archive_parts(elsewhere, archive, spec)
    assert "not what this call would write" in str(caught.value)
    assert roadmap.read_text() == ROADMAP and elsewhere.read_text() == ROADMAP and archive.read_text() == planned["archive"]

    assert move(files, spec)["finished_earlier_move"] == ["Follow-ups done"]
    assert "Add the caveat" not in roadmap.read_text() and archive.read_text() == planned["archive"]


def saves_while_the_new_file_is_written(monkeypatch, roadmap, which):
    """Have an editor save the roadmap while the new ``which`` is ready but not yet in place."""
    write = archive_roadmap_parts.write_whole

    def write_while_an_editor_saves(path, text, mode, unchanged):
        def asked_after_the_save():
            if path.name == which:
                roadmap.write_text(ROADMAP + "\nA decision that the user added.\n")
            return unchanged()
        write(path, text, mode, asked_after_the_save)

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", write_while_an_editor_saves)
    return write


def test_an_editor_that_saves_while_the_archive_is_written_stops_the_move(files, monkeypatch):
    roadmap, archive = files
    saves_while_the_new_file_is_written(monkeypatch, roadmap, "archive.md")

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})

    assert str(caught.value).startswith("nothing was moved: the roadmap or the archive changed while this ran")
    assert roadmap.read_text().endswith("A decision that the user added.\n") and not archive.exists()
    assert [path.name for path in roadmap.parent.iterdir() if path.name.startswith(".archive")] == []


def test_an_editor_that_saves_while_the_roadmap_is_written_is_not_overwritten(files, monkeypatch):
    roadmap, archive = files
    spec = {"title": "Item 1", "parts": [{"section": "## 1. First item"}]}
    write = saves_while_the_new_file_is_written(monkeypatch, roadmap, "roadmap.md")

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)
    assert "half done" in str(caught.value) and "changed while this ran" in str(caught.value)
    assert roadmap.read_text().endswith("A decision that the user added.\n") and "## 1. First item" in roadmap.read_text()

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", write)
    assert move(files, spec)["finished_earlier_move"] == ["Item 1"]
    assert roadmap.read_text().endswith("A decision that the user added.\n") and "## 1. First item" not in roadmap.read_text()


def test_a_time_inside_moved_text_is_compared_like_any_other_text(files):
    roadmap, archive = files
    roadmap.write_text("# Roadmap\n\n**Checked on 2026-12-28 at 10:00.** The run passed.\n\nStays.\n")
    spec = {"title": "The check", "parts": [{"line": "**Checked on"}]}
    archive.write_text(archive_roadmap_parts.plan(roadmap.read_text(), None, spec, "roadmap.md", "2026-01-02 at 03:04")["archive"])
    half = archive.read_text()
    roadmap.write_text(roadmap.read_text().replace("at 10:00", "at 10:30"))  # corrected after the move stopped

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)

    assert "not what this call would write" in str(caught.value)
    assert "at 10:30.** The run passed." in roadmap.read_text() and archive.read_text() == half


def test_a_move_is_done_only_when_every_part_is_gone(files):
    roadmap, archive = files
    spec = {"title": "Follow-ups done", "parts": [{"line": "| 1 | Add the caveat"}, {"line": "| 2 | A small"}]}
    archive.write_text(archive_roadmap_parts.plan(ROADMAP, None, spec, "roadmap.md", "2026-01-02 at 03:04")["archive"])
    roadmap.write_text(ROADMAP.replace("| 2 | A small thing | Open |", "| 2 | A small thing | Open |\n| 1 | Add the caveat, again | Open |"))
    before = roadmap.read_text(), archive.read_text()

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)

    assert "not all of its parts have left the roadmap" in str(caught.value) and "the move is done" not in str(caught.value)
    assert 'part 1, line: 2 lines start with "| 1 | Add the caveat"' in str(caught.value)
    assert (roadmap.read_text(), archive.read_text()) == before


def test_a_carriage_return_that_ends_no_line_is_refused(files):
    roadmap, archive = files
    roadmap.write_bytes(b"Done\r## Decisions\rKeep this\r")

    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Done", "parts": [{"line": "Done"}]})

    assert "carriage returns that are not part of a CRLF line end (3)" in str(caught.value)
    assert roadmap.read_bytes() == b"Done\r## Decisions\rKeep this\r" and not archive.exists()


def test_mixed_line_endings_are_refused_and_a_leave_gets_the_files_ending(files):
    roadmap, archive = files
    roadmap.write_bytes(ROADMAP.replace("\n", "\r\n", 3).encode())
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})
    assert "the roadmap has mixed line endings, 3 lines end with CRLF" in str(caught.value) and not archive.exists()

    roadmap.write_bytes(ROADMAP.replace("\n", "\r\n").encode())
    move(files, {"title": "Item 1", "parts": [{"line": "| 1 | First item | Finished", "leave": "| 1 | closed |\r\n| 1b | more |"}]})
    assert b"| 1 | closed |\r\n| 1b | more |\r\n| 2 |" in roadmap.read_bytes() and b"\r\r" not in roadmap.read_bytes()
    assert b"\r\r" not in archive.read_bytes()


def test_one_file_under_two_spellings_has_one_lock(files, tmp_path):
    roadmap, archive = files
    (tmp_path / "link").symlink_to(tmp_path)

    def names(paths):
        locks = archive_roadmap_parts.locked(paths)
        found = sorted(Path(lock.name).name for lock in locks)
        for lock in locks:
            lock.close()
        return found

    assert names([roadmap, archive]) == names([(tmp_path / "link" / "ROADMAP.md"), (tmp_path / "link" / "Archive.MD")])


def test_the_roadmap_is_not_replaced_when_the_archive_lost_the_entry_meanwhile(files, monkeypatch):
    roadmap, archive = files
    spec = {"title": "Item 1", "parts": [{"section": "## 1. First item"}]}
    write = archive_roadmap_parts.write_whole

    def write_while_somebody_restores_the_archive(path, text, mode, unchanged):
        def asked_after_the_restore():
            if path.name == "roadmap.md":
                archive.write_text("# Archive of roadmap.md\n\nAn older copy.\n")
            return unchanged()
        write(path, text, mode, asked_after_the_restore)

    for first in (False, True):  # a first run, and the second try after a move that stopped half way
        roadmap.write_text(ROADMAP)
        archive.unlink(missing_ok=True)
        if first:
            archive.write_text(archive_roadmap_parts.plan(ROADMAP, None, spec, "roadmap.md", "2026-01-02 at 03:04")["archive"])
        monkeypatch.setattr(archive_roadmap_parts, "write_whole", write_while_somebody_restores_the_archive)
        with pytest.raises(handoff.HandoffError) as caught:
            move(files, spec)
        monkeypatch.setattr(archive_roadmap_parts, "write_whole", write)

        assert "changed while this ran" in str(caught.value)
        assert roadmap.read_text() == ROADMAP and archive.read_text().endswith("An older copy.\n")


def test_a_title_or_note_with_a_line_end_of_any_kind_is_refused(files):
    roadmap, archive = files
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, {"title": "Item\r1", "note": "a\rb", "parts": [
            {"line": "| 1 | First item | Finished", "note": "c\rd", "leave": "| 1 | closed |\rmore"},
        ]})

    message = str(caught.value)
    assert "entry 1: title must be one line of text" in message and "entry 1: note must be one line of text" in message
    assert "part 1: note must be one line of text" in message
    assert "part 1: leave must be a string, with no carriage return except in a CRLF line end" in message
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_the_roadmap_is_read_last_before_it_is_replaced(files, monkeypatch):
    roadmap, archive = files
    spec = {"title": "Item 1", "parts": [{"section": "## 1. First item"}]}
    read = archive_roadmap_parts.read_whole
    saved = []

    def read_while_an_editor_saves(path):
        text = read(path)
        if path.name == "archive.md" and "# Item 1" in text and not saved:
            saved.append(True)  # the archive is in place: the editor saves during this read of it
            roadmap.write_text(ROADMAP + "\nA decision that the user added.\n")
        return text

    monkeypatch.setattr(archive_roadmap_parts, "read_whole", read_while_an_editor_saves)
    with pytest.raises(handoff.HandoffError) as caught:
        move(files, spec)

    assert saved and "half done" in str(caught.value)
    assert roadmap.read_text().endswith("A decision that the user added.\n") and "## 1. First item" in roadmap.read_text()


def test_a_roadmap_whose_name_has_a_line_end_is_refused(files, tmp_path):
    roadmap, archive = files
    for name in ("road\rmap.md", "road\nmap.md"):
        odd = tmp_path / name
        odd.write_text(ROADMAP)
        with pytest.raises(handoff.HandoffError) as caught:
            archive_roadmap_parts.archive_parts(odd, archive, {"title": "Item 1", "parts": [{"section": "## 1. First item"}]})
        assert "file name has a line end" in str(caught.value) and odd.read_text() == ROADMAP and not archive.exists()
