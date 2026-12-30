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
        self.pids, self.panes = {}, set()  # pane -> the PID of its agent, if not 1; panes that herdr still has
        monkeypatch.setattr(wait_worker, "list_agents", self.list_agents)
        self.pid_checks = []  # the agent's PID at each check, if it changes
        monkeypatch.setattr(wait_worker, "agent_pid", lambda machine, pane: self.next(self.pid_checks) if self.pid_checks else self.pids.get(pane, 1))
        self.start_checks = []  # the start time of the agent's process at each check, if it changes
        monkeypatch.setattr(wait_worker, "process_start", self.process_start)
        monkeypatch.setattr(wait_worker, "pane_exists", lambda machine, pane: pane in self.panes)
        monkeypatch.setattr(wait_worker, "waits_for", lambda agent, machine: self.next(self.jobs))
        monkeypatch.setattr(wait_worker, "read_screen", lambda machine, pane, source="visible": self.screen)

    @staticmethod
    def next(values):
        return values.pop(0) if len(values) > 1 else values[0]

    def process_start(self, machine, pid):
        started = self.next(self.start_checks) if self.start_checks else f"start of {pid}"
        if isinstance(started, Exception):
            raise started
        return started

    def list_agents(self, machine):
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


SESSION = {"agent_session": {"value": "s1"}}


def test_a_worker_resumed_in_a_new_terminal_is_restarted_not_gone(world):
    """herdr gives a restored pane a new terminal; the wait finds the worker again by its session and folder."""
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", terminal_id="term_new", **SESSION)]]
    result = world.wait()
    assert (result["reason"], result["handle"], result["session"]) == ("restarted", "w1:p1", "s1")
    assert result["waited_seconds"] == 15  # before the first idle check, and without the settle time


def test_a_worker_resumed_in_another_pane_is_reported_with_its_new_handle(world):
    world.checks = [[agent(**SESSION)], [agent("w1:p7", status="working", cwd="/work/item", **SESSION)]]
    result = world.wait()
    assert (result["reason"], result["handle"]) == ("restarted", "w1:p7")


@pytest.mark.parametrize("status", ["working", "idle"])
def test_a_new_process_in_the_same_terminal_is_restarted_at_work_or_idle(world, status):
    world.checks = [[agent(status="working", **SESSION)], [agent(status=status, **SESSION)]]
    world.pid_checks = [10, 20]
    assert world.wait()["reason"] == "restarted"


def test_another_session_in_the_terminal_is_gone_and_says_what_it_saw(world):
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", agent_session={"value": "s2"})]]
    world.pid_checks = [10, 20]
    result = world.wait()
    assert result["reason"] == "gone" and "another process now: claude with session s2" in result["saw"]
    assert "send no message there" in result["meaning"]


def test_another_agent_in_the_terminal_is_gone(world):
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", kind="codex", **SESSION)]]
    world.pid_checks = [10, 20]
    assert world.wait()["reason"] == "gone"


def test_a_pid_that_another_process_has_by_now_is_not_the_same_process(world):
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", **SESSION)]]
    world.start_checks = ["Wed Dec 30 11:00:00 2026", "Wed Dec 30 12:00:00 2026"]  # the PID stays 1
    assert world.wait()["reason"] == "restarted"


def test_a_look_at_the_process_that_fails_is_no_restart(world):
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", **SESSION)]]
    failed = handoff_launcher.AdapterError("ps did not say when process 1 started")
    world.start_checks = ["start", failed, failed, "start"]
    result = world.wait()
    assert result["reason"] == "stopped"  # the two failed looks were waited out, and nothing was concluded from them


def test_a_new_process_with_the_session_in_two_panes_is_not_restarted(world):
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", **SESSION), agent("w1:p9", **SESSION)]]
    world.pid_checks = [10, 20]
    result = world.wait()
    assert result["reason"] == "gone" and "is in several panes: w1:p1, w1:p9" in result["saw"]


def test_another_session_in_the_same_process_is_not_a_normal_stop(world):
    """After /clear the process is the same and the conversation is another one."""
    world.checks = [[agent(status="working", **SESSION)], [agent(status="idle", agent_session={"value": "s2"})]]
    result = world.wait()
    assert result["reason"] == "gone" and "the pane's process is the same, but it holds claude with session s2 now" in result["saw"]


def test_a_worker_whose_session_was_never_known_is_not_restarted(world):
    world.checks = [[agent(status="working")], [agent(status="idle")]]
    world.pid_checks = [10, 20]
    result = world.wait()
    assert result["reason"] == "gone" and "the worker was claude with session None" in result["saw"]


def test_a_session_in_two_panes_or_another_folder_is_gone_and_nothing_is_guessed(world):
    two = [agent("w1:p7", **SESSION), agent("w1:p8", **SESSION)]
    world.checks = [[agent(**SESSION)], two]
    result = world.wait()
    assert result["reason"] == "gone" and "its session s1 is in w1:p7 (claude, /work/item), w1:p8" in result["saw"]
    world.checks = [[agent(**SESSION)], [agent("w1:p7", cwd="/work/other", **SESSION)]]
    assert "w1:p7 (claude, /work/other)" in world.wait()["saw"]


def test_a_pane_that_is_still_there_gets_time_for_the_restore(world):
    """Between the server's start and the resume the pane is a shell: that is not gone yet."""
    world.panes = {"w1:p1"}
    world.checks = [[agent(**SESSION)]] + [[]] * 10 + [[agent(terminal_id="term_new", **SESSION)]]
    result = world.wait()
    assert (result["reason"], result["waited_seconds"]) == ("restarted", 11 * 15)
    world.checks = [[agent(**SESSION)], []]
    result = world.wait()
    assert (result["reason"], result["waited_seconds"]) == ("gone", 15 + wait_worker.RESTORE_SECONDS)


def test_a_pane_that_is_closed_is_gone_after_three_checks_as_before(world):
    world.checks = [[agent(**SESSION)], []]
    assert world.wait()["waited_seconds"] == 3 * 15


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
    assert wait_worker.waits_for(agent(kind=name), wait_worker.Machine()) == expected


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
    assert len(text.splitlines()) == 40  # not cut: what a report shows is noted as reported


def test_a_comment_in_a_code_block_does_not_end_the_status(tmp_path):
    log = tmp_path / "log.md"
    block = "```bash\n# the morning check\npython check.py\n```"
    log.write_text(f"## Status\n\nNEEDS: nothing\n\n{block}\n\n- May I restore the file?\n\n## Next\n\n- old\n")
    assert wait_worker.read_status(log) == (f"NEEDS: nothing\n\n{block}\n\n- May I restore the file?", None)
    log.write_text("## Status\n\nNEEDS: nothing\n\n```bash\npython check.py\n\n## Next\n\n- the fence above was never closed\n")
    assert wait_worker.read_status(log) == ("NEEDS: nothing\n\n```bash\npython check.py", None)


@pytest.mark.parametrize("content, error", [
    (None, "cannot read"), ("# Item\n", "no '## Status'"), ("## Status\n\n## Next\n", "is empty"),
])
def test_missing_status_says_why_and_shows_the_screen(world, tmp_path, content, error):
    log = tmp_path / "log.md"
    if content is not None:
        log.write_text(content)
    world.screen = [f"line {n}" for n in range(40)]
    result = wait_worker.report({"reason": "stopped", "handle": "w1:p1"}, log, wait_worker.Machine())
    assert result["status"] is None and error in result["status_error"]
    assert result["screen"][-1] == "line 39" and len(result["screen"]) == wait_worker.SCREEN_LINES


def test_screen_only_where_the_status_is_not_enough(world, tmp_path):
    log = tmp_path / "log.md"
    log.write_text("## Status\n\ndone\n")
    world.screen = ["dialog"]
    assert "screen" not in wait_worker.report({"reason": "stopped", "handle": "w1:p1"}, log, wait_worker.Machine())
    assert wait_worker.report({"reason": "blocked", "handle": "w1:p1"}, log, wait_worker.Machine())["screen"] == ["dialog"]
    assert "screen" not in wait_worker.report({"reason": "gone", "handle": "w1:p1"}, None, wait_worker.Machine())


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
    result = wait_worker.report(world.wait(), log, wait_worker.Machine())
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
    monkeypatch.setattr(wait_worker, "read_screen", lambda machine, pane, source="visible": screens[source])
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
    assert wait_worker.send_message(wait_worker.Machine(), "w1:p1", "go on") == expected
    assert calls == [["herdr", "agent", "prompt", "w1:p1", "go on", "--wait", "--until", "working", "--timeout", "10000"]]


def test_main_sends_then_waits(world, capsys, monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(wait_worker, "send_message", lambda machine, pane, text: sent.append((pane, text)))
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
    monkeypatch.setattr(wait_worker, "send_message", lambda machine, pane, text: steps.append("send"))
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
    monkeypatch.setattr(wait_worker, "send_message", lambda machine, pane, text: "agent_prompt_stalled")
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


@pytest.mark.parametrize("first_line", [
    "NEEDS (2): may the branch take item 4's fix?", "- **NEEDS (2):** may the branch take item 4's fix?",
    "**NEEDS** (2): may the branch take item 4's fix?",
])
def test_a_plain_needs_line_with_a_number_asks_like_the_older_form(world, tmp_path, first_line):
    world.jobs, world.checks = [JOB], [[agent()]]
    result = world.wait(status_file=log_with(tmp_path, first_line))
    assert (result["reason"], result["request"]) == ("needs_you_now", first_line)


@pytest.mark.parametrize("first_line", ["NEEDS: nothing", "**NEEDS:** nothing", "NEEDS: the merge, without a number", "NEEDSY (1): no"])
def test_a_needs_line_without_a_number_ends_no_wait(world, tmp_path, first_line):
    world.jobs, world.checks = [JOB], [[agent()]]
    result = world.wait(status_file=log_with(tmp_path, first_line), max_idle_seconds=300)
    assert result["reason"] == "waiting_too_long" and "request" not in result


STOPS = ("--settle-seconds", "0.01", "--poll-seconds", "0.01")
NEW = f"new, changed or moved ({wait_worker.UNDER}marks what the entries below it stand under):"


def run_text(capsys, log, *options):
    assert wait_worker.main(["w1:p1", "--status-file", str(log), "--text", *STOPS, *options]) == 0
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("first_line, request_line", [
    ("NEEDS: nothing", "request: NEEDS: nothing"),
    ("- **NEEDS (3):** may I restore the file that somebody changed?", "request: - **NEEDS (3):** may I restore the file that somebody changed?"),
    ("NEEDS YOU NOW (1): the older form", "request: NEEDS YOU NOW (1): the older form"),
    ("State: in review.", f"request: {wait_worker.NOT_STATED}"),
    ("State: the item NEEDS (1) a review.", f"request: {wait_worker.NOT_STATED}"),
])
def test_what_the_worker_needs_is_the_third_line_of_every_report_with_a_status(world, capsys, tmp_path, first_line, request_line):
    world.checks = [[agent()]]
    lines = run_text(capsys, log_with(tmp_path, first_line))
    assert lines[0].startswith("reason: stopped") and lines[1].startswith("worker: ") and lines[2] == request_line


def test_a_report_without_a_status_has_no_request_line(world, capsys, tmp_path):
    world.checks = [[agent()]]
    assert wait_worker.main(["w1:p1", "--text", *STOPS]) == 0
    assert "request:" not in capsys.readouterr().out
    lines = run_text(capsys, tmp_path / "missing.md")
    assert not any(line.startswith("request:") for line in lines) and any(line.startswith("status_error:") for line in lines)


def test_only_a_request_with_a_number_is_kept_as_reported(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = log_with(tmp_path, "NEEDS: nothing")
    assert run_main(capsys, log, *STOPS)["request"] == "NEEDS: nothing"
    assert wait_worker.reported_requests(log) == []
    log.write_text(log.read_text().replace("NEEDS: nothing", "NEEDS (1): the user's yes to Q4"))
    assert run_main(capsys, log, *STOPS)["request"] == "NEEDS (1): the user's yes to Q4"
    assert wait_worker.reported_requests(log) == ["NEEDS (1): the user's yes to Q4"]


def status_log(tmp_path, *entries):
    log = tmp_path / "log.md"
    log.write_text("# Log\n\n## Status\n\n" + "\n".join(entries) + "\n\n## Notes\n\n- an old note\n")
    return log


FIRST = ("NEEDS: nothing", "- **State:** the review of round 2 runs.", "- **Leftovers:** under the heading Leftovers.")


def test_the_first_report_has_the_status_whole_and_the_next_only_what_changed(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)
    assert run_text(capsys, log)[-4:] == ["status:", *FIRST]

    same = run_text(capsys, log)  # as after a message to every worker that changes nothing
    assert same[2] == "request: NEEDS: nothing" and same[-1].startswith("status: unchanged since the report of 20")
    assert f"3 entries in {log}; --full-status prints them" in same[-1] and FIRST[1] not in "\n".join(same)

    # What the first run missed: a question as the second entry, below a state that had not changed.
    question = "- May I restore `prices.py`? Somebody else changed it in my worktree."
    status_log(tmp_path, FIRST[0], FIRST[1], question, FIRST[2])
    asked = run_text(capsys, log)
    assert asked[-3].startswith("status: 1 entries new, changed or moved and 0 gone since the report of 20")
    assert asked[-2:] == [NEW, question]

    assert run_text(capsys, log, "--full-status")[-5:] == ["status:", FIRST[0], FIRST[1], question, FIRST[2]]


def test_an_entry_that_is_gone_or_reworded_is_named_by_its_beginning(world, capsys, tmp_path):
    world.checks = [[agent()]]
    long_one = "- **Leftover:** " + "the move of the one reader of the new table " * 8
    log = status_log(tmp_path, "NEEDS: nothing", "- **State:** in review.", long_one)
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS (1): your merge", "- **State:** in review.")
    lines = run_text(capsys, log)
    assert lines[2] == "request: NEEDS (1): your merge"
    assert lines[-6].startswith("status: 1 entries new, changed or moved and 2 gone")
    assert lines[-5:-3] == [NEW, "NEEDS (1): your merge"]
    assert lines[-3] == f"gone or reworded (the first {wait_worker.GONE_CHARACTERS} characters of each):"
    assert lines[-2:] == ["NEEDS: nothing", " ".join(long_one.split())[:wait_worker.GONE_CHARACTERS] + " …"]


def test_json_has_the_whole_status_and_the_changes(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)
    first = run_main(capsys, log, *STOPS)
    assert first["status"] == "\n".join(FIRST) and "status_changes" not in first
    status_log(tmp_path, FIRST[0], "- **State:** approved, ready for the merge.", FIRST[2])
    second = run_main(capsys, log, *STOPS)
    assert second["status"].splitlines()[1] == "- **State:** approved, ready for the merge."
    changes = second["status_changes"]
    assert changes["new_or_changed"] == [{"entry": "- **State:** approved, ready for the merge.", "under": []}]
    assert changes["gone"] == [{"entry": FIRST[1], "under": []}]
    assert (changes["entries"], changes["file"]) == (3, str(log)) and changes["since"].startswith("20")


@pytest.mark.parametrize("ends_as", ["context_full", "blocked"])
def test_a_report_that_the_caller_does_not_act_on_is_not_the_last_report(world, capsys, tmp_path, ends_as):
    log = status_log(tmp_path, *FIRST)
    world.checks = [[agent()]]
    run_text(capsys, log)
    status_log(tmp_path, FIRST[0], "- **State:** round 3 runs.", FIRST[2])
    world.checks = [[agent(status="blocked" if ends_as == "blocked" else "idle")]]
    world.screen = ["  ⎿  Context limit reached · /compact or /clear to continue"] if ends_as == "context_full" else ["a dialog"]
    shown = run_text(capsys, log)
    assert shown[0].startswith(f"reason: {ends_as}") and "- **State:** round 3 runs." in shown

    world.checks, world.screen = [[agent()]], []
    again = run_text(capsys, log)  # the stop that follows shows the change once more: this one is acted on
    assert again[0].startswith("reason: stopped") and again[-4:-2] == [NEW, "- **State:** round 3 runs."]
    assert again[-1] == FIRST[1]  # the entry that it took the place of, as gone
    assert run_text(capsys, log)[-1].startswith("status: unchanged")


def test_a_wait_that_is_replaced_does_not_move_the_last_report(world, tmp_path, capsys, monkeypatch):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)

    def replaced(*args, **options):
        raise wait_worker.Replaced

    with monkeypatch.context() as patched:
        patched.setattr(wait_worker, "wait", replaced)
        assert run_main(capsys, log)["reason"] == "replaced"
    assert wait_worker.reported_status(log) is None
    assert run_text(capsys, log)[-4:] == ["status:", *FIRST]


def test_the_status_that_is_kept_is_the_one_that_was_read_for_the_result(world, tmp_path, capsys, monkeypatch):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)
    monkeypatch.setattr(wait_worker, "read_status", lambda path: ("NEEDS: nothing\n- as read for the result", None))
    run_main(capsys, log, *STOPS)
    assert wait_worker.reported_status(log)["entries"] == [((), "NEEDS: nothing"), ((), "- as read for the result")]


def test_a_change_below_the_lines_that_are_printed_is_still_a_change(world, capsys, tmp_path):
    world.checks = [[agent()]]
    entries = ["NEEDS: nothing", *(f"- line {n}" for n in range(40))]
    log = status_log(tmp_path, *entries)
    assert run_text(capsys, log)[-41:] == entries  # the whole status, however long
    status_log(tmp_path, *entries, "- May I restore the file?")
    assert run_text(capsys, log)[-2:] == [NEW, "- May I restore the file?"]


def test_a_long_list_of_changes_is_not_cut(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS: nothing", "- **State:** round 1 runs.")
    run_text(capsys, log)
    added = [f"- finding {n}" for n in range(30)] + ["- May I restore the file?"]
    status_log(tmp_path, "NEEDS: nothing", "- **State:** round 1 runs.", *added)
    assert run_text(capsys, log)[-32:] == [NEW, *added]
    assert run_text(capsys, log)[-1].startswith("status: unchanged")  # all 31 were shown, so all count as reported


def test_an_entry_that_only_moved_is_shown_with_what_it_stands_under(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS: nothing", "- Pending", "  - review of the plan", "  - rehearsal", "- Done", "  - plan")
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS: nothing", "- Pending", "  - rehearsal", "- Done", "  - review of the plan", "  - plan")
    lines = run_text(capsys, log)
    assert lines[-6].startswith("status: 1 entries new, changed or moved and 1 gone")
    assert lines[-5:-2] == [NEW, "[under] - Done", "  - review of the plan"]
    assert lines[-1] == "- review of the plan"  # gone from where it stood


def test_an_entry_that_moved_to_the_first_place_under_another_is_shown_itself(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS: nothing", "- Pending", "  - rehearsal", "  - deploy", "- Done", "  - plan")
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS: nothing", "- Pending", "  - rehearsal", "- Done", "  - deploy", "  - plan")
    lines = run_text(capsys, log)
    start = lines.index(NEW)
    assert lines[start + 1:start + 3] == ["[under] - Done", "  - deploy"] and lines[-1] == "- deploy"
    assert run_text(capsys, log)[-1].startswith("status: unchanged")


def test_the_same_words_under_another_parent_are_printed_again(world, capsys, tmp_path):
    world.checks = [[agent()]]
    first = ["NEEDS: nothing", "- Project A", "  - Pending", "- Project B", "  - Done", "  - Pending"]
    log = status_log(tmp_path, *first)
    run_text(capsys, log)
    status_log(tmp_path, *first[:3], "    - test", *first[3:5], "    - build", first[5], "    - deploy")
    assert run_text(capsys, log)[-9:] == [
        NEW, "[under] - Project A", "[under]   - Pending", "    - test",
        "[under] - Project B", "[under]   - Done", "    - build", "[under]   - Pending", "    - deploy",
    ]


def test_a_table_ends_at_a_blank_line(world, capsys, tmp_path):
    world.checks = [[agent()]]
    passed = ["| Step | Passed |", "|---|---|", "| build | yes |"]
    log = status_log(tmp_path, "NEEDS: nothing", "", *passed, "", "| Step | Failed |", "|---|---|", "| deploy | no |")
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS: nothing", "", *passed, "", "| Step | Failed |", "|---|---|", "| deploy | yes |")
    assert run_text(capsys, log)[-5:-2] == [NEW, "[under] | Step | Failed |", "| deploy | yes |"]


def test_a_changed_table_row_comes_with_the_first_row_of_its_table(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS: nothing", "", "| Step | State |", "|---|---|", "| merge | waits |", "| push | waits |")
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS: nothing", "", "| Step | State |", "|---|---|", "| merge | done |", "| push | waits |")
    assert run_text(capsys, log)[-5:-2] == [NEW, "[under] | Step | State |", "| merge | done |"]


def test_a_report_that_cannot_be_written_notes_nothing(world, capsys, tmp_path, monkeypatch):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS (1): may I restore the file?", "- **State:** stopped.")

    def closed_pipe(*args, **options):
        raise BrokenPipeError

    with monkeypatch.context() as patched:
        patched.setattr("builtins.print", closed_pipe)
        with pytest.raises(BrokenPipeError):
            wait_worker.main(["w1:p1", "--status-file", str(log), "--text", *STOPS])
    assert wait_worker.reported_requests(log) == [] and wait_worker.reported_status(log) is None
    shown = run_text(capsys, log)  # the next wait has all of it again
    assert shown[2] == "request: NEEDS (1): may I restore the file?" and shown[-3] == "status:"


def test_a_note_that_cannot_be_written_removes_the_older_one(world, capsys, tmp_path, monkeypatch):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)
    run_text(capsys, log)  # report A is noted
    leftover = "- **Leftover:** the move of the one reader."
    status_log(tmp_path, *FIRST, leftover)

    real_replace = wait_worker.os.replace

    def no_space(source, target):
        if target.name.startswith("status-"):  # the lock's record is written the same way, and still can be
            raise OSError("no space left")
        real_replace(source, target)

    with monkeypatch.context() as patched:
        patched.setattr(wait_worker.os, "replace", no_space)
        assert run_text(capsys, log)[-2:] == [NEW, leftover]  # report B shows the leftover, and cannot be noted
    assert wait_worker.reported_status(log) is None and not list(wait_worker.LOCK_DIR.glob("status-*.tmp"))
    status_log(tmp_path, *FIRST)  # the leftover is taken out again
    assert run_text(capsys, log)[-4:] == ["status:", *FIRST]  # report C is whole, not "unchanged" against A


def test_a_status_is_split_into_its_entries():
    section = "\n".join([
        "NEEDS: nothing", "**State:** in review,", "which goes on.", "",
        "- a list item", "  that was wrapped", "- the next one", "1. a numbered one", "",
        "| When | What |", "|---|---|", "| tonight | the job |", "",
        "```bash", "python check.py", "  --all", "```", "A paragraph", "over two lines.",
    ])
    entries = wait_worker.status_entries(section)
    assert [entry for _, entry in entries] == [
        "NEEDS: nothing\n**State:** in review,\nwhich goes on.",
        "- a list item\n  that was wrapped", "- the next one", "1. a numbered one",
        "| When | What |", "|---|---|", "| tonight | the job |",
        "```bash", "python check.py", "  --all", "```", "A paragraph\nover two lines.",
    ]
    assert [under for under, _ in entries] == [(), (), (), (), (), ("| When | What |",), ("| When | What |",), (), (), (), (), ()]


def test_an_entry_stands_under_the_entries_above_it_that_are_indented_less():
    section = "\n".join([
        "- Project A", "  - Pending", "    - test", "", "    - a second one, after a blank line",
        "- Project B", "  - Done", "```", "    code is under nothing", "```", "    - build",
    ])
    assert wait_worker.status_entries(section) == [
        ((), "- Project A"), (("- Project A",), "  - Pending"), (("- Project A", "  - Pending"), "    - test"),
        (("- Project A", "  - Pending"), "    - a second one, after a blank line"),
        ((), "- Project B"), (("- Project B",), "  - Done"), ((), "```"), ((), "    code is under nothing"), ((), "```"),
        (("- Project B", "  - Done"), "    - build"),
    ]


def test_a_block_of_tildes_can_hold_a_block_of_backticks(tmp_path):
    log = tmp_path / "log.md"
    example = "~~~markdown\n```bash\n# a comment in the example\npython check.py\n```\n## a heading in the example\n~~~"
    log.write_text(f"## Status\n\nNEEDS: nothing\n\n{example}\n\n- May I restore the file?\n\n## Next\n")
    section, _ = wait_worker.read_status(log)
    assert section == f"NEEDS: nothing\n\n{example}\n\n- May I restore the file?"
    assert wait_worker.status_entries(section)[-2:] == [((), "~~~"), ((), "- May I restore the file?")]
    log.write_text("## Status\n\n````\n```\n# still code: three backticks do not close four\n````\n\n- after\n\n## Next\n")
    assert wait_worker.read_status(log)[0].endswith("- after")


def test_an_entry_that_stands_twice_counts_twice(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, "NEEDS: nothing", "|---|---|", "| a | b |", "", "|---|---|", "| c | d |")
    run_text(capsys, log)
    status_log(tmp_path, "NEEDS: nothing", "|---|---|", "| a | b |")
    lines = run_text(capsys, log)
    assert lines[-4].startswith("status: 0 entries new, changed or moved and 2 gone") and lines[-2:] == ["|---|---|", "| c | d |"]


def test_a_note_of_the_last_report_that_cannot_be_read_gives_the_status_whole(world, capsys, tmp_path):
    world.checks = [[agent()]]
    log = status_log(tmp_path, *FIRST)
    run_text(capsys, log)
    wait_worker._status_path(log).write_text("{not json")  # noqa: SLF001
    assert run_text(capsys, log)[-4:] == ["status:", *FIRST]
