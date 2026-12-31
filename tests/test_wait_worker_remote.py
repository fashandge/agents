"""A wait for a worker on another host, through a stand-in for ssh and one for that host's herdr."""

import json
import os
import subprocess
import sys
import time

import pytest

from agents.orchestration import compact_session
from agents.orchestration import context_size
from agents.orchestration import handoff_launcher
from agents.orchestration import wait_worker


HERDR = f"""#!{sys.executable}
import json, os, pathlib, sys
state = pathlib.Path(os.environ.get("FAKE_HERDR") or pathlib.Path.home() / "herdr")
command = sys.argv[1:3]
if command == ["agent", "list"]:
    print(json.dumps({{"result": {{"agents": json.loads((state / "agents.json").read_text())}}}}))
elif command == ["agent", "get"]:
    print(json.dumps({{"result": {{"agent": json.loads((state / "agents.json").read_text())[0]}}}}))
elif command == ["agent", "read"]:
    print((state / "screen").read_text())
elif command == ["pane", "list"]:
    agents = json.loads((state / "agents.json").read_text())
    print(json.dumps({{"result": {{"panes": [{{"pane_id": agent["pane_id"]}} for agent in agents]}}}}))
elif command == ["pane", "process-info"]:
    with open(state / "looks", "a") as looks:
        looks.write("x")
    print(json.dumps({{"result": {{"process_info": {{"foreground_process_group_id": int((state / "pid").read_text())}}}}}}))
elif command == ["agent", "prompt"]:
    with open(state / "sent", "a") as sent:
        sent.write(json.dumps(sys.argv[3:5]) + "\\n")
    if (state / "drop").exists():
        sys.exit(255)
"""
REAL_BACKGROUND_JOBS = wait_worker.background_jobs
STATUS = "# Log\n\n## Status\n\nNEEDS (1): may I go on?\n\n- State: \"quoted\" `code` $HOME ü\n"
FAST = ["--settle-seconds", "0.01", "--poll-seconds", "0.01", "--unreachable-minutes", "0.005"]


def record(pane="w1:p1", **extra):
    return {
        "agent": "codex", "agent_status": "idle", "cwd": "/home/opc/worktrees/prices/package", "pane_id": pane,
        "tab_id": pane.replace("p", "t"), "terminal_id": f"term_{pane}", "terminal_title_stripped": "Prices",
        "agent_session": {"value": "session-1"}, **extra,
    }


class Host:
    def __init__(self, home):
        self.home, self.state = home, home / "herdr"
        self.state.mkdir()
        self.log = home / "worktrees/prices/package/log.md"
        self.log.parent.mkdir(parents=True)
        self.log.write_text(STATUS, encoding="utf-8")
        self.agents(record(cwd=str(self.log.parent)))
        self.screen("one line")
        self.pid(os.getpid())

    def agents(self, *agents):
        (self.state / "agents.json").write_text(json.dumps(agents))

    def screen(self, text):
        (self.state / "screen").write_text(text)

    def pid(self, pid):
        (self.state / "pid").write_text(str(pid))

    def sent(self):
        path = self.state / "sent"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def down(self, is_down=True):
        (self.home / "down").touch() if is_down else (self.home / "down").unlink()


@pytest.fixture
def host(box, tmp_path, monkeypatch):
    herdr = tmp_path / "bin" / "herdr"
    herdr.write_text(HERDR)
    herdr.chmod(0o755)
    monkeypatch.setattr(wait_worker, "LOCK_DIR", tmp_path / "locks")
    monkeypatch.setattr(wait_worker, "REPORT_RETRY_SECONDS", 0.01)
    monkeypatch.delenv("HERDR_PANE_ID", raising=False)
    # The test itself is the agent's process.  Its children, such as the stand-ins, are no jobs of a worker.
    monkeypatch.setattr(wait_worker, "background_jobs", lambda pid, processes: [])
    return Host(box)


@pytest.fixture
def run(host, capsys):
    def call(*options, log="~/worktrees/prices/package/log.md", handle="w1:p1"):
        files = ["--status-file", str(log)] if log else []
        status = wait_worker.main([handle, "--remote-host", "oci-box", *files, *FAST, *options])
        captured = capsys.readouterr()
        return (json.loads(captured.out) if captured.out.startswith("{") else captured.out) if status == 0 else (status, captured.err)
    return call


@pytest.fixture
def message(tmp_path):
    path = tmp_path / "message"
    path.write_text("It's $HOME and `date`; \"go on\"\nsecond line")
    return path


def test_a_stop_is_reported_with_the_status_of_the_host(run):
    result = run()
    assert (result["reason"], result["host"], result["handle"], result["session"]) == ("stopped", "oci-box", "w1:p1", "session-1")
    assert result["request"] == "NEEDS (1): may I go on?"
    assert result["status"].endswith('- State: "quoted" `code` $HOME ü')
    assert result["status_file_age_seconds"] < 60


def test_text_names_the_host_and_the_session(run):
    lines = run("--text").splitlines()
    assert lines[1] == "worker: oci-box w1:p1 Prices"
    assert "session: session-1" in lines


def test_a_second_report_has_only_the_changes_however_the_path_is_written(run, host):
    run()
    assert run(log=host.log)["status_changes"]["new_or_changed"] == []


def test_notes_and_lock_are_those_of_the_host(host):
    here, there = record(), {**record(), "host": "oci-box"}
    first, _ = wait_worker.take_lock(here, [])
    second, other = wait_worker.take_lock(there, [])
    assert first and second and other is None
    third, other = wait_worker.take_lock(there, ["another status file"])
    assert third is None and other["pid"] == os.getpid()
    remote = wait_worker.HostFile(wait_worker.Machine(host="oci-box"), str(host.log))
    assert wait_worker._note_path("status", remote) != wait_worker._note_path("status", host.log)


def test_the_message_arrives_as_it_is(run, host, message):
    result = run("--send-file", str(message))
    assert (result["reason"], result["sent"]) == ("stopped", True)
    assert host.sent() == [["w1:p1", message.read_text()]]


def test_a_connection_that_breaks_while_sending(run, host, message):
    (host.state / "drop").touch()
    result = run("--send-file", str(message))
    assert (result["reason"], result["sent"], result["send_error"]) == ("send_failed", False, "host_unreachable")


def test_nothing_is_sent_without_a_readable_status_file(run, host, message):
    status, error = run("--send-file", str(message), log="~/worktrees/prices/package/other.md")
    assert status == 2 and "nothing was sent" in error and host.sent() == []


def test_a_forgotten_host_sends_nothing_and_ends_no_wait(host, message, capsys, tmp_path, monkeypatch):
    # The same pane ID has an agent here too.
    (tmp_path / "home").mkdir()
    local = Host(tmp_path / "home")
    monkeypatch.setenv("FAKE_HERDR", str(local.state))
    monkeypatch.setattr(wait_worker, "take_lock", lambda *args, **options: pytest.fail("it took the lock"))
    status = wait_worker.main(["w1:p1", "--status-file", "/home/opc/worktrees/prices/package/log.md", "--send-file", str(message)])
    assert status == 2 and "--remote-host" in capsys.readouterr().err
    assert local.sent() == [] and host.sent() == []


def test_a_message_without_a_status_file_still_goes_out(run, host, message):
    assert run("--send-file", str(message), log=None)["sent"] is True


def test_an_agent_of_another_item_gets_no_message(run, host, message):
    host.agents(record(cwd=str(host.home / "worktrees/prices-2/package")))
    status, error = run("--send-file", str(message))
    assert status == 2 and "worktrees/prices-2/package" in error and host.sent() == []


@pytest.mark.parametrize("change", [{"cwd": "/home/opc/worktrees/other/package"}, {"agent_session": {"value": "session-2"}}, {"agent_session": None}, {"agent": "claude"}])
def test_an_agent_that_took_the_terminal_meanwhile_gets_no_message(run, host, message, monkeypatch, change):
    take_lock = wait_worker.take_lock

    def lock_late(*arguments, **options):
        host.agents(record(**{"cwd": str(host.log.parent), **change}))
        return take_lock(*arguments, **options)

    monkeypatch.setattr(wait_worker, "take_lock", lock_late)
    status, error = run("--send-file", str(message))
    assert status == 2 and "othing was sent" in error and host.sent() == []


def test_an_empty_host_is_refused_and_not_taken_for_this_machine(host, capsys):
    assert wait_worker.main(["w1:p1", "--remote-host", ""]) == 2
    assert "remote host" in capsys.readouterr().err


def test_an_unquoted_home_is_named_as_the_cause(run, monkeypatch, tmp_path):
    monkeypatch.setattr(wait_worker.Path, "home", lambda: tmp_path / "mac")
    result = run(log=tmp_path / "mac/worktrees/prices/package/log.md")
    assert "quote a path that begins with ~/" in result["status_error"]


def test_a_host_that_is_down_at_the_first_look(run, host, message):
    host.down()
    result = run("--send-file", str(message))
    assert (result["reason"], result["sent"], result["host"]) == ("unreachable", False, "oci-box")
    assert run()["reason"] == "unreachable"


def test_a_host_that_goes_down_during_the_wait(run, host, monkeypatch):
    host.agents(record(agent_status="working"))
    sleep = time.sleep

    def stop_the_host(seconds):
        (host.home / "down").touch()
        sleep(seconds)

    monkeypatch.setattr(wait_worker.time, "sleep", stop_the_host)
    monkeypatch.setattr(wait_worker.wait, "__kwdefaults__", {**wait_worker.wait.__kwdefaults__, "sleep": stop_the_host})
    result = run()
    assert result["reason"] == "unreachable" and "status" not in result
    assert not list(wait_worker.LOCK_DIR.glob("status-*")) and not list(wait_worker.LOCK_DIR.glob("requests-*"))


def test_a_short_break_does_not_end_the_wait_and_starts_the_settle_time_again(monkeypatch):
    now = [0.0]
    checks = [[record()], wait_worker.HostUnreachable("x"), wait_worker.HostUnreachable("x"), [record()]]

    def list_agents(machine):
        current = checks.pop(0) if len(checks) > 1 else checks[0]
        if isinstance(current, Exception):
            raise current
        return current

    monkeypatch.setattr(wait_worker, "list_agents", list_agents)
    monkeypatch.setattr(wait_worker, "waits_for", lambda agent, machine: None)
    monkeypatch.setattr(wait_worker, "agent_pid", lambda machine, pane: 1)
    monkeypatch.setattr(wait_worker, "process_start", lambda machine, pid: "start")
    monkeypatch.setattr(wait_worker, "read_screen", lambda machine, pane, source="visible": [])
    result = wait_worker.wait("w1:p1", clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
    assert (result["reason"], result["waited_seconds"]) == ("stopped", 3 * 15 + 45)


def test_a_host_that_restarted_resumes_the_worker_in_a_new_terminal(run, host, tmp_path):
    """After a restart herdr gives the pane a new terminal and the session a new process; the pane ID may stay."""
    import threading

    child = subprocess.Popen(["sleep", "60"])
    looks = host.state / "looks"
    try:
        def restart():
            # Only once the wait has found the worker and looks at it again and again, however slow the machine is.
            until = time.monotonic() + 30
            while (not looks.exists() or looks.stat().st_size < 4) and time.monotonic() < until:
                time.sleep(0.05)
            host.down()
            host.agents(record(cwd=str(host.log.parent), terminal_id="term_after", agent_status="idle"))
            host.pid(child.pid)
            time.sleep(0.2)
            host.down(False)

        host.agents(record(cwd=str(host.log.parent), agent_status="working"))
        threading.Thread(target=restart).start()
        result = run("--unreachable-minutes", "5")
    finally:
        child.kill()
    assert (result["reason"], result["handle"], result["session"]) == ("restarted", "w1:p1", "session-1")
    assert "Send it the restart message" in result["meaning"]


def test_a_host_that_drops_before_the_status_is_read(run, host, monkeypatch):
    wait = wait_worker.wait

    def wait_then_drop(*arguments, **options):
        result = wait(*arguments, **options)
        host.down()
        return result

    monkeypatch.setattr(wait_worker, "wait", wait_then_drop)
    result = run()
    assert result["reason"] == "unreachable" and "status" not in result
    monkeypatch.setattr(wait_worker, "wait", wait)
    host.down(False)
    assert "status_changes" not in run()  # nothing was noted, so the status is whole


def test_an_error_of_a_host_that_answers_is_no_unreachable_host(host):
    with pytest.raises(handoff_launcher.AdapterError) as caught:
        wait_worker.Machine(host="oci-box").run(["sh", "-c", "echo broken >&2; exit 3"])
    assert not isinstance(caught.value, wait_worker.HostUnreachable) and "broken" in str(caught.value)


def test_the_callers_pane_is_left_out_of_the_reviewers_only_here(monkeypatch):
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    worker, other = record(tab_id="w1:t1"), record("w1:p2", tab_id="w1:t1")
    assert wait_worker.reviewers_of(worker, [worker, other]) == []
    worker = {**worker, "host": "oci-box"}
    assert wait_worker.reviewers_of(worker, [worker, other]) == [other]


def test_jobs_and_the_request_of_a_worker_on_the_host(run, host, monkeypatch):
    monkeypatch.setattr(wait_worker, "background_jobs", REAL_BACKGROUND_JOBS)
    leader = subprocess.Popen([
        sys.executable, "-c",
        "import subprocess, time; subprocess.Popen(['sh', '-c', 'sleep 20; true'], start_new_session=True); time.sleep(20)",
    ], start_new_session=True)
    try:
        time.sleep(0.5)
        host.pid(leader.pid)
        result = run()
        assert (result["reason"], result["request"]) == ("needs_you_now", "NEEDS (1): may I go on?")
        assert result["waiting_for"].startswith("1 background job")
    finally:
        subprocess.run(["pkill", "-P", str(leader.pid)], check=False)
        leader.kill()
        leader.wait()


def test_a_local_session_still_compacts_itself(host, tmp_path, monkeypatch):
    """compact_session uses this module's functions; only the processes are stand-ins here."""
    local = tmp_path / "local"
    local.mkdir()
    here = Host(local)
    here.agents(record(agent="claude", agent_session={"agent": "claude", "kind": "id", "value": "session-1"}))
    here.screen("answer\n" + "─" * 60 + "\n❯ \n" + "─" * 60 + "\n  footer")
    monkeypatch.setattr(handoff_launcher, "_process_env", lambda: {**os.environ, "FAKE_HERDR": str(here.state)})
    monkeypatch.setattr(compact_session, "LOCK_DIR", tmp_path / "compact-locks")
    monkeypatch.setattr(context_size, "transcript_of", lambda session_id: tmp_path / "transcript")
    monkeypatch.setattr(context_size, "count_compactions", lambda path, offset=0: (1 if here.sent() else 0, 0))
    result = compact_session.compact("w1:p1", "/compact Keep: x", poll_seconds=0.01)
    assert result["reason"] == "compacted"
    assert here.sent() == [["w1:p1", "/compact Keep: x"]]
