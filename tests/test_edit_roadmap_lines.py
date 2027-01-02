import io
import json
import subprocess
from collections import Counter

import pytest

from agents.orchestration import archive_roadmap_parts
from agents.orchestration import edit_roadmap_lines
from agents.orchestration import handoff


ROADMAP = """\
# Roadmap

Intro of the roadmap.

## At a glance

As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.

- **Finished:** 1 first item. Live.
- **In flight:** 2 second item: in review, a story that
  goes on in a second line.
- **Next:** 01-02 07:30 the check of the nightly run.

| # | Item | Status |
|---|---|---|
| 1 | First item | Closed, `abc1234` |
| 2 | Second item | In review, and a long story of how it came there |

## Workers

| Item | Pane | Waits for |
|---|---|---|
| 2 | `w1:p2` | Its reviewers |

Heavy jobs share one lock.

## Timers

| ID | Fires | Due then |
|---|---|---|
| `aa11` | 2026-01-02 07:30 | The check of the nightly run |

## Decisions

| Date | Decision |
|---|---|
| 2026-01-01 | Item 2 is reviewed by two |

## Open with the user

Every question that waits for the user.

- **Q1** (item 2): merge once approved? Without a yes I bring it to you then.
- **Q2** (item 2): the larger scope?
  Asked 2026-01-01 09:10.

A closing paragraph.

## Rules
"""


@pytest.fixture
def files(monkeypatch, tmp_path):
    monkeypatch.setattr(archive_roadmap_parts, "now_text", lambda: "2026-01-02 at 03:04")
    monkeypatch.setattr(archive_roadmap_parts, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(edit_roadmap_lines, "clock_text", lambda: "2026-01-02 03:04")
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text(ROADMAP)
    return roadmap, tmp_path / "archive.md"


def edit(files, do, text=None, **options):
    roadmap, archive = files
    dry_run = options.pop("dry_run", False)
    return edit_roadmap_lines.edit(roadmap, archive, {"do": do, "text": text, **options}, dry_run=dry_run)


def kept_lines(*texts):
    return Counter(line.rstrip() for text in texts for line in text.split("\n") if line.strip())


def refused(files, do, text=None, **options):
    roadmap, archive = files
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, do, text, **options)
    assert roadmap.read_text() == ROADMAP and not archive.exists()
    assert caught.value.exit_code == 2
    return str(caught.value)


def test_a_row_is_added_below_the_last_row_of_the_sections_table_with_the_clocks_time(files):
    roadmap, archive = files
    result = edit(files, "add", '| {now} | The user: "Q1: yes" |\n', under="## Decisions")

    assert '| 2026-01-01 | Item 2 is reviewed by two |\n| 2026-01-02 03:04 | The user: "Q1: yes" |\n\n## Open' in roadmap.read_text()
    assert result["changed"] is True and result["lines"] == "38" and result["under"] == "Decisions"
    assert result["after"] == "| 2026-01-01 | Item 2 is reviewed by two |"
    assert not archive.exists()


def test_a_list_item_is_added_below_the_last_item_and_not_below_the_paragraph_after_the_list(files):
    roadmap, _ = files
    edit(files, "add", "- **Q3** (item 2): push tonight?", under="## Open with the user")

    assert "  Asked 2026-01-01 09:10.\n- **Q3** (item 2): push tonight?\n\nA closing paragraph.\n" in roadmap.read_text()


def test_other_text_is_added_at_the_end_of_the_sections_own_text_with_blank_lines_around(files):
    roadmap, _ = files
    edit(files, "add", "The box pulls `main` every night.", under="## Rules")
    edit(files, "add", "A second closing paragraph.", under="## Open with the user")

    text = roadmap.read_text()
    assert text.endswith("## Rules\n\nThe box pulls `main` every night.\n")
    assert "A closing paragraph.\n\nA second closing paragraph.\n\n## Rules\n" in text


def test_add_after_an_entry_goes_below_all_of_its_lines(files):
    roadmap, _ = files
    edit(files, "add", "- **Q1b**: and pushed?", after="- **Q2**")
    edit(files, "add", "| `bb22` | 2026-01-03 07:30 | Another check |", under="## Timers", after="| `aa11`")

    text = roadmap.read_text()
    assert "  Asked 2026-01-01 09:10.\n- **Q1b**: and pushed?\n\nA closing" in text
    assert "| The check of the nightly run |\n| `bb22` | 2026-01-03 07:30 | Another check |\n\n## Decisions" in text


def test_the_same_add_a_second_time_adds_nothing(files):
    roadmap, _ = files
    edit(files, "add", "| 2026-01-02 | A decision |", under="## Decisions")
    once = roadmap.read_text()
    result = edit(files, "add", "| 2026-01-02 | A decision |", under="## Decisions")

    assert result["changed"] is False and result["lines"] == "38"
    assert roadmap.read_text() == once


def test_a_row_with_another_number_of_cells_is_refused_with_the_tables_columns(files):
    message = refused(files, "add", "| 2026-01-02 | A decision | with a | pipe |", under="## Decisions")

    assert "has 4 cells and the table has 2 columns (Date | Decision)" in message and "\\|" in message


def test_a_row_for_a_section_without_a_table_is_refused(files):
    assert "has no table" in refused(files, "add", "| a | b |", under="## Rules")


def test_replace_takes_a_whole_list_item_and_keeps_its_old_wording_in_the_archive(files):
    roadmap, archive = files
    result = edit(files, "replace", "- **Q2** (item 2): I went on with the smaller scope. Say so if you want the larger one.", entry="- **Q2**")

    text = roadmap.read_text()
    assert "Without a yes I bring it to you then.\n- **Q2** (item 2): I went on with the smaller scope. Say so if you want the larger one.\n\nA closing" in text
    assert "Asked 2026-01-01 09:10." not in text
    assert result["lines"] == "44-45" and result["archived"] == "Replaced on 2026-01-02 at 03:04: - **Q2** (item 2): the larger scope?"
    assert archive.read_text().endswith(
        "# Replaced on 2026-01-02 at 03:04: - **Q2** (item 2): the larger scope?\n\n"
        "> **Moved from roadmap.md on 2026-01-02 at 03:04.**\n\n"
        '> **From "Open with the user".** The wording before `edit_roadmap_lines.sh` replaced it.\n\n'
        "- **Q2** (item 2): the larger scope?\n  Asked 2026-01-01 09:10.\n"
    )
    assert archive.read_text().startswith("# Archive of roadmap.md\n\nHistory of closed items")
    assert not kept_lines(ROADMAP) - kept_lines(text, archive.read_text())


def test_replace_with_the_same_text_changes_nothing(files):
    roadmap, archive = files
    result = edit(files, "replace", "| 2026-01-01 | Item 2 is reviewed by two |", entry="| 2026-01-01 |")

    assert result["changed"] is False and roadmap.read_text() == ROADMAP and not archive.exists()


def test_a_start_that_fits_several_lines_is_refused_and_under_narrows_it(files):
    roadmap, _ = files
    message = refused(files, "set-cell", "x", row="| 2 |", column="Status")
    assert "2 lines in the roadmap start with" in message and "line 17" in message and "line 23" in message and "--under" in message

    edit(files, "set-cell", "Merged {now}", under="## Workers", row="| 2 |", column="Waits for")
    assert "| 2 | `w1:p2` | Merged 2026-01-02 03:04 |\n" in roadmap.read_text()


def test_a_start_that_fits_no_line_and_a_heading_that_is_not_there_are_refused(files):
    assert "no line in the roadmap starts with" in refused(files, "drop", entry="- **Q9**")
    message = refused(files, "drop", entry="- **Q1**", under="## Decisions of the owner")
    assert "0 headings are exactly" in message and "## Decisions; ## Open with the user" in message
    assert 'no line under "## Decisions" starts with' in refused(files, "drop", entry="- **Q1**", under="## Decisions")


def test_set_cell_changes_one_cell_and_the_archive_gets_the_row_with_its_tables_head(files):
    roadmap, archive = files
    result = edit(files, "set-cell", "Approved, waits for the merge", under="## At a glance", row="| 2 |", column="status")

    assert "| 2 | Second item | Approved, waits for the merge |\n\n## Workers" in roadmap.read_text()
    assert result["column"] == "Status" and result["chars_before"] == 48 and result["chars"] == 29
    assert archive.read_text().endswith(
        '> **From "At a glance".** The row before `edit_roadmap_lines.sh` set its cell "Status".\n\n'
        "| # | Item | Status |\n|---|---|---|\n| 2 | Second item | In review, and a long story of how it came there |\n"
    )


def test_set_cell_takes_a_columns_number_and_lists_the_columns_for_a_wrong_name(files):
    roadmap, _ = files
    message = refused(files, "set-cell", "x", under="## Workers", row="| 2 |", column="State")
    assert "the table's columns, which a number from 1 names too: Item | Pane | Waits for" in message

    edit(files, "set-cell", "`w1:p9`", under="## Workers", row="| 2 |", column="2")
    assert "| 2 | `w1:p9` | Its reviewers |" in roadmap.read_text()


def test_set_cell_refuses_a_pipe_several_lines_and_a_line_that_is_no_row(files):
    assert "would start another cell" in refused(files, "set-cell", "a | b", under="## Workers", row="| 2 |", column="Pane")
    assert "a cell is one line of text, and the new text has 2" in refused(files, "set-cell", "a\nb", under="## Workers", row="| 2 |", column="Pane")
    assert "is not a row of a table" in refused(files, "set-cell", "a", row="- **Q1**", column="1")


def test_set_cell_refuses_a_row_whose_cells_do_not_fit_the_head(files):
    roadmap, archive = files
    roadmap.write_text(ROADMAP.replace("| 2 | `w1:p2` | Its reviewers |", "| 2 | `a | b` | Its reviewers |"))
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "set-cell", "x", under="## Workers", row="| 2 |", column="Pane")
    assert "has 4 cells and its table has 3 columns" in str(caught.value) and not archive.exists()


def test_an_escaped_pipe_stays_inside_its_cell(files):
    roadmap, _ = files
    edit(files, "set-cell", "`a \\| b`", under="## Workers", row="| 2 |", column="Pane")
    edit(files, "set-cell", "Nothing", under="## Workers", row="| 2 |", column="Waits for")

    assert "| 2 | `a \\| b` | Nothing |" in roadmap.read_text()


def test_drop_takes_the_entry_out_and_leaves_one_blank_line_where_a_paragraph_stood(files):
    roadmap, archive = files
    edit(files, "drop", entry="| `aa11`")
    result = edit(files, "drop", entry="Heavy jobs share")

    text = roadmap.read_text()
    assert "|---|---|---|\n\n## Decisions" in text and "| 2 | `w1:p2` | Its reviewers |\n\n## Timers" in text
    assert result["archived"] == "Dropped on 2026-01-02 at 03:04: Heavy jobs share one lock."
    assert "| ID | Fires | Due then |\n|---|---|---|\n| `aa11` | 2026-01-02 07:30 | The check of the nightly run |" in archive.read_text()
    assert not kept_lines(ROADMAP) - kept_lines(text, archive.read_text())


def test_two_edits_of_one_line_in_a_minute_get_two_titles_in_the_archive(files):
    _, archive = files
    edit(files, "set-cell", "one", under="## Workers", row="| 2 |", column="Waits for")
    edit(files, "set-cell", "Its reviewers", under="## Workers", row="| 2 |", column="Waits for")
    edit(files, "set-cell", "two", under="## Workers", row="| 2 |", column="Waits for")

    titles = list(archive_roadmap_parts.archive_entries(archive.read_text().split("\n")))
    assert titles == [
        "Replaced on 2026-01-02 at 03:04: | 2 | `w1:p2` | Its reviewers |",
        "Replaced on 2026-01-02 at 03:04: | 2 | `w1:p2` | one |",
        "Replaced on 2026-01-02 at 03:04: | 2 | `w1:p2` | Its reviewers | (2)",
    ]


def test_glance_set_replaces_one_list_with_its_second_line_and_stamps_as_of(files):
    roadmap, archive = files
    result = edit(files, "glance", "1 first item, 2 second item: both live,\nand checked.", set="finished")

    text = roadmap.read_text()
    assert "As of 2026-01-02 03:04. Last shown: 2026-01-01 09:00.\n" in text
    assert "- **Finished:** 1 first item, 2 second item: both live,\n  and checked.\n- **In flight:**" in text
    assert "1 first item. Live." not in text and "1 first item. Live." in archive.read_text()
    assert result["as_of"] == "2026-01-02 03:04" and result["set"] == "Finished" and "block" not in result


def test_glance_set_puts_lines_that_are_list_items_below_the_label_one_item_on_each_line(files):
    roadmap, archive = files
    given = "  - 2 (second): approved,\n    waits for the merge\n  - 3 (third): planning"
    result = edit(files, "glance", given, set="in-flight", shown=True)

    below = "- **In flight:**\n  - 2 (second): approved,\n    waits for the merge\n  - 3 (third): planning\n- **Next:**"
    assert below in roadmap.read_text() and below in result["block"]
    assert "goes on in a second line" in archive.read_text()
    assert result["chars"] == sum(map(len, below.split("\n")[:-1]))

    again = edit(files, "glance", "- 2 (second): merged", set="in-flight")  # the list as a whole is one entry
    assert "- **In flight:**\n  - 2 (second): merged\n- **Next:**" in roadmap.read_text()
    assert "3 (third): planning" not in roadmap.read_text() and "3 (third): planning" in archive.read_text()
    assert again["lines"] == "10-13"


def test_glance_set_asks_for_the_number_and_the_short_name_of_each_unfinished_item(files):
    roadmap, archive = files
    before = roadmap.read_text()
    for given in ("- 2 second item: approved", "- 2: approved", "2 (second): approved", "- (second) 2: approved", "- 2 (second) approved"):
        with pytest.raises(handoff.HandoffError) as caught:
            edit(files, "glance", given, set="in-flight")
        assert 'the list "In flight" has one line for each item' in str(caught.value)
        assert '"- 8 (one-table): step 2 in review"' in str(caught.value) and given in str(caught.value)
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "glance", "- 2 (second): ready\n- 01-02 07:30: a check\n- 3b third: waits", set="in-flight")
    assert "- 01-02 07:30: a check; - 3b third: waits" in str(caught.value) and "- 2 (second)" not in str(caught.value)
    assert roadmap.read_text() == before and not archive.exists()

    edit(files, "glance", "- 2 (second): ready\n  for its merge\n- 3b (third-b): waits for item 2 (second)", set="in-flight")
    assert "  - 3b (third-b): waits for item 2 (second)\n" in roadmap.read_text()
    edit(files, "glance", "Nothing.", set="in-flight")
    assert "- **In flight:** Nothing.\n" in roadmap.read_text()


def test_glance_set_next_takes_an_item_or_a_date_at_the_beginning_of_a_line(files):
    roadmap, _ = files
    given = "- 01-02 07:30: the check of the nightly run, then item 2 (second) is merged\n- 2027-01-03 the user is back\n- 4 (fourth): starts after it\n- F12: the old view goes, after item 4 (fourth)"
    edit(files, "glance", given, set="next")
    assert "  - F12: the old view goes, after item 4 (fourth)\n" in roadmap.read_text()
    with pytest.raises(handoff.HandoffError):
        edit(files, "glance", "- F12: a future item is not in flight", set="in-flight")
    assert "- **Next:**\n  - 01-02 07:30: the check" in roadmap.read_text()
    for given in ("- later: the three smaller items", "- tomorrow 07:30: the check", "- 4 fourth: starts"):
        with pytest.raises(handoff.HandoffError) as caught:
            edit(files, "glance", given, set="next")
        assert "with a date" in str(caught.value) and "with a future item" in str(caught.value) and given in str(caught.value)


@pytest.mark.parametrize("which", ["in-flight", "next"])
def test_glance_set_refuses_an_item_that_is_mentioned_without_its_short_name(files, which):
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "glance", "- 2 (second): waits for item 3 and for item 4, not for item 5 (fifth)", set=which)
    assert "mentions an item without its short name: item 3, item 4. Write" in str(caught.value)


def test_glance_shown_says_which_list_still_has_the_old_form(files):
    roadmap, _ = files
    result = edit(files, "glance", shown=True)
    assert result["old_form"] == ["In flight"] and result["block"].startswith("As of ")  # "Next" begins with a date
    edit(files, "glance", "- 2 (second): in review", set="in-flight")
    assert "old_form" not in edit(files, "glance", shown=True)
    roadmap.write_text(roadmap.read_text().replace("- **Next:** 01-02 07:30 the check", "- **Next:** later the check"))
    assert edit(files, "glance", shown=True)["old_form"] == ["Next"]


def test_glance_shown_stamps_last_shown_only_and_returns_the_block(files):
    roadmap, archive = files
    result = edit(files, "glance", shown=True)

    assert "As of 2026-01-01 10:00. Last shown: 2026-01-02 03:04.\n" in roadmap.read_text()
    assert result["block"].startswith("As of 2026-01-01 10:00. Last shown: 2026-01-02 03:04.\n\n- **Finished:** 1 first item. Live.\n")
    assert result["block"].endswith("- **Next:** 01-02 07:30 the check of the nightly run.")
    assert not archive.exists()


def test_glance_as_of_stamps_without_new_text_and_a_roadmap_without_the_times_is_refused(files):
    roadmap, archive = files
    edit(files, "glance", as_of=True)
    assert "As of 2026-01-02 03:04. Last shown: 2026-01-01 09:00.\n" in roadmap.read_text()

    roadmap.write_text(ROADMAP.replace("As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.\n", "Soon.\n"))
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "glance", as_of=True)
    assert 'no line reads like "As of 2026-12-29 08:24. Last shown: 2026-12-29 08:24."' in str(caught.value)


@pytest.mark.parametrize("line", [
    "As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00. Hold the push until Q4.",
    "As of this morning. Last shown: 2026-01-01 09:00.",
    "As of 2026-01-01 10:00. Last shown: never.",
])
def test_glance_refuses_a_line_of_times_that_holds_anything_else(files, line):
    roadmap, archive = files
    text = ROADMAP.replace("As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.", line)
    roadmap.write_text(text)
    for options in ({"shown": True}, {"as_of": True}, {"set": "next", "text": "nothing"}):
        with pytest.raises(handoff.HandoffError) as caught:
            edit(files, "glance", **options)
        assert "line 7 has the two times but is not exactly like" in str(caught.value)
    assert roadmap.read_text() == text and not archive.exists()


def test_an_entry_ends_before_a_heading_that_is_indented(files):
    roadmap, archive = files
    text = ROADMAP.replace("\nA closing paragraph.\n\n## Rules\n", "\n  ## Rules\n\n  Rules of the run.\n")
    roadmap.write_text(text)
    result = edit(files, "drop", under="## Open with the user", entry="- **Q2**")

    assert result["lines"] == "44-45"
    assert roadmap.read_text().endswith("Without a yes I bring it to you then.\n\n  ## Rules\n\n  Rules of the run.\n")
    assert "Rules" not in archive.read_text().split("# Dropped on")[1]


def test_an_empty_heading_is_refused_and_does_not_mean_the_whole_roadmap(files):
    for do, options in (("drop", {"entry": "- **Q1**"}), ("replace", {"entry": "- **Q1**", "text": "- x"}), ("add", {"text": "x"})):
        message = refused(files, do, under="", **options)
        assert "--under must not be empty" in message and "## Decisions; ## Open with the user" in message
    with pytest.raises(handoff.HandoffError) as caught:
        edit_roadmap_lines.show(files[0], " ", None)
    assert "--under must not be empty" in str(caught.value)


def test_add_passes_over_a_table_and_a_list_inside_fenced_code(files):
    roadmap, _ = files
    example = "```\n| Date | Decision |\n|---|---|\n| 2026 | An example |\n\n- an example item\n```\n\n"
    text = ROADMAP.replace("## Decisions\n\n", "## Decisions\n\n" + example).replace("## Rules\n", "## Rules\n\n" + example + "- The first rule.\n")
    roadmap.write_text(text)
    edit(files, "add", "| 2026-01-02 | A decision |", under="## Decisions")
    edit(files, "add", "- The second rule.", under="## Rules")

    now = roadmap.read_text()
    assert "| 2026 | An example |\n\n- an example item\n```" in now and now.count("| 2026 | An example |\n\n") == 2
    assert "| 2026-01-01 | Item 2 is reviewed by two |\n| 2026-01-02 | A decision |\n" in now
    assert now.endswith("- The first rule.\n- The second rule.\n")


def test_add_after_a_tables_head_line_or_rule_is_refused(files):
    for start in ("| ID | Fires", "|---|---|---|\n| `aa11`"[:11]):
        message = refused(files, "add", "| `bb22` | 2026-01-03 07:30 | Another check |", under="## Timers", after=start)
        assert "is not a row below a table's two head lines" in message and "--under alone" in message


def test_set_cell_refuses_text_whose_last_backslash_would_take_the_next_pipe(files):
    roadmap, archive = files
    text = ROADMAP.replace("| 2 | `w1:p2` | Its reviewers |", "|2|`w1:p2`|Its reviewers|")
    roadmap.write_text(text)
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "set-cell", "C:\\", under="## Workers", row="|2|", column="Pane")
    assert "would no longer have its 3 cells" in str(caught.value)
    assert roadmap.read_text() == text and not archive.exists()

    edit(files, "set-cell", "`w1:p9`", under="## Workers", row="|2|", column="Pane")
    assert "|2|`w1:p9`|Its reviewers|" in roadmap.read_text()


def test_the_same_add_a_minute_later_adds_nothing_though_its_time_differs(files, monkeypatch):
    roadmap, _ = files
    edit(files, "add", '| {now} | The user: "Q1: yes" |', under="## Decisions")
    edit(files, "add", "| 2026-01-02 | Another decision |", under="## Decisions")
    once = roadmap.read_text()
    monkeypatch.setattr(edit_roadmap_lines, "clock_text", lambda: "2026-01-02 03:05")
    result = edit(files, "add", '| {now} | The user: "Q1: yes" |', under="## Decisions")
    cell = edit(files, "set-cell", "{now}: its reviewers", under="## Workers", row="| 2 |", column="Waits for")
    again = edit(files, "set-cell", "{now}: its reviewers", under="## Workers", row="| 2 |", column="Waits for")

    assert result["changed"] is False and result["lines"] == "38"
    assert roadmap.read_text().count("Q1: yes") == 1 and once.count("03:04 | The user") == 1
    assert cell["changed"] is True and again["changed"] is False


def test_add_after_is_not_held_back_by_the_same_text_elsewhere(files):
    roadmap, _ = files
    first = edit(files, "add", "- **Q1** (item 2): merge once approved? Without a yes I bring it to you then.", after="- **Q2**")
    second = edit(files, "add", "- **Q1** (item 2): merge once approved? Without a yes I bring it to you then.", after="- **Q2**")

    assert first["changed"] is True and first["lines"] == "46" and second["changed"] is False
    assert roadmap.read_text().count("- **Q1** (item 2): merge once approved?") == 2


def test_a_second_try_after_a_run_that_wrote_only_the_archive_adds_no_second_entry(files, monkeypatch):
    roadmap, archive = files
    real = archive_roadmap_parts.write_whole

    def roadmap_fails(path, text, mode, unchanged):
        if path.name == "roadmap.md":
            raise OSError("disk full")
        return real(path, text, mode, unchanged)

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", roadmap_fails)
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "drop", entry="- **Q2**")
    assert caught.value.exit_code == 1 and "The archive got an entry" in str(caught.value) and "Run the command again" in str(caught.value)
    assert roadmap.read_text() == ROADMAP
    half = archive.read_text()
    assert half.count("- **Q2** (item 2): the larger scope?\n  Asked") == 1

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", real)
    result = edit(files, "drop", entry="- **Q2**")

    assert result["changed"] is True and result["archived"] == "Dropped on 2026-01-02 at 03:04: - **Q2** (item 2): the larger scope?"
    assert "- **Q2**" not in roadmap.read_text() and archive.read_text() == half


def test_each_action_has_an_example_in_its_own_help(capsys):
    for name in ("add", "replace", "set-cell", "drop", "glance", "show"):
        with pytest.raises(SystemExit):
            edit_roadmap_lines.main(["roadmap.md", name, "--help"])
        assert f"example:\n  edit_roadmap_lines.sh docs/roadmap.md {name} " in capsys.readouterr().out


def test_a_dry_run_reports_and_writes_nothing(files):
    roadmap, archive = files
    result = edit(files, "drop", entry="- **Q1**", dry_run=True)

    assert result["changed"] is True and result["dry_run"] is True and result["archived"].startswith("Dropped on")
    assert roadmap.read_text() == ROADMAP and not archive.exists()


def test_long_new_text_is_named_in_the_result(files):
    result = edit(files, "set-cell", "x" * 601, under="## Workers", row="| 2 |", column="Waits for")
    short = edit(files, "set-cell", "x" * 600, under="## Workers", row="| 2 |", column="Waits for")

    assert result["long"] == "601 characters in one entry" and "long" not in short


def test_empty_new_text_is_refused(files):
    assert "got none" in refused(files, "replace", "  \n", entry="- **Q1**")


def test_line_ends_and_a_missing_last_line_end_stay_as_they_are(files):
    roadmap, archive = files
    roadmap.write_bytes(ROADMAP.replace("\n", "\r\n").encode().rstrip(b"\r\n"))
    edit(files, "add", "| 2026-01-02 | A decision |\n", under="## Decisions")
    edit(files, "drop", entry="- **Q1**")

    data = roadmap.read_bytes()
    assert b"\r\n| 2026-01-02 | A decision |\r\n" in data and data.count(b"\n") == data.count(b"\r\n")
    assert data.endswith(b"## Rules")
    assert archive.read_bytes().count(b"\n") == archive.read_bytes().count(b"\r\n")


def test_the_mover_and_the_editor_share_one_archive(files):
    roadmap, archive = files
    edit(files, "drop", entry="- **Q1**")
    archive_roadmap_parts.archive_parts(roadmap, archive, {"title": "Timers of January", "parts": [{"section": "## Timers"}]})
    edit(files, "drop", entry="- **Q2**")

    entries = list(archive_roadmap_parts.archive_entries(archive.read_text().split("\n")))
    assert [title.split(":")[0] for title in entries] == ["Dropped on 2026-01-02 at 03", "Timers of January", "Dropped on 2026-01-02 at 03"]
    assert not kept_lines(ROADMAP) - kept_lines(roadmap.read_text(), archive.read_text())


def test_a_roadmap_that_changes_while_the_edit_runs_is_left_alone(files, monkeypatch):
    roadmap, archive = files
    real = archive_roadmap_parts.write_whole

    def saved_meanwhile(path, text, mode, unchanged):
        roadmap.write_text(ROADMAP + "\nThe user saved this.\n")
        return real(path, text, mode, unchanged)

    monkeypatch.setattr(archive_roadmap_parts, "write_whole", saved_meanwhile)
    with pytest.raises(handoff.HandoffError) as caught:
        edit(files, "drop", entry="- **Q1**")

    assert caught.value.exit_code == 1 and "nothing was changed" in str(caught.value)
    assert roadmap.read_text() == ROADMAP + "\nThe user saved this.\n" and not archive.exists()


def test_show_prints_a_section_an_entry_or_the_headings(files):
    roadmap, _ = files
    part = edit_roadmap_lines.show(roadmap, "## Timers", None)
    entry = edit_roadmap_lines.show(roadmap, None, "- **Q2**")
    outline = edit_roadmap_lines.show(roadmap, None, None)

    assert part["text"].startswith("## Timers\n\n| ID | Fires | Due then |") and part["text"].rstrip().endswith("nightly run |")
    assert entry["text"] == "- **Q2** (item 2): the larger scope?\n  Asked 2026-01-01 09:10." and entry["lines"] == "44-45"
    assert [row["heading"] for row in outline["headings"]][:3] == ["# Roadmap", "## At a glance", "## Workers"]
    assert outline["headings"][0]["chars"] > outline["headings"][1]["chars"] > 0
    assert roadmap.read_text() == ROADMAP


def run_main(monkeypatch, capsys, files, arguments, stdin=""):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = edit_roadmap_lines.main([str(files[0]), *arguments])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_command_prints_one_line_with_text_and_one_json_object_without(files, monkeypatch, capsys):
    code, out, _ = run_main(monkeypatch, capsys, files, ["set-cell", "--under", "## Workers", "--row", "| 2 |", "--column", "Waits for", "--text"], "The merge\n")
    assert code == 0
    assert out == (
        'set: cell "Waits for" of line 23 under "Workers", 13 -> 9 characters; old wording: archive.md\n'
    )

    code, out, _ = run_main(monkeypatch, capsys, files, ["add", "--under", "## Decisions"], "| {now} | Yes |")
    assert code == 0 and json.loads(out)["lines"] == "38" and out.count("\n") == 1

    code, out, _ = run_main(monkeypatch, capsys, files, ["glance", "--shown", "--text"])
    first, rest = out.split("\n", 1)
    assert first.startswith("glance: As of 2026-01-01 10:00, Last shown 2026-01-02 03:04; old form: In flight: set that list again")
    reminder, rest = rest.split("\n", 1)
    assert reminder == "archive: closed items still in roadmap: 1 (use close)"
    assert rest.startswith("As of 2026-01-01 10:00. Last shown: 2026-01-02 03:04.\n\n- **Finished:**")

    code, out, _ = run_main(monkeypatch, capsys, files, ["show", "--under", "## Rules", "--text"])
    assert (code, out) == (0, "## Rules\n")


def test_the_command_says_on_stderr_what_does_not_fit_and_exits_2(files, monkeypatch, capsys):
    code, out, err = run_main(monkeypatch, capsys, files, ["glance", "--text"])
    assert (code, out) == (2, "") and "glance needs at least one of" in err

    code, out, err = run_main(monkeypatch, capsys, files, ["drop", "--entry", "| 2 |"])
    assert (code, out) == (2, "") and err.startswith("edit_roadmap_lines: nothing was changed: --entry: 2 lines")


LIST_WITH_CODE = """\
# Roadmap

## Rules

- Item 7: run the check
  ```bash
check --all
## not a heading
  ```
- Item 8: nothing yet

## Decisions

```
| Date | Decision |
|---|---|
| 2026-01-01 09:00 | The user: "Q1: yes" |
```

| Date | Decision |
|---|---|

## At a glance

```
As of 2026-01-01 08:00. Last shown: 2026-01-01 08:00.

- **Next:** an example
```

As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.

- **Next:** the real one
"""


@pytest.fixture
def with_code(files):
    files[0].write_text(LIST_WITH_CODE)
    return files


def test_a_list_item_takes_its_fenced_block_along_whole(with_code):
    roadmap, archive = with_code
    shown = edit_roadmap_lines.show(roadmap, None, "- Item 7")
    edit(with_code, "add", "- Item 9: later", under="## Rules")
    edit(with_code, "add", "  - a step of item 7", after="- Item 7")
    assert shown["lines"] == "5-9"
    assert "## not a heading\n  ```\n  - a step of item 7\n- Item 8: nothing yet\n- Item 9: later\n\n## Decisions" in roadmap.read_text()

    result = edit(with_code, "drop", entry="- Item 7")
    assert result["lines"] == "5-10"
    assert roadmap.read_text().startswith("# Roadmap\n\n## Rules\n\n- Item 8: nothing yet\n- Item 9: later\n\n## Decisions")
    assert "- Item 7: run the check\n  ```bash\ncheck --all\n## not a heading\n  ```\n  - a step of item 7\n" in archive.read_text()


def test_the_same_add_after_an_item_adds_no_second_child(with_code):
    roadmap, _ = with_code
    first = edit(with_code, "add", "  - a step of item 7", after="- Item 7")
    once = roadmap.read_text()
    second = edit(with_code, "add", "  - a step of item 7", after="- Item 7")

    assert first["changed"] is True and second["changed"] is False and roadmap.read_text() == once


def test_an_example_in_fenced_code_is_no_second_try_and_no_entry(with_code):
    roadmap, archive = with_code
    result = edit(with_code, "add", '| {now} | The user: "Q1: yes" |', under="## Decisions")

    assert result["changed"] is True
    assert '```\n\n| Date | Decision |\n|---|---|\n| 2026-01-02 03:04 | The user: "Q1: yes" |\n\n## At a glance' in roadmap.read_text()
    with pytest.raises(handoff.HandoffError) as caught:
        edit(with_code, "drop", entry="| 2026-01-01 09:00")
    assert "outside fenced code (1 inside, which are examples)" in str(caught.value) and not archive.exists()


def test_glance_keeps_the_block_outside_fenced_code(with_code):
    roadmap, _ = with_code
    result = edit(with_code, "glance", "- 01-03: the real one, later", set="next", shown=True)

    text = roadmap.read_text()
    assert "```\nAs of 2026-01-01 08:00. Last shown: 2026-01-01 08:00.\n\n- **Next:** an example\n```" in text
    assert text.endswith("As of 2026-01-02 03:04. Last shown: 2026-01-02 03:04.\n\n- **Next:**\n  - 01-03: the real one, later\n")
    assert result["block"] == "As of 2026-01-02 03:04. Last shown: 2026-01-02 03:04.\n\n- **Next:**\n  - 01-03: the real one, later"

    roadmap.write_text(LIST_WITH_CODE.split("As of 2026-01-01 10:00")[0])
    with pytest.raises(handoff.HandoffError) as caught:
        edit(with_code, "glance", shown=True)
    assert "no line reads like" in str(caught.value)


def test_two_roadmaps_with_one_archive_each_get_their_own_entry(files):
    alpha, archive = files
    beta = alpha.with_name("beta.md")
    beta.write_text(ROADMAP)
    edit_roadmap_lines.edit(alpha, archive, {"do": "drop", "entry": "- **Q1**"})
    edit_roadmap_lines.edit(beta, archive, {"do": "drop", "entry": "- **Q1**"})
    again = edit_roadmap_lines.edit(beta, archive, {"do": "set-cell", "under": "## Workers", "row": "| 2 |", "column": "Pane", "text": "x"})

    text = archive.read_text()
    assert text.count("> **Moved from roadmap.md on") == 1 and text.count("> **Moved from beta.md on") == 2
    assert text.count("I bring it to you then.") == 2 and again["changed"] is True


def test_the_same_text_in_the_next_section_does_not_hold_an_add_after_a_paragraph_back(files):
    roadmap, _ = files
    text = ROADMAP.replace("Heavy jobs share one lock.\n\n## Timers\n", "Heavy jobs share one lock.\n## Timers\nNo push before the check.\n")
    roadmap.write_text(text)
    first = edit(files, "add", "No push before the check.", under="## Workers", after="Heavy jobs share")
    once = roadmap.read_text()
    second = edit(files, "add", "No push before the check.", under="## Workers", after="Heavy jobs share")

    assert first["changed"] is True and second["changed"] is False and roadmap.read_text() == once
    assert "Heavy jobs share one lock.\n\nNo push before the check.\n## Timers\nNo push before the check.\n" in once


def test_the_same_add_of_an_entry_with_a_fenced_block_adds_nothing(with_code):
    roadmap, _ = with_code
    rule = "- Item 10: run the other check\n  ```bash\ncheck --other\n  ```"
    first = edit(with_code, "add", rule, under="## Rules")
    once = roadmap.read_text()
    second = edit(with_code, "add", rule, under="## Rules")
    assert first["changed"] is True and second["changed"] is False and roadmap.read_text() == once

    after = edit(with_code, "add", "```\nraw\n```", after="- Item 10")
    once = roadmap.read_text()
    after_again = edit(with_code, "add", "```\nraw\n```", after="- Item 10")
    assert after["changed"] is True and after_again["changed"] is False and roadmap.read_text() == once
    assert once.count("check --other") == 1 and once.count("\nraw\n") == 1


def git_in(folder, *arguments):
    done = subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=Test", "-c", "user.email=user@example.com", *arguments],
        capture_output=True, text=True, check=True,
    )
    return done.stdout


@pytest.fixture
def in_repo(tmp_path):
    """A roadmap and its archive in a folder of a git repository that tracks one other file."""
    repo = tmp_path / "repo"
    run = repo / "docs" / "run"
    run.mkdir(parents=True)
    git_in(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("A project.\n")
    git_in(repo, "add", "README.md")
    git_in(repo, "commit", "-q", "-m", "start")
    (run / "roadmap.md").write_text(ROADMAP)
    (run / "archive.md").write_text("# Archive\n")
    (run / "notes.md").write_text("Notes of the run.\n")
    return repo, run / "roadmap.md", run / "archive.md"


def test_exclude_from_git_adds_the_roadmap_and_its_archive_and_a_second_call_adds_nothing(in_repo):
    repo, roadmap, archive = in_repo
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_text() if exclude.exists() else ""
    assert "?? docs/" in git_in(repo, "status", "--porcelain")

    result = edit_roadmap_lines.exclude_from_git(roadmap, archive)

    assert result["changed"] is True and result["added"] == ["/docs/run/roadmap.md", "/docs/run/archive.md"]
    assert result["exclude_file"] == str(exclude.resolve()) and result["repository"] == str(repo.resolve())
    assert exclude.read_text() == before + edit_roadmap_lines.GIT_EXCLUDE_NOTE + "\n/docs/run/roadmap.md\n/docs/run/archive.md\n"
    assert git_in(repo, "status", "--porcelain", "--untracked-files=all") == "?? docs/run/notes.md\n"

    again = edit_roadmap_lines.exclude_from_git(roadmap, archive)
    assert again["changed"] is False and again["added"] == []
    assert again["already_excluded"] == ["docs/run/roadmap.md", "docs/run/archive.md"]
    assert exclude.read_text().count("/docs/run/roadmap.md") == 1
    assert edit_roadmap_lines.as_text(again) == "unchanged: git ignores docs/run/roadmap.md, docs/run/archive.md already"


def test_exclude_from_git_takes_the_whole_folder_with_folder_and_keeps_the_note_once(in_repo):
    repo, roadmap, archive = in_repo
    edit_roadmap_lines.exclude_from_git(roadmap, archive)
    result = edit_roadmap_lines.exclude_from_git(roadmap, archive, folder=True)

    assert result["added"] == ["/docs/run/"]
    assert git_in(repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert (repo / ".git" / "info" / "exclude").read_text().count(edit_roadmap_lines.GIT_EXCLUDE_NOTE) == 1


def test_exclude_from_git_refuses_the_folder_at_the_top_of_the_repository(in_repo):
    repo, _, _ = in_repo
    (repo / "roadmap.md").write_text(ROADMAP)
    with pytest.raises(handoff.HandoffError) as caught:
        edit_roadmap_lines.exclude_from_git(repo / "roadmap.md", repo / "archive.md", folder=True)
    assert caught.value.exit_code == 2 and "leave --folder out" in str(caught.value)
    assert "roadmap.md" not in (repo / ".git" / "info" / "exclude").read_text()


def test_exclude_from_git_names_a_tracked_roadmap_and_gives_it_no_line(in_repo):
    repo, roadmap, archive = in_repo
    git_in(repo, "add", "docs/run/roadmap.md")
    result = edit_roadmap_lines.exclude_from_git(roadmap, archive)

    assert result["tracked"] == ["docs/run/roadmap.md"] and result["added"] == ["/docs/run/archive.md"]
    assert "tracked by git, so their changes are still shown: docs/run/roadmap.md" in edit_roadmap_lines.as_text(result)


def test_exclude_from_git_has_nothing_to_do_outside_a_repository(files, monkeypatch):
    roadmap, archive = files
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(roadmap.parent.parent))
    result = edit_roadmap_lines.exclude_from_git(roadmap, archive)
    assert result["changed"] is False and result["repository"] is None
    assert edit_roadmap_lines.as_text(result).startswith("unchanged: the roadmap is in no working tree of a git repository")


def test_exclude_from_git_in_a_linked_worktree_writes_the_list_that_the_repository_shares(in_repo, tmp_path):
    repo, _, _ = in_repo
    tree = tmp_path / "tree"
    git_in(repo, "worktree", "add", "-q", str(tree), "-b", "other")
    (tree / "plan").mkdir()
    (tree / "plan" / "roadmap.md").write_text(ROADMAP)
    result = edit_roadmap_lines.exclude_from_git(tree / "plan" / "roadmap.md", tree / "plan" / "archive.md")

    assert result["exclude_file"] == str((repo / ".git" / "info" / "exclude").resolve())
    assert result["added"] == ["/plan/roadmap.md", "/plan/archive.md"]
    assert git_in(tree, "status", "--porcelain", "--untracked-files=all") == ""


def test_the_command_excludes_from_git_in_one_line_and_a_dry_run_writes_nothing(in_repo, monkeypatch, capsys):
    repo, roadmap, archive = in_repo
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_text() if exclude.exists() else ""

    code, out, _ = run_main(monkeypatch, capsys, (roadmap, archive), ["exclude-from-git", "--dry-run", "--text"])
    assert code == 0 and "(dry run: nothing written)" in out and (exclude.read_text() if exclude.exists() else "") == before

    code, out, _ = run_main(monkeypatch, capsys, (roadmap, archive), ["exclude-from-git", "--text"])
    assert code == 0
    assert out == (
        f"excluded: /docs/run/roadmap.md, /docs/run/archive.md in {exclude.resolve()}; git status and Claude Code leave "
        "their changes out, a Claude Code session from its next start\n"
    )
    code, out, _ = run_main(monkeypatch, capsys, (roadmap, archive), ["exclude-from-git"])
    assert code == 0 and json.loads(out)["changed"] is False


def test_exclude_from_git_undo_takes_the_lines_of_the_files_and_of_the_folder_out_again(in_repo):
    repo, roadmap, archive = in_repo
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_text() if exclude.exists() else ""
    edit_roadmap_lines.exclude_from_git(roadmap, archive)
    edit_roadmap_lines.exclude_from_git(roadmap, archive, folder=True)

    seen = edit_roadmap_lines.exclude_from_git(roadmap, archive, undo=True, dry_run=True)
    assert seen["removed"] == ["/docs/run/roadmap.md", "/docs/run/archive.md", "/docs/run/"] and "/docs/run/" in exclude.read_text()

    result = edit_roadmap_lines.exclude_from_git(roadmap, archive, undo=True)
    assert result["changed"] is True and result["removed"] == seen["removed"] and result["still_ignored"] == []
    assert exclude.read_text() == before + edit_roadmap_lines.GIT_EXCLUDE_NOTE + "\n"
    assert "?? docs/run/roadmap.md" in git_in(repo, "status", "--porcelain", "--untracked-files=all")
    assert edit_roadmap_lines.as_text(result).startswith("included again: took /docs/run/roadmap.md, /docs/run/archive.md, /docs/run/ out of ")

    again = edit_roadmap_lines.exclude_from_git(roadmap, archive, undo=True)
    assert again["changed"] is False
    assert edit_roadmap_lines.as_text(again) == "unchanged: the exclude list has no line of this roadmap"


def test_exclude_from_git_undo_says_when_another_rule_still_ignores_a_file(in_repo, monkeypatch, capsys):
    repo, roadmap, archive = in_repo
    edit_roadmap_lines.exclude_from_git(roadmap, archive)
    (repo / "docs" / ".gitignore").write_text("roadmap.md\n")

    code, out, _ = run_main(monkeypatch, capsys, (roadmap, archive), ["exclude-from-git", "--undo", "--text"])
    assert code == 0 and out.startswith("included again: took /docs/run/roadmap.md, /docs/run/archive.md out of ")
    assert "; git still ignores docs/run/roadmap.md: another rule does" in out
