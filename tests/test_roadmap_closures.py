"""Synthetic roadmaps only. Exercise the same editor and two-file writer as the CLI."""

import json

import pytest

from agents.orchestration import archive_roadmap_parts as archive
from agents.orchestration import edit_roadmap_lines as editor
from agents.orchestration import handoff
from agents.orchestration import roadmap_run


PAGE = """# Example

## At a glance
As of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.

- **Finished:** 0 closed.
- **In flight:** Nothing.
- **Next:** Nothing.

| # | Item | Status |
|---|---|---|
| 2 | Paint | Ready |
| 2b | Tiles | **Closed.** |
| 12 | Light job, kiln | Closed. session-test in /demo, session-extra |
| 42 | Show | Active |

## 2. Paint
Use blue.
### Tests
With spaces.\x20\x20

## 2b. Tiles
Separate.

## Workers, logs and waits
| Item | Pane | Log |
|---|---|---|
| 2 | test-pane | logs/paint.md |

## Decisions
The old wording.
"""


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "LOCK_DIR", tmp_path / "locks")
    road = tmp_path / "plan.md"
    road.write_text(PAGE)
    return road, tmp_path / "archive.md"


def close(files, number="2", **kwargs):
    return editor.edit(*files, {"do": "close", "number": number, "result": "Passed", "proof": "report.md"}, **kwargs)


def undo(files, number="2"):
    return editor.edit(*files, {"do": "undo-close", "number": number})


def test_exact_number_and_verbatim_section_and_worker(files):
    road, log = files
    assert close(files, dry_run=True)["every_line_kept"]
    assert road.read_text() == PAGE and not log.exists()
    assert close(files)["finished"] == "- **Finished:** 1 closed. Latest: 2 Paint"
    live, history = road.read_text(), log.read_text()
    for block in ("| 2 | Paint | Ready |", PAGE[PAGE.index("## 2."):PAGE.index("## 2b.")],
                  "| 2 | test-pane | logs/paint.md |"):
        assert block in history and block not in live
    assert "## 2b." in live and "\n## 2b." not in history and "| 12 |" in live
    assert not close(files)["changed"]
    assert (live, history) == (road.read_text(), log.read_text())
    assert undo(files)["changed"]
    assert road.read_text() == PAGE and log.read_text().startswith(history)
    assert not undo(files)["changed"]
    assert close(files)["changed"]


def test_light_job_list_and_read_from_cli(files, capsys):
    road, log = files

    def run(*args):
        assert editor.main([str(road), *args]) == 0
        return json.loads(capsys.readouterr().out)

    for n in ("2", "42", "12", "2b"):
        result = run("close", n, "--name", "name-" + n, "--result", "ready", "--proof", "log-" + n)
    assert result["finished"] == "- **Finished:** 4 closed. Latest: 2b name-2b · 12 name-12 · 42 name-42"
    assert [r["number"] for r in run("list-closed")["items"]] == ["2", "42", "12", "2b"]
    assert "Tiles" in run("show-closed", "2b")["text"] and "Tiles" not in run("show-closed", "2")["text"]
    assert "session-extra" in run("show-closed", "12")["text"]
    assert "session-test" in run("search-archive", "/DEMO")["matches"][0]["text"]
    assert "log-12" in log.read_text()


def test_new_light_job_keeps_only_one_short_row_on_close_and_undo(files, capsys, monkeypatch):
    road, log = files
    road.write_text(PAGE.replace("Closed. session-test in /demo, session-extra", "working draft")
                    .replace("Light job, kiln", "Light job, kiln: lengthy request"))
    monkeypatch.setattr(archive, "now_text", lambda: "2026-01-02 at 12:00")
    editor.edit(*files, dict(do="set-cell", row="| 12 |", column="Status", text="draft two"))
    editor.edit(*files, dict(do="replace", entry="| 12 |", text="| 12 | Light job, kiln: lengthy request | delivered |"))
    assert not log.exists()
    with pytest.raises(handoff.HandoffError, match="--session"):
        close(files, "12")
    args = [str(road), "close", "12", "--name", "kiln", "--session", "test-one", "--session", "test-two",
            "--proof", "answers/kiln.md"]
    assert editor.main(args) == 0
    assert json.loads(capsys.readouterr().out)["light_job"]
    short = "| 12 | Light job, kiln | Closed 2026-01-02. Sessions test-one, test-two. answers/kiln.md |"
    assert short not in road.read_text()
    assert log.read_text().splitlines().count(short) == 1
    assert all(s not in log.read_text() for s in ("draft", "lengthy request", "delivered"))
    assert editor.main(args) == 0 and not json.loads(capsys.readouterr().out)["changed"]
    assert editor.edit(*files, {"do": "show-closed", "number": "12"})["text"] == short
    undo(files, "12")
    assert short in road.read_text() and "lengthy request" not in road.read_text()


@pytest.mark.parametrize("heading,entry", [
    ("Open with the user", "- **Q6** (job 2): release?"),
    ("Open questions", "- Q8: publish item 2 (paint)?"),
    ("Timers", "| alarm | 10:00 | Check item 2 |"),
    ("Timers", "| ID | Item | Status |\n|---|---|---|\n| alarm | 2 | Active |"),
    ("Steps owed", "| 2 (paint) | Check |"),
    ("Watches", "- 2 (paint) until tomorrow"),
    ("Workers, logs and waits", "**Waits and watches** on items 7, 2 and 5."),
    ("Follow-ups", "| F8 | 2, 5 | Cleanup | Later | Given to worker |"),
    ("Future items", "- F9: item 2 needs work"),
])
def test_refusal_names_the_line_and_writes_nothing(files, heading, entry):
    road, log = files
    text = PAGE + f"\n## {heading}\n{entry}\n"
    road.write_text(text)
    with pytest.raises(handoff.HandoffError, match=f"line {len(text.splitlines())}:") as problem:
        close(files)
    assert entry.splitlines()[-1] in str(problem.value)
    assert road.read_text() == text and not log.exists()


def test_unrelated_numbers_questions_and_examples(files):
    road, _ = files
    road.write_text(PAGE + """
## Timers
| t | 07:42 (clock) | item 2b and job 12 |
## Open with the user
Q2 is answered for item 2.
- Q42: ship item 2b?
## Follow-ups
| F2 | 12 | Later | Open |
| F4 | 2 | Earlier | Done |
## Watches
~~~
Watch item 2
## 2. Another
~~~
""")
    close(files, "42")
    close(files)


@pytest.mark.parametrize("number", ["", "2.*", "2a", "2.", "12A"])
def test_unknown_number(files, number):
    with pytest.raises(handoff.HandoffError):
        close(files, number)


@pytest.mark.parametrize("operation", [close, undo])
def test_interruption_after_the_archive_write(files, monkeypatch, operation):
    road, log = files
    if operation == undo:
        close(files)
    before = road.read_bytes()
    real = archive.write_whole

    def interrupted(path, *args):
        if path == road:
            raise OSError("stopped")
        real(path, *args)

    with monkeypatch.context() as patch:
        patch.setattr(archive, "write_whole", interrupted)
        with pytest.raises(handoff.HandoffError, match="stopped"):
            operation(files)
    history = log.read_bytes()
    assert road.read_bytes() == before
    assert bool(editor.edit(*files, dict(do="list-closed"))["items"]) == (operation == undo)
    with pytest.raises(handoff.HandoffError, match="interrupted"):
        close(files, "12")
    assert operation(files)["finished_earlier_move"]
    assert log.read_bytes() == history
    assert ("## 2. Paint" in road.read_text()) == (operation == undo)


def test_two_plans_can_share_an_archive(files):
    road, log = files
    other = road.with_name("other.md")
    other.write_text(PAGE.replace("Paint", "Draw"))
    close(files)
    close((other, log))
    assert "Draw" not in editor.edit(*files, dict(do="show-closed", number="2"))["text"]
    undo(files)
    assert editor.edit(other, log, dict(do="list-closed"))["items"][0]["name"] == "Draw"


def test_undo_preserves_later_edits_and_archive_search_omits_old_edits(files):
    road, log = files
    road.write_bytes(PAGE.rstrip().replace("\n", "\r\n").encode())
    close(files)
    editor.edit(*files, dict(do="replace", entry="The old", text="New wording."))
    editor.edit(*files, dict(do="set-cell", row="| 2b |", column="Status", text="Updated"))
    editor.edit(*files, dict(do="add", under="## 2b. Tiles", text="A new idea."))
    lookup = dict(do="search-archive", query="old wording")
    assert not editor.edit(*files, lookup)["matches"]
    assert editor.edit(*files, dict(lookup, history=True))["matches"]
    history = log.read_bytes()
    undo(files)
    assert log.read_bytes().startswith(history)
    assert "New wording." in road.read_text() and "A new idea." in road.read_text()
    assert "| 2b | Tiles | Updated |" in road.read_text()
    assert road.read_text().index("## 2.") < road.read_text().index("## 2b.")
    assert b"With spaces.  \r\n" in road.read_bytes() and not road.read_bytes().endswith(b"\n")


@pytest.mark.parametrize("extra", ["\n## 2. New work\n", ""])
def test_undo_refuses_a_conflict(files, extra):
    road, log = files
    close(files)
    text = road.read_text() + extra if extra else road.read_text().replace("1 closed.", "my edit")
    road.write_text(text)
    history = log.read_bytes()
    with pytest.raises(handoff.HandoffError):
        undo(files)
    assert road.read_text() == text and log.read_bytes() == history


def test_reminders_are_outside_the_block_and_for_the_owner(files, monkeypatch, capsys):
    road, _ = files
    monkeypatch.setattr(editor.context_size, "reminder", lambda *args: None)
    road.write_text(PAGE.replace("Use blue.", "- **Finished when** checked."))
    assert editor.main([str(road), "glance", "--shown", "--text"]) == 0
    output = capsys.readouterr().out
    assert output.count("archive:") == 1 and output.index("archive:") < output.index("\nAs of 2026")
    assert "2b, 12 (use close)" in output and "2, 2b" not in output
    close(files, "2b")
    close(files, "12")
    assert "archive_reminder" not in editor.edit(*files, dict(do="glance", shown=True))
    road.write_text(road.read_text() + "\n## 2b. Stray section\n")
    for holder in ("you", "another process"):
        monkeypatch.setattr(roadmap_run, "check", lambda *args, **kw: dict(holder=holder, roadmap=str(road)))
        assert roadmap_run.main(["check", str(road)]) == 0
        assert ("archive_reminder" in json.loads(capsys.readouterr().out)) == (holder == "you")
