"""The cleanup of what an item made, on folders below pytest's own temporary folder and with a home of its own.

Most tests are about what must stay.  Processes are real ones, started here; herdr is a stand-in.
"""

import json
import os
import pathlib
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


@pytest.fixture(autouse=True)
def no_real_records(tmp_path, monkeypatch):
    """No test of this file reads or writes the records of the machine that it runs on."""
    monkeypatch.setenv("AGENTS_STATE_DIR", str(tmp_path / "this-machines-state"))
    yield
    assert not host_part.state_dir().startswith(os.path.join(os.path.expanduser("~" + os.environ.get("USER", "")), ".local")), "a test used the real records"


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


BLOCKED = "nothing is deleted on this machine while something on record is not at its place"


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
    assert worktree.exists() and f"{clone}: a repository with work of its own" in kept(result)[str(worktree)]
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


def test_a_folder_that_is_swapped_while_it_is_looked_at_stays(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    walk = host_part.repositories_in
    swapped = []

    def swap_then_walk(top, refs, itself=True):
        found = walk(top, refs, itself)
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


def test_an_ignored_folder_where_another_disk_is_mounted_keeps_the_worktree(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    mounted = worktree / "mount.db"  # ignored by its name
    mounted.mkdir()
    (mounted / "theirs.txt").write_text("on another disk\n")
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if host_part.under(path, str(mounted)) else real(path))
    result = clean("prices", "--discard-ignored")
    assert (mounted / "theirs.txt").exists() and f"{mounted} in it is on another file system" in kept(result)[str(worktree)]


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


# ---- round 8: the cleanup stops where it cannot know, and does not search


def saved_anew(path, text):
    """Save a file as an editor does: a new file in the old one's place, which is another object."""
    new = path.with_suffix(".new")
    new.write_text(text)
    os.replace(new, path)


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
    assert (scratch / "first.db").read_text() == "the table before\n" and "a backup of item prices" in kept(result)[str(scratch)] and str(worktree) in deleted(result)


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


# ---- a folder goes whole or stays whole: each reason by itself


def tree_of(*tops):
    """Everything in some folders: names, and what is in the files."""
    return {str(p): p.read_bytes() if p.is_file() and not p.is_symlink() else None for top in tops for p in [top, *sorted(top.rglob("*"))]}


def stays_whole(mac, change, reason, undo=None, item="prices", kind="scratch", options=()):
    """One thing in one of the item's folders keeps that folder whole, and nothing else; without the thing it goes."""
    folder, worktree, scratch, trial, backup = mac.item(item)
    top = {"scratch": scratch, "worktree": worktree}[kind]
    change(mac, top)
    before = tree_of(top)
    result = clean(item, *options)
    assert tree_of(top) == before
    assert reason in kept(result)[str(top)], kept(result)[str(top)]
    assert str(trial) in deleted(result) and str(scratch if kind == "worktree" else worktree) in deleted(result)
    assert backup.exists()
    if undo is not None:
        undo(mac, top)
        assert str(top) in deleted(clean(item, *options)) and not top.exists()


def test_a_kept_file_deep_in_the_scratch_folder_keeps_all_of_it(mac):
    def change(mac, scratch):
        (scratch / "a" / "b").mkdir(parents=True)
        (scratch / "a" / "b" / "result.txt").write_text("F12 needs this\n")
        assert call("keep", "prices", scratch / "a" / "b", "--because", "F12 reads it")["changed"]

    stays_whole(
        mac, change, f"in it is {mac.home}/worktrees/prices/scratch/a/b: kept by item prices: F12 reads it",
        lambda mac, scratch: call("keep", "prices", scratch / "a" / "b", "--no-longer"),
    )


def test_a_backup_in_the_scratch_folder_is_called_misplaced_and_keeps_all_of_it_until_it_is_moved_out(mac):
    def change(mac, scratch):
        (scratch / "Old.db").write_text("a backup\n")
        said = record("prices", scratch / "Old.db", "backup")
        assert said["changed"] and "That folder stays as long as the backup is in it" in said["misplaced"]

    def undo(mac, scratch):
        (scratch / "Old.db").rename(mac.live / "Old.db")
        assert record("prices", mac.live / "Old.db", "backup")["moved_from"] == str(scratch / "Old.db")

    stays_whole(mac, change, "Old.db: a backup of item prices, the user's to delete", undo)
    assert (mac.live / "Old.db").read_text() == "a backup\n"


def test_a_backup_renamed_only_in_its_case_still_keeps_the_folder(mac):
    def change(mac, scratch):
        (scratch / "Old.db").write_text("a backup\n")
        record("prices", scratch / "Old.db", "backup")
        (scratch / "Old.db").rename(scratch / "OLD.db")
        if not (scratch / "Old.db").exists():
            pytest.skip("this file system tells the two spellings apart")

    stays_whole(mac, change, "a backup of item prices")


@pytest.mark.parametrize("discard", [[], ["--discard-ignored"]])
def test_a_kept_file_in_the_worktree_keeps_the_worktree_and_its_branch(mac, discard):
    def change(mac, worktree):
        (worktree / "result.db").write_text("ignored by git, and needed\n")
        call("keep", "prices", worktree / "result.db", "--because", "F3")

    stays_whole(mac, change, "result.db: kept by item prices: F3", kind="worktree", options=discard)
    assert "roadmap/prices" in git(mac.repo, "branch")


def test_a_folder_on_another_file_system_and_one_that_cannot_be_read(mac, monkeypatch):
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if str(path).endswith("/mounted") else real(path))

    def mount(mac, scratch):
        (scratch / "mounted").mkdir()
        (scratch / "mounted" / "theirs.txt").write_text("on another disk\n")

    stays_whole(mac, mount, "in it is on another file system")
    folder, worktree, scratch, trial, backup = mac.item("dates")
    closed = scratch / "closed"
    closed.mkdir()
    closed.chmod(0)
    try:
        result = clean("dates")
        assert (scratch / "prompt.txt").exists() and "could not be read, so what is in it is not known" in kept(result)[str(scratch)]
        assert str(trial) in deleted(result)
    finally:
        closed.chmod(0o755)
    assert str(scratch) in deleted(clean("dates"))


REPOSITORIES = {
    "a changed file": "1 file(s) changed or unknown to git", "an unknown file": "1 file(s) changed or unknown to git",
    "a commit that is in no main": "not in any main: ", "a commit pushed only to a branch of a remote": "not in any main: ",
    "a detached HEAD": "not in any main: ", "a tag": "refs/tags/kept", "a stash": "stashed changes",
    "a worktree of its own": "worktrees of its own", "a bare repository with a commit": "not in any main: ",
    "a bare repository with a stash": "stashed changes", "notes": "refs/notes/commits", "a ref of another name": "refs/saved/one",
    "a copy of a branch that its source has no more": "refs/remotes/origin/feature",
    "a rebase that is not finished": "a git operation in it is not finished", "a merge that is not finished": "a git operation in it is not finished",
    "a change that git was told not to report": "git was told not to report changes to 1 file(s) in it",
    "a file left out of the work tree": "git was told not to report changes to 1 file(s) in it",
    "a submodule with work": "it has submodules", "a submodule that was emptied": "it has submodules (lib)",
    "a git store under another name": "it is the git store of a work tree that is elsewhere",
    "a linked worktree": "it is a worktree of another repository", "a .git file that leads nowhere": "it is a worktree of another repository",
    "a store that git cannot read": "it could not be looked at", "a repository in a folder that a clone ignores": "cache.db: a repository with work of its own",
    "a clone inside a bare repository": "hidden: a repository with work of its own", "a clone inside a clone's store": "hidden: a repository with work of its own",
    "a .git folder that is none": "it could not be looked at",
    "a bare repository with staged work": "it has an index, though it is bare",
    "a clone whose store names another one": "answers for",
    "a .git in another spelling": "its .git is spelled otherwise", "a store in another spelling": "it looks like a git store with names in another spelling",
    "a repository whose files are in a folder with almost its name": "for the files of the repository in",
    "a repository whose files are in a folder with its name and a carriage return": "for the files of the repository in",
    "a repository whose files are elsewhere": "for the files of the repository in", "a commit replaced by a merged one": "not in any main: ", "a commit grafted under main": "not in any main: ",
}


def spoil(how, mac, scratch):
    import shutil

    if how in ("a commit pushed only to a branch of a remote", "a changed file", "an unknown file", "a commit that is in no main", "a detached HEAD", "a tag", "a stash", "a worktree of its own", "a bare repository with a commit"):
        return spoiled(how)(mac, scratch)
    if how == "a linked worktree":
        return git(mac.repo, "worktree", "add", "--quiet", "--detach", str(scratch / "preview"))
    if how == "a .git file that leads nowhere":
        (scratch / "broken").mkdir()
        return (scratch / "broken" / ".git").write_text("gitdir: /nowhere/at/all\n")
    if how == "a store that git cannot read":
        for name in ("objects", "refs"):
            (scratch / "half.git" / name).mkdir(parents=True)
        return (scratch / "half.git" / "HEAD").write_text("not a ref\n")
    if how == "a bare repository with a stash":
        git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(scratch / "origin.git"))
        return git(scratch / "origin.git", "update-ref", "refs/stash", git(mac.repo, "rev-parse", "main"))
    if how == "a copy of a branch that its source has no more":
        git(mac.repo, "switch", "--quiet", "-c", "feature")
        commit(mac.repo, "feature.txt")
        git(mac.repo, "switch", "--quiet", "main")
        clone_in(mac, scratch)
        return git(mac.repo, "branch", "-D", "feature")
    if how == "a .git folder that is none":
        return (scratch / "sub" / ".git").mkdir(parents=True)
    if how.startswith("a clone inside"):
        if how == "a clone inside a bare repository":
            around = scratch / "origin.git"
            git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(around))
        else:
            around = clone_in(mac, scratch) / ".git"
        return (clone_in(mac, around, "hidden") / "one").write_text("changed\n")
    if how == "a bare repository with staged work":
        git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(scratch / "origin.git"))
        (mac.home / "files").mkdir()
        (mac.home / "files" / "new.txt").write_text("staged from elsewhere\n")
        return git(scratch / "origin.git", "--work-tree", str(mac.home / "files"), "add", "new.txt")
    if how == "a store in another spelling":
        git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(scratch / "origin.git"))
        return (scratch / "origin.git" / "HEAD").rename(scratch / "origin.git" / "Head")
    clone = clone_in(mac, scratch)
    if how == "a clone whose store names another one":
        commit(clone, "only-here.txt")
        return (clone / ".git" / "commondir").write_text(str(mac.repo / ".git") + "\n")
    if how == "a .git in another spelling":
        (clone / "one").write_text("changed\n")
        return (clone / ".git").rename(clone / ".GIT")
    if how.startswith("a repository whose files are in a folder with "):
        almost = scratch / ("clone " if how.endswith("almost its name") else "clone\r")
        shutil.copytree(clone, almost)
        shutil.rmtree(almost / ".git")
        git(clone, "config", "core.worktree", str(almost))
        return (clone / "one").write_text("an edit that git does not look at\n")
    if how == "a repository whose files are elsewhere":
        git(clone, "config", "core.worktree", str(mac.repo))
        return (clone / "one").write_text("an edit that git does not look at\n")
    if how in ("a commit replaced by a merged one", "a commit grafted under main"):
        head = commit(clone, "x.txt")
        git(mac.repo, "fetch", "--quiet", str(clone), "main")
        if how == "a commit grafted under main":
            (mac.repo / ".git" / "info").mkdir(exist_ok=True)
            (mac.repo / ".git" / "info" / "grafts").write_text(f"{git(mac.repo, 'rev-parse', 'main')} {head}\n")
            return git(mac.repo, "merge-base", "--is-ancestor", head, "main")
        git(mac.repo, "replace", "--graft", "main", head)  # git takes the commit for a parent of main now
        return git(mac.repo, "merge-base", "--is-ancestor", head, "main")
    if how == "notes":
        git(clone, "notes", "add", "-m", "a thought")
    elif how == "a ref of another name":
        head = commit(clone, "x.txt")
        git(clone, "reset", "--quiet", "--hard", "HEAD~1")
        git(clone, "update-ref", "refs/saved/one", head)
    elif how == "a rebase that is not finished":
        (clone / ".git" / "rebase-merge").mkdir()
        (clone / ".git" / "rebase-merge" / "autostash").write_text("0" * 40)
    elif how == "a merge that is not finished":
        (clone / ".git" / "MERGE_HEAD").write_text(git(clone, "rev-parse", "HEAD"))
    elif how == "a change that git was told not to report":
        git(clone, "update-index", "--assume-unchanged", "one")
        (clone / "one").write_text("an edit that git status does not show\n")
    elif how == "a file left out of the work tree":
        git(clone, "update-index", "--skip-worktree", "one")
        (clone / "one").write_text("an edit that git status does not show\n")
    elif how == "a repository in a folder that a clone ignores":
        hidden = clone / "cache.db"
        hidden.mkdir()
        git(hidden, "init", "--quiet", "--initial-branch", "main")
        commit(hidden, "work.txt")
    elif how == "a git store under another name":
        commit(clone, "new.txt")
        (clone / ".git").rename(scratch / "saved-git")
        shutil.rmtree(clone)
    elif how.startswith("a submodule"):
        with_a_submodule(mac, clone)
        commit(clone / "lib", "work-in-the-submodule.txt")
        git(clone / "lib", "branch", "saved")
        git(clone / "lib", "reset", "--quiet", "--hard", "HEAD~1")
        if how == "a submodule that was emptied":
            git(clone, "submodule", "deinit", "--quiet", "--force", "lib")
            git(clone, "rm", "--quiet", "-f", "lib")
            git(clone, "rm", "--quiet", "-f", ".gitmodules")
            git(clone, "commit", "--quiet", "-m", "the submodule is gone")
        git(mac.repo, "pull", "--quiet", str(clone), "main")
        assert git(clone, "status", "--porcelain") == ""
    else:
        raise AssertionError(how)


@pytest.mark.parametrize("how", list(REPOSITORIES))
def test_a_repository_with_something_of_its_own_keeps_the_scratch_folder_whole(mac, how):
    stays_whole(mac, lambda mac, scratch: spoil(how, mac, scratch), REPOSITORIES[how])


def test_a_clone_with_all_branches_of_its_source_goes_while_the_source_has_them(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(mac.repo, "switch", "--quiet", "-c", "feature")
    commit(mac.repo, "feature.txt")
    git(mac.repo, "switch", "--quiet", "main")
    clone_in(mac, scratch)
    assert "refs/remotes/origin/feature" in git(scratch / "clone", "for-each-ref")
    assert str(scratch) in deleted(clean())


@pytest.mark.parametrize("what, reason", [
    ("a rebase", "a git operation in it is not finished"), ("a hidden change", "git was told not to report changes"), ("a submodule", "it has submodules"),
])
def test_the_items_own_worktree_stays_for_what_git_status_does_not_tell(mac, what, reason):
    def change(mac, worktree):
        if what == "a rebase":
            os.mkdir(os.path.join(git(worktree, "rev-parse", "--absolute-git-dir"), "rebase-merge"))
        elif what == "a hidden change":
            git(worktree, "update-index", "--assume-unchanged", "one")
        else:
            with_a_submodule(mac, worktree)
            git(mac.repo, "merge", "--quiet", "--ff-only", "roadmap/prices")

    stays_whole(mac, change, reason, kind="worktree")


def test_other_branches_of_the_repository_do_not_keep_the_items_worktree(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(mac.repo, "switch", "--quiet", "-c", "feature")
    commit(mac.repo, "feature.txt")
    git(mac.repo, "switch", "--quiet", "main")
    assert str(worktree) in deleted(clean())


def test_a_trial_copy_that_git_tracks_or_does_not_ignore_is_the_repositorys_work(mac):
    """Inside a work tree a recorded folder is disposable only if git ignores all of it."""
    folder, worktree, scratch, trial, backup = mac.item()
    tracked, loose = mac.repo / "fixtures", mac.repo / "notes"
    tracked.mkdir()
    commit(mac.repo, "fixtures/rows.txt")
    loose.mkdir()
    (loose / "todo.txt").write_text("git neither tracks nor ignores this\n")
    record("prices", tracked, "trial-data")
    record("prices", loose, "trial-data")
    result = clean()
    assert (tracked / "rows.txt").exists() and "1 file(s) in it that git tracks" in kept(result)[str(tracked)]
    assert (loose / "todo.txt").exists() and "git neither tracks nor ignores" in kept(result)[str(loose)]
    assert str(trial) in deleted(result)


# ---- records do not lie inside each other


def test_record_refuses_a_path_inside_or_around_another_recorded_one(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    for inner in (worktree / "cache.db", scratch / "inner", mac.live / "saved" / "inner"):
        inner.mkdir(parents=True)
    assert record("prices", mac.live / "saved", "backup")["changed"]
    for item, path, kind, word in (
        ("prices", worktree / "cache.db", "trial-data", "lies inside"), ("prices", scratch / "inner", "trial-data", "lies inside"),
        ("dates", scratch / "inner", "scratch", "lies inside"), ("dates", folder, "scratch", "lies around"),
        ("prices", mac.live / "saved" / "inner", "trial-data", "lies inside"), ("dates", mac.live, "backup", "lies around"),
    ):
        status, said = record(item, path, kind)
        assert status == 2 and word in said and "Records do not lie inside each other" in said, (path, said)
    # A trial copy inside the item's worktree needs no record: it goes with the worktree.
    (worktree / "cache.db" / "rows").write_text("x")
    result = clean()
    assert worktree.exists() and "cache.db" in kept(result)[str(worktree)]
    assert str(worktree) in deleted(clean("prices", "--discard-ignored"))


def test_another_spelling_is_the_same_path_also_for_that_refusal(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    shouted = folder / "SCRATCH"
    if not shouted.exists():
        pytest.skip("this file system tells the two spellings apart")
    (scratch / "Old-Table.db").write_text("a backup\n")
    said = record("prices", shouted / "old-table.DB", "backup")
    assert said["recorded"] == str(scratch / "Old-Table.db") and "misplaced" in said
    status, refused = record("dates", shouted, "scratch")
    assert status == 2 and "is recorded for item prices" in refused
    status, refused = record("dates", folder.parent / "PRICES", "scratch")
    assert status == 2 and "lies around" in refused
    status, refused = call("list", "PRICES")
    assert status == 2 and "the item is recorded as 'prices'" in refused
    scratch.rename(folder / "Scratch")  # the folder itself, renamed only in its case: still the recorded one
    result = clean()
    assert (scratch / "Old-Table.db").read_text() == "a backup\n" and "a backup of item prices" in kept(result)[str(folder / "Scratch")]


def test_two_records_of_one_thing_delete_nothing(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    one = host_part.read_record("prices")
    one["paths"].append({**next(e for e in one["paths"] if e["kind"] == "backup"), "kind": "trial-data"})  # as nothing here would make it
    host_part.write_record(one)
    result = clean()
    assert backup.read_text() == "the table before\n" and "a backup of item prices" in " ".join(entry["reason"] for entry in result["kept"] if entry["kind"] == "trial-data")


# ---- everything on record stands at its place, or nothing is deleted


def deletes_nothing(item="prices"):
    """A real cleanup that is stopped: what it says of the scratch folder."""
    top = pathlib.Path(os.environ["HOME"])
    before = tree_of(top / "worktrees", top / "projects")
    result = clean(item)
    assert result["deleted"] == [] and tree_of(top / "worktrees", top / "projects") == before
    reason = kept(result)[str(top / "worktrees" / item / "scratch")]
    assert BLOCKED in reason
    return reason


@pytest.mark.parametrize("how", ["moved into scratch", "saved anew", "saved anew and moved", "deleted", "not to be looked at", "moved with a case-only twin"])
def test_a_backup_that_is_not_at_its_place_stops_everything(mac, how, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    if how.startswith("saved anew"):
        saved_anew(backup, "saved anew\n")
    if "moved" in how:
        backup.rename(scratch / "moved.db")
    if how == "deleted":
        backup.unlink()
    if how == "moved with a case-only twin":
        (backup.parent / backup.name.upper()).write_text("another file\n")
    real = os.lstat
    if how == "not to be looked at":
        def closed(path, *arguments, **options):
            if str(path) == str(backup):
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, *arguments, **options)
        monkeypatch.setattr(host_part.os, "lstat", closed)
    assert f"item prices, the backup {backup}" in deletes_nothing() if how != "not to be looked at" else clean()["deleted"] == []
    monkeypatch.setattr(host_part.os, "lstat", real)
    # Each has a call that settles it.
    if how == "moved into scratch":
        status, said = call("forget", "prices", backup)
        assert status == 2 and "its thing lies at " + str(scratch / "moved.db") in said
        assert record("prices", scratch / "moved.db", "backup")["moved_from"] == str(backup)
    elif how == "saved anew":
        first = backups_on_record()[0][0]
        assert "both" not in record("prices", backup, "backup").get("also_on_record", "")
        assert call("forget", "prices", backup, "--recorded-at", first)["changed"]
    elif how == "saved anew and moved":
        assert record("prices", scratch / "moved.db", "backup")["changed"] and BLOCKED in deletes_nothing()
        assert call("forget", "prices", backup)["changed"]
    elif how == "deleted":
        assert call("forget", "prices", backup)["changed"]
    elif how == "moved with a case-only twin":
        assert record("prices", scratch / "moved.db", "backup")["moved_from"] == str(backup)
    result = clean()
    assert str(worktree) in deleted(result) and str(trial) in deleted(result)
    if "moved" in how:
        assert (scratch / "moved.db").exists() and "a backup of item prices" in kept(result)[str(scratch)]


@pytest.mark.parametrize("what", ["backup", "kept path", "scratch", "trial-data"])
@pytest.mark.parametrize("how", ["moved into this item's scratch folder", "moved there from another disk", "deleted", "replaced"])
def test_a_thing_of_another_item_that_is_not_at_its_place_stops_everything(mac, what, how):
    folder, worktree, scratch, trial, backup = mac.item()
    around = mac.live / "dates_trial"
    around.mkdir()
    theirs = around / "needed" if what == "kept path" else mac.live / "dates_thing"
    theirs.mkdir()
    (theirs / "rows").write_text("the other item's\n")
    if what == "kept path":
        record("dates", around, "trial-data")
        call("keep", "dates", theirs, "--because", "F3")
    else:
        record("dates", theirs, what)
    import shutil

    lies = scratch / "theirs"
    if how == "moved into this item's scratch folder":
        theirs.rename(lies)
    elif how == "moved there from another disk":  # which is a copy and a deletion: another object
        shutil.copytree(theirs, lies)
        shutil.rmtree(theirs)
    elif how == "deleted":
        shutil.rmtree(theirs)
    else:
        theirs.rename(mac.live / "dates_away")
        theirs.mkdir()
    assert f"item dates, the {what} {theirs}" in deletes_nothing()
    # Settled where it lies now, or taken out on the other item's word.
    if how == "moved into this item's scratch folder" and what == "kept path":
        assert call("keep", "dates", lies, "--because", "F3")["moved_from"] == str(theirs)
    elif how == "moved into this item's scratch folder" and what == "backup":
        assert record("dates", lies, "backup")["moved_from"] == str(theirs)
    elif how == "moved into this item's scratch folder":
        assert record("dates", lies, what)[0] == 2  # not inside this item's folder: it goes back to where it was
        lies.rename(theirs)
    elif what == "kept path":
        assert call("keep", "dates", theirs, "--no-longer")["changed"]
    else:
        assert call("forget", "dates", theirs)["changed"]
    result = clean()
    assert str(worktree) in deleted(result)
    if how == "moved into this item's scratch folder" and what in ("kept path", "backup"):
        assert (lies / "rows").exists() and f"in it is {lies}: " in kept(result)[str(scratch)] and "item dates" in kept(result)[str(scratch)]


def test_with_two_backups_from_one_path_finding_one_does_not_hide_that_the_other_is_missing(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    backup.rename(scratch / "first.db")
    backup.write_text("the second backup\n")
    assert "Nothing is deleted on this machine until that record is settled" in record("prices", backup, "backup")["also_on_record"]
    saved_anew(backup, "the second backup, saved anew\n")
    backup.rename(scratch / "second.db")
    deletes_nothing()
    assert record("prices", scratch / "first.db", "backup")["moved_from"] == str(backup)
    deletes_nothing()
    assert (scratch / "second.db").read_text() == "the second backup, saved anew\n"


def test_the_items_own_folder_that_was_moved_is_not_deleted_and_stops_nothing(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    moved = mac.live / "prices_trial_moved"
    trial.rename(moved)
    result = clean()
    assert (moved / "copy.db").exists() and str(worktree) in deleted(result)  # without a record nothing there is the item's
    assert record("prices", moved, "trial-data")["changed"] and str(moved) in deleted(clean())


def test_a_kept_file_that_was_moved_with_its_folder_is_kept_again_where_it_lies(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (trial / "needed.db").write_text("F7 needs this\n")
    call("keep", "prices", trial / "needed.db", "--because", "F7")
    moved = mac.live / "prices_trial_moved"
    trial.rename(moved)
    assert "the kept path " + str(trial / "needed.db") in deletes_nothing()
    assert record("prices", moved, "trial-data")["changed"]
    status, said = call("keep", "prices", trial / "needed.db", "--no-longer")
    assert status == 2 and "its thing lies at " + str(moved / "needed.db") in said
    assert call("keep", "prices", moved / "needed.db", "--because", "F7")["moved_from"] == str(trial / "needed.db")
    result = clean()
    assert (moved / "copy.db").exists() and "needed.db: kept by item prices: F7" in kept(result)[str(moved)] and str(worktree) in deleted(result)


def test_a_kept_file_that_was_moved_into_another_items_folder_is_kept_there(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    needed = scratch / "needed.db"
    needed.write_text("F7 needs this\n")
    call("keep", "prices", needed, "--because", "F7")
    theirs = mac.item("dates")[2]
    needed.rename(theirs / "needed.db")
    assert "item prices, the kept path" in deletes_nothing("dates")
    assert call("keep", "prices", theirs / "needed.db", "--because", "F7")["moved_from"] == str(needed)
    result = clean("dates")
    assert (theirs / "needed.db").exists() and "kept by item prices: F7" in kept(result)[str(theirs)]
    # Moved to where no cleanup deletes: keep says so, and names the way to settle the old mark.
    (theirs / "needed.db").rename(mac.live / "needed.db")
    status, said = call("keep", "prices", mac.live / "needed.db", "--because", "F7")
    assert status == 2 and "nothing would delete it there" in said and "--no-longer" in said
    assert call("keep", "prices", theirs / "needed.db", "--no-longer")["changed"]
    assert str(theirs) in deleted(clean("dates"))


def test_a_mark_is_named_as_list_prints_it_also_when_another_name_differs_only_in_case(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    old, new = scratch / "needed.db", scratch / "NEEDED.db"
    old.write_text("the first\n")
    call("keep", "prices", old, "--because", "F7")
    old.unlink()
    new.write_text("the second\n")
    if not old.exists():
        pytest.skip("this file system tells the two spellings apart")
    said = call("keep", "prices", new, "--because", "F8")
    assert str(old) + " --no-longer --kept-at " in said["also_kept"]
    assert {entry["path"]: entry["state"] == "there" for entry in call("list", "prices")["items"][0]["kept"]} == {str(old): False, str(new): True}
    assert call("keep", "prices", old, "--no-longer")["changed"]
    assert [entry["path"] for entry in call("list", "prices")["items"][0]["kept"]] == [str(new)]
    assert "kept by item prices: F8" in kept(clean())[str(scratch)]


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
    deletes_nothing()


def test_forget_names_only_what_it_has_seen_as_the_place_of_a_backup(mac):
    """The skill's round 7: a folder that could not be read is not given as the place where the backup is."""
    folder, worktree, scratch, trial, backup = mac.item()
    closed = scratch / "closed"
    closed.mkdir()
    backup.rename(closed / "table.before.db")
    closed.chmod(0)
    try:
        assert clean()["deleted"] == []
        status, said = call("forget", "prices", backup)
        assert status == 2 and "lies at" not in said and str(closed) + " in it could not be read" in said and "do not record that place" in said
    finally:
        closed.chmod(0o755)
    status, said = call("forget", "prices", backup)
    assert status == 2 and "its thing lies at " + str(closed / "table.before.db") in said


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
    backup.rename(mac.live / "moved-backup.db")
    assert record("prices", mac.live / "moved-backup.db", "backup")["moved_from"] == str(backup)
    result = clean()
    assert str(worktree) in deleted(result) and "kept by item prices: F2" in kept(result)[str(scratch)]


def test_an_object_whose_time_of_making_cannot_be_read_now_is_not_deleted(mac, monkeypatch):
    """The record knows when the object was made; the question for it fails now.  That is not a yes for a deletion."""
    assert host_part.same_object({"dev": 1, "ino": 7, "born": 5.0}, {"dev": 1, "ino": 7, "born": None}) is None
    assert host_part.same_object({"dev": 1, "ino": 7, "born": None}, {"dev": 1, "ino": 7, "born": 5.0}) is None
    assert host_part.same_object({"dev": 1, "ino": 7, "born": None}, {"dev": 1, "ino": 7, "born": None}) is None
    folder, worktree, scratch, trial, backup = mac.item()
    real = host_part.born
    monkeypatch.setattr(host_part, "born", lambda path, seen: None if str(path) == str(trial) else real(path, seen))
    result = clean()
    assert (trial / "copy.db").exists() and "not known to be the recorded object" in kept(result)[str(trial)]
    assert str(worktree) in deleted(result)
    monkeypatch.setattr(host_part, "born", lambda path, seen: None if str(path) == str(backup) else real(path, seen))
    trial.exists() and deletes_nothing_but_by_reason(clean(), backup)


def deletes_nothing_but_by_reason(result, backup):
    assert result["deleted"] == [] and str(backup) in " ".join(kept(result).values())


def test_a_backup_whose_spelling_cannot_be_read_still_keeps_its_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "table.db"
    inner.write_text("a backup in the scratch folder\n")
    record("prices", inner, "backup")
    inner.chmod(0)
    (scratch / "table.db").rename(scratch / "TABLE.db")
    if not inner.exists():
        pytest.skip("this file system tells the two spellings apart")
    try:
        result = clean()
        assert (scratch / "prompt.txt").exists() and "a backup of item prices" in kept(result)[str(scratch)]
    finally:
        inner.chmod(0o644)


def test_what_has_no_time_of_making_is_not_recorded(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    (mac.live / "new").mkdir()
    monkeypatch.setattr(host_part, "born", lambda path, seen: None)
    for said in (record("prices", mac.live / "new", "trial-data"), record("prices", mac.live / "new", "backup"), call("keep", "prices", scratch / "prompt.txt", "--because", "F1")):
        assert said[0] == 2 and "the system does not say when" in said[1]


def test_a_folder_that_could_not_be_told_at_first_stays_though_the_next_look_can(mac, monkeypatch):
    """Its processes and repositories were not asked for: a second answer does not make up for that."""
    folder, worktree, scratch, trial, backup = mac.item()
    mac.process("import time; print('ready', flush=True); time.sleep(60)", cwd=trial).stdout.readline()
    real, asked = host_part.state_of, []

    def wavering(entry):
        if entry["path"] == str(trial):
            asked.append(1)
            if len(asked) % 2:
                return "not to be looked at now"
        return real(entry)

    monkeypatch.setattr(host_part, "state_of", wavering)
    result = clean()
    assert (trial / "copy.db").exists() and "it is not to be looked at now" in kept(result)[str(trial)]


def test_a_backup_in_the_scratch_folder_is_not_forgotten_at_its_recorded_place_either(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "Old.db"
    inner.write_text("a backup\n")
    record("prices", inner, "backup")
    status, said = call("forget", "prices", inner)
    assert status == 2 and "Move it out and record it where it lies then" in said
    assert "a backup of item prices" in kept(clean())[str(scratch)]
    inner.unlink()  # the user no longer wants it
    assert call("forget", "prices", inner)["changed"] and str(scratch) in deleted(clean())


def test_a_recorded_file_does_not_stop_a_record_from_being_settled(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    single = mac.live / "one-file.db"
    single.write_text("a trial copy that is one file\n")
    assert record("prices", single, "trial-data")["changed"]
    backup.unlink()
    assert call("forget", "prices", backup)["changed"]
    assert str(single) in deleted(clean()) and not single.exists()


@pytest.mark.parametrize("where", ["a clone's store", "a bare store", "one file"])
def test_another_disk_inside_a_git_store_keeps_the_folder(mac, monkeypatch, where):
    folder, worktree, scratch, trial, backup = mac.item()
    if where == "one file":
        mounted = scratch / "sub" / "mounted"
        mounted.parent.mkdir()
        mounted.write_text("a file of another disk\n")
    else:
        store = clone_in(mac, scratch) / ".git" if where == "a clone's store" else scratch / "origin.git"
        if where == "a bare store":
            git(mac.home, "clone", "--quiet", "--bare", str(mac.repo), str(store))
        mounted = store / "mounted"
        mounted.mkdir()
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if str(path) == str(mounted) else real(path))
    result = clean()
    assert mounted.exists() and f"{mounted} in it is on another file system" in kept(result)[str(scratch)]


@pytest.mark.parametrize("call_of", ["listdir", "lstat"])
def test_one_failed_answer_anywhere_in_a_folder_ends_the_look(mac, monkeypatch, call_of):
    """Each question of safety goes through one walk: whichever of its answers fails, the folder stays, and forget refuses."""
    folder, worktree, scratch, trial, backup = mac.item()
    inner = scratch / "sub"
    inner.mkdir()
    lost = inner / "moved.db"
    backup.rename(lost)
    real, left = getattr(os, call_of), []

    def failing_once(path=".", *arguments, **options):
        if left and str(path) == str(inner):
            left.pop()
            raise OSError(5, "Input/output error", str(path))
        return real(path, *arguments, **options)

    monkeypatch.setattr(host_part.os, call_of, failing_once)
    monkeypatch.setattr(host_part, "size", lambda path: 0)  # what the list shows of a size is no question of safety
    left.append(1)
    status, said = call("forget", "prices", backup)
    assert not left and status == 2 and "not all of this could be read" in said
    assert record("prices", lost, "backup")["moved_from"] == str(backup)
    lost.rename(mac.live / "out.db")
    assert record("prices", mac.live / "out.db", "backup")["changed"]
    left.append(1)
    result = clean("prices", "--dry-run")
    assert not left and "it could not be looked at" in kept(result)[str(scratch)] and str(trial) in deleted(result)
    assert str(scratch) in deleted(clean())


def test_a_git_folder_that_is_none_is_not_answered_for_by_the_repository_around_it(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (trial / "sub" / ".git").mkdir(parents=True)  # below a real repository, which git finds instead
    with pytest.raises(host_part.Unknown, match="answers for"):
        host_part.repository_work(str(trial / "sub"), [])
    assert "answers for" in kept(clean())[str(trial)]


@pytest.mark.parametrize("how", ["it lies there", "it is reached through a link", "its objects are borrowed from there", "they are borrowed over another one", "its store is a link to that one", "one object is a link into it", "its store names that one as its own", "that one is mounted over it", "the store of that one is mounted over its own", "its branches are a link to that one's"])
def test_a_clone_in_the_scratch_folder_does_not_answer_for_its_own_commits(mac, monkeypatch, how):
    """A worktree of it was recorded and is gone: its main is no other place where the commits are."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch)
    commit(clone, "only-here.txt")
    other = folder / "of-the-clone"
    if how != "it lies there":
        outside = mac.home / "projects" / "clones" / "clone"
        outside.parent.mkdir()
        if how == "it is reached through a link":
            clone.rename(outside)
        elif how == "its store is a link to that one":
            import shutil

            git(mac.home, "clone", "--quiet", str(clone), str(outside))
            shutil.rmtree(outside / ".git" / "objects")
            (outside / ".git" / "objects").symlink_to(clone / ".git" / "objects")
        elif how in ("its store names that one as its own", "that one is mounted over it", "the store of that one is mounted over its own"):
            git(mac.home, "clone", "--quiet", str(clone), str(outside))
        elif how == "its branches are a link to that one's":
            git(mac.home, "clone", "--quiet", "--no-hardlinks", str(clone), str(outside))
        elif how == "one object is a link into it":
            git(mac.home, "clone", "--quiet", "--no-hardlinks", str(clone), str(outside))
            one = git(outside, "rev-parse", "HEAD")
            loose = pathlib.Path(".git", "objects", one[:2], one[2:])
            (outside / loose).unlink()
            (outside / loose).symlink_to(clone / loose)
        else:
            source = clone
            if how == "they are borrowed over another one":
                source = outside.parent / "between"
                git(mac.home, "clone", "--quiet", "--shared", str(clone), str(source))
            git(mac.home, "clone", "--quiet", "--shared", str(source), str(outside))
        git(outside, "worktree", "add", "--quiet", "-b", "side", str(other), "main")
        assert record("prices", other, "worktree", "--repo", str(outside), "--branch", "side")["changed"]
        git(outside, "worktree", "remove", str(other))
        if how == "its branches are a link to that one's":
            import shutil

            shutil.rmtree(outside / ".git" / "refs" / "heads")
            (outside / ".git" / "refs" / "heads").symlink_to(clone / ".git" / "refs" / "heads")
        if how == "the store of that one is mounted over its own":
            git(outside, "fetch", "--quiet", str(clone), "+main:main", "--update-head-ok")
            monkeypatch.setattr(host_part, "SECOND_PLACES", True)
            monkeypatch.setattr(host_part, "mounts", lambda: [("/", False), (str(outside / ".git"), True)])
        if how == "that one is mounted over it":
            git(outside, "fetch", "--quiet", str(clone), "+main:main", "--update-head-ok")
            monkeypatch.setattr(host_part, "SECOND_PLACES", True)
            monkeypatch.setattr(host_part, "mounts", lambda: [("/", False), (str(outside), True)])
        if how == "its store names that one as its own":  # record refuses such a one, so it comes later
            (outside / ".git" / "commondir").write_text(str(clone / ".git") + "\n")
        if how == "it is reached through a link":
            outside.rename(clone)
            outside.parent.rmdir()
            outside.parent.symlink_to(scratch)  # the folder above it is the link: the last name is a real folder
        result = clean()
        assert (clone / "only-here.txt").exists() and "not in any main" in kept(result)[str(scratch)]
        return
    git(clone, "worktree", "add", "--quiet", "-b", "side", str(other), "main")
    assert record("prices", other, "worktree", "--repo", str(clone), "--branch", "side")["changed"]
    git(clone, "worktree", "remove", str(other))
    result = clean()
    assert (clone / "only-here.txt").exists() and "not in any main" in kept(result)[str(scratch)]


def test_a_tracked_folder_renamed_only_in_its_case_is_still_the_repositorys_work(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    tracked = mac.repo / "Fix [x]"  # and characters that git would read as a pattern
    tracked.mkdir()
    commit(mac.repo, "Fix [x]/rows.txt")
    if not (mac.repo / "FIX [x]").exists():
        pytest.skip("this file system tells the two spellings apart")
    tracked.rename(mac.repo / "fix [x]")
    (mac.repo / "fix [x]" / "rows.txt").write_text("an edit that nobody committed\n")
    assert record("prices", mac.repo / "fix [x]", "trial-data")["changed"]
    result = clean()
    assert "file(s) in it that git tracks" in kept(result)[str(mac.repo / "fix [x]")]


def test_a_path_with_two_dots_is_refused_in_every_call(mac):
    """Behind a link, "a/link/../b" is not "a/b"."""
    folder, worktree, scratch, trial, backup = mac.item()
    (mac.live / "link").symlink_to(scratch)
    dotted = f"{mac.live}/link/../prices_trial"
    for said in (record("prices", dotted, "trial-data"), call("keep", "prices", dotted, "--because", "F1"), call("keep", "prices", dotted, "--no-longer"), call("forget", "prices", dotted)):
        assert said[0] == 2 and "has .. in it" in said[1]


def test_a_worktree_inside_another_work_tree_that_does_not_ignore_it_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    outer = mac.home / "projects" / "outer"
    outer.mkdir()
    git(outer, "init", "--quiet", "--initial-branch", "main")
    inner = outer / "vendor"
    git(mac.repo, "worktree", "add", "--quiet", "-b", "side", str(inner), "main")
    assert record("prices", inner, "worktree", "--repo", str(mac.repo), "--branch", "side")["changed"]
    result = clean()
    assert inner.exists() and "git neither tracks nor ignores" in kept(result)[str(inner)]
    (outer / ".git" / "info" / "exclude").write_text("vendor\n")
    assert str(inner) in deleted(clean())


def test_a_single_recorded_file_that_may_not_be_read_stays(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    single = mac.live / "one-file.db"
    single.write_text("a trial copy that is one file\n")
    record("prices", single, "trial-data")
    monkeypatch.setattr(host_part, "canonical", lambda path: str(path))  # as on Linux, where it opens nothing
    single.chmod(0)
    result = clean()
    assert single.exists() and "could not be read" in kept(result)[str(single)]


def test_a_repository_between_does_not_hide_the_one_that_tracks_the_files(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    inner = mac.repo / "sub" / "copy"
    inner.mkdir(parents=True)
    commit(mac.repo, "sub/copy/rows.txt")
    git(mac.repo / "sub", "init", "--quiet", "--initial-branch", "main")
    (mac.repo / "sub" / ".git" / "info" / "exclude").write_text("copy\n")
    (inner / "rows.txt").write_text("an edit that nobody committed\n")
    assert record("prices", inner, "trial-data")["changed"]
    assert "file(s) in it that git tracks in " + str(mac.repo) in kept(clean())[str(inner)] and (inner / "rows.txt").exists()


@pytest.mark.parametrize("name, stops", [("node", True), ("sshd", False), ("gnome-keyring-d", False)])
def test_a_process_that_cannot_be_looked_into_keeps_everything_but_a_logins_own_services_do_not(mac, monkeypatch, name, stops):
    folder, worktree, scratch, trial, backup = mac.item()
    real = host_part.run

    def lsof(argv, *arguments, **options):
        done = real(argv, *arguments, **options)
        if "lsof" in argv[0]:
            done.stdout += f"p999999\nc{name}\nfcwd\nn/proc/999999/cwd (readlink: Permission denied)\nfNOFD\nn/proc/999999/fd (opendir: Permission denied)\n"
        return done

    monkeypatch.setattr(host_part, "run", lsof)
    result = clean()
    if stops:
        assert result["deleted"] == [] and "lsof could not look into PID 999999 node" in kept(result)[str(scratch)]
    else:
        assert str(scratch) in deleted(result)


@pytest.mark.parametrize("what", ["a folder that may not be changed", "a locked file", "an access list", "a thing of another user", "a socket"])
def test_what_a_deletion_would_stop_at_keeps_the_folder_whole(mac, monkeypatch, what):
    import socket

    folder, worktree, scratch, trial, backup = mac.item()
    (scratch / "z").mkdir()
    inner = scratch / "z" / "last.txt"
    listening = None
    if what == "a socket":
        listening = socket.socket(socket.AF_UNIX)
        here = os.getcwd()
        os.chdir(inner.parent)  # the name of a socket has to be short
        listening.bind("s")
        os.chdir(here)
    else:
        inner.write_text("x")
    if what == "a folder that may not be changed":
        inner.parent.chmod(0o555)
    elif what == "a locked file":
        if not hasattr(os, "chflags"):
            pytest.skip("this system has no such flags")
        os.chflags(inner, 2)  # uchg
    elif what == "an access list":
        if sys.platform != "darwin":
            pytest.skip("only the Mac has these")
        subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(inner)], check=True)
    elif what == "a thing of another user":
        real = host_part.held_fast

        class Theirs:
            st_uid = os.getuid() + 1

        monkeypatch.setattr(host_part, "held_fast", lambda path, seen: real(path, Theirs if path == str(inner) else seen))
    before = tree_of(scratch) if what != "a socket" else None
    try:
        result = clean()
        assert {"a socket": "is a socket"}.get(what, "so the deletion would stop there") in kept(result)[str(scratch)]
        assert (scratch / "prompt.txt").exists() and (before is None or tree_of(scratch) == before) and str(trial) in deleted(result)
    finally:
        inner.parent.chmod(0o755)
        if what == "a locked file":
            os.chflags(inner, 0)
        if what == "an access list":
            subprocess.run(["/bin/chmod", "-N", str(inner)], check=True)
        if listening:
            listening.close()


def test_a_branch_that_moved_or_that_only_the_present_head_has_is_not_deleted(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(mac.repo, "switch", "--quiet", "-c", "side")
    commit(mac.repo, "side.txt")
    git(mac.repo, "branch", "only-in-side")
    assert "not merged into main" in host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), "only-in-side", "main")
    git(mac.repo, "switch", "--quiet", "main")
    assert str(worktree) in host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), "roadmap/prices", "main")  # git says who has it
    assert "only-in-side" in git(mac.repo, "branch") and str(worktree) in deleted(clean())
    assert "roadmap/prices" not in git(mac.repo, "branch")


def test_a_folder_whose_parent_is_locked_is_not_emptied(mac):
    if not hasattr(os, "chflags"):
        pytest.skip("this system has no such flags")
    folder, worktree, scratch, trial, backup = mac.item()
    os.chflags(folder, 4)  # uappnd: things can be added there, and none taken out
    try:
        assert os.access(folder, os.W_OK | os.X_OK)
        result = clean()
        assert (scratch / "prompt.txt").exists() and f"{folder} is locked against changes" in kept(result)[str(scratch)] and str(trial) in deleted(result)
    finally:
        os.chflags(folder, 0)


@pytest.mark.skipif(sys.platform != "darwin", reason="only the Mac has these")
def test_an_access_list_that_cannot_be_looked_at_is_not_taken_for_none(tmp_path, monkeypatch):
    (tmp_path / "f").write_text("x")
    assert host_part.has_access_list(str(tmp_path / "f")) is False
    monkeypatch.setattr(host_part.ctypes, "get_errno", lambda: 13)
    with pytest.raises(host_part.Unknown, match="Permission denied"):
        host_part.has_access_list(str(tmp_path / "f"))


class LinuxStat:
    """What a stat gives on Linux: no flags."""
    st_uid, st_mode = os.getuid(), 0o100644


@pytest.mark.parametrize("flags, word", [(0, ""), (0x10, "is locked"), (0x20, "is locked"), (0x80000, ""), (OSError(25, "no such ioctl"), ""), (OSError(5, "Input/output error"), None)])
def test_on_linux_a_locked_file_is_known_by_its_flags(tmp_path, monkeypatch, flags, word):
    (tmp_path / "f").write_text("x")

    def ioctl(descriptor, request, buffer):
        if isinstance(flags, OSError):
            raise flags
        return flags.to_bytes(8, sys.byteorder)

    monkeypatch.setattr(host_part.fcntl, "ioctl", ioctl)
    monkeypatch.setattr(host_part.errno, "ENOTTY", 25)
    if word is None:
        with pytest.raises(host_part.Unknown, match="is locked cannot be looked at"):
            host_part.held_fast(str(tmp_path / "f"), LinuxStat)
    else:
        assert host_part.held_fast(str(tmp_path / "f"), LinuxStat).startswith(word) and (word or not host_part.held_fast(str(tmp_path / "f"), LinuxStat))


def test_the_main_branch_and_a_branch_that_points_to_it_are_never_deleted(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(mac.repo, "switch", "--quiet", "-c", "elsewhere")  # nobody has main checked out
    for name in ("main", "Main"):
        assert "it is the main branch" == host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), name, "main")
    git(mac.repo, "branch", "target", "main")
    git(mac.repo, "symbolic-ref", "refs/heads/pointer", "refs/heads/target")
    assert "could be this one" in host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), "target", "pointer") and "target" in git(mac.repo, "branch")
    git(mac.repo, "symbolic-ref", "refs/heads/alias", "refs/heads/main")
    assert "it only points to another branch" == host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), "alias", "main")
    of_main = folder / "of-main"
    git(mac.repo, "worktree", "add", "--quiet", str(of_main), "main")
    assert record("prices", of_main, "worktree", "--repo", str(mac.repo), "--branch", "main")["changed"]
    result = clean()
    assert [entry["branch_kept_because"] for entry in result["deleted"] if entry["path"] == str(of_main)] == ["it is the main branch"]
    assert git(mac.repo, "rev-parse", "--verify", "refs/heads/main")


@pytest.mark.parametrize("stranger", ["another folder at the worktree's path", "another repository at the repository's path"])
def test_nothing_is_handed_over_for_a_stranger_at_a_recorded_place(mac, stranger):
    folder, worktree, scratch, trial, backup = mac.item()
    git(worktree, "switch", "--quiet", "-c", "roadmap/other")
    if stranger == "another folder at the worktree's path":
        git(mac.repo, "worktree", "move", str(worktree), str(mac.home / "moved"))
        git(mac.repo, "worktree", "add", "--quiet", "-b", "third", str(worktree), "main")
    else:
        mac.repo.rename(mac.repo.parent / "relocated")
        git(mac.home, "clone", "--quiet", str(mac.repo.parent / "relocated"), str(mac.repo))
        git(mac.repo, "branch", "roadmap/prices", "main")
    result = clean()
    assert "roadmap/prices" in git(mac.repo, "branch") and not any("record_dropped" in entry for entry in result["kept"])
    assert "worktree" in [entry["kind"] for entry in call("list", "prices")["items"][0]["paths"]]


def test_a_branch_stays_if_the_machine_is_not_settled_any_more_when_its_turn_comes(mac, monkeypatch):
    """A backup is moved while the worktree is being removed, or while an earlier folder is: the branch comes later."""
    folder, worktree, scratch, trial, backup = mac.item()
    real = host_part.run

    def moving(argv, *arguments, **options):
        done = real(argv, *arguments, **options)
        if "remove" in argv and backup.exists():
            backup.rename(mac.live / "moved.db")
        return done

    monkeypatch.setattr(host_part, "run", moving)
    result = clean()
    of_the_worktree = [entry for entry in result["deleted"] if entry["path"] == str(worktree)][0]
    assert BLOCKED in of_the_worktree["branch_kept_because"] and "roadmap/prices" in git(mac.repo, "branch")
    judged = host_part.store_of(str(mac.repo))
    assert "another repository by now" in host_part.delete_merged_branch(None, str(mac.repo), {**judged, "ino": 1}, "roadmap/prices", "main")


@pytest.mark.parametrize("listed, found", [
    ("22 1 8:1 / / rw - xfs /dev/sda rw\n23 22 8:1 /home/x /top/scratch/live\\040data rw - xfs /dev/sda rw\n", [("/", False), ("/top/scratch/live data", True)]),
    ("22 1 8:1 / / rw - xfs /dev/sda rw\n23 22 8:1 /home/a\u00a0b\u2028c /top/scratch/live rw - xfs /dev/sda rw\n", [("/", False), ("/top/scratch/live", True)]),
    ("22 1 8:1 / / rw - xfs /dev/sda rw\n23 22 8:16 / /mnt/disk rw - xfs /dev/sdb rw\n24 22 8:1 / /mirror rw - xfs /dev/sda rw\n", [("/", False), ("/mnt/disk", False), ("/mirror", True)]),
    ("nothing of the kind\n", None),
])
def test_on_linux_the_mounts_are_read_from_the_system(monkeypatch, listed, found):
    import builtins
    import io

    real = builtins.open
    monkeypatch.setattr(host_part.sys, "platform", "linux")
    monkeypatch.setattr(builtins, "open", lambda name, *arguments, **options: io.StringIO(listed) if name == "/proc/self/mountinfo" else real(name, *arguments, **options))
    if found is None:
        with pytest.raises(host_part.Unknown):
            host_part.mounts()
    else:
        assert host_part.mounts() == found


def test_a_folder_that_is_mounted_a_second_time_in_the_scratch_folder_keeps_it(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    second = scratch / "live"
    second.mkdir()
    (second / "table.db").write_text("the live data itself, by a second path\n")
    assert ("/", False) in host_part.mounts()
    monkeypatch.setattr(host_part, "SECOND_PLACES", True)
    monkeypatch.setattr(host_part, "mounts", lambda: [("/", False), (str(second), True)])
    result = clean()
    assert (second / "table.db").exists() and "something is mounted there" in kept(result)[str(scratch)] and str(trial) in deleted(result)


def test_a_backup_that_is_recorded_through_a_second_mount_stops_everything(mac, monkeypatch):
    """scratch/data is mounted at "other" too, and a backup there was recorded: by its path it lies in no recorded folder."""
    folder, worktree, scratch, trial, backup = mac.item()
    other = mac.live / "other"
    other.mkdir()
    (other / "save.db").write_text("a backup\n")
    disk = mac.live / "disk"
    disk.mkdir()
    (disk / "save.db").write_text("a backup on a disk of its own\n")
    assert record("dates", other / "save.db", "backup")["changed"]
    monkeypatch.setattr(host_part, "SECOND_PLACES", True)
    monkeypatch.setattr(host_part, "mounts", lambda: [("/", False), (str(other), True), (str(disk), False)])
    assert "mounted there from somewhere else now" in deletes_nothing()
    status, said = record("dates", other / "save.db", "backup")
    assert status == 2 and "record the thing where it really is" in said
    assert call("forget", "dates", other / "save.db")["changed"]
    assert record("dates", disk / "save.db", "backup")["changed"]  # a whole disk is no second place
    assert str(worktree) in deleted(clean())


def test_a_process_that_works_in_a_second_place_of_some_folder_counts_as_a_user(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    other = mac.live / "other"
    other.mkdir()
    (other / "rows.db").write_text("x")
    reader = mac.process(f"import time; f = open({str(other / 'rows.db')!r}); print('ready', flush=True); time.sleep(60)", cwd=mac.home)
    reader.stdout.readline()
    monkeypatch.setattr(host_part, "SECOND_PLACES", True)
    monkeypatch.setattr(host_part, "mounts", lambda: [("/", False), (str(other), True)])
    result = clean()
    assert result["deleted"] == [] and f"PID {reader.pid} " in kept(result)[str(scratch)] and str(other / "rows.db") in kept(result)[str(scratch)]


@pytest.mark.parametrize("worktree_is", ["removed", "handed over"])
def test_a_clone_is_still_judged_against_the_repository_of_a_worktree_that_went_before(mac, worktree_is):
    """Something else holds the scratch folder at first; the next call finds the clone in it as harmless as before."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone_in(mac, scratch)
    if worktree_is == "handed over":
        git(worktree, "switch", "--quiet", "-c", "roadmap/other")
    assert str(scratch) in deleted(clean("prices", "--dry-run"))
    call("keep", "prices", scratch / "prompt.txt", "--because", "F1")
    result = clean()
    assert "worktree" not in [entry["kind"] for entry in call("list", "prices")["items"][0]["paths"]] and scratch.exists()
    call("keep", "prices", scratch / "prompt.txt", "--no-longer")
    assert str(scratch) in deleted(clean())


def test_a_backup_that_goes_missing_after_a_path_was_judged_still_keeps_that_path(mac, monkeypatch):
    """The look's last question finds it: then none of its judgments is a deletion, in the plan, before a deletion and on a host."""
    folder, worktree, scratch, trial, backup = mac.item()
    (folder / "host").mkdir()
    checkout = clone_in(mac, folder / "host", "shop")
    record("prices", checkout, "checkout", "--repo", str(mac.repo), "--branch", "roadmap/prices")
    guard = {"item": "prices", "path": str(checkout), "repo": str(mac.repo), "branch": "roadmap/prices", **{key: host_part.identity(str(checkout))[key] for key in ("dev", "ino", "born")}}
    assert host_part.guard_faults(guard) == []
    real = host_part.named_by_others
    monkeypatch.setattr(host_part, "named_by_others", lambda *arguments: (backup.exists() and backup.rename(scratch / "moved.db"), real(*arguments))[1])
    assert BLOCKED in host_part.guard_faults(guard)[0]
    (scratch / "moved.db").rename(backup)
    found = host_part.look("prices", only=str(scratch))
    assert found["stopped"] and [one["action"] for one in found["paths"]] == ["keep"]
    (scratch / "moved.db").rename(backup)
    assert clean()["deleted"] == [] and (scratch / "moved.db").exists() and worktree.exists()


def test_a_repository_with_links_among_its_hooks_still_answers(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    hooks = mac.repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").symlink_to("/usr/bin/true")
    clone_in(mac, scratch)
    assert str(scratch) in deleted(clean())


def test_a_recorded_folder_that_is_a_mounted_disk_is_not_emptied(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    real = host_part.device
    monkeypatch.setattr(host_part, "device", lambda path: 99 if host_part.under(str(path), str(scratch)) else real(path))
    result = clean()
    assert (scratch / "prompt.txt").exists() and "a disk is mounted there" in kept(result)[str(scratch)] and str(trial) in deleted(result)


def test_the_order_of_the_records_decides_nothing(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    clone_in(mac, scratch)
    git(worktree, "switch", "--quiet", "-c", "roadmap/other")
    one = host_part.read_record("prices")
    assert one["paths"][0]["kind"] == "worktree"  # it comes first, and its record goes in this call
    result = clean()
    assert str(scratch) in deleted(result) and any("record_dropped" in entry for entry in result["kept"])


def test_a_name_with_rare_characters_does_not_shift_what_is_read(mac):
    """A branch may have a character in its name that Python takes for the end of a line."""
    folder, worktree, scratch, trial, backup = mac.item()
    clone = clone_in(mac, scratch)
    commit(clone, "only-here.txt")
    git(clone, "branch", "a\u2028b")
    git(clone, "reset", "--quiet", "--hard", "HEAD~1")
    assert "refs/heads/a\u2028b" in kept(clean())[str(scratch)]


def test_an_answer_with_a_name_that_is_no_text_is_still_given(mac, monkeypatch, capsys):
    folder, worktree, scratch, trial, backup = mac.item()
    result = {"item": "prices", "dry_run": False, "deleted": [], "kept": [{"path": "/a/\udcff", "kind": "scratch", "bytes": 1, "reason": "x"}], "freed_bytes": 0, "helpers_you_could_name": [], "notes": [], "item_folder": {"path": "/a", "there": True, "not_recorded": []}}
    monkeypatch.setattr(item_cleanup, "clean", lambda *arguments, **options: result)
    assert item_cleanup.main(["clean", "prices"]) == 0 and "\\udcff" in capsys.readouterr().out
    assert item_cleanup.main(["clean", "prices", "--text"]) == 0 and "\\udcff" in capsys.readouterr().out


def test_no_branch_is_deleted_through_a_link_to_another_repositorys_branches(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    import shutil

    linked = mac.home / "linked"
    git(mac.home, "clone", "--quiet", str(mac.repo), str(linked))
    git(mac.repo, "branch", "done", "main")
    shutil.rmtree(linked / ".git" / "refs" / "heads")
    (linked / ".git" / "refs" / "heads").symlink_to(mac.repo / ".git" / "refs" / "heads")
    assert "done" in git(linked, "branch")
    assert "is no repository of its own" in host_part.delete_merged_branch("prices", str(linked), host_part.store_of(str(linked)), "done", "main")
    assert "done" in git(mac.repo, "branch")


def test_a_branch_whose_name_ends_with_a_rare_space_is_another_branch(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    git(worktree, "switch", "--quiet", "-c", "roadmap/prices\u00a0")
    result = clean()
    assert worktree.exists() and "not on roadmap/prices" in kept(result)[str(worktree)]


def test_a_branch_that_a_worktree_rebases_is_not_deleted(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    other = mac.home / "rebasing"
    git(mac.repo, "branch", "side", "main")
    git(mac.repo, "worktree", "add", "--quiet", str(other), "side")
    subprocess.run(["git", "-C", str(other), "rebase", "--quiet", "-x", "false", "HEAD~1"], capture_output=True)  # it stops there
    assert "detached" in git(mac.repo, "worktree", "list", "--porcelain")
    assert host_part.delete_merged_branch("prices", str(mac.repo), host_part.store_of(str(mac.repo)), "side", "main") and "side" in git(mac.repo, "branch")


def test_a_shared_worktree_is_handed_over_also_after_a_rename_of_its_case(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    if not (folder / "SHOP").exists():
        pytest.skip("this file system tells the two spellings apart")
    git(worktree, "switch", "--quiet", "-c", "roadmap/other")
    worktree.rename(folder / "Shop")
    git(mac.repo, "worktree", "repair", str(folder / "Shop"))
    result = clean()
    assert "record_dropped" in [entry for entry in result["kept"] if entry["kind"] == "worktree"][0]
    assert "worktree" not in [entry["kind"] for entry in call("list", "prices")["items"][0]["paths"]]


def test_a_path_that_lsof_cannot_be_asked_for_stays(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    named = mac.live / "\u682a\u4fa1"
    named.mkdir()
    (named / "copy.db").write_text("rows")
    record("prices", named, "trial-data")
    reader = mac.process(f"import time; f = open({str(named / 'copy.db')!r}); print('ready', flush=True); time.sleep(60)", cwd=mac.home)
    reader.stdout.readline()
    (scratch / "\u682a.txt").write_text("such a name inside is no problem\n")
    result = clean()
    assert (named / "copy.db").exists() and "lsof cannot be asked" in " ".join(kept(result).values()) and str(scratch) in deleted(result)


def test_a_file_that_may_not_be_read_keeps_the_folder(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    closed = scratch / "closed.txt"
    closed.write_text("nobody has looked at this\n")
    closed.chmod(0)
    result = clean()
    assert closed.exists() and "closed.txt in it could not be read" in kept(result)[str(scratch)]
    closed.chmod(0o644)
    assert str(scratch) in deleted(clean())


def test_a_callers_git_dir_does_not_answer_for_another_repository(mac):
    code = "import json, os, sys; from agents.orchestration import item_cleanup_host as h; print(json.dumps([k for k in h.ENVIRONMENT if k in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')]))"
    root = pathlib.Path(host_part.__file__).resolve().parents[2]
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(root), "GIT_DIR": "/x", "GIT_INDEX_FILE": "/y"})
    assert json.loads(done.stdout) == [], done.stderr


# ---- the second look, with the quick questions last


@pytest.mark.parametrize("what", ["the item's backup", "another item's folder", "the folder itself"])
def test_what_is_moved_while_the_second_look_asks_git_is_still_missed(mac, monkeypatch, what):
    folder, worktree, scratch, trial, backup = mac.item()
    theirs = mac.live / "dates_scratch"
    theirs.mkdir()
    (theirs / "rows").write_text("theirs\n")
    record("dates", theirs, "scratch")
    look, slow_faults, judging, moved = host_part.look, host_part.slow_faults, [], []

    def noting(item, *arguments, only=None, **options):
        judging.append(only)
        return look(item, *arguments, only=only, **options)

    def slow(entry, *arguments):
        found = slow_faults(entry, *arguments)
        if judging[-1] == str(scratch) and not moved:
            moved.append(what)
            if what == "the item's backup":
                backup.rename(scratch / "moved.db")
            elif what == "another item's folder":
                theirs.rename(scratch / "theirs")
            else:
                scratch.rename(folder / "away")
                scratch.mkdir()
                (scratch / "live.txt").write_text("somebody put something else here\n")
        return found

    monkeypatch.setattr(host_part, "look", noting)
    monkeypatch.setattr(host_part, "slow_faults", slow)
    result = clean()
    assert moved and scratch.exists() and "it changed between the look and the deletion" in kept(result)[str(scratch)]
    assert {"the item's backup": scratch / "moved.db", "another item's folder": scratch / "theirs" / "rows", "the folder itself": scratch / "live.txt"}[what].exists()


def test_the_last_look_at_a_hosts_checkout_asks_the_same(mac):
    folder, worktree, scratch, trial, backup = mac.item()
    (folder / "host").mkdir()
    checkout = clone_in(mac, folder / "host", "shop")
    record("prices", checkout, "checkout", "--repo", str(mac.repo), "--branch", "roadmap/prices")
    guard = {"item": "prices", "path": str(checkout), "repo": str(mac.repo), "branch": "roadmap/prices", **{key: host_part.identity(str(checkout))[key] for key in ("dev", "ino", "born")}}
    assert host_part.guard_faults(guard) == []
    assert "names another repository or branch by now" in host_part.guard_faults({**guard, "repo": "/another"})[0]
    assert "names another repository or branch by now" in host_part.guard_faults({**guard, "branch": "another"})[0]
    backup.rename(checkout / "moved.db")
    assert BLOCKED in host_part.guard_faults(guard)[0]


# ---- the item's own folder below ~/worktrees


def test_the_items_empty_folder_stays_for_a_process_another_items_record_or_a_stop(mac):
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
    assert folder.exists() and "item dates has recorded it as scratch" in again["item_folder"]["kept_because"]
    # The other item's empty folder, moved to that very place: its record is not settled.
    call("forget", "dates", folder)
    folder.rmdir()
    theirs = mac.live / "dates_scratch"
    theirs.mkdir()
    assert record("dates", theirs, "scratch")["changed"]
    theirs.rename(folder)
    assert any(BLOCKED in fault for fault in host_part.folder_faults("prices"))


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
    assert (checkout / "result.db").exists() and "in it is " in kept(result)[str(checkout)] and "kept by item prices: F5" in kept(result)[str(checkout)]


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


@pytest.mark.parametrize("what, reason", [
    ("files in a folder with almost its name", "was not made by this command"), ("a store that names another one", "from another store"), ("a monitor that reports nothing", "files that are not committed"),
    ("notes", "refs/notes/commits"), ("a stash without its list", "1 stash(es)"), ("a copy that the Mac has no more", "refs/remotes/mac/feature"),
    ("a hidden change", "git was told not to report changes"), ("a rebase", "a git operation in it is not finished"),
])
def test_a_checkout_stays_for_work_that_its_branches_do_not_show(hosted, what, reason):
    repo, folder, checkout, scratch, trial, backup = hosted
    if what == "files in a folder with almost its name":
        import shutil

        almost = checkout.parent / (checkout.name + " ")
        shutil.copytree(checkout, almost)
        shutil.rmtree(almost / ".git")
        git(checkout, "config", "core.worktree", str(almost))
        (checkout / "one").write_text("an edit that git does not look at\n")
    elif what == "a store that names another one":
        copy = folder.parent / "copy"
        git(folder.parent, "clone", "--quiet", str(checkout), str(copy))
        for key in ("item", "package", "branch"):
            git(copy, "config", "remoteworktree." + key, git(checkout, "config", "remoteworktree." + key))
        git(copy, "remote", "remove", "origin")
        commit(checkout, "only-here.txt")
        git(checkout, "reset", "--quiet", "--hard", "HEAD~1")
        (checkout / ".git" / "commondir").write_text(str(copy / ".git") + "\n")
    elif what == "a monitor that reports nothing":
        monitor = folder.parent / "monitor"
        monitor.write_text("#!/bin/sh\nprintf 'token\\0'\n")
        monitor.chmod(0o755)
        git(checkout, "config", "core.fsmonitor", str(monitor))
        git(checkout, "config", "core.fsmonitorHookVersion", "2")
        git(checkout, "status")
        git(checkout, "status")
        (checkout / "one").write_text("an edit that the monitor does not report\n")
        assert git(checkout, "status", "--porcelain") == ""
    elif what == "notes":
        git(checkout, "notes", "add", "-m", "a thought")
    elif what == "a stash without its list":
        (checkout / "one").write_text("changed\n")
        git(checkout, "stash", "--quiet")
        (checkout / ".git" / "logs" / "refs" / "stash").unlink()
        assert git(checkout, "stash", "list") == ""
    elif what == "a copy that the Mac has no more":
        git(repo, "switch", "--quiet", "-c", "feature")
        commit(repo, "feature.txt")
        git(repo, "switch", "--quiet", "main")
        assert remote_worktree.main(["send", "prices", "--repo", str(repo), "--from", "feature", "--remote-host", "oci-box"]) == 0
        planned = clean("prices", "--remote-host", "oci-box", "--dry-run")
        assert str(checkout) in deleted(planned)  # the Mac still has the branch: nothing is lost with the copy
        git(repo, "branch", "-D", "feature")
    elif what == "a hidden change":
        git(checkout, "update-index", "--assume-unchanged", "one")
        (checkout / "one").write_text("an edit that git status does not show\n")
    else:
        (checkout / ".git" / "rebase-merge").mkdir()
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "two").exists() and reason in kept(result)[str(checkout)] and str(scratch) in deleted(result)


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


@pytest.mark.parametrize("order", ["as recorded", "the other way round"])
def test_a_checkout_goes_after_the_one_that_holds_a_clone_of_it(hosted, box, tmp_path, order):
    repo, folder, checkout, scratch, trial, backup = hosted
    library, other = second_checkout(hosted, box, tmp_path)
    assert remote_worktree.main(["send", "prices", "--repo", str(repo), "--remote-host", "oci-box"]) == 0  # its main, with the merge
    (other / ".git" / "info" / "exclude").write_text("*.db\n")
    git(box, "clone", "--quiet", str(checkout), str(other / "copy.db"))  # ignored there by its name
    if order == "the other way round":
        of = folder.parent.parent / ".local/state/agents/item_cleanup/prices.json"
        one = json.loads(of.read_text())
        one["paths"].reverse()
        of.write_text(json.dumps(one))
    result = clean("prices", "--remote-host", "oci-box", "--discard-ignored")
    assert not checkout.exists() and not other.exists(), kept(result)


@pytest.mark.parametrize("where", ["in the scratch folder", "the scratch folder itself"])
def test_a_checkout_waits_for_a_clone_in_the_scratch_folder_that_something_else_holds(hosted, where):
    repo, folder, checkout, scratch, trial, backup = hosted
    assert remote_worktree.main(["send", "prices", "--repo", str(repo), "--remote-host", "oci-box"]) == 0  # its main, with the merge
    git(folder, "clone", "--quiet", str(checkout), str(folder / "new"))
    if where == "in the scratch folder":
        (folder / "new").rename(scratch / "clone")
        needed = scratch / "prompt.txt"
    else:
        for one in (folder / "new").iterdir():
            one.rename(scratch / one.name)
        (folder / "new").rmdir()
        (scratch / "prompt.txt").unlink()
        needed = scratch / "one"
    call("keep", "prices", needed, "--because", "F1", "--remote-host", "oci-box")
    for more in (["--dry-run"], []):  # the dry run says what the real call does
        result = clean("prices", "--remote-host", "oci-box", *more)
        assert str(checkout) not in deleted(result) and "that goes first" in kept(result)[str(checkout)]
    assert (checkout / "two").exists()
    call("keep", "prices", needed, "--no-longer", "--remote-host", "oci-box")
    assert str(checkout) in deleted(clean("prices", "--remote-host", "oci-box", "--dry-run"))
    result = clean("prices", "--remote-host", "oci-box")
    assert not checkout.exists() and not scratch.exists(), kept(result)


@pytest.mark.parametrize("why", ["both hold clones", "the one with the clone has work of its own"])
def test_a_dry_run_over_two_checkouts_says_what_the_real_call_does(hosted, box, tmp_path, why):
    repo, folder, checkout, scratch, trial, backup = hosted
    library, other = second_checkout(hosted, box, tmp_path)
    assert remote_worktree.main(["send", "prices", "--repo", str(repo), "--remote-host", "oci-box"]) == 0
    for one in (checkout, other):
        (one / ".git" / "info" / "exclude").write_text("*.db\n")
    git(box, "clone", "--quiet", str(checkout), str(other / "copy.db"))
    if why == "both hold clones":
        git(box, "clone", "--quiet", str(other), str(checkout / "copy.db"))
    else:
        commit(other, "only-here.txt")
    planned = clean("prices", "--remote-host", "oci-box", "--discard-ignored", "--dry-run")
    real = clean("prices", "--remote-host", "oci-box", "--discard-ignored")
    for result in (planned, real):
        assert {str(checkout), str(other)} <= set(kept(result)) and not {str(checkout), str(other)} & set(deleted(result))
    assert "that goes first" in kept(planned)[str(checkout)] and "that goes first" in kept(real)[str(checkout)]
    assert planned["freed_bytes"] == real["freed_bytes"] and checkout.exists() and other.exists()


def test_a_checkout_that_is_replaced_during_the_last_look_at_what_is_beside_it_stays(mac, monkeypatch):
    folder, worktree, scratch, trial, backup = mac.item()
    (folder / "host").mkdir()
    checkout = clone_in(mac, folder / "host", "shop")
    record("prices", checkout, "checkout", "--repo", str(mac.repo), "--branch", "roadmap/prices")
    guard = {"item": "prices", "path": str(checkout), "repo": str(mac.repo), "branch": "roadmap/prices", **{key: host_part.identity(str(checkout))[key] for key in ("dev", "ino", "born")}}
    assert host_part.guard_faults(guard) == []
    real = host_part.holds_a_repository

    def slow(path, itself):
        if checkout.exists() and not (folder / "away").exists():
            checkout.rename(folder / "away")
            clone_in(mac, folder / "host", "shop")
        return real(path, itself)

    monkeypatch.setattr(host_part, "holds_a_repository", slow)
    assert "another object than the one recorded" in host_part.guard_faults(guard)[0]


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


def test_a_checkouts_repository_is_recorded_whole_and_is_the_one_it_was_made_from(hosted, tmp_path, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    made = json.loads((folder.parent.parent / ".local/state/agents/item_cleanup/prices.json").read_text())
    assert [entry["repo"] for entry in made["paths"] if entry["kind"] == "checkout"] == [str(repo.resolve())]
    call("forget", "prices", checkout, "--remote-host", "oci-box")
    monkeypatch.chdir(repo.parent)
    assert record("prices", checkout, "checkout", "--repo", repo.name, "--branch", "roadmap/prices", "--remote-host", "oci-box")["changed"]
    made = json.loads((folder.parent.parent / ".local/state/agents/item_cleanup/prices.json").read_text())
    assert [entry["repo"] for entry in made["paths"] if entry["kind"] == "checkout"] == [str(repo.resolve())]
    status, said = record("dates", checkout, "checkout", "--repo", str(tmp_path), "--branch", "roadmap/dates", "--remote-host", "oci-box")
    assert status == 2 and "is not this machine's repository of" in said


def test_a_backup_missing_on_this_machine_keeps_the_branch_here_and_the_checkout_with_it(hosted, tmp_path):
    repo, folder, checkout, scratch, trial, backup = hosted
    ours = tmp_path / "mac" / "ours.db"
    ours.write_text("a backup on this machine\n")
    assert record("dates", ours, "backup")["changed"]
    ours.unlink()
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "two").exists() and "roadmap/prices" in git(repo, "branch")
    assert "nothing was deleted" in kept(result)[str(checkout)] and str(ours) in kept(result)[str(checkout)]
    assert call("forget", "dates", ours)["changed"]
    assert str(checkout) in deleted(clean("prices", "--remote-host", "oci-box")) and "roadmap/prices" not in git(repo, "branch")


def test_a_corrected_repository_of_a_checkout_is_taken_into_its_record(hosted, tmp_path):
    repo, folder, checkout, scratch, trial, backup = hosted
    other = tmp_path / "other" / "package"
    other.parent.mkdir()
    git(tmp_path, "clone", "--quiet", str(repo), str(other))

    def recorded():
        entries = json.loads((folder.parent.parent / ".local/state/agents/item_cleanup/prices.json").read_text())["paths"]
        return [entry["repo"] for entry in entries if entry["kind"] == "checkout"]

    again = ["--branch", "roadmap/prices", "--remote-host", "oci-box"]
    assert record("prices", checkout, "checkout", "--repo", str(repo), *again)["changed"] is False
    assert record("prices", checkout, "checkout", "--repo", str(other), *again)["changed"] is True
    assert recorded() == [str(other.resolve())]


def test_a_repository_here_that_answers_for_another_one_removes_nothing(hosted, tmp_path):
    repo, folder, checkout, scratch, trial, backup = hosted
    full = tmp_path / "full"
    git(tmp_path, "clone", "--quiet", str(repo), str(full))
    git(full, "branch", "roadmap/prices")
    (repo / ".git" / "commondir").write_text(str(full / ".git") + "\n")
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "two").exists() and "no repository with branches and objects of its own" in kept(result)[str(checkout)]
    assert "roadmap/prices" in git(full, "branch")


def test_a_repository_that_vanished_while_the_host_deleted_is_not_replaced_by_one_around_it(hosted, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script

    def vanish_after(host, action, *arguments, **options):
        result = script(host, action, *arguments, **options)
        if action == "delete":
            git(repo.parent, "init", "--quiet", "--initial-branch", "main")
            git(repo.parent, "fetch", "--quiet", str(repo), "+main:main", "roadmap/prices:roadmap/prices", "--update-head-ok")
            (repo / ".git").rename(repo.parent / "away")
        return result

    monkeypatch.setattr(remote_worktree, "_host_script", vanish_after)
    result = clean("prices", "--remote-host", "oci-box")
    assert "is no repository of its own any more" in [entry for entry in result["deleted"] if entry["kind"] == "checkout"][0]["branch_kept_because"]
    assert "roadmap/prices" in git(repo.parent, "branch")


def test_another_repository_that_came_while_the_host_deleted_keeps_its_branch(hosted, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script

    def replace_after(host, action, *arguments, **options):
        result = script(host, action, *arguments, **options)
        if action == "delete":
            repo.rename(repo.parent / "away")
            git(repo.parent, "clone", "--quiet", str(repo.parent / "away"), str(repo))
            git(repo, "branch", "roadmap/prices", "main")
        return result

    monkeypatch.setattr(remote_worktree, "_host_script", replace_after)
    result = clean("prices", "--remote-host", "oci-box")
    assert "is another repository by now" in [entry for entry in result["deleted"] if entry["kind"] == "checkout"][0]["branch_kept_because"]
    assert "roadmap/prices" in git(repo, "branch")


def test_a_repository_that_was_replaced_while_the_host_was_looked_at_removes_nothing(hosted, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script

    def replace_after(host, action, *arguments, **options):
        result = script(host, action, *arguments, **options)
        if action == "inspect" and not (repo.parent / "away").exists():
            repo.rename(repo.parent / "away")
            git(repo.parent, "clone", "--quiet", str(repo.parent / "away"), str(repo))
        return result

    monkeypatch.setattr(remote_worktree, "_host_script", replace_after)
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "two").exists() and "is another repository by now than at the beginning" in kept(result)[str(checkout)]


def test_a_branch_that_moved_while_the_host_deleted_stays(hosted, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    script = remote_worktree._host_script

    def move_after(host, action, *arguments, **options):
        result = script(host, action, *arguments, **options)
        if action == "delete":
            git(repo, "switch", "--quiet", "roadmap/prices")
            commit(repo, "later.txt")
            git(repo, "switch", "--quiet", "-c", "elsewhere")  # HEAD has the commit, main does not
        return result

    monkeypatch.setattr(remote_worktree, "_host_script", move_after)
    result = clean("prices", "--remote-host", "oci-box")
    assert str(checkout) in deleted(result), kept(result)
    assert "roadmap/prices" in git(repo, "branch")
    assert "not merged into main" in [entry for entry in result["deleted"] if entry["kind"] == "checkout"][0]["branch_kept_because"]


def test_a_repository_around_the_recorded_one_does_not_answer_for_it(hosted):
    """The recorded repository lost its .git, and its folder lies in another repository, which git finds instead."""
    repo, folder, checkout, scratch, trial, backup = hosted
    git(repo.parent, "init", "--quiet", "--initial-branch", "main")
    git(repo.parent, "fetch", "--quiet", str(repo), "+main:main", "roadmap/prices:roadmap/prices", "--update-head-ok")
    (repo / ".git").rename(repo.parent / "away")
    result = clean("prices", "--remote-host", "oci-box")
    assert (checkout / "two").exists() and "is not the top folder of a git repository" in kept(result)[str(checkout)]
    assert "roadmap/prices" in git(repo.parent, "branch")


def test_the_callers_git_variables_do_not_reach_the_removal_on_either_machine(hosted, tmp_path, monkeypatch):
    repo, folder, checkout, scratch, trial, backup = hosted
    (checkout / "one").write_text("staged work\n")
    git(checkout, "add", "one")
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    git(empty, "init", "--quiet", "--initial-branch", "main")
    monkeypatch.setenv("GIT_DIR", str(empty / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(empty / "index"))
    result = clean("prices", "--remote-host", "oci-box")
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert (checkout / "two").exists() and "files that are not committed" in kept(result)[str(checkout)]
    assert "roadmap/prices" in git(repo, "branch")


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
