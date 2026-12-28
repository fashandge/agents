import json

import pytest

from agents.orchestration import context_size
from agents.orchestration import handoff
from agents.orchestration import handoff_launcher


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
