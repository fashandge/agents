import io
import json

import pytest

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import wait_worker


JOB = "1 background job(s), the oldest for 3 minutes"


def agent(pane="w1:p1", status="idle", kind="claude", **extra):
    record = {
        "agent": kind, "agent_status": status, "cwd": "/work/item", "pane_id": pane,
        "tab_id": pane.replace("p", "t"), "terminal_id": f"term_{pane}",
        "terminal_title_stripped": f"title {pane}",
    }
    return {**record, **extra}


class World:
    """A fake herdr: one list of agents and one job state per check, and a clock that sleep() moves."""

    def __init__(self, monkeypatch):
        self.checks, self.jobs, self.screen, self.now = [], [None], [], 0.0
        monkeypatch.setattr(wait_worker, "list_agents", self.list_agents)
        monkeypatch.setattr(wait_worker, "waits_for", lambda agent, binary: self.next(self.jobs))
        monkeypatch.setattr(wait_worker, "read_screen", lambda binary, pane, source="visible": self.screen)

    @staticmethod
    def next(values):
        return values.pop(0) if len(values) > 1 else values[0]

    def list_agents(self, binary):
        current = self.next(self.checks)
        if isinstance(current, Exception):
            raise current
        return current

    def sleep(self, seconds):
        self.now += seconds

    def wait(self, handle="w1:p1", **options):
        return wait_worker.wait(handle, clock=lambda: self.now, sleep=self.sleep, **options)


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    monkeypatch.setattr(wait_worker, "LOCK_DIR", tmp_path / "locks")
    return World(monkeypatch)


def test_stops_only_after_the_settle_time(world):
    world.checks = [[agent(status="working")], [agent(status="done")]]
    result = world.wait()
    assert result["reason"] == "stopped"
    assert result["waited_seconds"] == 60  # one working check, then 45 seconds of idle


@pytest.mark.parametrize("kind", ["claude", "codex", "agy"])
def test_idle_with_a_background_job_is_not_a_stop(world, kind):
    world.jobs = [JOB] * 20 + [None]
    world.checks = [[agent(kind=kind)]]
    result = world.wait()
    assert result["reason"] == "stopped"
    assert result["waited_seconds"] == 20 * 15 + 45


def test_short_gap_before_the_next_turn_is_not_a_stop(world):
    world.jobs = [JOB, None]
    world.checks = [[agent()], [agent()], [agent()], [agent(status="working")], [agent()]]
    assert world.wait()["waited_seconds"] == 4 * 15 + 45


def test_waiting_too_long_says_what_for(world):
    world.jobs = [JOB]
    world.checks = [[agent()]]
    result = world.wait(max_idle_seconds=600)
    assert (result["reason"], result["waiting_for"]) == ("waiting_too_long", JOB)
    assert result["waited_seconds"] == 600


def reviewer(pane="w1:p2", status="done", **extra):
    return agent(pane, status, "codex", **extra)


def test_jobs_do_not_count_once_the_reviewers_are_idle(world):
    world.jobs = [JOB]
    busy, first_done = reviewer(status="working"), reviewer("w1:p3", "idle")
    world.checks = [[agent(), busy, first_done]] * 8 + [[agent(), reviewer(), first_done]]
    result = world.wait()
    assert (result["reason"], result["waited_seconds"]) == ("reviewers_idle", 8 * 15 + 600)
    assert result["reviewers"] == [
        {"handle": "w1:p2", "agent": "codex", "status": "done"},
        {"handle": "w1:p3", "agent": "codex", "status": "idle"},
    ]


def test_a_reviewer_that_works_again_restarts_the_time(world):
    world.jobs = [JOB]
    world.checks = [[agent(), reviewer()]] * 30 + [[agent(), reviewer(status="working")], [agent(), reviewer()]]
    assert world.wait()["waited_seconds"] == 31 * 15 + 600


def test_a_turn_of_the_worker_restarts_the_time(world):
    world.jobs = [JOB]
    world.checks = [[agent(), reviewer()]] * 30 + [[agent(status="working"), reviewer()], [agent(), reviewer()]]
    assert world.wait()["waited_seconds"] == 31 * 15 + 600


@pytest.mark.parametrize("others", [
    [],
    [reviewer(cwd="/work/other")],
    [agent("w1:p2", "done")],  # an unrelated Claude session in the same folder
    [agent("w1:p2", "done"), reviewer("w1:p3", tab_id="w1:t2")],  # and its reviewer
])
def test_a_long_job_without_reviewers_still_counts_as_waiting(world, others):
    world.jobs = [JOB]
    world.checks = [[agent(), *others]]
    result = world.wait()
    assert (result["reason"], result["waited_seconds"]) == ("waiting_too_long", 5400)


def test_idle_reviewers_do_not_delay_a_real_stop(world):
    world.checks = [[agent(), reviewer()]]
    assert (world.wait()["reason"], world.now) == ("stopped", 45)


def test_blocked_returns_at_once(world):
    world.checks = [[agent(status="blocked")]]
    result = world.wait()
    assert (result["reason"], result["waited_seconds"]) == ("blocked", 0)


def test_gone_needs_several_checks(world):
    world.checks = [[agent(status="working")], [], [agent(status="working")], []]
    result = world.wait()
    assert result["reason"] == "gone"
    assert result["waited_seconds"] == 5 * 15


def test_follows_a_pane_that_moved(world):
    world.checks = [[agent(status="working")], [agent("w2:p7", terminal_id="term_w1:p1")]]
    result = world.wait()
    assert (result["reason"], result["handle"]) == ("stopped", "w2:p7")


def test_wrong_handle_lists_the_live_agents(world):
    world.checks = [[agent("w1:p2")]]
    with pytest.raises(handoff.HandoffError, match=r"w1:p2 \(title w1:p2\)") as caught:
        world.wait()
    assert caught.value.exit_code == 2


def test_herdr_errors_are_tolerated_then_raised(world):
    error = handoff_launcher.AdapterError("no server")
    world.checks = [[agent(status="working")], error, error, [agent()]]
    assert world.wait()["reason"] == "stopped"
    world.checks = [[agent(status="working")], error]
    with pytest.raises(handoff_launcher.AdapterError):
        world.wait()


PS = """\
  100     1   100 01-02:00:00 /home/user/.local/bin/{name} --model x
  101   100   100 01-01:59:58 npm exec some-mcp
  102   100   102 01-01:59:57 /Applications/App.app/bin/unknown_helper
  103   100   103    50:00 /opt/{name}/codex-code-mode-host
  104   100   100    02:00 caffeinate -i -t 300
  900     1   900    10:00 /bin/zsh -c sleep 9
{jobs}"""


@pytest.mark.parametrize("name", ["claude", "codex", "agy"])
@pytest.mark.parametrize("jobs, expected", [
    ("", None),
    ("  200   100   200    03:20 /bin/zsh -c source snapshot && eval 'x'\n  201   200   200    03:20 sleep 60\n", JOB),
    ("  200   100   200    03:20 python train.py\n", JOB),  # the shell was replaced by its only command
    ("  200   100   200 01-01:59:55 zsh -c ./serve\n", "1 background job(s), the oldest for 1559 minutes"),
    ("  200   100   200    03:20 sleep 9\n  201   100   201    01:00 bash -lc x\n",
     "2 background job(s), the oldest for 3 minutes"),
])
def test_jobs_are_told_from_helpers(monkeypatch, name, jobs, expected):
    def run(argv, check=True):
        if argv[0] == "ps":
            stdout = PS.format(name=name, jobs=jobs)
        else:
            assert argv[1:] == ["pane", "process-info", "--pane", "w1:p1"]
            stdout = json.dumps({"result": {"process_info": {"foreground_process_group_id": 100}}})
        return type("Completed", (), {"stdout": stdout, "returncode": 0})()

    monkeypatch.setattr(handoff_launcher, "_run", run)
    assert wait_worker.waits_for(agent(kind=name), "herdr") == expected


def test_elapsed_time():
    assert [wait_worker._seconds(t) for t in ("00:09", "01:02:03", "03-04:05:06")] == [9, 3723, 273906]


def test_the_caller_is_not_a_reviewer(world, monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    worker = agent(kind="codex")
    assert wait_worker.reviewers_of(worker, [worker, reviewer(), reviewer("w1:p3")]) == [reviewer("w1:p3")]


def test_status_section(tmp_path):
    log = tmp_path / "log.md"
    log.write_text("# Item\n\n## Status\n\n- State: in review\n- Decide: none\n\n## Round 1\n\n- State: old\n")
    assert wait_worker.read_status(log) == ("- State: in review\n- Decide: none", None)
    log.write_text("## Status\n" + "- line\n" * 40 + "## Next\n")
    text, _ = wait_worker.read_status(log)
    assert len(text.splitlines()) == wait_worker.STATUS_LINES + 1
    assert "10 more lines" in text


@pytest.mark.parametrize("content, error", [
    (None, "cannot read"), ("# Item\n", "no '## Status'"), ("## Status\n\n## Next\n", "is empty"),
])
def test_missing_status_says_why_and_shows_the_screen(world, tmp_path, content, error):
    log = tmp_path / "log.md"
    if content is not None:
        log.write_text(content)
    world.screen = [f"line {n}" for n in range(40)]
    result = wait_worker.report({"reason": "stopped", "handle": "w1:p1"}, log, "herdr")
    assert result["status"] is None and error in result["status_error"]
    assert result["screen"][-1] == "line 39" and len(result["screen"]) == wait_worker.SCREEN_LINES


def test_screen_only_where_the_status_is_not_enough(world, tmp_path):
    log = tmp_path / "log.md"
    log.write_text("## Status\n\ndone\n")
    world.screen = ["dialog"]
    assert "screen" not in wait_worker.report({"reason": "stopped", "handle": "w1:p1"}, log, "herdr")
    assert wait_worker.report({"reason": "blocked", "handle": "w1:p1"}, log, "herdr")["screen"] == ["dialog"]
    assert "screen" not in wait_worker.report({"reason": "gone", "handle": "w1:p1"}, None, "herdr")


def test_main_prints_one_json_object(world, capsys):
    world.checks = [[agent(status="blocked")]]
    world.screen = ["Trust this folder?"]
    assert wait_worker.main(["w1:p1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["screen"]) == ("blocked", ["Trust this folder?"])
    assert wait_worker.main(["w9:p9"]) == 2
    assert "live agents: w1:p1" in capsys.readouterr().err


RULE = "─" * 40
BOX = [RULE, "❯", RULE, "  -- INSERT -- ⏵⏵ bypass permissions on"]
CONTEXT_FULL = "  ⎿  Context limit reached · /compact or /clear to continue · auto-compact is off"
# The rows that the first worker with a full context showed, in a pane 28 columns wide.
NARROW = [
    "  Ran 3 shell commands", "  ⎿  Context limit reached ·", "     /compact or /clear to", "     continue · auto-compact",
    "     is off · /config to", "     turn on", "  Context low (0% remaining)", "─" * 28, "❯ Once fixed, send a message", "─" * 28,
]


@pytest.mark.parametrize("screen", [["⏺ Applying the fixes.", "  Ran 3 shell commands", CONTEXT_FULL, *BOX], NARROW])
def test_a_full_context_is_not_an_ordinary_stop(world, tmp_path, screen):
    log = tmp_path / "log.md"
    log.write_text("## Status\n\nround 4 in progress\n")
    world.checks = [[agent(status="done")]]
    world.screen = screen
    result = wait_worker.report(world.wait(), log, "herdr")
    assert (result["reason"], result["waited_seconds"]) == ("context_full", 45)
    assert result["screen"] == screen[-wait_worker.SCREEN_LINES:]  # the status is older than the stop


@pytest.mark.parametrize("screen", [
    [CONTEXT_FULL, "❯ /compact Keep: the state of round 4", "  ⎿  Compacted (ctrl+o to see full summary)", *BOX],
    [*NARROW[:6], "❯ /compact", "  ⎿  Compacted", "❯ go on", "⏺ Done.", *BOX],  # a short turn since
    ["⏺ The wait reports Context limit reached · /compact as a reason of its own.", *BOX],  # only writes about it
    ["⏺ It printed:", "  Context limit reached, as expected.", *BOX],  # the first words alone
    ["⏺ Done.", *BOX],
])
def test_an_old_or_quoted_message_is_an_ordinary_stop(world, screen):
    world.checks = [[agent(status="done")]]
    world.screen = screen
    assert world.wait()["reason"] == "stopped"


def test_the_visible_screen_is_read_when_the_unwrapped_one_is_empty(world, monkeypatch):
    screens = {"recent-unwrapped": [], "visible": NARROW}
    monkeypatch.setattr(wait_worker, "read_screen", lambda binary, pane, source="visible": screens[source])
    world.checks = [[agent(status="done")]]
    assert world.wait()["reason"] == "context_full"


def test_one_wait_per_worker(world):
    worker = agent()
    first, none = wait_worker.take_lock(worker, ["w1:p1", "--text"])
    assert none is None
    second, other = wait_worker.take_lock(worker, ["w1:p1"])
    assert second is None and other["options"] == "w1:p1 --text" and other["handle"] == "w1:p1"
    assert "asked_to_leave" not in other
    moved, _ = wait_worker.take_lock(agent("w2:p7", terminal_id="term_w1:p1"), [])
    assert moved is None  # the same worker in another pane
    another, _ = wait_worker.take_lock(agent("w1:p2"), [])
    assert another is not None
    first.close()
    again, _ = wait_worker.take_lock(worker, [])
    assert again is not None


def test_replace_asks_the_other_wait_to_leave(world, monkeypatch):
    worker = agent()
    first, _ = wait_worker.take_lock(worker, ["old"])
    asked = []

    def leave(pid):
        asked.append(pid)
        first.close()

    second, other = wait_worker.take_lock(worker, ["new"], replace=True, signal_to_leave=leave)
    assert second is not None and other is None and asked == [wait_worker.os.getpid()]
    monkeypatch.setattr(wait_worker, "REPLACE_SECONDS", 0.5)
    asked.clear()
    third, other = wait_worker.take_lock(worker, [], replace=True, signal_to_leave=asked.append)
    assert third is None and other["options"] == "new"  # the other wait did not leave
    assert len(asked) == 1  # and was asked once, not at every look
    assert other["asked_to_leave"] is True  # it may leave yet, after this caller has given up


def test_only_the_process_that_wrote_the_record_is_asked_to_leave(world, monkeypatch):
    """A record may be left by a wait that is gone, and its process ID may be another program's by now."""
    monkeypatch.setattr(wait_worker, "REPLACE_SECONDS", 0.5)
    monkeypatch.setattr(wait_worker, "RECORD_SECONDS", 0.3)
    worker = agent()
    held, _ = wait_worker.take_lock(worker, ["held"])
    record_path = next(wait_worker.LOCK_DIR.glob("*.json"))
    record = json.loads(record_path.read_text())
    asked = []
    for stale in (
        {**record, "started_at": "Mon Jan  1 00:00:00 2001"},  # the same ID, another process
        {**record, "pid": 2 ** 22 + 12345},  # no such process
        {"pid": record["pid"]},  # no start time
    ):
        record_path.write_text(json.dumps(stale))
        lock, other = wait_worker.take_lock(worker, [], replace=True, signal_to_leave=asked.append)
        assert lock is None and other == {} and asked == []
    record_path.write_text("")  # the holder is writing it
    lock, other = wait_worker.take_lock(worker, [])
    assert lock is None and other == {}
    held.close()


def test_a_record_that_arrives_late_is_still_read(world, monkeypatch):
    worker = agent()
    held, _ = wait_worker.take_lock(worker, ["held"])
    record_path = next(wait_worker.LOCK_DIR.glob("*.json"))
    record = record_path.read_text()
    record_path.unlink()
    looks = []

    def sleep(seconds):
        looks.append(seconds)
        record_path.write_text(record)

    monkeypatch.setattr(wait_worker.time, "sleep", sleep)
    lock, other = wait_worker.take_lock(worker, [])
    assert lock is None and other["options"] == "held" and len(looks) == 1
    held.close()


def test_main_does_not_wait_twice(world, capsys):
    world.checks = [[agent(status="working")]]
    held, _ = wait_worker.take_lock(agent(), ["w1:p1", "--max-idle-minutes", "20"])
    assert wait_worker.main(["w1:p1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "already_waiting"
    assert result["other_wait"]["options"] == "w1:p1 --max-idle-minutes 20"
    assert "screen" not in result and "status" not in result  # the wait that runs reports those
    held.close()


def test_main_says_when_it_was_replaced(world, capsys, monkeypatch):
    world.checks = [[agent(status="working")]]

    def replaced(*args, **options):
        raise wait_worker.Replaced

    monkeypatch.setattr(wait_worker, "wait", replaced)
    assert wait_worker.main(["w1:p1"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "replaced"
    lock, _ = wait_worker.take_lock(agent(), [])
    assert lock is not None  # the replaced wait gave the lock back


def test_main_follows_the_worker_it_found(world, capsys):
    """Between the first look and the wait, the pane may move, and its old ID may then name another agent."""
    moved, other = agent("w2:p7", "blocked", terminal_id="term_w1:p1"), agent("w1:p1", "working", terminal_id="other")
    world.checks = [[agent(status="working")], [moved, other]]
    assert wait_worker.main(["w1:p1"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["handle"]) == ("blocked", "w2:p7")


def test_a_worker_that_left_after_the_first_look_is_gone(world, capsys):
    world.checks = [[agent(status="working")], []]
    assert wait_worker.main(["w1:p1", "--poll-seconds", "0.01"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "gone"


@pytest.mark.parametrize("returncode, stdout, stderr, expected", [
    (0, '{"result": {}}', "", None),
    (1, "", '{"error": {"code": "agent_prompt_stalled", "message": "no turn"}}', "agent_prompt_stalled"),
    (1, '{"error": {"code": "agent_blocked"}}', "", "agent_blocked"),
    (1, "", "socket closed", "socket closed"),
])
def test_send_message(monkeypatch, returncode, stdout, stderr, expected):
    calls = []

    def run(argv, check=True):
        calls.append(argv)
        return type("Completed", (), {"stdout": stdout, "stderr": stderr, "returncode": returncode})()

    monkeypatch.setattr(handoff_launcher, "_run", run)
    assert wait_worker.send_message("herdr", "w1:p1", "go on") == expected
    assert calls == [["herdr", "agent", "prompt", "w1:p1", "go on", "--wait", "--until", "working", "--timeout", "10000"]]


def test_main_sends_then_waits(world, capsys, monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(wait_worker, "send_message", lambda binary, pane, text: sent.append((pane, text)))
    message = tmp_path / "message.md"
    message.write_text("- Item 2 is merged.\nGo on with `main`.\n")
    world.checks = [[agent()], [agent()], [agent(status="blocked")]]
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["sent"], "queued" in result) == ("blocked", True, False)
    assert sent == [("w1:p1", "- Item 2 is merged.\nGo on with `main`.")]

    monkeypatch.setattr(wait_worker.sys, "stdin", io.StringIO("from standard input\n"))
    world.checks = [[agent(status="working")], [agent(status="working")], [agent(status="blocked")]]
    assert wait_worker.main(["w1:p1", "--send-file", "-", "--text"]) == 0
    assert "sent: True\nqueued: True\n" in capsys.readouterr().out  # it waits behind the turn that was running
    assert sent[-1] == ("w1:p1", "from standard input")


def test_the_wait_that_sends_is_the_wait_that_goes_on(world, capsys, monkeypatch, tmp_path):
    """A wait that runs may have seen the worker idle already, and would report the turn before the message."""
    steps = []
    take_lock = wait_worker.take_lock

    def lock(worker, options, *, replace=False):
        steps.append(("lock", replace))
        return take_lock(worker, options, replace=replace)

    monkeypatch.setattr(wait_worker, "take_lock", lock)
    monkeypatch.setattr(wait_worker, "send_message", lambda binary, pane, text: steps.append("send"))
    monkeypatch.setattr(wait_worker, "wait", lambda *args, **options: steps.append("wait") or {
        **wait_worker.describe(agent(), "stopped"), "waiting_for": None, "waited_seconds": 60,
    })
    message = tmp_path / "message.md"
    message.write_text("go on\n")
    world.checks = [[agent()]]
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
    assert steps == [("lock", True), "send", "wait"]

    # A wait that does not leave in time keeps the worker: the message is not sent behind its back.  That wait may
    # still leave afterwards, for example once its own message is out, so the result is not "another wait runs".
    monkeypatch.setattr(wait_worker, "REPLACE_SECONDS", 0.5)
    monkeypatch.setattr(wait_worker, "take_lock", take_lock)
    held, _ = take_lock(agent(), ["earlier"])
    del steps[:]
    capsys.readouterr()
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["sent"], steps) == ("takeover_failed", False, [])
    assert result["other_wait"]["options"] == "earlier" and "run the command again" in result["meaning"]
    assert wait_worker.main(["w1:p1", "--replace"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "takeover_failed"
    assert wait_worker.main(["w1:p1"]) == 0
    assert json.loads(capsys.readouterr().out)["reason"] == "already_waiting"
    held.close()


def test_a_message_that_starts_no_turn_ends_without_a_wait(world, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(wait_worker, "send_message", lambda binary, pane, text: "agent_prompt_stalled")
    monkeypatch.setattr(wait_worker, "wait", lambda *args, **options: pytest.fail("it waited"))
    message = tmp_path / "message.md"
    message.write_text("go on\n")
    world.checks = [[agent()]]
    world.screen = ["❯ go on"]
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["sent"], result["send_error"]) == ("send_failed", False, "agent_prompt_stalled")
    assert result["screen"] == ["❯ go on"]
    assert set(wait_worker.SEND_ERRORS) >= {result["send_error"]}


@pytest.mark.parametrize("content", [None, "  \n"])
def test_a_message_that_cannot_be_sent_is_refused_first(world, capsys, monkeypatch, tmp_path, content):
    monkeypatch.setattr(wait_worker, "send_message", lambda *args: pytest.fail("it sent"))
    message = tmp_path / "message.md"
    if content is not None:
        message.write_text(content)
    world.checks = [[agent()]]
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 2
    assert "--send-file" in capsys.readouterr().err


def test_text_output(world, capsys, tmp_path):
    log = tmp_path / "log.md"
    log.write_text("## Status\n\n- **State:** ready to merge\n- **Needs:** nothing\n")
    world.checks = [[agent(status="blocked")]]
    world.screen = ["Trust this folder?"]
    assert wait_worker.main(["w1:p1", "--status-file", str(log), "--text"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["reason: blocked (a dialog or question is open in its pane)", "worker: w1:p1 title w1:p1"]
    assert lines[-5:] == ["status:", "- **State:** ready to merge", "- **Needs:** nothing", "screen:", "Trust this folder?"]
    text = wait_worker.as_text({
        **wait_worker.describe(agent(), "reviewers_idle"), "waiting_for": JOB,
        "reviewers": [{"handle": "w1:p2", "agent": "codex", "status": "done"}],
    })
    assert f"waiting_for: {JOB}" in text and "reviewers: w1:p2 codex done" in text


def test_a_message_goes_only_to_the_terminal_that_was_found(world, capsys, monkeypatch, tmp_path):
    """While the lock is taken the worker may leave, and its pane ID may then name another agent."""
    monkeypatch.setattr(wait_worker, "send_message", lambda *args: pytest.fail("it sent to another agent"))
    monkeypatch.setattr(wait_worker, "wait", lambda *args, **options: pytest.fail("it waited"))
    message = tmp_path / "message.md"
    message.write_text("The user decided: drop the tables.\n")
    world.checks = [[agent()], [agent("w1:p1", terminal_id="another terminal")]]
    assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["reason"], result["sent"]) == ("gone", False)


@pytest.mark.parametrize("has_message", [True, False])
def test_a_wait_asked_to_leave_while_it_sends_finishes_sending(world, capsys, monkeypatch, tmp_path, has_message):
    sent = []

    def send(binary, pane, text):
        wait_worker.os.kill(wait_worker.os.getpid(), wait_worker.signal.SIGUSR1)  # a second sender takes over
        sent.append(text)

    monkeypatch.setattr(wait_worker, "send_message", send)
    monkeypatch.setattr(wait_worker, "wait", lambda *args, **options: pytest.fail("it waited after it was replaced"))
    message = tmp_path / "message.md"
    message.write_text("first correction\n")
    world.checks = [[agent(status="working")]]
    if has_message:
        assert wait_worker.main(["w1:p1", "--send-file", str(message)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert (result["reason"], result["sent"], result["queued"]) == ("replaced", True, True)
        assert sent == ["first correction"]
    else:
        take_lock = wait_worker.take_lock

        def lock(*args, **options):
            wait_worker.os.kill(wait_worker.os.getpid(), wait_worker.signal.SIGUSR1)  # asked before the wait began
            return take_lock(*args, **options)

        monkeypatch.setattr(wait_worker, "take_lock", lock)
        assert wait_worker.main(["w1:p1"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["reason"] == "replaced" and "sent" not in result


def log_with(tmp_path, first_line):
    log = tmp_path / "log.md"
    log.write_text(f"# Log\n\n## Status\n\n{first_line}\nState: the review of the commit runs.\n\n## Notes\n")
    return log


def test_a_status_that_asks_now_ends_the_wait_of_a_worker_that_is_idle_with_a_job(world, tmp_path):
    world.jobs, world.checks = [JOB], [[agent(status="working")], [agent()]]
    log = log_with(tmp_path, "**NEEDS YOU NOW (2): may the branch take item 4's fix?**")

    result = world.wait(status_file=log)

    assert (result["reason"], result["waited_seconds"], result["waiting_for"]) == ("needs_you_now", 15, JOB)
    assert result["request"] == "**NEEDS YOU NOW (2): may the branch take item 4's fix?**"


def run_main(capsys, log, *options):
    assert wait_worker.main(["w1:p1", "--status-file", str(log), *options]) == 0
    return json.loads(capsys.readouterr().out)


def test_a_request_is_reported_once_and_a_new_one_again(world, tmp_path, capsys):
    world.jobs, world.checks = [JOB], [[agent()]]
    log = log_with(tmp_path, "NEEDS YOU NOW (2): may the branch take item 4's fix?")
    assert run_main(capsys, log)["reason"] == "needs_you_now"

    again = world.wait(status_file=log, max_idle_seconds=300)  # the line still stands there: the answer is on its way
    assert (again["reason"], again["waited_seconds"]) == ("waiting_too_long", 300)

    log.write_text(log.read_text().replace("(2): may the branch take item 4's fix?", "(3): the rehearsal failed, go on?"))
    assert world.wait(status_file=log)["request"] == "NEEDS YOU NOW (3): the rehearsal failed, go on?"


def test_the_wait_alone_uses_no_request_up(world, tmp_path):
    world.jobs, world.checks = [JOB], [[agent()]]
    log = log_with(tmp_path, "NEEDS YOU NOW (2): may the branch take item 4's fix?")
    assert world.wait(status_file=log)["reason"] == "needs_you_now"
    assert world.wait(status_file=log)["reason"] == "needs_you_now" and wait_worker.reported_requests(log) == []


def test_a_wait_that_is_replaced_after_it_saw_a_request_leaves_it_to_the_next_wait(world, tmp_path, capsys, monkeypatch):
    world.jobs, world.checks = [JOB], [[agent()]]
    log = log_with(tmp_path, "NEEDS YOU NOW (2): may the branch take item 4's fix?")
    real_wait = wait_worker.wait

    def asked_to_leave_right_after(*args, **options):
        assert real_wait(*args, clock=lambda: world.now, sleep=world.sleep, **options)["reason"] == "needs_you_now"
        raise wait_worker.Replaced

    monkeypatch.setattr(wait_worker, "wait", asked_to_leave_right_after)
    assert run_main(capsys, log)["reason"] == "replaced" and wait_worker.reported_requests(log) == []

    monkeypatch.setattr(wait_worker, "wait", real_wait)
    assert run_main(capsys, log, "--poll-seconds", "0.01")["request"].startswith("NEEDS YOU NOW (2)")


def test_only_the_request_that_the_result_prints_is_used_up(world, tmp_path, capsys, monkeypatch):
    log = log_with(tmp_path, "NEEDS YOU NOW (5): written after the status was read")
    world.checks = [[agent()]]
    monkeypatch.setattr(wait_worker, "read_status", lambda path: ("State: waits for the merge.", None))  # as read for the result

    shown = run_main(capsys, log, "--settle-seconds", "0.01", "--poll-seconds", "0.01")

    assert shown["reason"] == "stopped" and shown["status"] == "State: waits for the merge."
    assert wait_worker.reported_requests(log) == []


@pytest.mark.parametrize("ends_as", ["context_full", "blocked"])
def test_a_result_that_the_caller_does_not_act_on_uses_no_request_up(world, tmp_path, capsys, ends_as):
    log = log_with(tmp_path, "NEEDS YOU NOW (1): which of the two tables is the source?")
    world.checks = [[agent(status="blocked" if ends_as == "blocked" else "idle")]]
    world.screen = ["  ⎿  Context limit reached · /compact or /clear to continue"] if ends_as == "context_full" else ["a dialog"]

    shown = run_main(capsys, log, "--settle-seconds", "0.01", "--poll-seconds", "0.01")

    assert shown["reason"] == ends_as and shown["status"].startswith("NEEDS YOU NOW (1)")
    assert wait_worker.reported_requests(log) == []
    world.jobs, world.checks = [JOB], [[agent()]]  # it went on, and is idle with a job: the request is still to be reported
    assert run_main(capsys, log)["reason"] == "needs_you_now"


@pytest.mark.parametrize("first_line", [
    "State: waits for its reviewers.",
    "State: it needs you now (2), says the plan.",
    "NEEDS YOU NOW: without a number",
])
def test_any_other_first_line_leaves_the_wait_as_it_was(world, tmp_path, first_line):
    world.jobs, world.checks = [JOB], [[agent()]]
    result = world.wait(status_file=log_with(tmp_path, first_line), max_idle_seconds=300)
    assert result["reason"] == "waiting_too_long" and "request" not in result


def test_a_request_does_not_end_the_wait_while_the_worker_works_and_is_no_new_reason_without_a_job(world, tmp_path):
    log = log_with(tmp_path, "NEEDS YOU NOW (1): which of the two tables is the source?")
    world.checks = [[agent(status="working")], [agent(status="working")], [agent()]]

    result = world.wait(status_file=log)  # no job: an ordinary stop, whose report has the status

    assert (result["reason"], result["waited_seconds"]) == ("stopped", 2 * 15 + 45) and "request" not in result


def test_a_request_that_any_report_showed_is_not_reported_again(world, tmp_path, capsys):
    log = log_with(tmp_path, "NEEDS YOU NOW (1): which of the two tables is the source?")
    world.checks = [[agent()]]
    assert wait_worker.main(["w1:p1", "--status-file", str(log), "--settle-seconds", "0.01", "--poll-seconds", "0.01"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["reason"] == "stopped" and shown["status"].startswith("NEEDS YOU NOW (1)")

    world.jobs = [JOB]  # the worker went on, and is idle with a job; the line was not taken out
    assert world.wait(status_file=log, max_idle_seconds=300)["reason"] == "waiting_too_long"


def test_main_reports_a_request_with_its_line(world, capsys, tmp_path):
    world.jobs, world.checks = [JOB], [[agent()]]
    log = log_with(tmp_path, "NEEDS YOU NOW (4): the data of 12-28 is missing on the box")
    assert wait_worker.main(["w1:p1", "--status-file", str(log), "--text"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("reason: needs_you_now (idle with background jobs, and the first line of its status asks")
    assert "request: NEEDS YOU NOW (4): the data of 12-28 is missing on the box" in out and f"waiting_for: {JOB}" in out
