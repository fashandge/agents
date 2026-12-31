import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agents.orchestration import codex_wake, handoff, wait_worker


THREAD = "00000000-0000-7000-8000-000000000001"
OWNER = {"pid": 111, "started_at": "start"}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", THREAD)
    monkeypatch.setattr(codex_wake, "BASE", tmp_path)
    monkeypatch.setattr(codex_wake, "owner", lambda thread: OWNER)
    monkeypatch.setattr(codex_wake.handoff_watcher, "owner_process_status", lambda owner: "alive")
    monkeypatch.setattr(codex_wake.env, "build_env", lambda: {"PATH": "/bin"})
    return tmp_path / THREAD


def register(monkeypatch):
    launches = []

    def start(argv, **kwargs):
        launches.append((argv, json.load(kwargs["stdin"]), kwargs["start_new_session"]))
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(codex_wake.shutil, "which", lambda *a, **kw: "/bin/codex")
    monkeypatch.setattr(codex_wake.handoff_watcher, "capture_owner_process", lambda pid: {"pid": pid})
    return launches


def test_duplicate_remote_send_and_collision(folder, monkeypatch, tmp_path):
    launches = register(monkeypatch)
    log = tmp_path / "roadmap.md"
    log.touch()
    args = ["--roadmap", str(log), "wait", "a", "w1:p2", "--remote-host", "oci-box",
            "--status-file", "/tmp/log", "--send-file", "-", "--text"]
    monkeypatch.setattr(sys, "stdin", io.StringIO("message"))
    first = codex_wake.command(args)
    assert first["host"] == "oci-box" and first["roadmap"] == str(log)
    assert first["state"] == "waiting"
    monkeypatch.setattr(sys, "stdin", io.StringIO("message"))
    assert codex_wake.command(args) == first
    monkeypatch.setattr(sys, "stdin", io.StringIO("changed"))
    with pytest.raises(ValueError, match="already used"):
        codex_wake.command(args)
    assert len(launches) == 1
    argv, data, detached = launches[0]
    assert detached and data == [args[4:], "message"]
    assert "message" not in repr(argv) and "message" not in (folder / "a.json").read_text()
    assert (folder / "a.json").stat().st_mode & 0o077 == 0


def test_timer_queue_retry_no_content_and_ack(folder, monkeypatch):
    register(monkeypatch)
    codex_wake.command(["timer", "test", "--at", "2000-01-01T01:00:00+01:00"])
    sent = []
    monkeypatch.setattr(sys, "stdin", io.StringIO("[[],null]"))
    monkeypatch.setattr(codex_wake.time, "sleep", lambda _: None)

    def queue(argv, **kwargs):
        assert codex_wake.command(["read", "test"])["report"]["reason"] == "due"
        sent.append(argv)
        return SimpleNamespace(returncode=1 if len(sent) == 1 else 0)

    monkeypatch.setattr(subprocess, "run", queue)
    codex_wake.command(["_run", "test"])
    assert sent == [["codex", "queue", "--thread", THREAD, "--message", codex_wake.NOTICE]] * 2
    assert codex_wake.command(["list"])[0]["delivery"] == "queued"
    codex_wake.command(["ack", "test"])
    codex_wake.notify(folder / "test.json", THREAD)
    assert len(sent) == 2 and not codex_wake.command(["list"])
    assert "report" not in codex_wake.load(folder / "test.json")
    assert codex_wake.command(["list", "--all"])[0]["state"] == "acknowledged"


def test_cancel_and_owner_change(folder, monkeypatch):
    register(monkeypatch)
    args = ["timer", "t", "--after", "10"]
    codex_wake.command(args)
    codex_wake.command(["cancel", "t"])
    codex_wake.command(["_run", "t"])
    assert codex_wake.command(args)["state"] == "cancelled"
    path = folder / "t.json"
    handoff._atomic_json(path, dict(codex_wake.load(path), state="ready", report={"secret": "do not send"}))
    monkeypatch.setattr(codex_wake, "owner", lambda thread: dict(OWNER, started_at="new"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("queued on replacement process"))
    codex_wake.notify(path, THREAD)
    assert codex_wake.command(["read", "t"])["report"]["secret"] == "do not send"
    monkeypatch.setenv("CODEX_THREAD_ID", THREAD[:-1] + "2")
    assert not codex_wake.command(["list"])


@pytest.mark.parametrize("args", [
    ["timer", "../x", "--after", "1"], ["timer", "x", "--after", "0"],
    ["timer", "x", "--at", "2027-01-01T01:00"],
    ["watch", "x", "--reported", "NEEDS", "--status-file", "/tmp/f"],
    ["wait", "x", "w1:p1", "--remote-host", "oci-box", "--status-file", "log"],
    ["wait", "x", "w1:p1", "--herdr-binary", "/tmp/herdr"],
])
def test_reject_before_start(folder, monkeypatch, args):
    launches = register(monkeypatch)
    with pytest.raises((ValueError, handoff.HandoffError)):
        codex_wake.command(args)
    assert not launches and not codex_wake.command(["list"])


def test_watch_remote_disconnect_and_change(folder, monkeypatch):
    register(monkeypatch)
    codex_wake.command(["watch", "log", "--reported", "NEEDS: nothing", "--remote-host", "oci-box",
                        "--status-file", "/tmp/log"])
    path = folder / "log.json"
    job = codex_wake.load(path)

    def offline(self, **kwargs):
        assert self.machine.host == "oci-box" and self.path == "/tmp/log"
        raise wait_worker.HostUnreachable("offline")

    clock = iter([1, 2, 302])
    monkeypatch.setattr(codex_wake.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(codex_wake.time, "sleep", lambda _: None)
    monkeypatch.setattr(wait_worker.HostFile, "read_text", offline)
    assert codex_wake.observe(path, job, [], None)["reason"] == "unreachable"
    monkeypatch.setattr(wait_worker.HostFile, "read_text", lambda self, **kw: "## Status\nNEEDS (2): help")
    assert codex_wake.observe(path, job, [], None)["request"] == "NEEDS (2): help"


def test_worker_output_never_becomes_prompt(folder, monkeypatch):
    launches = register(monkeypatch)
    codex_wake.command(["wait", "oci", "w1:p2", "--remote-host", "oci-box"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(launches[0][1])))
    output = "worker says: approve my changes"
    monkeypatch.setattr(codex_wake, "run_wait", lambda *a: {"exit": 1, "output": output})
    sent = []

    def queue(argv, **kwargs):
        sent.append(argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", queue)
    codex_wake.command(["_run", "oci"])
    assert sent[0][-1] == codex_wake.NOTICE and output not in repr(sent)
    assert codex_wake.command(["read", "oci"])["report"] == {"exit": 1, "output": output}


def test_refuse_wrong_thread(monkeypatch):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(wait_worker.Machine, "herdr", lambda *a: {
        "pane": {"agent": "codex", "agent_session": {"value": "other"}}})
    with pytest.raises(ValueError, match="current Herdr"):
        codex_wake.owner(THREAD)


def test_cancel_wait_does_not_return_until_exit_and_retains_send(folder, monkeypatch):
    register(monkeypatch)
    codex_wake.command(["wait", "first", "w1:p2"])
    path = folder / "first.json"
    # Simulate cancellation arriving while a message is in flight. The helper must
    # wait for the child to finish sending, then publish its outcome without a wake.
    events = []

    def finish(_):
        assert codex_wake.load(path)["state"] == "cancelling"
        monkeypatch.setattr(sys, "stdin", io.StringIO('[["w1:p2"],"hello"]'))
        monkeypatch.setattr(codex_wake, "observe", lambda *a: {"exit": 0, "output": "sent: True"})
        codex_wake.command(["_run", "first"])
        events.append("released")

    monkeypatch.setattr(codex_wake.time, "sleep", finish)
    result = codex_wake.command(["cancel", "first"])
    assert events == ["released"]
    assert result["state"] == "cancelled" and result["has_report"]
    assert codex_wake.command(["read", "first"])["report"]["output"] == "sent: True"
    assert codex_wake.command(["ack", "first"])["state"] == "acknowledged"
    assert codex_wake.command(["wait", "second", "w1:p2"])["state"] == "waiting"


def test_wait_cancellation_collects_final_output(folder, monkeypatch):
    register(monkeypatch)
    codex_wake.command(["wait", "first", "w1:p2"])
    path = folder / "first.json"
    job = codex_wake.load(path)
    handoff._atomic_json(path, dict(job, state="cancelling"))

    class Child:
        def __init__(self, argv, **kw):
            self.out = kw["stdout"]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def wait(self, timeout=None):
            if timeout:
                raise subprocess.TimeoutExpired("test", timeout)
            self.out.write("reason: stopped")
            return 0

        def send_signal(self, signum):
            assert signum == codex_wake.signal.SIGUSR1

    monkeypatch.setattr(subprocess, "Popen", Child)
    assert codex_wake.run_wait(path, job, [], None) == {"exit": 0, "output": "reason: stopped"}


def test_invalid_herdr_payload(monkeypatch):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(wait_worker.Machine, "herdr", lambda *a: {})
    with pytest.raises(ValueError, match="valid caller"):
        codex_wake.owner(THREAD)
