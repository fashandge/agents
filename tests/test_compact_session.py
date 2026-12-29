import fcntl
import json

import pytest

from agents.orchestration import compact_session
from agents.orchestration import context_size
from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import wait_worker


SESSION = "00000000-0000-4000-8000-000000000001"
BOUNDARY = json.dumps({"type": "system", "subtype": "compact_boundary", "isSidechain": False})
RULE = "─" * 40
EMPTY_SCREEN = ["⏺ done", RULE, "❯", RULE, "  -- INSERT -- ⏵⏵ bypass permissions on"]


def screen_with(*input_lines):
    return ["⏺ done", RULE, *input_lines, RULE, "  -- INSERT --"]


class Pane:
    """A herdr with one Claude pane: its states in turn, its screen, and what was typed into it."""

    def __init__(self, transcript, statuses, screen=EMPTY_SCREEN, send_error=None, compacts=True):
        self.transcript, self.statuses, self.screen = transcript, list(statuses), screen
        self.send_error, self.compacts = send_error, compacts
        self.typed: list[str] = []
        self.calls: list[str] = []
        self.now = 0.0

    def record(self, status="idle", session=SESSION):
        return {
            "agent": "claude", "pane_id": "w1:p1", "terminal_id": "term_1", "terminal_title_stripped": "Roadmap",
            "agent_status": status, "agent_session": {"agent": "claude", "kind": "id", "value": session},
        }

    def list_agents(self, binary):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if status == "gone":
            return []
        if status == "other session":  # after /clear, or another agent started in the same terminal
            return [self.record("idle", "00000000-0000-4000-8000-000000000002")]
        if status == "compacted by hand":
            with self.transcript.open("a") as lines:
                lines.write(BOUNDARY + "\n")
            status = "idle"
        return [self.record(status)]

    def read_screen(self, binary, pane_id, source="visible"):
        self.calls.append("screen")
        return self.screen

    def send_message(self, binary, pane_id, text):
        self.calls.append("send")
        if self.send_error == "agent_blocked":
            return self.send_error
        self.typed.append(text)
        if self.compacts:
            with self.transcript.open("a") as lines:
                lines.write(BOUNDARY + "\n")
        return self.send_error

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def pane(monkeypatch, tmp_path):
    project = tmp_path / "-work-item"
    project.mkdir()
    transcript = project / f"{SESSION}.jsonl"
    transcript.write_text(json.dumps({"type": "user"}) + "\n")
    monkeypatch.setattr(context_size, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(compact_session, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)

    def make(statuses=("idle",), **options):
        fake = Pane(transcript, statuses, **options)
        monkeypatch.setattr(handoff_launcher, "_herdr_result", lambda argv: {"agent": fake.record()})
        monkeypatch.setattr(wait_worker, "list_agents", fake.list_agents)
        monkeypatch.setattr(wait_worker, "read_screen", fake.read_screen)
        count = context_size.count_compactions

        def counted(transcript, offset=0):
            fake.calls.append("transcript")
            return count(transcript, offset)

        monkeypatch.setattr(context_size, "count_compactions", counted)
        monkeypatch.setattr(wait_worker, "send_message", fake.send_message)
        return fake

    return make


def run(fake, line="/compact Keep: the roadmap", **limits):
    return compact_session.compact("w1:p1", line, clock=lambda: fake.now, sleep=fake.sleep, **limits)


def test_the_line_is_the_command_and_the_instructions():
    assert compact_session.command_line(" Keep: the roadmap\n") == "/compact Keep: the roadmap"
    assert compact_session.command_line("/compact Keep: the roadmap") == "/compact Keep: the roadmap"
    assert compact_session.command_line(None) == "/compact"


def test_a_line_that_claude_code_would_paste_is_refused_with_every_reason():
    with pytest.raises(handoff.HandoffError) as error:
        compact_session.command_line("Keep: the roadmap\n" + "x" * 700)
    assert error.value.exit_code == 2
    assert "2 lines" in str(error.value) and "at most 700" in str(error.value)
    assert len(compact_session.command_line("x" * 691)) == 700
    with pytest.raises(handoff.HandoffError):
        compact_session.command_line("x" * 692)


@pytest.mark.parametrize(("lines", "text"), [
    (EMPTY_SCREEN, ""),
    (screen_with("❯\xa0an answer that I am typing"), "an answer that I am typing"),
    (screen_with("❯ a draft of", "  two lines"), "a draft of two lines"),
    (["⏺ done", "  Do you want to proceed?", "  1. Yes"], None),  # no input box
    (screen_with("! ls"), None),  # a box that does not begin with the prompt sign
    (screen_with("❯ a draft with", "a line that is not indented"), None),  # not the layout of a draft
    (["⏺ done", "  " + RULE, "  ❯", RULE], None),  # rules that are not drawn from the first column
])
def test_the_input_line_is_read_between_the_last_two_rules(lines, text):
    assert compact_session.input_text(lines) == text
    if text is None:
        assert compact_session.screen_above_input(lines) == []


def test_a_rule_and_a_prompt_sign_pasted_into_a_draft_do_not_end_it(pane):
    # As Claude Code 2.1.358 draws a draft of three lines: the further lines are indented by two columns.
    draft = screen_with("❯\xa0my answer so far", "  " + RULE, "  ❯")
    assert compact_session.input_text(draft) == f"my answer so far {RULE} ❯"
    assert compact_session.screen_above_input(draft) == ["⏺ done"]
    fake = pane(screen=draft)
    result = run(fake)
    assert fake.typed == [] and result["reason"] == "input_not_empty" and "my answer" not in said(result)


def test_it_types_after_the_turn_has_ended_and_reports_the_compaction(pane):
    fake = pane(["working", "working", "idle", "working", "idle", "idle"])
    result = run(fake)
    assert fake.typed == ["/compact Keep: the roadmap"]
    assert (result["reason"], result["handle"], result["title"]) == ("compacted", "w1:p1", "Roadmap")
    assert result["waited_seconds"] == 10  # five checks of two seconds before two idle ones in a row


def test_a_compaction_from_before_the_command_does_not_count(pane):
    fake = pane(compacts=False)
    fake.transcript.write_text(BOUNDARY + "\n")
    result = run(fake, compaction_timeout_seconds=6)
    assert fake.typed and result["reason"] == "not_confirmed"
    assert result["screen"] == ["⏺ done"] and "send_error" not in result  # the screen above the input line


def test_a_command_that_started_no_turn_is_still_watched_and_says_so(pane):
    fake = pane(compacts=False, send_error="agent_prompt_stalled")
    assert run(fake, compaction_timeout_seconds=6)["send_error"] == "agent_prompt_stalled"
    fake = pane(send_error="agent_prompt_stalled")  # herdr missed the turn, but the session compacted
    assert run(fake)["reason"] == "compacted"


def test_nothing_is_typed_over_a_draft_and_the_draft_is_not_passed_on(pane):
    fake = pane(screen=screen_with("❯\xa0Q4: yes, and"))
    result = run(fake)
    assert fake.typed == [] and result["reason"] == "input_not_empty"
    assert "Q4" not in json.dumps(result) + compact_session.as_text(result)  # the user has not sent it
    assert "screen" not in result


def test_only_the_look_at_the_input_line_stands_before_the_typing(pane):
    fake = pane(["working", "idle", "idle"])
    run(fake)
    assert fake.calls[:4] == ["transcript", "transcript", "screen", "send"]  # the whole transcript is read first


def test_another_session_in_the_pane_gets_no_command(pane):
    fake = pane(["working", "other session"])
    result = run(fake)
    assert fake.typed == [] and result["reason"] == "session_changed"


def test_a_compaction_that_somebody_else_ran_meanwhile_is_not_followed_by_a_second(pane):
    fake = pane(["working", "compacted by hand", "idle"])
    result = run(fake)
    assert fake.typed == [] and result["reason"] == "already_compacted"


def test_a_second_run_for_the_same_session_types_nothing(pane):
    fake = pane()
    compact_session.LOCK_DIR.mkdir()
    with open(compact_session.LOCK_DIR / f"{SESSION}.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        result = run(fake)
        assert fake.typed == [] and result["reason"] == "already_running"
    assert run(fake)["reason"] == "compacted"  # the lock is free again


def said(result):
    return json.dumps(result, ensure_ascii=False) + compact_session.as_text(result)


@pytest.mark.parametrize("screen", [
    ["a dialog", "  type here: my password is hunter2"],  # no input box at all
    screen_with("! echo hunter2"),  # a box that does not begin with the prompt sign
])
def test_nothing_is_typed_or_shown_where_no_empty_input_line_is_recognized(pane, screen):
    fake = pane(screen=screen)
    result = run(fake)
    assert fake.typed == [] and result["reason"] == "input_not_found"
    assert "screen" not in result and "hunter2" not in said(result)


def test_a_draft_typed_while_the_compaction_is_awaited_is_not_shown(pane, monkeypatch):
    fake = pane(compacts=False)
    send = fake.send_message

    def send_then_the_user_types(binary, pane_id, text):
        error = send(binary, pane_id, text)
        fake.screen = screen_with("❯\xa0Q4: yes, and")
        return error

    monkeypatch.setattr(wait_worker, "send_message", send_then_the_user_types)
    result = run(fake, compaction_timeout_seconds=6)
    assert result["reason"] == "not_confirmed" and result["screen"] == ["⏺ done"]
    assert "Q4" not in said(result)


def test_a_blocked_session_shows_its_screen_only_above_an_input_line(pane):
    fake = pane(["working", "blocked"], screen=["Do you want to proceed?", "  type here: hunter2"])
    assert "screen" not in run(fake)
    fake = pane(["working", "blocked"], screen=screen_with("❯\xa0hunter2"))
    assert run(fake)["screen"] == ["⏺ done"]


@pytest.mark.parametrize(("statuses", "options", "reason"), [
    (["working", "blocked"], {}, "blocked"),
    (["idle"], {"send_error": "agent_blocked"}, "blocked"),  # a dialog opened after the last check
    (["working"], {}, "still_working"),
    (["working", "gone"], {}, "gone"),
])
def test_a_session_that_cannot_take_the_command_gets_none(pane, statuses, options, reason):
    fake = pane(statuses, **options)
    result = run(fake, idle_timeout_seconds=20)
    assert fake.typed == [] and result["reason"] == reason


def test_compactions_are_counted_from_an_offset_and_whole_lines_only(tmp_path):
    transcript = tmp_path / "session.jsonl"
    sidechain = json.dumps({**json.loads(BOUNDARY), "isSidechain": True})
    quoted = json.dumps({"type": "user", "message": {"content": 'it says "compact_boundary"'}})
    transcript.write_text("\n".join([BOUNDARY, sidechain, quoted]) + "\n" + BOUNDARY)  # the last line is unfinished
    count, offset = context_size.count_compactions(transcript)
    assert count == 1 and offset == len((BOUNDARY + "\n" + sidechain + "\n" + quoted + "\n").encode())
    assert context_size.count_compactions(transcript, offset) == (0, offset)
    with transcript.open("a") as lines:
        lines.write("\n")
    assert context_size.count_compactions(transcript, offset)[0] == 1


def test_main_refuses_a_long_line_before_it_looks_at_any_pane(pane, capsys, tmp_path):
    pane()
    instructions = tmp_path / "keep.txt"
    instructions.write_text("x" * 800)
    assert compact_session.main(["w1:p1", "--instructions-file", str(instructions)]) == 2
    assert "pasted message" in capsys.readouterr().err
    assert compact_session.main([]) == 2  # no pane named, and not inside herdr
    assert "HERDR_PANE_ID" not in capsys.readouterr().out


def test_main_compacts_the_callers_own_session_and_prints_the_result(pane, capsys, monkeypatch, tmp_path):
    fake = pane()
    monkeypatch.setattr(compact_session.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    instructions = tmp_path / "keep.txt"
    instructions.write_text("Keep: the roadmap\n")
    assert compact_session.main(["--instructions-file", str(instructions)]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "compacted"
    assert fake.typed == ["/compact Keep: the roadmap"]
    assert compact_session.main(["--text"]) == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        "reason: compacted (a new compaction is in the session's transcript)", "session: w1:p1 Roadmap",
    ]
    assert fake.typed[-1] == "/compact"
