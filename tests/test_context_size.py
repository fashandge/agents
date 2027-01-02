import json

import pytest

from agents.orchestration import archive_roadmap_parts
from agents.orchestration import context_size
from agents.orchestration import edit_roadmap_lines
from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import roadmap_run


SESSION = "00000000-0000-4000-8000-000000000001"


def answer(tokens, *, sidechain=False, model="claude-test-1"):
    usage = {
        "input_tokens": 4, "cache_read_input_tokens": tokens, "cache_creation_input_tokens": 100, "output_tokens": 900,
        "service_tier": "standard",
    }
    return json.dumps({"type": "assistant", "isSidechain": sidechain, "message": {"model": model, "usage": usage}})


@pytest.fixture
def session(monkeypatch, tmp_path):
    """A herdr with one Claude pane, and a projects folder for its transcript."""
    agents = {"w1:p1": {
        "agent": "claude", "pane_id": "w1:p1", "terminal_title_stripped": "Roadmap",
        "agent_session": {"agent": "claude", "kind": "id", "value": SESSION},
    }}

    def herdr(argv):
        if argv == ["herdr", "agent", "list"]:
            return {"agents": list(agents.values()), "type": "agent_list"}
        assert argv[:3] == ["herdr", "agent", "get"]
        if argv[3] not in agents:
            raise handoff_launcher.AdapterError(f"agent target {argv[3]} not found")
        return {"agent": agents[argv[3]], "type": "agent_info"}

    monkeypatch.setattr(handoff_launcher, "_herdr_result", herdr)
    monkeypatch.setattr(context_size, "PROJECTS_DIR", tmp_path)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    project = tmp_path / "-work-item"
    project.mkdir()
    return agents, project / f"{SESSION}.jsonl"


def test_the_last_answer_of_the_session_itself_counts(session):
    _, transcript = session
    transcript.write_text("\n".join([
        answer(10_000),
        json.dumps({"type": "user", "message": {"content": 'a tool result that says "usage"'}}),
        answer(250_000),
        answer(40_000, sidechain=True),  # a subagent has a context of its own
        '{"type": "assistant", "message": {"usage": ',  # a line that is still being written
    ]) + "\n")
    result = context_size.context_size("herdr", "w1:p1")
    assert result["context_tokens"] == 4 + 250_000 + 100 + 900
    assert (result["model"], result["session"], result["transcript"]) == ("claude-test-1", SESSION, str(transcript))
    assert context_size.as_text(result) == "context: about 251k tokens in use (claude-test-1; w1:p1 Roadmap)"


BOUNDARY = json.dumps({
    "type": "system", "subtype": "compact_boundary", "isSidechain": False,
    "compactMetadata": {"trigger": "auto", "preTokens": 439_860, "postTokens": 33_598},
})
API_ERROR = json.dumps({
    "type": "assistant", "isSidechain": False, "isApiErrorMessage": True,
    "message": {"model": "<synthetic>", "usage": {
        "input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
    }},
})


def test_a_compaction_makes_the_counts_before_it_untrue(session, capsys):
    _, transcript = session
    transcript.write_text("\n".join([answer(439_000), BOUNDARY]) + "\n")
    assert context_size.main(["w1:p1"]) == 2  # not the 440k from before
    assert "since the last compaction" in capsys.readouterr().err
    transcript.write_text("\n".join([answer(439_000), BOUNDARY, answer(80_000)]) + "\n")
    assert context_size.context_size("herdr", "w1:p1")["context_tokens"] == 81_004
    sidechain = json.dumps({**json.loads(BOUNDARY), "isSidechain": True})  # a subagent's compaction is not ours
    transcript.write_text("\n".join([answer(439_000), sidechain]) + "\n")
    assert context_size.context_size("herdr", "w1:p1")["context_tokens"] == 440_004


@pytest.mark.parametrize("entry", [
    API_ERROR,  # what Claude Code writes after an API error, also when the context was full
    json.dumps({"type": "assistant", "message": {"model": "<synthetic>", "usage": {"input_tokens": 7}}}),
    json.dumps({"type": "assistant", "message": {"model": "claude-test-1", "usage": {}}}),
    json.dumps({"type": "assistant", "message": {"model": "claude-test-1", "usage": {"input_tokens": "many"}}}),
    json.dumps({"type": "assistant", "message": {"model": "claude-test-1", "usage": {"input_tokens": 0, "output_tokens": 9}}}),
    json.dumps(["usage"]),
])
def test_an_entry_that_is_no_measurement_does_not_replace_one(session, entry):
    _, transcript = session
    transcript.write_text("\n".join([answer(250_000), entry]) + "\n")
    result = context_size.context_size("herdr", "w1:p1")
    assert (result["context_tokens"], result["model"]) == (251_004, "claude-test-1")


def test_a_transcript_that_cannot_be_read_says_why(session, capsys):
    _, transcript = session
    transcript.mkdir()  # found by name, but not a file
    assert context_size.main(["w1:p1"]) == 2
    assert "cannot read the transcript" in capsys.readouterr().err


def test_main_reads_the_callers_own_pane(session, capsys, monkeypatch):
    _, transcript = session
    transcript.write_text(answer(120_000) + "\n")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    assert context_size.main([]) == 0
    assert json.loads(capsys.readouterr().out)["context_tokens"] == 121_004
    assert context_size.main(["w1:p1", "--text"]) == 0
    assert capsys.readouterr().out.startswith("context: about 121k tokens in use")


@pytest.mark.parametrize("record, error", [
    ({"agent": "codex", "pane_id": "w1:p2", "agent_session": {"value": "x"}}, "w1:p2 runs codex: only Claude Code"),
    ({"agent": "claude", "pane_id": "w1:p2", "agent_session": None}, "without a session ID"),
    ({"agent": "claude", "pane_id": "w1:p2", "agent_session": {"value": "no-such-session"}}, "no transcript"),
])
def test_a_pane_that_cannot_be_read_says_why(session, capsys, record, error):
    agents, _ = session
    agents["w1:p2"] = record
    assert context_size.main(["w1:p2"]) == 2
    assert error in capsys.readouterr().err


def test_other_failures_say_why(session, capsys):
    _, transcript = session
    transcript.write_text(json.dumps({"type": "user", "message": {"content": "hello"}}) + "\n")
    assert context_size.main(["w1:p1"]) == 2
    assert "no answer with token counts yet" in capsys.readouterr().err
    assert context_size.main([]) == 2
    assert "give a pane ID" in capsys.readouterr().err
    assert context_size.main(["w9:p9"]) == 6  # herdr's own error
    assert "not found" in capsys.readouterr().err
    with pytest.raises(handoff.HandoffError):
        context_size.transcript_of("no-such-session")


# ---- the reminder, and the two commands that give it


@pytest.fixture
def calling(session, monkeypatch):
    """The session of pane w1:p1 is the one that runs the command."""
    agents, transcript = session
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SESSION)
    return agents, transcript


@pytest.fixture(params=["glance", "check"])
def command(request, monkeypatch, tmp_path, capsys):
    """Run one of the two commands on a roadmap; give its exit status and what it printed."""
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text(
        "# Roadmap\n\n## At a glance\n\nAs of 2026-01-01 10:00. Last shown: 2026-01-01 09:00.\n\n"
        "- **Finished:** Nothing.\n- **In flight:** Nothing.\n- **Next:** Nothing.\n"
    )
    monkeypatch.setattr(archive_roadmap_parts, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(edit_roadmap_lines, "clock_text", lambda: "2026-01-02 03:04")
    monkeypatch.setattr(roadmap_run, "check", lambda path, world: {"holder": "you", "meaning": "it is", "roadmap": str(path)})

    def run(*more):
        if request.param == "glance":
            code = edit_roadmap_lines.main([str(roadmap), "glance", "--shown", *more])
        else:
            code = roadmap_run.main(["check", str(roadmap), *more])
        out = capsys.readouterr()
        return code, out.out, out.err

    run.name = request.param
    return run


def of_size(tokens):
    """An answer after which the context has exactly this many tokens."""
    return answer(tokens - 4 - 100 - 900) + "\n"


def test_above_the_limit_both_commands_say_so_and_what_to_do(calling, command):
    _, transcript = calling
    transcript.write_text(of_size(context_size.LIMIT + 255_000))
    code, out, err = command()
    reminder = json.loads(out)["context_reminder"]
    assert (code, err) == (0, "")
    assert reminder.startswith("context: about 755k tokens in use, above the limit of 500k: compact this session")
    assert "compact_session.sh" in reminder and "\n" not in reminder
    code, out, err = command("--text")
    assert (code, err) == (0, "") and out.splitlines().count(reminder) == 1
    if command.name == "glance":  # the block is shown to the user as it is, so the line stands before it
        assert out.split(reminder + "\n")[1].startswith("As of 2026-01-01 10:00.")


def test_the_size_is_the_callers_also_when_its_pane_changes_the_session_meanwhile(calling, command, monkeypatch):
    agents, transcript = calling
    other = "00000000-0000-4000-8000-000000000002"
    mine, herdr = dict(agents["w1:p1"]), handoff_launcher._herdr_result

    def then_another_session(argv):
        result = herdr(argv)
        agents["w1:p1"] = {**mine, "agent_session": {"value": other}}
        return result

    monkeypatch.setattr(handoff_launcher, "_herdr_result", then_another_session)
    for own, others, reminded in ((110_000, 750_000, False), (750_000, 110_000, True)):
        transcript.write_text(of_size(own))
        transcript.with_name(f"{other}.jsonl").write_text(of_size(others))
        agents["w1:p1"] = dict(mine)
        code, out, err = command()
        reminder = json.loads(out).get("context_reminder", "")
        assert (code, err, bool(reminder)) == (0, "", reminded)
        assert not reminded or reminder.startswith("context: about 750k")


def test_other_sessions_in_other_panes_do_not_keep_the_reminder_away(calling):
    agents, transcript = calling
    transcript.write_text(of_size(700_000))
    agents["w1:p2"] = {"agent": "codex", "pane_id": "w1:p2", "agent_session": None}
    agents["w1:p3"] = {"agent": "claude", "pane_id": "w1:p3", "agent_session": {"value": "another"}}
    assert context_size.reminder().startswith("context: about 700k")


def test_the_reminder_begins_above_the_limit_not_at_it(calling):
    _, transcript = calling
    transcript.write_text(of_size(context_size.LIMIT))
    assert context_size.reminder() is None
    transcript.write_text(of_size(context_size.LIMIT + 1))
    assert context_size.reminder()


LARGE = of_size(900_000)


def no_transcript(agents, transcript, monkeypatch):
    transcript.unlink()


def not_in_herdr(agents, transcript, monkeypatch):
    monkeypatch.delenv("HERDR_PANE_ID")


def not_claude_code(agents, transcript, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    agents["w1:p1"] = {"agent": "codex", "pane_id": "w1:p1", "agent_session": {"value": "thread"}}


def codex_with_an_inherited_session(agents, transcript, monkeypatch):
    agents["w1:p1"] = {"agent": "codex", "pane_id": "w1:p1", "agent_session": {"value": "thread"}}


def another_session_in_the_pane(agents, transcript, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "00000000-0000-4000-8000-000000000002")


def the_same_conversation_in_a_second_pane(agents, transcript, monkeypatch):
    agents["w1:p2"] = {**agents["w1:p1"], "pane_id": "w1:p2"}  # the last answer may be that pane's


def the_session_in_another_pane_only(agents, transcript, monkeypatch):
    agents["w1:p2"] = {**agents.pop("w1:p1"), "pane_id": "w1:p2"}


def unknown_pane(agents, transcript, monkeypatch):
    agents.clear()


def record_without_its_fields(agents, transcript, monkeypatch):
    del agents["w1:p1"]["pane_id"]


def right_after_a_compaction(agents, transcript, monkeypatch):
    transcript.write_text(LARGE + BOUNDARY + "\n")


def below_the_limit(agents, transcript, monkeypatch):
    transcript.write_text(of_size(499_000))


@pytest.mark.parametrize("case", [
    below_the_limit, right_after_a_compaction, no_transcript, not_in_herdr, not_claude_code,
    codex_with_an_inherited_session, another_session_in_the_pane,
    the_same_conversation_in_a_second_pane, the_session_in_another_pane_only, unknown_pane, record_without_its_fields,
])
def test_below_the_limit_or_without_a_size_both_commands_print_what_they_always_did(calling, command, monkeypatch, case):
    agents, transcript = calling
    transcript.write_text(LARGE)
    assert "context_reminder" in json.loads(command()[1])  # the case alone makes the difference
    case(agents, transcript, monkeypatch)
    with_case = [command(), command("--text")]
    monkeypatch.setattr(context_size, "reminder", lambda *binary: None)
    assert with_case == [command(), command("--text")]
    assert all(code == 0 and "context" not in out and not err for code, out, err in with_case)


def test_a_refused_edit_says_only_why(calling, monkeypatch, tmp_path, capsys):
    _, transcript = calling
    transcript.write_text(LARGE)
    roadmap = tmp_path / "other.md"
    roadmap.write_text("# Roadmap\n")
    monkeypatch.setattr(archive_roadmap_parts, "LOCK_DIR", tmp_path / "locks")
    assert edit_roadmap_lines.main([str(roadmap), "glance", "--shown"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "context" not in out.err
