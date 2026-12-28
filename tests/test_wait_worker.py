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
        monkeypatch.setattr(wait_worker, "read_screen", lambda binary, pane: self.screen)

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
def world(monkeypatch):
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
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
