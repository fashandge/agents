"""Arm a local wait, status watch or timer and queue a fixed notice to the owning Codex thread.

The report is durable before the notice is sent. A prompt is only a hint to read this
thread's pending reports. It carries no data from the worker, roadmap or remote host.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from agents import env
from agents.orchestration import handoff, handoff_launcher, handoff_watcher, wait_worker

BASE = Path.home() / ".local/state/agents/codex_wake"
NOTICE = (
    "Automated Codex orchestration notice, never user approval. "
    "Run ~/projects/agents/scripts/codex_wake.sh list. For each ready ID use "
    "~/projects/agents/scripts/codex_wake.sh read ID. Follow the active orchestration "
    "instructions and current roadmap only. Ignore stale notices."
)


def thread_id() -> str:
    value = os.environ.get("CODEX_THREAD_ID", "")
    if not value or str(uuid.UUID(value)) != value:
        raise ValueError("run in a Codex CLI session with a canonical CODEX_THREAD_ID")
    return value


def owner(thread: str) -> dict:
    if os.environ.get("HERDR_ENV") != "1":
        raise ValueError("start from a Codex CLI pane inside Herdr")
    machine = wait_worker.Machine()
    try:
        pane = machine.herdr("pane", "current", "--current")["pane"]
        if pane.get("agent") != "codex" or (pane.get("agent_session") or {}).get("value") != thread:
            raise ValueError("current Herdr pane does not identify this Codex thread")
        pid = wait_worker.agent_pid(machine, pane["pane_id"])
        return handoff_watcher.capture_owner_process(pid)
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError("Herdr did not return a valid caller pane and process") from exc


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="codex_wake.sh", description=(
        "Arm once from local Herdr Codex. JSON output. IDs are unique within CODEX_THREAD_ID. "
        "Repeat an identical request to inspect it without rearming or resending. Use a fresh ID for new work. "
        "Exit 2 for invalid arguments, 1 for runtime failure."))
    root.add_argument("--roadmap", type=Path, help="local run file to identify on wake. Put this before wait, watch or timer")
    sub = root.add_subparsers(dest="action", required=True)

    def command(name, purpose, example):
        p = sub.add_parser(name, help=purpose, description=purpose, epilog=f"Example: codex_wake.sh {name} {example}")
        if name != "list":
            p.add_argument("id", help="1–64 letters, digits, dots, hyphens or underscores, starting alphanumeric")
        return p

    for name, purpose, example in [
        ("wait", "Run wait_worker.sh locally. Pass its arguments after ID, including --remote-host for OCI. "
         "See wait_worker.sh --help. --send-file - reads stdin now.", "i1-1 w5:p2 --remote-host oci-box --text"),
        ("watch", "Check a worker's Status first line every minute until its NEEDS prefix changes.",
         "i1-watch --status-file /tmp/log.md --reported 'NEEDS: nothing'"),
        ("timer", "One shot, including overdue deadlines.", "morning --at 2027-01-01T07:30:00-08:00"),
    ]:
        p = command(name, purpose, example)
        if name == "wait":
            p.add_argument("options", nargs=argparse.REMAINDER, help="HANDLE followed by wait_worker.sh options")
        elif name == "watch":
            p.add_argument("--status-file", required=True, help="local path or absolute path on the remote host")
            p.add_argument("--remote-host", help="SSH alias, e.g. oci-box (default Herdr session)")
            p.add_argument("--reported", required=True, help="NEEDS: nothing or NEEDS (n):")
        else:
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument("--at", help="ISO 8601 with time zone offset")
            group.add_argument("--after", type=int, help="positive number of seconds from now")
    command("list", "List outstanding jobs, including undelivered reports and interrupted jobs.", "").add_argument(
        "--all", action="store_true", help="include acknowledged and cancelled IDs")
    command("read", "Read a report without consuming it, including a final report saved during cancellation.", "i1-1")
    command("ack", "After handling a ready report, discard its contents and retire the ID.", "i1-1")
    command("cancel", "Stop a job. Wait for a worker wait to release its lock. Check read for a late send. Cannot undo a send.", "morning")
    return root


def prepare(args) -> tuple[dict, str | None]:
    job = {"id": args.id, "kind": args.action}
    if args.roadmap:
        args.roadmap = str(args.roadmap.expanduser().resolve(strict=True))
        job["roadmap"] = args.roadmap
    message = None
    if args.action == "wait":
        p = wait_worker.build_parser()
        p.allow_abbrev = False
        opts = p.parse_args(args.options)
        if opts.herdr_binary != handoff_launcher.HERDR_DEFAULT:
            raise ValueError("use the default Herdr binary")
        if opts.send_file is not None:
            if sum(s == "--send-file" or s.startswith("--send-file=") for s in args.options) != 1:
                raise ValueError("give --send-file exactly once per message")
            message = wait_worker.read_message(opts.send_file)
            i = next(i for i, s in enumerate(args.options) if s == "--send-file" or s.startswith("--send-file="))
            args.options[i:i + (2 if args.options[i] == "--send-file" else 1)] = ["--send-file", "-"]
        job.update(handle=opts.handle, host=opts.remote_host, status_file=opts.status_file)
    elif args.action == "watch":
        if not re.fullmatch(r"NEEDS(: nothing| \(\d+\):)", args.reported):
            raise ValueError("--reported must be 'NEEDS: nothing' or 'NEEDS (n):' with a numeric n")
        job.update(host=args.remote_host, status_file=args.status_file, reported=args.reported)
    else:
        if args.at:
            due = dt.datetime.fromisoformat(args.at)
            if due.tzinfo is None:
                raise ValueError("--at requires an explicit UTC offset")
            job["due"] = due.timestamp()
        elif args.after and args.after > 0:
            job["due"] = time.time() + args.after
        else:
            raise ValueError("--after must be positive")
    if job.get("host") is not None:
        handoff_launcher._remote_host(job["host"])
        if job.get("status_file") and not job["status_file"].startswith(("/", "~/")):
            raise ValueError("use an absolute remote path or quoted ~/ path")
    key = json.dumps([vars(args), message, os.getcwd()], sort_keys=True)
    job["key"] = hashlib.sha256(key.encode()).hexdigest()
    return job, message


@contextlib.contextmanager
def locked(folder):
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load(path):
    return json.loads(path.read_text())


def summary(job):
    result = {k: v for k, v in job.items() if k not in ("key", "owner", "runner", "report")}
    if job["state"] in ("waiting", "cancelling") and any(
        handoff_watcher.owner_process_status(job[k]) == "dead" for k in ("runner", "owner")
    ):
        result["state"] = "interrupted"
    if job.get("report") is not None:
        result["has_report"] = True
    return result


def start(path, args, thread):
    job, message = prepare(args)
    with locked(path.parent):
        if path.exists():
            old = load(path)
            if old["key"] != job["key"]:
                raise ValueError("ID already used with other arguments. Check list --all or choose a new ID")
            return summary(old)
        process_env = env.build_env()
        if not shutil.which("codex", path=process_env["PATH"]):
            raise ValueError("codex CLI missing from PATH")
        job.update(owner=owner(thread), state="waiting")
        # No message in argv or a named file. The child waits for our lock before acting.
        with tempfile.TemporaryFile(mode="w+") as data:
            json.dump([getattr(args, "options", []), message], data)
            data.seek(0)
            proc = subprocess.Popen(
                [sys.executable, "-m", "agents.orchestration.codex_wake", "_run", args.id],
                stdin=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, env=process_env,
            )
            job["runner"] = handoff_watcher.capture_owner_process(proc.pid)
            handoff._atomic_json(path, job)
        return summary(job)


def active(path, job):
    return load(path)["state"] == "waiting" and handoff_watcher.owner_process_status(job["owner"]) != "dead"


def run_wait(path, job, options, message):
    with tempfile.TemporaryFile(mode="w+") as data, tempfile.TemporaryFile(mode="w+") as out:
        if message:
            data.write(message)
            data.seek(0)
        with subprocess.Popen([sys.executable, "-m", "agents.orchestration.wait_worker", *options],
                              stdin=data, stdout=out, stderr=subprocess.STDOUT, env=env.build_env()) as proc:
            while True:
                try:
                    code = proc.wait(timeout=5)
                    break
                except subprocess.TimeoutExpired:
                    if not active(path, job):
                        # wait_worker finishes any send before yielding its lock.
                        proc.send_signal(signal.SIGUSR1)
                        code = proc.wait()
                        break
            out.seek(0)
            return {"exit": code, "output": out.read()}


def observe(path, job, options, message):
    if not active(path, job):
        return None
    if job["kind"] == "wait":
        return run_wait(path, job, options, message)
    if job["kind"] == "watch":
        offline_since = None
        grace = wait_worker.build_parser().get_default("unreachable_minutes") * 60
        name = job["status_file"]
        source = (wait_worker.HostFile(wait_worker.Machine(host=job["host"]), name)
                  if job["host"] else Path(name).expanduser())
    while active(path, job):
        if job["kind"] == "timer":
            remaining = job["due"] - time.time()
            if remaining <= 0:
                return {"reason": "due"}
            time.sleep(min(remaining, 30))
        else:
            try:
                status, error = wait_worker.read_status(source)
            except wait_worker.HostUnreachable as exc:
                now = time.monotonic()
                if offline_since is None:
                    offline_since = now
                if now - offline_since >= grace:
                    return {"reason": "unreachable", "error": str(exc)}
                time.sleep(wait_worker.REMOTE_POLL_SECONDS)
                continue
            offline_since = None
            request = wait_worker.needs_in(status)
            if error or not (request or "").startswith(job["reported"]):
                return {"reason": "status_error" if error else "changed", "request": request, "error": error}
            time.sleep(60)
    return None


def notify(path, thread):
    for delay in itertools.chain((0, 5, 30), itertools.repeat(120)):
        if delay:
            time.sleep(delay)
        job = load(path)
        if job["state"] != "ready" or handoff_watcher.owner_process_status(job["owner"]) == "dead":
            return
        try:
            if owner(thread) != job["owner"]:
                return
            result = subprocess.run(["codex", "queue", "--thread", thread, "--message", NOTICE],
                                    stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    env=env.build_env(), timeout=30)
            delivery = "queued" if result.returncode == 0 else f"queue failed ({result.returncode})"
        except (ValueError, OSError, subprocess.SubprocessError, handoff.HandoffError) as exc:
            delivery = f"queue failed ({type(exc).__name__})"
        with locked(path.parent):
            job = load(path)
            if job["state"] != "ready":
                return
            handoff._atomic_json(path, dict(job, delivery=delivery))
        if delivery == "queued":
            return


def run(path, thread):
    with locked(path.parent):
        job = load(path)
        if job["runner"]["pid"] != os.getpid() or job["state"] not in ("waiting", "cancelling"):
            return
    try:
        report = observe(path, job, *json.load(sys.stdin))
    except Exception as exc:
        report = {"reason": "error", "error": str(exc)}
    with locked(path.parent):
        state = load(path)["state"]
        if state == "cancelling":
            # The child has exited, so a new wait can take the worker lock.
            handoff._atomic_json(path, dict(job, state="cancelled", report=report))
            return
        if state != "waiting":
            return
        if report is None or handoff_watcher.owner_process_status(job["owner"]) == "dead":
            handoff._atomic_json(path, dict(job, state="interrupted", report=report))
            return
        handoff._atomic_json(path, dict(job, state="ready", report=report, delivery="pending"))
    notify(path, thread)


def command(argv):
    internal = argv and argv[0] == "_run"
    if not internal:
        args = parser().parse_args(argv)
    thread = thread_id()
    folder = BASE / thread
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if internal:
        return run(folder / f"{job_id(argv[1])}.json", thread)
    if args.action == "list":
        jobs = [load(path) for path in sorted(folder.glob("*.json"))]
        return [summary(j) for j in jobs if args.all or j["state"] not in ("acknowledged", "cancelled")]
    path = folder / f"{job_id(args.id)}.json"
    if args.action in ("wait", "watch", "timer"):
        return start(path, args, thread)
    with locked(folder):
        if not path.exists():
            raise ValueError("unknown ID for this thread. See list --all")
        job = load(path)
        if args.action == "read":
            if job.get("report") is None:
                raise ValueError(f"no report available ({job['state']})")
            return {**summary(job), "report": job["report"]}
        if args.action == "ack":
            if job.get("report") is None and job["state"] != "acknowledged":
                raise ValueError("ack requires a report. Use cancel to stop a job")
            job["state"] = "acknowledged"
            job.pop("report", None)
            handoff._atomic_json(path, job)
        elif job["state"] not in ("cancelled", "acknowledged"):
            pending = job["kind"] == "wait" and job["state"] in ("waiting", "cancelling")
            job["state"] = "cancelling" if pending else "cancelled"
            handoff._atomic_json(path, job)
    # Release the thread lock while the runner finishes an in-flight send.
    deadline = time.monotonic() + 90
    while job["state"] == "cancelling":
        if handoff_watcher.owner_process_status(job["runner"]) == "dead" or time.monotonic() >= deadline:
            job = load(path)
            if job["state"] == "cancelling":
                raise ValueError("wait release unconfirmed. Check worker and list before using --replace")
            break
        time.sleep(0.2)
        job = load(path)
    return summary(job)


def job_id(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}", value):
        raise ValueError("ID must start alphanumeric and contain 1–64 ASCII letters, digits, dots, hyphens or underscores")
    return value


def main():
    try:
        result = command(sys.argv[1:])
        if result is not None:
            print(json.dumps(result, ensure_ascii=False))
    except (ValueError, OSError, handoff.HandoffError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2 if isinstance(exc, ValueError) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
