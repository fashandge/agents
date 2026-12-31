"""The cleanup of what an item made, on folders below pytest's own temporary folder and with a home of its own.

Most tests are about what must stay.  Processes are real ones, started here; herdr is a stand-in.
"""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from agents.orchestration import item_cleanup
from agents.orchestration import item_cleanup_host as host_part
from agents.orchestration import remote_worktree


SESSION = "00000000-0000-4000-8000-000000000001"
HERDR = f"""#!{sys.executable}
import json, os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_HERDR"])
if sys.argv[1:3] == ["agent", "list"]:
    print(json.dumps({{"result": {{"agents": json.loads((state / "agents.json").read_text())}}}}))
elif sys.argv[1:3] == ["pane", "process-info"]:
    print(json.dumps({{"result": {{"process_info": {{"foreground_process_group_id": int((state / "pid").read_text())}}}}}}))
"""


def git(repo, *arguments):
    return subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text="text\n"):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", name)
    return git(repo, "rev-parse", "HEAD")


class Machine:
    """A home folder with a repository, and an item "prices" with a worktree, a scratch folder, a trial copy and a backup."""

    def __init__(self, home):
        self.home = home
        self.repo = home / "projects" / "shop"
        self.repo.mkdir(parents=True)
        git(self.repo, "init", "--quiet", "--initial-branch", "main")
        (self.repo / ".gitignore").write_text("*.db\n__pycache__/\n")
        git(self.repo, "add", ".gitignore")
        commit(self.repo, "one")
        (self.repo / "data").mkdir()
        self.live = self.repo / "data"
        self.started = []

    def item(self, name="prices", merged=True):
        folder = self.home / "worktrees" / name
        worktree, scratch = folder / "shop", folder / "scratch"
        folder.mkdir(parents=True)
        git(self.repo, "worktree", "add", "--quiet", "-b", f"roadmap/{name}", str(worktree), "main")
        commit(worktree, f"{name}.txt")
        if merged:
            git(self.repo, "merge", "--quiet", "--ff-only", f"roadmap/{name}")
        scratch.mkdir()
        (scratch / "prompt.txt").write_text("review this\n")
        trial = self.live / f"{name}_trial"
        trial.mkdir()
        (trial / "copy.db").write_text("rows " * 1000)
        backup = self.live / f"table.before-{name}.db"
        backup.write_text("the table before\n")
        record(name, worktree, "worktree", "--repo", str(self.repo), "--branch", f"roadmap/{name}")
        record(name, scratch, "scratch")
        record(name, trial, "trial-data")
        record(name, backup, "backup")
        return folder, worktree, scratch, trial, backup

    def process(self, code, cwd, **options):
        started = subprocess.Popen([sys.executable, "-c", code], cwd=cwd, stdout=subprocess.PIPE, text=True, **options)
        self.started.append(started)
        return started

    def stop(self):
        for started in self.started:
            for pid in [started.pid, *getattr(started, "children", [])]:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            started.wait()


@pytest.fixture
def mac(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENTS_STATE_DIR", raising=False)
    for name, value in {
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "user@example.com",
        "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "user@example.com",
    }.items():
        monkeypatch.setenv(name, value)
        monkeypatch.setitem(host_part.ENVIRONMENT, name, value)
    monkeypatch.setitem(host_part.ENVIRONMENT, "HOME", str(home))
    herdr = tmp_path / "fake-bin" / "herdr"
    herdr.parent.mkdir()
    herdr.write_text(HERDR)
    herdr.chmod(0o755)
    (tmp_path / "herdr-state").mkdir()
    (tmp_path / "herdr-state" / "agents.json").write_text("[]")
    monkeypatch.setitem(host_part.ENVIRONMENT, "FAKE_HERDR", str(tmp_path / "herdr-state"))
    monkeypatch.setitem(host_part.ENVIRONMENT, "PATH", f"{herdr.parent}:{os.environ['PATH']}")
    machine = Machine(home)
    machine.herdr = tmp_path / "herdr-state"
    yield machine
    machine.stop()


def call(*arguments):
    """Run the command; return its result, or (exit status, what it said)."""
    import contextlib
    import io

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = item_cleanup.main([str(a) for a in arguments])
    return json.loads(out.getvalue()) if status == 0 else (status, err.getvalue())


def record(item, path, kind, *more):
    return call("record", item, path, "--kind", kind, *more)


def clean(item="prices", *more):
    return call("clean", item, *more)


def kept(result):
    return {entry["path"]: entry["reason"] for entry in result["kept"]}


def deleted(result):
    return [entry["path"] for entry in result["deleted"]]


BLOCKED = "nothing is deleted on this machine while a backup or kept path on record is not at its place"


# ---- what goes


def test_a_closed_item_loses_everything_but_its_backup(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    dry = clean("prices", "--dry-run")
    assert set(deleted(dry)) == {str(worktree), str(scratch), str(trial)} and dry["dry_run"]
    assert all(path.exists() for path in (worktree, scratch, trial, backup))

    result = clean()
    assert set(deleted(result)) == {str(worktree), str(scratch), str(trial)}
    assert kept(result) == {str(backup): "a backup: the user's to delete"}
    assert result["kept"][0]["bytes"] > 0 and result["freed_bytes"] > 4000
    assert not folder.exists() and result["item_folder"]["removed"]
    assert backup.read_text() == "the table before\n" and not trial.exists()
    assert "roadmap/prices" not in git(mac.repo, "branch") and "prices.txt" in os.listdir(mac.repo)
    assert result["still_recorded"] == [{"path": str(backup), "kind": "backup"}]
    assert clean()["deleted"] == []  # a second call finds nothing left to delete


def test_an_open_item_beside_it_keeps_everything(mac):
    mac.item("prices")
    folder, worktree, scratch, trial, backup = mac.item("dates", merged=False)
    clean("prices")
    assert all(path.exists() for path in (worktree, scratch / "prompt.txt", trial / "copy.db", backup))
    assert call("list", "dates")["items"][0]["paths"][0]["state"] == "there"


def test_nothing_without_a_record_is_touched(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (folder / "notes.txt").write_text("nobody recorded this\n")
    (mac.live / "prices_trial_2").mkdir()
    result = clean()
    assert (folder / "notes.txt").exists() and (mac.live / "prices_trial_2").exists()
    assert result["item_folder"]["not_recorded"] == [{"path": str(folder / "notes.txt"), "bytes": result["item_folder"]["not_recorded"][0]["bytes"]}]
    assert folder.exists() and not result["item_folder"].get("removed")


# ---- what record refuses


def test_record_refuses_what_is_never_an_items_to_delete(mac, tmp_path):
    folder, worktree, scratch, trial, backup = mac.item()
    link = folder / "link"
    link.symlink_to(scratch)
    for path, why in (
        (folder / "missing", "does not exist"), (link, "reached through a link"), (mac.home, "never an item's to delete"),
        (mac.repo, "never an item's to delete"), (mac.home / "projects", "never an item's to delete"),
        (mac.home / "worktrees", "never an item's to delete"), (mac.repo / ".git" / "hooks", "inside a .git"),
        ("relative/path", "not an absolute path"),
    ):
        status, said = record("prices", path, "scratch")
        assert status == 2 and why in said, said
    status, said = record("dates", scratch, "scratch")
    assert status == 2 and "is recorded for item prices as scratch" in said
    status, said = record("prices", scratch, "trial-data")
    assert status == 2 and "one path has one record" in said
    assert record("prices", scratch, "scratch") == {"recorded": str(scratch), "kind": "scratch", "changed": False}
    status, said = record("prices", worktree, "scratch")
    assert status == 2 and "is a repository" in said
    status, said = record("prices", scratch, "worktree", "--repo", mac.repo, "--branch", "x")
    assert status == 2 and "is not a git worktree" in said
    status, said = record("prices", worktree, "worktree", "--repo", mac.repo, "--branch", "roadmap/other")
    assert status == 2 and "one path has one record" in said
    other = mac.home / "projects" / "other"
    other.mkdir()
    git(other, "init", "--quiet", "--initial-branch", "main")
    (folder / "plain").mkdir()
    status, said = record("prices", folder / "plain", "worktree", "--repo", other, "--branch", "x")
    assert status == 2 and "is not a git worktree" in said
    status, said = call("record", "bad/name", scratch, "--kind", "scratch")
    assert status == 2 and "must be a folder name" in said


# ---- backups, and what is kept


def test_a_backup_inside_the_scratch_folder_is_recorded_protected_and_called_misplaced(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (scratch / "sub").mkdir()
    inner = scratch / "sub" / "old-table.db"
    inner.write_text("another backup\n")
    said = record("prices", inner, "backup")
    assert said["changed"] and "which the cleanup empties" in said["misplaced"]
    result = clean()
    assert inner.read_text() == "another backup\n" and not (scratch / "prompt.txt").exists()
    assert kept(result)[str(inner)] == "a backup: the user's to delete"
    assert [entry for entry in result["deleted"] if entry["path"] == str(scratch)][0]["emptied"]
    assert folder.exists()


def test_a_kept_path_stays_with_the_folders_that_lead_to_it(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (scratch / "a" / "b").mkdir(parents=True)
    (scratch / "a" / "b" / "result.txt").write_text("F12 needs this\n")
    (scratch / "a" / "other.txt").write_text("x")
    assert call("keep", "prices", scratch / "a" / "b", "--because", "F12 reads it")["changed"]
    result = clean()
    assert (scratch / "a" / "b" / "result.txt").exists() and not (scratch / "a" / "other.txt").exists()
    assert kept(result)[str(scratch / "a" / "b")] == "kept: F12 reads it"
    call("keep", "prices", scratch / "a" / "b", "--no-longer")
    assert str(scratch) in deleted(clean()) and not scratch.exists()


@pytest.mark.parametrize("discard", [[], ["--discard-ignored"]])
def test_a_kept_file_inside_a_worktree_keeps_the_worktree_whole(mac, discard):
    folder, worktree, scratch, trial, backup = mac.item()
    (worktree / "result.db").write_text("ignored by git, and needed\n")
    call("keep", "prices", worktree / "result.db", "--because", "F3")
    result = clean("prices", *discard)
    assert (worktree / "result.db").exists() and (worktree / "prices.txt").exists()
    assert "kept: F3" in kept(result)[str(worktree)] or "files that git ignores" in kept(result)[str(worktree)]
    assert "roadmap/prices" in git(mac.repo, "branch")


@pytest.mark.parametrize("order", ["inner first", "outer first"])
@pytest.mark.parametrize("outer_is", ["kept", "backup", "another item's"])
def test_nothing_below_a_protected_folder_is_deleted_also_with_a_record_of_its_own(mac, order, outer_is):
    folder = mac.home / "worktrees" / "prices"
    outer, inner = mac.live / "outer", mac.live / "outer" / "inner"
    inner.mkdir(parents=True)
    (inner / "rows.db").write_text("x")
    top = mac.live / "top"
    steps = {
        "inner": lambda: record("prices", inner, "trial-data"),
        "outer": {
            "kept": lambda: (record("prices", mac.live / "top", "trial-data"), call("keep", "prices", outer, "--because", "F9")),
            "backup": lambda: record("prices", outer, "backup"),
            "another item's": lambda: record("dates", outer, "trial-data"),
        }[outer_is],
    }
    if outer_is == "kept":  # a kept path lies inside something recorded: here the whole folder moves below "top"
        top.mkdir()
        outer.rename(top / "outer")
        outer, inner = top / "outer", top / "outer" / "inner"
    for name in (["inner", "outer"] if order == "inner first" else ["outer", "inner"]):
        steps[name]()
    result = clean()
    assert (inner / "rows.db").exists(), result
    assert str(inner) not in deleted(result)


def test_a_path_that_is_another_object_now_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    trial.rename(mac.live / "moved")
    trial.mkdir()
    (trial / "live.db").write_text("somebody put live data here\n")
    elsewhere = mac.home / "elsewhere"
    scratch.rename(elsewhere)
    scratch.symlink_to(elsewhere)
    result = clean()
    assert (trial / "live.db").exists() and (elsewhere / "prompt.txt").exists()
    assert kept(result)[str(trial)] == "it is another object than the one recorded"
    assert kept(result)[str(scratch)] == "it is reached through a link now"


# ---- processes


def test_a_process_that_works_in_a_folder_or_has_a_file_open_there_keeps_it(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    mac.process("import time; print('ready', flush=True); time.sleep(60)", cwd=scratch).stdout.readline()
    reader = mac.process(f"import time; f = open({str(trial / 'copy.db')!r}); print('ready', flush=True); time.sleep(60)", cwd=mac.home)
    reader.stdout.readline()
    result = clean()
    assert "in use: PID" in kept(result)[str(scratch)] and "has its working folder in" in kept(result)[str(scratch)]
    assert f"has {trial / 'copy.db'} open" in kept(result)[str(trial)]
    assert (scratch / "prompt.txt").exists() and (trial / "copy.db").exists()
    assert str(worktree) in deleted(result)


def test_a_look_at_the_processes_that_fails_keeps_everything(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    monkeypatch.setattr(host_part, "LSOF", ("/nonexistent/lsof",))
    monkeypatch.setattr(host_part.shutil, "which", lambda name: None)
    result = clean()
    assert result["deleted"] == [] and all(path.exists() for path in (worktree, scratch, trial))
    assert "the look at the processes failed: there is no lsof" in kept(result)[str(scratch)]


def agent_in(mac, folder, status="idle"):
    """An "agent" that sits in a folder with a helper in its own process group and a job in another."""
    code = (
        "import subprocess, time\n"
        "helper = subprocess.Popen(['sleep', '60'])\n"
        "job = subprocess.Popen(['sleep', '61'], start_new_session=True)\n"
        "print(helper.pid, job.pid, flush=True)\ntime.sleep(60)\n"
    )
    agent = mac.process(code, cwd=folder, start_new_session=True)
    agent.children = [int(pid) for pid in agent.stdout.readline().split()]
    (mac.herdr / "agents.json").write_text(json.dumps([{
        "agent": "claude", "pane_id": "w1:p1", "agent_status": status, "agent_session": {"value": SESSION},
    }]))
    (mac.herdr / "pid").write_text(str(agent.pid))
    time.sleep(0.3)
    return agent, agent.children[0], agent.children[1]


def test_an_idle_agent_that_is_not_named_keeps_its_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    agent, helper, job = agent_in(mac, worktree)
    result = clean()
    assert worktree.exists() and f"PID {agent.pid}" in kept(result)[str(worktree)]
    assert result["helpers_you_could_name"] == []  # nobody is named, so nobody's helpers are offered


def test_a_named_idle_agent_is_passed_over_but_its_job_and_its_unnamed_helper_are_not(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    agent, helper, job = agent_in(mac, worktree)
    result = clean("prices", "--idle-session", SESSION)
    reason = kept(result)[str(worktree)]
    assert worktree.exists() and f"PID {agent.pid} " not in reason
    assert f"PID {helper} " in reason and f"PID {job} " in reason
    # Both are offered: a helper may have a process group of its own, as the watchdog of an MCP server has. Which of
    # them is a helper is the caller's to say, one by one, from the command.
    could = {one["pid"]: one["helper"] for one in result["helpers_you_could_name"]}
    assert set(could) == {helper, job} and could[helper].startswith(f"{helper}@20")

    named = clean("prices", "--idle-session", SESSION, "--helper", could[helper])
    reason = kept(named)[str(worktree)]
    assert f"PID {job} " in reason and f"PID {helper} " not in reason and worktree.exists()  # the job, not named, keeps it

    os.kill(job, signal.SIGKILL)
    time.sleep(0.3)
    gone = clean("prices", "--idle-session", SESSION, "--helper", could[helper])
    assert str(worktree) in deleted(gone) and not worktree.exists()


def test_a_helper_in_a_process_group_of_its_own_can_be_named_and_a_strangers_process_cannot(mac):
    """An MCP server's watchdog has a group of its own; it still descends from the agent, and a stranger does not."""
    folder, worktree, scratch, trial, backup = mac.item()
    agent, helper, watchdog = agent_in(mac, worktree)
    stranger = mac.process("import time; print('ready', flush=True); time.sleep(60)", cwd=worktree, start_new_session=True)
    stranger.stdout.readline()
    seen = clean("prices", "--idle-session", SESSION, "--dry-run")
    could = {one["pid"]: one["helper"] for one in seen["helpers_you_could_name"]}
    assert set(could) == {helper, watchdog}  # the stranger is not offered
    word = f"{stranger.pid}@{host_part.processes()[stranger.pid]['started']}"
    result = clean("prices", "--idle-session", SESSION, "--helper", could[helper], "--helper", could[watchdog], "--helper", word)
    assert worktree.exists() and f"PID {stranger.pid} " in kept(result)[str(worktree)]
    assert any("was not started by a named idle session's agent" in note for note in result["notes"])
    stranger.kill()
    stranger.wait()
    time.sleep(0.3)
    gone = clean("prices", "--idle-session", SESSION, "--helper", could[helper], "--helper", could[watchdog])
    assert str(worktree) in deleted(gone) and not worktree.exists()


def test_a_helper_is_the_process_with_that_pid_and_that_start_and_nothing_else(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    agent, helper, job = agent_in(mac, worktree)
    os.kill(job, signal.SIGKILL)
    time.sleep(0.3)
    for word, why in (
        (f"{helper}@2020-01-01T00:00:00", "no process with that PID and that start is there now"),
        (f"{helper}", "is not <PID>@<start>"),
        (f"{os.getpid()}@{host_part.processes()[os.getpid()]['started']}", "was not started by a named idle session's agent"),
    ):
        result = clean("prices", "--idle-session", SESSION, "--helper", word)
        assert worktree.exists() and any(why in note for note in result["notes"]), result["notes"]
    busy = clean("prices", "--idle-session", SESSION)
    word = busy["helpers_you_could_name"][0]["helper"]
    (mac.herdr / "agents.json").write_text(json.dumps([{
        "agent": "claude", "pane_id": "w1:p1", "agent_status": "working", "agent_session": {"value": SESSION},
    }]))
    working = clean("prices", "--idle-session", SESSION, "--helper", word)
    assert worktree.exists() and any("is working in w1:p1, not idle" in note for note in working["notes"])


def test_a_named_helper_that_has_a_file_open_in_the_folder_is_a_user(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    reads = f"import time; f = open({str(scratch / 'prompt.txt')!r}); time.sleep(60)"
    code = (
        "import subprocess, sys, time\n"
        f"helper = subprocess.Popen([sys.executable, '-c', {reads!r}])\n"
        "print(helper.pid, flush=True)\ntime.sleep(60)\n"
    )
    agent = mac.process(code, cwd=scratch, start_new_session=True)
    agent.children = [int(agent.stdout.readline())]
    (mac.herdr / "agents.json").write_text(json.dumps([{"agent": "claude", "pane_id": "w1:p1", "agent_status": "idle", "agent_session": {"value": SESSION}}]))
    (mac.herdr / "pid").write_text(str(agent.pid))
    time.sleep(0.5)
    word = f"{agent.children[0]}@{host_part.processes()[agent.children[0]]['started']}"
    result = clean("prices", "--idle-session", SESSION, "--helper", word)
    assert (scratch / "prompt.txt").exists() and f"has {scratch / 'prompt.txt'} open" in kept(result)[str(scratch)]


# ---- worktrees


@pytest.mark.parametrize("spoil, reason", [
    (lambda w: (w / "prices.txt").write_text("changed\n"), "1 file(s) not committed or unknown to git: prices.txt"),
    (lambda w: (w / "new.txt").write_text("unknown\n"), "1 file(s) not committed or unknown to git: new.txt"),
    (lambda w: commit(w, "late.txt"), "its branch roadmap/prices is not merged into main"),
    (lambda w: (w / "result.db").write_text("ignored\n"), "files that git ignores, which --discard-ignored would delete: result.db"),
    (lambda w: git(w, "checkout", "--quiet", "-b", "roadmap/other"), "it is on roadmap/other, not on roadmap/prices"),
])
def test_a_worktree_with_work_of_its_own_stays(mac, spoil, reason):
    folder, worktree, scratch, trial, backup = mac.item()
    spoil(worktree)
    result = clean()
    assert worktree.exists() and reason in kept(result)[str(worktree)]
    assert str(scratch) in deleted(result) and folder.exists()


def test_ignored_files_go_with_the_worktree_when_told_but_not_a_clone_with_work_among_them(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (worktree / "result.db").write_text("ignored\n")
    (worktree / "__pycache__").mkdir()
    assert str(worktree) in kept(clean())
    clone = worktree / "trial.db"  # a folder that git ignores by its name, with a clone in it
    clone.mkdir()
    git(clone, "init", "--quiet", "--initial-branch", "main")
    commit(clone, "work.txt")
    result = clean("prices", "--discard-ignored")
    assert worktree.exists() and f"{clone} inside it is a repository with work of its own" in kept(result)[str(worktree)]
    import shutil

    shutil.rmtree(clone)
    assert str(worktree) in deleted(clean("prices", "--discard-ignored")) and not worktree.exists()


def test_a_folder_that_holds_another_items_branch_stays_and_only_the_closed_items_branch_goes(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(worktree, "checkout", "--quiet", "-b", "roadmap/next")
    commit(worktree, "next.txt")
    assert record("next", worktree, "worktree", "--repo", mac.repo, "--branch", "roadmap/next")["changed"]
    result = clean()
    stays = [entry for entry in result["kept"] if entry["path"] == str(worktree)][0]
    assert worktree.exists() and "item next has recorded it" in stays["reason"]
    assert stays["branch_deleted"] == "roadmap/prices" and "roadmap/prices" not in git(mac.repo, "branch")
    assert str(worktree) not in [entry["path"] for entry in result["still_recorded"]]
    # The folder is the next item's now: its cleanup removes it once that work is merged.
    git(mac.repo, "merge", "--quiet", "--ff-only", "roadmap/next")
    assert str(worktree) in deleted(clean("next")) and not worktree.exists()


def test_another_items_path_inside_or_around_keeps_a_path(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (trial / "theirs").mkdir()
    (trial / "theirs" / "x.db").write_text("x")
    record("dates", trial / "theirs", "trial-data")
    big = mac.live / "big"
    (big / "mine").mkdir(parents=True)
    record("dates", big, "trial-data")
    record("prices", big / "mine", "trial-data")
    result = clean()
    assert (trial / "theirs" / "x.db").exists() and not (trial / "copy.db").exists()
    assert kept(result)[str(trial / "theirs")] == "item dates has recorded it"
    assert (big / "mine").exists() and f"it lies inside {big}, which is protected (item dates has recorded it)" in kept(result)[str(big / "mine")]


def test_a_change_between_the_look_and_the_deletion_keeps_the_path(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    look = host_part.look
    calls = []

    def look_then_change(item, *arguments, **options):
        result = look(item, *arguments, **options)
        if not calls:
            (worktree / "late.txt").write_text("written after the look\n")
        calls.append(options.get("only"))
        return result

    monkeypatch.setattr(host_part, "look", look_then_change)
    result = clean()
    assert (worktree / "late.txt").exists()
    assert "it changed between the look and the deletion" in kept(result)[str(worktree)] and "run the command again" in kept(result)[str(worktree)]


# ---- repositories inside what is deleted


def clone_in(mac, folder, name="clone"):
    clone = folder / name
    git(mac.home, "clone", "--quiet", str(mac.repo), str(clone))
    return clone


def spoiled(how):
    def bare_with_commit(mac, scratch):
        clone = clone_in(mac, scratch, "work")
        commit(clone, "new.txt")
        git(mac.home, "clone", "--quiet", "--bare", str(clone), str(scratch / "origin.git"))
        import shutil

        shutil.rmtree(clone)
        return scratch / "origin.git"

    def pushed_to_a_branch_of_a_remote(mac, scratch):
        remote = mac.home / "remote.git"
        git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(remote))
        clone = clone_in(mac, scratch)
        git(clone, "checkout", "--quiet", "-b", "feature")
        commit(clone, "feature.txt")
        git(clone, "push", "--quiet", str(remote), "feature")
        return clone

    def clone_then(action):
        def make(mac, scratch):
            clone = clone_in(mac, scratch)
            action(mac, clone)
            return clone
        return make

    return {
        "a changed file": clone_then(lambda mac, c: (c / "one").write_text("changed\n")),
        "an unknown file": clone_then(lambda mac, c: (c / "new.txt").write_text("x")),
        "a commit that is in no main": clone_then(lambda mac, c: commit(c, "new.txt")),
        "a commit pushed only to a branch of a remote": pushed_to_a_branch_of_a_remote,
        "a detached HEAD": clone_then(lambda mac, c: (commit(c, "new.txt"), git(c, "checkout", "--quiet", "--detach"), git(c, "branch", "-f", "main", "HEAD~1"))),
        "a tag": clone_then(lambda mac, c: (commit(c, "new.txt"), git(c, "tag", "kept"), git(c, "reset", "--quiet", "--hard", "HEAD~1"))),
        "a stash": clone_then(lambda mac, c: ((c / "one").write_text("changed\n"), git(c, "stash", "--quiet"))),
        "a worktree of its own": clone_then(lambda mac, c: git(c, "worktree", "add", "--quiet", "--detach", str(mac.home / "elsewhere-worktree"))),
        "a bare repository with a commit": bare_with_commit,
    }[how]


@pytest.mark.parametrize("how", [
    "a changed file", "an unknown file", "a commit that is in no main", "a commit pushed only to a branch of a remote",
    "a detached HEAD", "a tag", "a stash", "a worktree of its own", "a bare repository with a commit",
])
def test_a_repository_with_work_of_its_own_inside_the_scratch_folder_stays(mac, how):
    folder, worktree, scratch, trial, backup = mac.item()
    repository = spoiled(how)(mac, scratch)
    result = clean()
    assert repository.exists() and not (scratch / "prompt.txt").exists(), result
    assert "a repository with work of its own" in kept(result)[str(repository)]
    assert [entry for entry in result["deleted"] if entry["path"] == str(scratch)][0]["emptied"]


def test_a_worktree_of_another_repository_inside_the_scratch_folder_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "preview"
    git(mac.repo, "worktree", "add", "--quiet", "--detach", str(inner))
    result = clean()
    assert (inner / "one").exists() and "it is a worktree of another repository" in kept(result)[str(inner)]


def test_a_clone_that_holds_nothing_of_its_own_goes_with_the_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    clone_in(mac, scratch)
    git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(scratch / "origin.git"))
    result = clean()
    assert not scratch.exists() and str(scratch) in deleted(result)


def test_a_link_goes_as_a_link_and_what_it_points_at_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    outside = mac.home / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the item's\n")
    (scratch / "to-outside").symlink_to(outside)
    (scratch / "sub").mkdir()
    (scratch / "sub" / "deep-link").symlink_to(outside / "keep.txt")
    result = clean()
    assert not scratch.exists() and (outside / "keep.txt").read_text() == "not the item's\n"
    assert str(scratch) in deleted(result)


def test_a_folder_on_another_file_system_inside_the_scratch_folder_stays(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    mounted = scratch / "mounted"
    mounted.mkdir()
    (mounted / "theirs.txt").write_text("on another disk\n")
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if host_part.under(path, str(mounted)) else real(path))
    result = clean()
    assert (mounted / "theirs.txt").exists() and not (scratch / "prompt.txt").exists()
    assert kept(result)[str(mounted)] == f"it is on another file system than {scratch}"


def test_a_second_process_beside_a_named_helper_still_keeps_the_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    code = (
        "import subprocess, time\n"
        "one = subprocess.Popen(['sleep', '60'])\ntwo = subprocess.Popen(['sleep', '62'])\n"
        "print(one.pid, two.pid, flush=True)\ntime.sleep(60)\n"
    )
    agent = mac.process(code, cwd=scratch, start_new_session=True)
    agent.children = [int(pid) for pid in agent.stdout.readline().split()]
    (mac.herdr / "agents.json").write_text(json.dumps([{"agent": "claude", "pane_id": "w1:p1", "agent_status": "idle", "agent_session": {"value": SESSION}}]))
    (mac.herdr / "pid").write_text(str(agent.pid))
    time.sleep(0.3)
    one, two = agent.children
    seen = clean("prices", "--idle-session", SESSION, "--dry-run")
    words = {could["pid"]: could["helper"] for could in seen["helpers_you_could_name"]}
    assert set(words) == {one, two}
    result = clean("prices", "--idle-session", SESSION, "--helper", words[one])
    assert (scratch / "prompt.txt").exists() and f"PID {two} " in kept(result)[str(scratch)] and f"PID {one} " not in kept(result)[str(scratch)]
    both = clean("prices", "--idle-session", SESSION, "--helper", words[one], "--helper", words[two])
    assert str(scratch) in deleted(both) and not scratch.exists()


def test_a_repository_in_an_ignored_folder_of_a_clean_clone_keeps_that_clone(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch)  # nothing of its own, by git status
    hidden = clone / "cache.db"  # a folder that the clone's .gitignore hides, with a repository in it
    hidden.mkdir()
    git(hidden, "init", "--quiet", "--initial-branch", "main")
    commit(hidden, "work.txt")
    result = clean()
    assert (hidden / "work.txt").exists() and not (scratch / "prompt.txt").exists()
    assert "inside it: " in kept(result)[str(clone)] and str(hidden) in kept(result)[str(clone)]


def test_a_recorded_folder_inside_a_repository_that_must_stay_is_not_deleted(mac):
    """Protection that only a look finds reaches down too: here a clone with a changed file."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch)
    (clone / "one").write_text("changed\n")
    inner = clone / "trial.db"
    inner.mkdir()
    (inner / "rows").write_text("x")
    assert record("prices", inner, "trial-data")["changed"]
    result = clean()
    assert (inner / "rows").exists() and (clone / "one").read_text() == "changed\n"
    assert f"it lies inside {clone}, which is protected" in kept(result)[str(inner)]


def test_a_recorded_folder_inside_a_folder_that_a_process_uses_is_not_deleted(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "inner"
    inner.mkdir()
    (inner / "rows").write_text("x")
    record("prices", inner, "trial-data")
    (scratch / "elsewhere").mkdir()
    mac.process("import time; print('ready', flush=True); time.sleep(60)", cwd=scratch / "elsewhere").stdout.readline()
    result = clean()
    assert (inner / "rows").exists() and "in use: PID" in kept(result)[str(scratch)]
    assert f"it lies inside {scratch}, which is protected" in kept(result)[str(inner)]


def test_a_path_spelled_in_another_case_is_the_same_path(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    shouted = scratch.parent / "SCRATCH"
    if not shouted.exists():
        pytest.skip("this file system tells the two spellings apart")
    (scratch / "Old-Table.db").write_text("a backup\n")
    said = record("prices", shouted / "old-table.DB", "backup")
    assert said["recorded"] == str(scratch / "Old-Table.db") and "misplaced" in said
    status, refused = record("dates", shouted, "scratch")
    assert status == 2 and "is recorded for item prices" in refused
    status, refused = call("list", "PRICES")
    assert status == 2 and "the item is recorded as 'prices'" in refused
    result = clean()
    assert (scratch / "Old-Table.db").read_text() == "a backup\n" and not (scratch / "prompt.txt").exists()


def test_records_made_at_the_same_time_all_stay(mac):
    import threading

    folder, worktree, scratch, trial, backup = mac.item()
    paths = []
    for number in range(12):
        path = mac.live / f"backup-{number}.db"
        path.write_text("x")
        paths.append(path)
    threads = [threading.Thread(target=host_part.record, args=("prices", str(path), "backup")) for path in paths]
    threads += [threading.Thread(target=host_part.keep, args=("prices", str(scratch / "prompt.txt"), "F1"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    listed = call("list", "prices")["items"][0]
    assert {str(path) for path in paths} <= {entry["path"] for entry in listed["paths"]}
    assert [entry["path"] for entry in listed["kept"]] == [str(scratch / "prompt.txt")]


def test_a_recorded_folder_with_files_that_git_tracks_is_the_repositorys_work(mac):
    """Inside a work tree a folder is disposable only if git ignores all of it."""
    folder, worktree, scratch, trial, backup = mac.item()
    tracked = worktree / "fixtures"
    tracked.mkdir()
    commit(worktree, "fixtures/rows.txt")
    git(mac.repo, "merge", "--quiet", "--ff-only", "roadmap/prices")
    (tracked / "rows.txt").write_text("changed and not committed\n")
    loose = worktree / "notes"
    loose.mkdir()
    (loose / "todo.txt").write_text("git neither tracks nor ignores this\n")
    ignored = worktree / "cache.db"
    ignored.mkdir()
    (ignored / "rows").write_text("x")
    for path in (tracked, loose, ignored):
        assert record("prices", path, "trial-data")["changed"]
    result = clean("prices", "--discard-ignored")
    assert (tracked / "rows.txt").read_text() == "changed and not committed\n" and (loose / "todo.txt").exists()
    assert "1 file(s) in it that git tracks" in kept(result)[str(tracked)]
    assert "git neither tracks nor ignores" in kept(result)[str(loose)]
    # The worktree itself stays for its uncommitted work, and then nothing inside it goes, also not what git ignores.
    assert worktree.exists() and (ignored / "rows").exists()
    assert f"it lies inside {worktree}, which is protected" in kept(result)[str(ignored)]


def test_a_recorded_folder_that_git_ignores_goes_before_its_clean_worktree(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    ignored = worktree / "cache.db"
    ignored.mkdir()
    (ignored / "rows").write_text("x")
    assert record("prices", ignored, "trial-data")["changed"]
    result = clean()
    assert deleted(result).index(str(ignored)) < deleted(result).index(str(worktree)) and not worktree.exists()


def test_a_folder_that_is_swapped_while_it_is_looked_at_stays(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    walk = host_part.repositories_in
    swapped = []

    def swap_then_walk(top, refs):
        found = walk(top, refs)
        if top == str(trial) and not swapped:
            trial.rename(mac.live / "moved-away")
            trial.mkdir()
            (trial / "live.db").write_text("somebody put live data here\n")
            swapped.append(top)
        return found

    monkeypatch.setattr(host_part, "repositories_in", swap_then_walk)
    result = clean()
    assert swapped and (trial / "live.db").exists()
    assert kept(result)[str(trial)] == "it is another object than the one recorded"


def test_a_clone_with_work_inside_a_cache_folder_keeps_the_worktree_without_any_option(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    hidden = worktree / "__pycache__" / "clone"
    hidden.mkdir(parents=True)
    git(hidden, "init", "--quiet", "--initial-branch", "main")
    commit(hidden, "work.txt")
    result = clean()
    assert (hidden / "work.txt").exists() and "a repository with work of its own" in kept(result)[str(worktree)]


def test_a_recorded_folder_around_a_worktree_does_not_excuse_its_ignored_files(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (worktree / "result.db").write_text("ignored by git\n")
    assert record("prices", folder, "scratch")["changed"]  # the whole item folder, around the worktree
    result = clean()
    assert (worktree / "result.db").exists() and "files that git ignores, which --discard-ignored would delete: result.db" in kept(result)[str(worktree)]


def test_a_backup_that_was_renamed_only_in_its_case_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "Before.db"
    inner.write_text("a backup\n")
    record("prices", inner, "backup")
    inner.rename(scratch / "before.db")
    if not inner.exists():
        pytest.skip("this file system tells the two spellings apart")
    result = clean()
    assert (scratch / "before.db").read_text() == "a backup\n" and not (scratch / "prompt.txt").exists()
    assert kept(result)[str(scratch / "before.db")] == "a backup: the user's to delete"


def test_a_worktree_that_stays_for_something_in_it_keeps_everything_in_it(mac):
    """A repository leaves only whole: a recorded folder beside the kept one stays too."""
    folder, worktree, scratch, trial, backup = mac.item()
    (worktree / "result.db").write_text("ignored by git, and needed\n")
    call("keep", "prices", worktree / "result.db", "--because", "F3")
    sibling = worktree / "cache.db"
    sibling.mkdir()
    (sibling / "rows").write_text("x")
    record("prices", sibling, "trial-data")
    result = clean("prices", "--discard-ignored")
    assert (sibling / "rows").exists() and (worktree / "result.db").exists()
    assert kept(result)[str(worktree)].startswith(f"it contains {worktree / 'result.db'} (kept: F3)")
    assert f"it lies inside {worktree}, which is protected" in kept(result)[str(sibling)]


def test_a_second_record_for_a_path_that_was_renamed_only_in_its_case_is_refused(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = mac.live / "Before.db"
    inner.write_text("a backup\n")
    record("prices", inner, "backup")
    inner.rename(mac.live / "before.db")
    if not inner.exists():
        pytest.skip("this file system tells the two spellings apart")
    status, said = record("prices", mac.live / "before.db", "trial-data")
    assert status == 2 and "is recorded for this item as backup" in said
    status, said = record("dates", mac.live / "before.db", "trial-data")
    assert status == 2 and "is recorded for item prices as backup" in said
    clean()
    assert (mac.live / "before.db").read_text() == "a backup\n"


def test_two_records_that_are_one_path_now_delete_nothing(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    one = host_part.read_record("prices")
    twin = {**next(e for e in one["paths"] if e["kind"] == "backup"), "kind": "trial-data"}  # as an older version might have left it
    one["paths"].append(twin)
    host_part.write_record(one)
    result = clean()
    assert backup.read_text() == "the table before\n" and "two records name this path" in kept(result)[str(backup)]


def test_an_ignored_folder_where_another_disk_is_mounted_keeps_the_worktree(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    mounted = worktree / "mount.db"  # ignored by its name
    mounted.mkdir()
    (mounted / "theirs.txt").write_text("on another disk\n")
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if host_part.under(path, str(mounted)) else real(path))
    result = clean("prices", "--discard-ignored")
    assert (mounted / "theirs.txt").exists() and f"{mounted} inside it is it is on another file system" in kept(result)[str(worktree)]


def test_a_repository_that_git_cannot_read_is_never_taken_for_none(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    broken = scratch / "broken"
    (broken / "sub").mkdir(parents=True)
    (broken / ".git").write_text("gitdir: /nowhere/at/all\n")
    bare = scratch / "half.git"
    for name in ("objects", "refs"):
        (bare / name).mkdir(parents=True)
    (bare / "HEAD").write_text("not a ref\n")
    result = clean()
    assert (broken / "sub").exists() and (bare / "HEAD").exists() and not (scratch / "prompt.txt").exists()
    assert "a worktree of another repository" in kept(result)[str(broken)]  # a .git file: it stays, whatever it points at
    assert "it could not be looked at" in kept(result)[str(bare)]

    inside = broken / "sub"
    assert record("prices", inside, "trial-data")["changed"]
    again = clean()
    assert inside.exists()  # a folder inside something that looks like a repository and cannot be read


def test_a_record_of_another_item_waits_while_a_cleanup_holds_the_lock(mac):
    import fcntl
    import threading

    folder, worktree, scratch, trial, backup = mac.item()
    other = mac.live / "dates-backup.db"
    other.write_text("x")
    done = []
    with open(os.path.join(host_part.state_dir(), "cleanup.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        thread = threading.Thread(target=lambda: done.append(host_part.record("dates", str(other), "backup")))
        thread.start()
        time.sleep(0.5)
        assert not done  # the other item's record does not come between a judgment and a deletion
        fcntl.flock(lock, fcntl.LOCK_UN)
    thread.join()
    assert done and done[0]["changed"]


def test_a_backup_that_was_moved_and_recorded_again_is_protected_where_it_is_now(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    moved = scratch / "table.before.db"
    backup.rename(moved)
    said = record("prices", moved, "backup")
    assert said["changed"] and said["moved_from"] == str(backup) and "which the cleanup empties" in said["misplaced"]
    listed = [entry["path"] for entry in call("list", "prices")["items"][0]["paths"]]
    assert str(moved) in listed and str(backup) not in listed
    result = clean()
    assert moved.read_text() == "the table before\n" and not (scratch / "prompt.txt").exists()
    assert kept(result)[str(moved)] == "a backup: the user's to delete"


def test_a_stash_in_a_repository_without_a_work_tree_keeps_it(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    bare = scratch / "origin.git"
    git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(bare))
    assert str(scratch) in deleted(clean("prices", "--dry-run"))  # as it is, it holds nothing of its own
    git(bare, "update-ref", "refs/stash", git(bare, "rev-parse", "main"))
    result = clean()
    assert bare.exists() and "stashed changes (refs/stash)" in kept(result)[str(bare)]


def test_the_items_empty_folder_stays_while_a_process_sits_in_it_or_another_item_has_it_on_record(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    sitter = mac.process("import time; print('ready', flush=True); time.sleep(60)", cwd=folder)
    sitter.stdout.readline()
    result = clean()
    assert not worktree.exists() and not scratch.exists() and folder.exists()
    assert f"PID {sitter.pid} " in result["item_folder"]["kept_because"]
    sitter.kill()
    sitter.wait()
    time.sleep(0.3)
    assert record("dates", folder, "scratch")["changed"]
    again = clean()
    assert folder.exists() and f"item dates has {folder} on record" in again["item_folder"]["kept_because"]


def test_a_backup_and_a_kept_file_that_were_moved_stop_every_deletion_until_they_are_recorded_where_they_lie(mac):
    """Moved with the folder around them, or alone into a folder that is emptied: the cleanup does not search, it stops."""
    folder, worktree, scratch, trial, backup = mac.item()
    inner = trial / "table.before.db"
    inner.write_text("a backup inside the trial copy\n")
    record("prices", inner, "backup")
    (trial / "needed.db").write_text("F7 needs this\n")
    call("keep", "prices", trial / "needed.db", "--because", "F7")
    moved = mac.live / "prices_trial_moved"
    trial.rename(moved)
    backup.rename(scratch / "the-other-backup.db")  # and the item's other backup, alone, into the scratch folder

    first = clean()
    assert (moved / "copy.db").exists() and first["deleted"] == [] and (scratch / "prompt.txt").exists() and worktree.exists()
    assert BLOCKED in kept(first)[str(scratch)] and BLOCKED in kept(first)[str(worktree)]
    assert str(backup) in kept(first)[str(scratch)] and "record or keep it there" in kept(first)[str(scratch)]
    assert (scratch / "the-other-backup.db").read_text() == "the table before\n"

    # The backup that lies in the scratch folder keeps its record: forget refuses, and says where the backup is.
    status, said = call("forget", "prices", backup)
    assert status == 2 and "its thing lies at " + str(scratch / "the-other-backup.db") in said and "Record or keep it there" in said
    moved_record = record("prices", scratch / "the-other-backup.db", "backup")
    assert moved_record["moved_from"] == str(backup) and "misplaced" in moved_record

    # The folder's old record went with its old place, so nothing in the folder is the item's until it is recorded
    # where it lies now.  The backup and the kept file inside it are still on record at their old places, so still
    # nothing goes, and their records do not go either: they lie in a recorded folder.
    assert record("prices", moved, "trial-data")["changed"]
    still = clean()
    assert still["deleted"] == [] and (moved / "copy.db").exists() and BLOCKED in kept(still)[str(moved)]
    status, said = call("forget", "prices", inner)
    assert status == 2 and "its thing lies at " + str(moved / "table.before.db") in said
    status, said = call("keep", "prices", trial / "needed.db", "--no-longer")
    assert status == 2 and "its thing lies at " + str(moved / "needed.db") in said
    assert record("prices", moved / "table.before.db", "backup")["moved_from"] == str(inner)
    assert call("keep", "prices", moved / "needed.db", "--because", "F7")["changed"]
    second = clean()
    assert (moved / "table.before.db").read_text() == "a backup inside the trial copy\n"
    assert (moved / "needed.db").read_text() == "F7 needs this\n" and not (moved / "copy.db").exists()
    assert kept(second)[str(moved / "table.before.db")] == "a backup: the user's to delete"
    assert kept(second)[str(moved / "needed.db")] == "kept: F7"
    assert not (scratch / "prompt.txt").exists() and kept(second)[str(scratch / "the-other-backup.db")] == "a backup: the user's to delete"

    # A backup's record goes only when somebody takes it out.
    states = {entry["path"]: entry["state"] for entry in call("list", "prices")["items"][0]["paths"]}
    assert states[str(scratch / "the-other-backup.db")] == "there"
    status, said = call("forget", "prices", mac.live / "never-recorded")
    assert status == 2 and "is not on record for item prices" in said


def test_a_kept_folder_that_was_moved_and_recorded_anew_is_kept_again_where_it_lies(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    call("keep", "prices", trial, "--because", "F9 reads the whole copy")
    moved = mac.live / "prices_trial_moved"
    trial.rename(moved)
    clean()  # the trial copy's own record goes with its old place; the keep stays, and names the object
    assert record("prices", moved, "trial-data")["changed"]
    inner = moved / "part.db"
    inner.mkdir()
    (inner / "rows").write_text("x")
    assert record("prices", inner, "trial-data")["changed"]
    result = clean()
    assert (moved / "copy.db").exists() and (inner / "rows").exists() and (scratch / "prompt.txt").exists()
    assert BLOCKED in kept(result)[str(moved)] and "the kept path " + str(trial) in kept(result)[str(moved)]
    # Kept again where it lies: the mark follows the object, and the old place has none left.
    assert call("keep", "prices", moved, "--because", "F9 reads the whole copy")["changed"]
    assert [entry["path"] for entry in call("list", "prices")["items"][0]["kept"]] == [str(moved)]
    result = clean()
    assert (moved / "copy.db").exists() and (inner / "rows").exists() and not (scratch / "prompt.txt").exists()
    assert kept(result)[str(moved)] == "kept: F9 reads the whole copy"
    assert f"it lies inside {moved}, which is protected" in kept(result)[str(inner)]


def test_another_items_thing_that_was_moved_into_this_items_folder_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    theirs = mac.live / "dates_trial"
    theirs.mkdir()
    (theirs / "rows.db").write_text("the other item's rows\n")
    assert record("dates", theirs, "trial-data")["changed"]
    theirs.rename(scratch / "dates_trial")
    result = clean()
    assert (scratch / "dates_trial" / "rows.db").read_text() == "the other item's rows\n" and not (scratch / "prompt.txt").exists()
    assert "item dates recorded it as" in kept(result)[str(scratch / "dates_trial")]


def test_a_folder_that_cannot_be_read_is_not_searched_past(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    closed = scratch / "closed"
    closed.mkdir()
    backup.rename(closed / "table.before.db")  # the item's backup, moved where nobody can look
    closed.chmod(0)
    try:
        result = clean()
        # The backup is not at its place: nothing goes.  And its record is not forgotten either, because the backup
        # may be in the folder that cannot be read.
        assert closed.exists() and result["deleted"] == [] and (scratch / "prompt.txt").exists()
        assert BLOCKED in kept(result)[str(scratch)]
        status, said = call("forget", "prices", backup)
        assert status == 2 and "its thing lies at " + str(closed) in said
    finally:
        closed.chmod(0o755)
    assert (closed / "table.before.db").read_text() == "the table before\n"
    assert record("prices", closed / "table.before.db", "backup")["moved_from"] == str(backup)
    again = clean()  # recorded where it lies: it stays there, and the rest goes
    assert kept(again)[str(closed / "table.before.db")] == "a backup: the user's to delete" and not (scratch / "prompt.txt").exists()


def test_a_path_that_is_used_again_has_a_record_for_each_object(mac):
    """A kept file and a backup that were moved, and new ones at their old paths: all four stay, and nothing goes until each is settled."""
    folder, worktree, scratch, trial, backup = mac.item()
    kept_one = trial / "needed.db"
    kept_one.write_text("the first kept file\n")
    call("keep", "prices", kept_one, "--because", "F7")
    kept_one.rename(scratch / "needed-moved.db")
    kept_one.write_text("its replacement at the old path\n")
    assert "keep " + str(kept_one) + " --no-longer --kept-at " in call("keep", "prices", kept_one, "--because", "F8")["also_kept"]

    backup.rename(scratch / "backup-moved.db")
    backup.write_text("a second backup at the old path\n")
    second = record("prices", backup, "backup")  # a record of its own; the first backup's record stays, and is not settled
    assert second["changed"] and "Nothing is deleted on this machine until that record is settled" in second["also_on_record"]
    backup.rename(scratch / "second-backup-moved.db")

    files = (("needed-moved.db", "the first kept file\n"), ("backup-moved.db", "the table before\n"), ("second-backup-moved.db", "a second backup at the old path\n"))
    result = clean()
    assert result["deleted"] == [] and (scratch / "prompt.txt").exists() and BLOCKED in kept(result)[str(scratch)]
    for name, text in files:
        assert (scratch / name).read_text() == text, name

    # Each is recorded or kept where it lies: the record follows its object.
    assert call("keep", "prices", scratch / "needed-moved.db", "--because", "F7")["changed"]
    assert record("prices", scratch / "backup-moved.db", "backup")["moved_from"] == str(backup)
    assert record("prices", scratch / "second-backup-moved.db", "backup")["moved_from"] == str(backup)
    result = clean()
    for name, text in files:
        assert (scratch / name).read_text() == text, name
    assert kept_one.read_text() == "its replacement at the old path\n" and not (scratch / "prompt.txt").exists()
    assert not (trial / "copy.db").exists() and "kept: F8" in kept(result)[str(kept_one)]


def test_a_recorded_path_where_another_object_stands_is_recorded_again_only_after_forget(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    trial.rename(mac.live / "moved-away")
    trial.mkdir()
    (trial / "live.db").write_text("somebody put live data here\n")
    status, said = record("prices", trial, "trial-data")  # the routine call that "changes nothing" must not bless it
    assert status == 2 and "another object stands there now" in said and "forget" in said
    assert (trial / "live.db").exists() and str(trial) in kept(clean("prices", "--dry-run"))
    assert call("forget", "prices", trial)["kinds"] == ["trial-data"]
    clean()
    assert (trial / "live.db").exists()  # without a record nothing there is the item's to delete


def test_the_items_folder_stays_if_it_is_another_items_recorded_thing_that_was_moved_there(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    theirs = mac.live / "dates_scratch"
    theirs.mkdir()
    assert record("dates", theirs, "scratch")["changed"]
    clean()  # the item's folder is gone now
    assert not folder.exists()
    theirs.rename(folder)  # and the other item's empty folder is moved to that very place
    faults = host_part.folder_faults("prices")
    assert any("item dates recorded it as" in fault for fault in faults), faults


def test_a_restart_that_gives_the_disk_another_device_number_changes_nothing(mac):
    """The Mac numbers its disks anew at some starts: an object is known by its inode and the time it was made."""
    folder, worktree, scratch, trial, backup = mac.item()
    call("keep", "prices", scratch / "prompt.txt", "--because", "F2")
    one = host_part.read_record("prices")
    for entry in one["paths"] + one["kept"]:
        entry["dev"] += 3  # as if all of it had been recorded before the restart
    host_part.write_record(one)
    listed = call("list", "prices")["items"][0]
    assert {entry["state"] for entry in listed["paths"] + listed["kept"]} == {"there"}
    # A moved backup is still known as the recorded object, and a kept file too.
    backup.rename(scratch / "moved-backup.db")
    assert record("prices", scratch / "moved-backup.db", "backup")["moved_from"] == str(backup)
    (scratch / "prompt.txt").rename(trial / "moved-prompt.db")
    assert call("keep", "prices", trial / "moved-prompt.db", "--because", "F2")["changed"]
    assert [entry["path"] for entry in call("list", "prices")["items"][0]["kept"]] == [str(trial / "moved-prompt.db")]
    result = clean()
    assert (scratch / "moved-backup.db").read_text() == "the table before\n" and (trial / "moved-prompt.db").exists()
    assert str(worktree) in deleted(result) and not (trial / "copy.db").exists()


def test_a_file_that_was_saved_anew_at_its_path_and_then_moved_is_still_protected(mac):
    """Saving by writing a new file in its place gives the path a new object; the next call of the command notes it."""
    folder, worktree, scratch, trial, backup = mac.item()
    results = scratch / "results.db"
    results.write_text("first\n")
    call("keep", "prices", results, "--because", "F4")
    for path, text in ((results, "edited\n"), (backup, "the table before, saved again\n")):
        new = path.with_suffix(".new")
        new.write_text(text)
        os.replace(new, path)  # as an editor saves
    assert call("list", "prices")["items"][0]["kept"]  # any call that changes the record notes the new objects ...
    assert record("prices", scratch, "scratch") == {"recorded": str(scratch), "kind": "scratch", "changed": False}
    results.rename(scratch / "results-moved.db")
    backup.rename(scratch / "backup-moved.db")
    result = clean()
    assert (scratch / "results-moved.db").read_text() == "edited\n"
    assert (scratch / "backup-moved.db").read_text() == "the table before, saved again\n"


def test_a_backup_recorded_under_another_spelling_does_not_take_the_old_backups_record(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    shouted = backup.parent / backup.name.upper()
    backup.rename(scratch / "the-first-backup.db")
    shouted.write_text("a new backup at the old place, spelled otherwise\n")
    if not backup.exists():
        pytest.skip("this file system tells the two spellings apart")
    assert record("prices", shouted, "backup")["changed"] is not None
    result = clean()
    assert (scratch / "the-first-backup.db").read_text() == "the table before\n"
    assert shouted.read_text() == "a new backup at the old place, spelled otherwise\n"


def test_a_git_store_under_any_name_is_a_repository(mac):
    """A .git that was renamed or copied, or kept apart from its work tree, is not bare and is still a repository."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch, "work")
    commit(clone, "new.txt")
    (clone / ".git").rename(scratch / "saved-git")
    import shutil

    shutil.rmtree(clone)
    result = clean()
    assert (scratch / "saved-git" / "HEAD").exists() and not (scratch / "prompt.txt").exists()
    assert "it is the git store of a work tree that is elsewhere" in kept(result)[str(scratch / "saved-git")]


def test_work_in_a_submodule_of_a_clean_clone_keeps_the_clone(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    library = mac.home / "library"
    library.mkdir()
    git(library, "init", "--quiet", "--initial-branch", "main")
    commit(library, "lib.txt")
    clone = clone_in(mac, scratch)
    subprocess.run(
        ["git", "-C", str(clone), "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", str(library), "lib"],
        check=True, capture_output=True,
    )
    git(clone, "commit", "--quiet", "-m", "a submodule")
    git(mac.repo, "pull", "--quiet", str(clone), "main")  # the clone itself holds nothing that main lacks
    commit(clone / "lib", "work-in-the-submodule.txt")
    git(clone / "lib", "branch", "saved")
    git(clone / "lib", "reset", "--quiet", "--hard", "HEAD~1")  # the outer status is clean again
    assert git(clone, "status", "--porcelain") == ""
    result = clean()
    assert (clone / "lib" / "lib.txt").exists() and "inside it: " in kept(result)[str(clone)]


def test_a_backup_that_is_gone_keeps_everything_until_its_record_is_taken_out(mac):
    """Deleted by the user, or saved anew and moved where no search knows it: the command cannot tell which."""
    folder, worktree, scratch, trial, backup = mac.item()
    replacement = backup.with_suffix(".new")
    replacement.write_text("saved anew\n")
    os.replace(replacement, backup)  # another object at the backup's path, which no call of the command has seen
    backup.rename(scratch / "moved.db")
    result = clean()
    assert (scratch / "moved.db").read_text() == "saved anew\n" and result["deleted"] == [] and worktree.exists()
    assert BLOCKED in kept(result)[str(scratch)] and "forget" in kept(result)[str(scratch)]
    assert record("prices", scratch / "moved.db", "backup")["changed"]  # it is found, and recorded where it is
    assert call("forget", "prices", backup)["changed"]
    assert str(worktree) in deleted(clean()) and (scratch / "moved.db").exists()


# ---- round 8: the cleanup stops where it cannot know, and does not search


def saved_anew(path, text):
    """Save a file as an editor does: a new file in the old one's place, which is another object."""
    new = path.with_suffix(".new")
    new.write_text(text)
    os.replace(new, path)


def test_finding_an_older_backup_does_not_hide_that_a_newer_one_is_missing(mac):
    """Two backups recorded at one path; the first moved into scratch, the second saved anew and moved there too."""
    folder, worktree, scratch, trial, backup = mac.item()
    backup.rename(scratch / "first.db")
    backup.write_text("the second backup\n")
    assert record("prices", backup, "backup")["changed"]
    saved_anew(backup, "the second backup, saved anew\n")  # no call of the command has seen this object
    backup.rename(scratch / "second.db")
    result = clean()
    assert result["deleted"] == [] and BLOCKED in kept(result)[str(scratch)]
    assert (scratch / "first.db").read_text() == "the table before\n"
    assert (scratch / "second.db").read_text() == "the second backup, saved anew\n"
    # Recording the first where it lies settles the first only: the second still stops everything.
    assert record("prices", scratch / "first.db", "backup")["moved_from"] == str(backup)
    result = clean()
    assert result["deleted"] == [] and BLOCKED in kept(result)[str(scratch)] and (scratch / "second.db").exists()


def test_another_items_backup_that_is_not_at_its_place_stops_this_items_cleanup(mac):
    """Saved anew and moved into this item's scratch folder: no record knows the object, so nothing here is emptied."""
    folder, worktree, scratch, trial, backup = mac.item()
    theirs = mac.live / "dates.before.db"
    theirs.write_text("the other item's backup\n")
    assert record("dates", theirs, "backup")["changed"]
    saved_anew(theirs, "the other item's backup, saved anew\n")
    theirs.rename(scratch / "dates.before.db")
    result = clean()
    assert result["deleted"] == [] and worktree.exists() and (scratch / "prompt.txt").exists()
    assert BLOCKED in kept(result)[str(scratch)] and "item dates, the backup " + str(theirs) in kept(result)[str(scratch)]
    assert (scratch / "dates.before.db").read_text() == "the other item's backup, saved anew\n"
    # The other item records it where it lies; then this item's cleanup goes on, around it.
    assert record("dates", scratch / "dates.before.db", "backup")["changed"]
    assert call("forget", "dates", theirs)["changed"]
    result = clean()
    assert str(worktree) in deleted(result) and not (scratch / "prompt.txt").exists()
    assert (scratch / "dates.before.db").read_text() == "the other item's backup, saved anew\n"


def test_another_items_kept_path_that_is_not_at_its_place_stops_this_items_cleanup(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    theirs = mac.live / "dates_trial"
    theirs.mkdir()
    (theirs / "needed.db").write_text("F3 needs this\n")
    record("dates", theirs, "trial-data")
    call("keep", "dates", theirs / "needed.db", "--because", "F3")
    (theirs / "needed.db").unlink()
    result = clean()
    assert result["deleted"] == [] and "item dates, the kept path " + str(theirs / "needed.db") + " (gone)" in kept(result)[str(scratch)]
    assert call("keep", "dates", theirs / "needed.db", "--no-longer")["changed"]
    assert str(worktree) in deleted(clean())


def backups_on_record(item="prices"):
    return [(entry["recorded_at"], entry["state"]) for entry in call("list", item)["items"][0]["paths"] if entry["kind"] == "backup"]


def test_forget_takes_out_one_record_which_the_caller_names_where_a_path_has_several(mac):
    """A path that was used again: the first backup was deleted by the user, the second stands there."""
    folder, worktree, scratch, trial, backup = mac.item()
    backup.unlink()
    backup.write_text("the second backup\n")
    assert record("prices", backup, "backup")["changed"]
    (first, gone), (second, there) = backups_on_record()
    assert (gone, there) == ("another object than the one recorded", "there") and first != second
    status, said = call("forget", "prices", backup)
    assert status == 2 and "has 2 records" in said and first in said and second in said and "--recorded-at" in said
    status, said = call("forget", "prices", backup, "--recorded-at", "2026-01-01 00:00:00")
    assert status == 2 and "0 of them were made at" in said
    assert len(backups_on_record()) == 2
    assert call("forget", "prices", backup, "--recorded-at", first)["recorded_at"] == first
    assert backups_on_record() == [(second, "there")]
    result = clean()
    assert backup.read_text() == "the second backup\n" and str(worktree) in deleted(result)
    assert call("forget", "prices", backup)["recorded_at"] == second  # one record is left: nothing to name


def test_forgetting_the_backup_that_is_gone_leaves_the_record_of_the_other_that_nobody_can_find(mac):
    """The first was deleted; the second was saved anew and moved into scratch: neither is at the path or known anywhere."""
    folder, worktree, scratch, trial, backup = mac.item()
    backup.unlink()
    backup.write_text("the second backup\n")
    assert record("prices", backup, "backup")["changed"]
    saved_anew(backup, "the second backup, saved anew\n")
    backup.rename(scratch / "second.db")
    first, second = [made for made, _ in backups_on_record()]
    assert call("forget", "prices", backup)[0] == 2
    assert call("forget", "prices", backup, "--recorded-at", first)["changed"]
    result = clean()
    assert result["deleted"] == [] and BLOCKED in kept(result)[str(scratch)]
    assert (scratch / "second.db").read_text() == "the second backup, saved anew\n"


def test_forget_never_takes_the_record_of_a_backup_that_lies_in_a_recorded_folder(mac):
    """A path that was used again: the first backup was moved into scratch, the second was deleted by the user."""
    folder, worktree, scratch, trial, backup = mac.item()
    backup.rename(scratch / "first.db")
    backup.write_text("the second backup\n")
    assert record("prices", backup, "backup")["changed"]
    backup.unlink()
    first, second = [made for made, _ in backups_on_record()]
    status, said = call("forget", "prices", backup, "--recorded-at", first)
    assert status == 2 and "keeps this record" in said and str(scratch / "first.db") in said
    assert call("forget", "prices", backup, "--recorded-at", second)["changed"]
    # The first backup's record is still there, so the cleanup still stops, until the backup is recorded where it lies.
    result = clean()
    assert result["deleted"] == [] and BLOCKED in kept(result)[str(scratch)] and (scratch / "first.db").exists()
    assert record("prices", scratch / "first.db", "backup")["moved_from"] == str(backup)
    result = clean()
    assert (scratch / "first.db").read_text() == "the table before\n" and not (scratch / "prompt.txt").exists()


@pytest.mark.parametrize("how", ["record", "forget", "keep", "no longer"])
def test_no_call_takes_a_record_away_from_another_thing_that_stands_at_its_path_in_a_folder_that_goes(mac, how):
    """A recorded folder or a kept one was moved out of scratch, and somebody put other data at its old path."""
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "inner"
    inner.mkdir()
    if how in ("record", "forget"):
        record("prices", inner, "trial-data")
    else:
        call("keep", "prices", inner, "--because", "F7")
    moved = trial / "inner-moved" if how == "keep" else mac.live / "inner-moved"
    inner.rename(moved)
    inner.mkdir()
    (inner / "other.db").write_text("nobody has said that this may go\n")
    status, said = {
        "record": lambda: record("prices", moved, "trial-data"),
        "forget": lambda: call("forget", "prices", inner),
        "keep": lambda: call("keep", "prices", moved, "--because", "F7"),
        "no longer": lambda: call("keep", "prices", inner, "--no-longer"),
    }[how]()
    assert status == 2 and "something else stands at " + str(inner) in said and "mark it first" in said
    clean()
    assert (inner / "other.db").exists()
    # Marked, as the refusal says, it has a record of its own, and the call goes through.
    assert call("keep", "prices", inner, "--because", "F8")["changed"]
    if how == "record":
        assert record("prices", moved, "trial-data")["moved_from"] == str(inner)
    elif how == "forget":
        assert call("forget", "prices", inner)["changed"]
    elif how == "keep":
        assert call("keep", "prices", moved, "--because", "F7")["moved_from"] == str(inner)
    else:
        first = call("list", "prices")["items"][0]["kept"][0]["at"]
        assert call("keep", "prices", inner, "--no-longer", "--kept-at", first)["changed"]
    result = clean()
    assert (inner / "other.db").exists() and kept(result)[str(inner)] == "kept: F8" and not (scratch / "prompt.txt").exists()


def test_a_kept_file_that_was_moved_into_another_items_folder_is_kept_there(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    needed = scratch / "needed.db"
    needed.write_text("F7 needs this\n")
    call("keep", "prices", needed, "--because", "F7")
    theirs = mac.item("dates")[2]
    needed.rename(theirs / "needed.db")
    assert clean("dates")["deleted"] == [] and call("keep", "prices", needed, "--no-longer")[0] == 2
    assert call("keep", "prices", theirs / "needed.db", "--because", "F7")["moved_from"] == str(needed)
    result = clean("dates")
    assert (theirs / "needed.db").read_text() == "F7 needs this\n" and not (theirs / "prompt.txt").exists()
    assert "kept by item prices: F7" in kept(result)[str(theirs / "needed.db")]
    # Moved to where no cleanup deletes: keep says so, and names the way to settle the old mark.
    (theirs / "needed.db").rename(mac.live / "needed.db")
    status, said = call("keep", "prices", mac.live / "needed.db", "--because", "F7")
    assert status == 2 and "nothing would delete it there" in said and "--no-longer" in said
    assert call("keep", "prices", theirs / "needed.db", "--no-longer")["changed"]
    assert str(worktree) in deleted(clean())


def test_a_backup_whose_spelling_cannot_be_read_stops_the_cleanup(mac):
    """Renamed only in its case, and closed to reading: its name in the folder is not the recorded one, and cannot be told."""
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "table.db"
    inner.write_text("a backup in the scratch folder\n")
    record("prices", inner, "backup")
    if not (scratch / "TABLE.db").exists():
        pytest.skip("this file system tells the two spellings apart")
    inner.rename(scratch / "TABLE.db")
    inner.chmod(0)
    try:
        status, said = clean()
        assert status == 6 and "how the file system spells" in said
    finally:
        inner.chmod(0o644)
    assert (scratch / "TABLE.db").read_text() == "a backup in the scratch folder\n" and (scratch / "prompt.txt").exists()
    clean()
    assert (scratch / "TABLE.db").exists() and not (scratch / "prompt.txt").exists()


def test_a_backup_that_is_moved_during_the_second_look_is_still_missed_right_before_the_deletion(mac, monkeypatch):
    """The scratch folder's own second look has seen every backup at its place; one is moved while that look asks git."""
    folder, worktree, scratch, trial, backup = mac.item()
    look, repositories_in, judging = host_part.look, host_part.repositories_in, []

    def noting(item, *arguments, only=None, **options):
        judging.append(only)
        return look(item, *arguments, only=only, **options)

    def slow(top, refs, own=None):
        if judging[-1] == str(scratch) and backup.exists():
            backup.rename(scratch / "moved-meanwhile.db")
        return repositories_in(top, refs, own)

    monkeypatch.setattr(host_part, "look", noting)
    monkeypatch.setattr(host_part, "repositories_in", slow)
    result = clean()
    assert (scratch / "moved-meanwhile.db").read_text() == "the table before\n"
    assert "is not at its place any more" in kept(result)[str(scratch)] and str(backup) in kept(result)[str(scratch)]


def test_a_hosts_checkout_is_looked_at_once_more_after_its_last_look(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    guard = {"item": "prices", "path": str(scratch), **{key: host_part.identity(str(scratch))[key] for key in ("dev", "ino", "born")}}
    monkeypatch.setattr(host_part, "look", lambda *arguments, **options: {"paths": [{"action": "remove checkout"}]})
    assert host_part.guard_faults(guard) == []
    backup.rename(scratch / "moved-meanwhile.db")
    assert "is not at its place any more" in host_part.guard_faults(guard)[0]


def test_no_branch_is_deleted_while_the_cleanup_is_stopped(mac):
    """The folder is on another item's branch by now; the item's own merged branch would be deleted, and the record handed over."""
    folder, worktree, scratch, trial, backup = mac.item()
    git(worktree, "switch", "--quiet", "-c", "roadmap/other")
    lost = backup.read_text()
    backup.unlink()
    result = clean()
    assert "roadmap/prices" in git(mac.repo, "branch", "--list", "roadmap/prices") and result["deleted"] == []
    assert str(worktree) in [entry["path"] for entry in call("list", "prices")["items"][0]["paths"]]
    assert lost and call("forget", "prices", backup)["changed"]
    clean()
    assert git(mac.repo, "branch", "--list", "roadmap/prices") == ""


def test_keep_no_longer_never_takes_the_mark_of_a_kept_file_that_lies_in_a_recorded_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    needed = scratch / "needed.db"
    needed.write_text("F7 needs this\n")
    call("keep", "prices", needed, "--because", "F7")
    needed.rename(trial / "needed-moved.db")
    status, said = call("keep", "prices", needed, "--no-longer")
    assert status == 2 and "keeps this record" in said and str(trial / "needed-moved.db") in said
    result = clean()
    assert result["deleted"] == [] and (trial / "needed-moved.db").read_text() == "F7 needs this\n"


class Seen:
    """What os.lstat gives on Linux: no time of making."""
    st_ino = 7


def test_on_linux_the_time_an_object_was_made_is_read_with_its_fraction(monkeypatch):
    asked = []

    def stat(argv, **options):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=answers.pop(0), stderr="")

    monkeypatch.setattr(host_part.subprocess, "run", stat)
    answers = ["1783562499.792000000\n", "1783562499.792000001\n", "0.000000000\n", "?\n"]
    first, second = host_part.born("/x", Seen()), host_part.born("/x", Seen())
    assert asked[0][:3] == ["stat", "-c", "%.9W"] and first == "1783562499.792000000" and second != first
    assert host_part.born("/x", Seen()) is None and host_part.born("/x", Seen()) is None  # not known, and not readable
    # An inode number that was handed out again within the same second is another object.
    assert host_part.same_object({"dev": 1, "ino": 7, "born": first}, {"dev": 1, "ino": 7, "born": second}) is False
    assert host_part.same_object({"dev": 1, "ino": 7, "born": first}, {"dev": 9, "ino": 7, "born": first}) is True


def test_an_object_whose_time_of_making_cannot_be_read_now_is_not_deleted_and_is_still_protected(mac, monkeypatch):
    """The record knows when the object was made; the question for it fails now.  That is not a yes for a deletion."""
    assert host_part.same_object({"dev": 1, "ino": 7, "born": 5.0}, {"dev": 1, "ino": 7, "born": None}) is None
    assert host_part.same_object({"dev": 1, "ino": 7, "born": None}, {"dev": 1, "ino": 7, "born": 5.0}) is None
    assert host_part.same_object({"dev": 1, "ino": 7, "born": None}, {"dev": 1, "ino": 7, "born": None}) is True
    folder, worktree, scratch, trial, backup = mac.item()
    real = host_part.born
    monkeypatch.setattr(host_part, "born", lambda path, seen: None if str(path) == str(trial) else real(path, seen))
    result = clean()
    assert (trial / "copy.db").exists() and "not known to be the recorded object" in kept(result)[str(trial)]
    assert str(worktree) in deleted(result)  # the rest is known, and goes
    # For a protection it counts as a yes: a backup that was moved, and whose time cannot be read where it lies.
    folder, worktree, scratch, trial, backup = mac.item("dates")
    moved = scratch / "moved.db"
    backup.rename(moved)
    monkeypatch.setattr(host_part, "born", lambda path, seen: None if str(path) == str(moved) else real(path, seen))
    its_record = [entry for entry in host_part.read_record("dates")["paths"] if entry["kind"] == "backup"][0]
    assert host_part.lies_now(its_record, [host_part.read_record("dates")]) == [str(moved)]
    status, said = call("forget", "dates", backup)
    assert status == 2 and "its thing lies at " + str(moved) in said
    assert clean("dates")["deleted"] == [] and moved.exists()


def with_a_submodule(mac, clone):
    library = mac.home / "library"
    library.mkdir()
    git(library, "init", "--quiet", "--initial-branch", "main")
    commit(library, "lib.txt")
    subprocess.run(
        ["git", "-C", str(clone), "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", str(library), "lib"],
        check=True, capture_output=True,
    )
    git(clone, "commit", "--quiet", "-m", "a submodule")


def test_a_clone_whose_submodule_was_emptied_still_has_the_submodules_repository_and_stays(mac):
    """git submodule deinit leaves the submodule's repository in .git/modules, with its branches and stashes."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch)
    with_a_submodule(mac, clone)
    commit(clone / "lib", "work-in-the-submodule.txt")
    git(clone / "lib", "branch", "saved")
    git(clone / "lib", "reset", "--quiet", "--hard", "HEAD~1")
    git(clone, "submodule", "deinit", "--quiet", "--force", "lib")
    git(clone, "rm", "--quiet", "-f", "lib")
    git(clone, "rm", "--quiet", "-f", ".gitmodules")
    git(clone, "commit", "--quiet", "-m", "the submodule is gone")
    git(mac.repo, "pull", "--quiet", str(clone), "main")  # the clone itself holds nothing that main lacks
    assert git(clone, "status", "--porcelain") == "" and not (clone / ".gitmodules").exists() and not (clone / "lib").exists()
    result = clean()
    assert (clone / ".git" / "modules" / "lib" / "HEAD").exists() and not (scratch / "prompt.txt").exists()
    assert "it has submodules (lib), which the cleanup does not judge" in kept(result)[str(clone)]


def test_a_worktree_with_a_submodule_is_not_removed(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    with_a_submodule(mac, worktree)
    git(mac.repo, "merge", "--quiet", "--ff-only", "roadmap/prices")
    result = clean()
    assert worktree.exists() and "it has submodules" in kept(result)[str(worktree)]


def test_a_path_that_cannot_be_looked_at_now_is_not_gone(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    real = os.lstat

    def no_access(path, *arguments, **options):
        if str(path) == str(backup):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *arguments, **options)

    monkeypatch.setattr(host_part.os, "lstat", no_access)
    result = clean()
    assert "it is not to be looked at now" in kept(result)[str(backup)]
    assert result["deleted"] == [] and BLOCKED in kept(result)[str(scratch)]  # and with it, everything else
    monkeypatch.setattr(host_part.os, "lstat", real)
    assert "backup" in [entry["kind"] for entry in call("list", "prices")["items"][0]["paths"]]  # its record stayed
    again = clean()
    assert backup.exists() and kept(again)[str(backup)] == "a backup: the user's to delete" and str(worktree) in deleted(again)


def test_the_items_folder_in_another_spelling_is_the_same_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    shouted = folder.parent / "PRICES"
    if not shouted.exists():
        pytest.skip("this file system tells the two spellings apart")
    assert record("dates", shouted, "scratch")["recorded"] == str(folder)
    result = clean()
    # Everything of "prices" lies inside a folder that "dates" has on record, however it is spelled: nothing goes.
    assert folder.exists() and scratch.exists() and worktree.exists()
    assert f"it lies inside {folder}, which is protected (item dates has recorded it)" in kept(result)[str(scratch)]


# ---- the command


def test_the_text_says_what_was_deleted_and_what_stays_with_sizes(mac, capsys):
    folder, worktree, scratch, trial, backup = mac.item()
    assert item_cleanup.main(["clean", "prices", "--dry-run", "--text"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("dry run, nothing is deleted: item prices\nwould delete 3 path(s), ")
    assert f"  backup     {backup}  " in out and ": a backup: the user's to delete" in out
    assert item_cleanup.main(["list", "--text"]) == 0
    assert f"  worktree   {worktree}  there  on roadmap/prices" in capsys.readouterr().out
    assert item_cleanup.main(["keep", "prices", str(mac.home / "nowhere"), "--because", "x"]) == 2
    assert "does not exist" in capsys.readouterr().err


# ---- on a host


@pytest.fixture
def hosted(box, tmp_path, monkeypatch):
    """This machine's repository, and an item whose checkout, scratch folder, trial copy and backup are on the host."""
    monkeypatch.delenv("AGENTS_STATE_DIR", raising=False)
    monkeypatch.setitem(host_part.ENVIRONMENT, "GIT_CONFIG_GLOBAL", os.devnull)
    repo = tmp_path / "mac" / "package"
    repo.mkdir(parents=True)
    git(repo, "init", "--quiet", "--initial-branch", "main")
    (repo / ".gitignore").write_text("*.db\n__pycache__/\n")
    git(repo, "add", ".gitignore")
    commit(repo, "one")
    assert remote_worktree.main(["create", "prices", "--repo", str(repo), "--branch", "roadmap/prices", "--remote-host", "oci-box"]) == 0
    folder = box / "worktrees" / "prices"
    checkout, scratch = folder / "package", folder / "scratch"
    scratch.mkdir()
    (scratch / "prompt.txt").write_text("x")
    (box / "data").mkdir()
    trial, backup = box / "data" / "trial", box / "data" / "table.before.db"
    trial.mkdir()
    (trial / "copy.db").write_text("rows")
    backup.write_text("before")
    on_host = ["--remote-host", "oci-box"]
    for path, kind, more in (
        (checkout, "checkout", ["--repo", str(repo), "--branch", "roadmap/prices"]), (scratch, "scratch", []),
        (trial, "trial-data", []), (backup, "backup", []),
    ):
        assert record("prices", path, kind, *more, *on_host)["changed"]
    # The worker commits, and this machine fetches and merges it.
    commit(checkout, "two")
    assert remote_worktree.main(["fetch", "prices", "--repo", str(repo), "--branch", "roadmap/prices", "--remote-host", "oci-box"]) == 0
    git(repo, "merge", "--quiet", "--ff-only", "roadmap/prices")
    return repo, folder, checkout, scratch, trial, backup


def test_one_command_cleans_an_item_on_a_host(hosted, capsys):
    repo, folder, checkout, scratch, trial, backup = hosted
    capsys.readouterr()
    dry = clean("prices", "--remote-host", "oci-box", "--dry-run")
    assert set(deleted(dry)) == {str(checkout), str(scratch), str(trial)} and checkout.exists() and scratch.exists()
    result = clean("prices", "--remote-host", "oci-box")
    assert result["host"] == "oci-box" and set(deleted(result)) == {str(checkout), str(scratch), str(trial)}
    assert kept(result) == {str(backup): "a backup: the user's to delete"}
    assert not folder.exists() and backup.read_text() == "before"
    assert "roadmap/prices" not in git(repo, "branch")
    assert call("list", "prices", "--remote-host", "oci-box")["items"][0]["paths"] == [
        {"path": str(backup), "kind": "backup", "recorded_at": call("list", "prices", "--remote-host", "oci-box")["items"][0]["paths"][0]["recorded_at"], "state": "there"},
    ]


def test_a_checkout_with_work_that_this_machine_lacks_stays_and_the_rest_goes(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    commit(checkout, "three")
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "three").exists() and "is not in main" in kept(result)[str(checkout)]
    assert not scratch.exists() and not trial.exists()


def test_a_backup_or_a_kept_file_inside_a_checkout_keeps_it(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    (checkout / "result.db").write_text("ignored by git")
    assert call("keep", "prices", checkout / "result.db", "--because", "F5", "--remote-host", "oci-box")["changed"]
    result = clean("prices", "--remote-host", "oci-box", "--discard-ignored")
    assert (checkout / "result.db").exists() and "it contains" in kept(result)[str(checkout)] and "kept: F5" in kept(result)[str(checkout)]


def test_the_checkouts_removal_holds_the_items_lock_from_its_last_look_to_the_deletion(hosted, box, monkeypatch):
    """A keep or a record waits for the removal, and the removal for them: none can come between the look and the deletion."""
    import fcntl
    import threading

    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script
    waited = []

    def hold_the_lock_first(host, action, *arguments, **options):
        if action != "delete":
            return script(host, action, *arguments, **options)
        with open(box / ".local/state/agents/item_cleanup/cleanup.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            threading.Timer(1.5, lambda: fcntl.flock(lock, fcntl.LOCK_UN)).start()
            started = time.monotonic()
            result = script(host, action, *arguments, **options)
            waited.append((time.monotonic() - started, checkout.exists()))
            return result

    monkeypatch.setattr(remote_worktree, "_host_script", hold_the_lock_first)
    result = clean("prices", "--remote-host", "oci-box")
    assert waited and waited[0][0] >= 1.4 and str(checkout) in deleted(result)


def test_a_file_written_into_the_checkout_while_its_removal_waits_for_the_lock_stops_it(hosted, box, monkeypatch):
    """What git says of the checkout is asked once more under the lock."""
    import fcntl
    import threading

    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script

    def write_while_it_waits(host, action, *arguments, **options):
        if action != "delete":
            return script(host, action, *arguments, **options)
        with open(box / ".local/state/agents/item_cleanup/cleanup.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)

            def write_and_release():
                (checkout / "late.txt").write_text("written while the removal waited\n")
                fcntl.flock(lock, fcntl.LOCK_UN)

            threading.Timer(1.0, write_and_release).start()
            return script(host, action, *arguments, **options)

    monkeypatch.setattr(remote_worktree, "_host_script", write_while_it_waits)
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "late.txt").exists() and "changed during the check" in kept(result)[str(checkout)]


def test_a_folder_with_tracked_files_inside_a_checkout_is_not_deleted_before_the_checkout_is_judged(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    inner = checkout / "fixtures"
    inner.mkdir()
    (inner / "rows.txt").write_text("x")
    git(checkout, "add", "fixtures/rows.txt")
    assert record("prices", inner, "trial-data", "--remote-host", "oci-box")["changed"]
    result = clean("prices", "--remote-host", "oci-box")
    assert (inner / "rows.txt").exists() and "file(s) in it that git tracks" in kept(result)[str(inner)]
    assert checkout.exists()


def test_a_clone_with_work_inside_a_checkouts_cache_folder_keeps_it(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    hidden = checkout / "__pycache__" / "clone"
    hidden.mkdir(parents=True)
    git(hidden, "init", "--quiet", "--initial-branch", "main")
    commit(hidden, "work.txt")
    result = clean("prices", "--remote-host", "oci-box")
    assert (hidden / "work.txt").exists() and "a repository with work of its own" in kept(result)[str(checkout)]


def test_a_checkout_that_was_removed_and_made_again_is_not_the_one_that_was_judged(hosted, box, monkeypatch):
    """The guard names the object, not only the path: a new checkout at the same path does not go by an old judgment."""
    repo, folder, checkout, scratch, trial, backup = hosted
    remove = remote_worktree.remove
    replaced = []

    def replace_first(host, repository, item, branch, main_branch, discard_ignored, guard=None, dry_run=False):
        if not replaced:
            old = box / "worktrees" / "prices" / "old-package"
            checkout.rename(old)
            subprocess.run(["cp", "-R", str(old), str(checkout)], check=True)  # the same contents, another object
            replaced.append(old)
        return remove(host, repository, item, branch, main_branch, discard_ignored, guard=guard, dry_run=dry_run)

    monkeypatch.setattr(remote_worktree, "remove", replace_first)
    result = clean("prices", "--remote-host", "oci-box")
    assert replaced and (checkout / "two").exists()
    assert "not, for certain, the object that the cleanup judged" in kept(result)[str(checkout)]


def second_checkout(hosted, box, tmp_path):
    """A second repository of the same item on the host, as for a package that the item imports."""
    library = tmp_path / "mac" / "library"
    library.mkdir()
    git(library, "init", "--quiet", "--initial-branch", "main")
    commit(library, "lib")
    assert remote_worktree.main(["create", "prices", "--repo", str(library), "--branch", "roadmap/prices-lib", "--remote-host", "oci-box"]) == 0
    there = box / "worktrees" / "prices" / "library"
    assert record("prices", there, "checkout", "--repo", library, "--branch", "roadmap/prices-lib", "--remote-host", "oci-box")["changed"]
    return library, there


def test_each_checkout_of_an_item_is_removed_by_its_own_record(hosted, box, tmp_path):
    repo, folder, checkout, scratch, trial, backup = hosted
    library, there = second_checkout(hosted, box, tmp_path)
    commit(checkout, "three")  # the package has work that this machine lacks; the library has none
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "three").exists() and "is not in main" in kept(result)[str(checkout)]
    assert not there.exists() and str(there) in deleted(result)
    assert "roadmap/prices-lib" not in git(library, "branch") and "roadmap/prices" in git(repo, "branch")


def test_a_removal_of_another_path_than_the_one_judged_is_refused(hosted, box, tmp_path, capsys):
    repo, folder, checkout, scratch, trial, backup = hosted
    library, there = second_checkout(hosted, box, tmp_path)
    guard = {"item": "prices", "path": str(there)}  # the cleanup's judgment of the library
    with pytest.raises(Exception, match="the cleanup judged .*library, and this removal is of .*package"):
        remote_worktree.remove("oci-box", repo, "prices", "roadmap/prices", "main", False, guard=guard)
    assert (checkout / "two").exists() and there.exists()


def test_a_clone_with_work_among_a_checkouts_ignored_files_keeps_it_also_when_they_may_go(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    hidden = checkout / "trial.db"
    hidden.mkdir()
    git(hidden, "init", "--quiet", "--initial-branch", "main")
    commit(hidden, "work.txt")
    result = clean("prices", "--remote-host", "oci-box", "--discard-ignored")
    assert (hidden / "work.txt").exists() and "a repository with work of its own" in kept(result)[str(checkout)]


def test_a_checkout_that_had_a_submodule_is_not_removed(hosted):
    """What git submodule deinit leaves in the checkout's git folder: a repository that nobody has judged."""
    repo, folder, checkout, scratch, trial, backup = hosted
    left = checkout / ".git" / "modules" / "lib"
    left.mkdir(parents=True)
    (left / "HEAD").write_text("ref: refs/heads/saved\n")
    result = clean("prices", "--remote-host", "oci-box")
    assert left.exists() and "it has submodules (lib), which the cleanup does not judge" in kept(result)[str(checkout)]
    assert not (scratch / "prompt.txt").exists()  # the rest of the item goes


def test_another_items_backup_that_is_not_at_its_place_stops_the_removal_of_a_checkout(hosted):
    repo, folder, checkout, scratch, trial, backup = hosted
    theirs = trial.parent / "dates.before.db"
    theirs.write_text("the other item's backup\n")
    assert record("dates", theirs, "backup", "--remote-host", "oci-box")["changed"]
    theirs.rename(checkout / "dates.before.db")  # git ignores *.db there
    result = clean("prices", "--remote-host", "oci-box", "--discard-ignored")
    assert (checkout / "dates.before.db").read_text() == "the other item's backup\n" and (scratch / "prompt.txt").exists()
    assert BLOCKED in kept(result)[str(checkout)] and result["deleted"] == []


def test_a_process_that_opens_the_checkout_between_the_two_stages_stops_its_removal(hosted, monkeypatch):
    """The real removal function: its last look on the host is the cleanup's own."""
    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script
    started = []

    def open_first(host, action, *arguments, **options):
        if action == "delete":
            code = "import time; print('ready', flush=True); time.sleep(60)"
            process = subprocess.Popen([sys.executable, "-c", code], cwd=checkout, stdout=subprocess.PIPE, text=True)
            process.stdout.readline()
            started.append(process)
        return script(host, action, *arguments, **options)

    monkeypatch.setattr(remote_worktree, "_host_script", open_first)
    try:
        result = clean("prices", "--remote-host", "oci-box")
    finally:
        for process in started:
            process.kill()
            process.wait()
    assert started and (checkout / "two").exists()
    assert "must stay: in use: PID" in kept(result)[str(checkout)]
    assert "roadmap/prices" in git(repo, "branch")
