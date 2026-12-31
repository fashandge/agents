import json
import os
import subprocess
from pathlib import Path

import pytest

from agents.orchestration import handoff_launcher
from agents.orchestration import remote_worktree


def git(repo, *arguments):
    return subprocess.run(["git", "-C", str(repo), *arguments], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text="text\n"):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", name)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(box, tmp_path):
    repo = tmp_path / "mac" / "package"
    repo.mkdir(parents=True)
    git(repo, "init", "--quiet", "--initial-branch", "main")
    (repo / ".gitignore").write_text("*.db\n__pycache__/\n")
    git(repo, "add", ".gitignore")
    commit(repo, "one")
    return repo


def run(capsys, action, repo, *options, item="prices", host="oci-box"):
    branch = [] if action == "send" else ["--branch", "roadmap/prices"]
    status = remote_worktree.main([action, item, "--repo", str(repo), "--remote-host", host, *branch, *options])
    captured = capsys.readouterr()
    return status, json.loads(captured.out) if status == 0 else captured.err


@pytest.fixture
def checkout(box, repo, capsys):
    status, result = run(capsys, "create", repo)
    assert status == 0, result
    return box / "worktrees" / "prices" / "package"


def merged(repo, checkout, capsys):
    """The worker commits, and this machine fetches and merges it."""
    commit(checkout, "two")
    assert run(capsys, "fetch", repo)[0] == 0
    git(repo, "merge", "--quiet", "--ff-only", "roadmap/prices")


def test_create_makes_a_repository_without_a_remote_on_a_new_branch(checkout, repo):
    assert git(checkout, "rev-parse", "HEAD", "mac/main").split() == [git(repo, "rev-parse", "main")] * 2
    assert git(checkout, "symbolic-ref", "--short", "HEAD") == "roadmap/prices"
    assert git(checkout, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/roadmap/prices"
    assert git(checkout, "remote") == ""


def test_create_refuses_what_exists(checkout, box, repo, capsys):
    assert run(capsys, "create", repo)[0] == 2
    git(repo, "branch", "roadmap/prices")
    status, message = run(capsys, "create", repo, item="other")
    assert status == 2 and "already has a branch" in message
    assert not (box / "worktrees" / "other").exists()


def test_create_goes_on_after_a_transfer_that_broke_off(box, repo, capsys, monkeypatch):
    push = remote_worktree._push

    def broken(*arguments):
        raise handoff_launcher.AdapterError("connection closed")

    monkeypatch.setattr(remote_worktree, "_push", broken)
    assert run(capsys, "create", repo)[0] == 6
    monkeypatch.setattr(remote_worktree, "_push", push)
    assert run(capsys, "create", repo)[0] == 0
    assert (box / "worktrees/prices/package/one").exists()


def test_create_does_not_take_a_folder_of_somebody_else(box, repo, capsys):
    folder = box / "worktrees/prices/package"
    folder.mkdir(parents=True)
    git(folder, "init", "--quiet")
    status, message = run(capsys, "create", repo)
    assert status == 2 and "not made by this command" in message


def test_create_from_a_held_branch(box, repo, capsys):
    git(repo, "checkout", "--quiet", "-b", "held")
    held = commit(repo, "held")
    status, result = run(capsys, "create", repo, "--from", "held")
    assert (status, result["commit"], result["from"]) == (0, held, "mac/held")


def test_send_moves_main_forward_and_leaves_the_branch(checkout, repo, capsys):
    before = git(checkout, "rev-parse", "HEAD")
    new = commit(repo, "three")
    assert run(capsys, "send", repo)[1]["commit"] == new
    assert git(checkout, "rev-parse", "mac/main", "HEAD").split() == [new, before]


def test_send_does_not_rewind(checkout, repo, capsys):
    commit(repo, "three")
    run(capsys, "send", repo)
    git(repo, "reset", "--quiet", "--hard", "HEAD~1")
    commit(repo, "four")
    assert run(capsys, "send", repo)[0] == 6


def test_fetch_brings_the_branch(checkout, repo, capsys):
    new = commit(checkout, "two")
    status, result = run(capsys, "fetch", repo)
    assert (status, result["before"], result["commit"], result["ready_to_merge"]) == (0, None, new, True)
    assert git(repo, "rev-parse", "roadmap/prices") == new


@pytest.mark.parametrize("change", ["untracked", "modified", "other branch", "detached"])
def test_fetch_says_when_the_host_is_not_at_that_commit(checkout, repo, capsys, change):
    commit(checkout, "two")
    if change == "untracked":
        (checkout / "new").write_text("x")
    elif change == "modified":
        (checkout / "two").write_text("changed")
    elif change == "other branch":
        git(checkout, "checkout", "--quiet", "-b", "aside")
    else:
        git(checkout, "checkout", "--quiet", "--detach")
        commit(checkout, "three")
    result = run(capsys, "fetch", repo)[1]
    assert result["ready_to_merge"] is False
    assert bool(result["uncommitted_on_host"]) == (change in ("untracked", "modified"))


def test_fetch_lists_ignored_files_without_caches(checkout, repo, capsys):
    (checkout / "result.db").write_text("12345")
    (checkout / "__pycache__").mkdir()
    (checkout / "__pycache__" / "a.pyc").write_text("x")
    result = run(capsys, "fetch", repo)[1]
    assert result["ignored_on_host"] == [{"path": "result.db", "bytes": 5}]
    assert result["ready_to_merge"] is True


def test_remove_deletes_the_checkout_and_the_branch(checkout, box, repo, capsys):
    merged(repo, checkout, capsys)
    (checkout / ".git" / "roadmap.md").write_text("the copy of the roadmap, which nothing lists as a file")
    (box / "worktrees" / "neighbour").mkdir()
    status, result = run(capsys, "remove", repo)
    assert (status, result["branch_deleted"], result["left_in_item_folder"]) == (0, True, [])
    assert [entry.name for entry in (box / "worktrees").iterdir()] == ["neighbour"]
    assert git(repo, "branch", "--list", "roadmap/prices") == ""


def test_remove_leaves_what_else_is_in_the_items_folder(checkout, repo, capsys):
    merged(repo, checkout, capsys)
    (checkout.parent / "roadmap.md").write_text("copy")
    (checkout.parent / "sibling").mkdir()
    assert run(capsys, "remove", repo)[1]["left_in_item_folder"] == ["roadmap.md", "sibling"]
    assert (checkout.parent / "roadmap.md").exists() and not checkout.exists()


@pytest.mark.parametrize(("action", "command"), [
    *(("remove", command) for command in ("status", "stash", "worktree", "for-each-ref", "config", "rev-parse", "symbolic-ref")),
    ("fetch", "status"),
])
def test_a_git_that_fails_on_the_host_is_not_taken_for_an_empty_answer(checkout, box, repo, capsys, tmp_path, monkeypatch, action, command):
    merged(repo, checkout, capsys)
    (checkout / "new").write_text("not committed")
    real = subprocess.run(["which", "git"], capture_output=True, text=True).stdout.strip()
    broken = tmp_path / "broken"
    broken.mkdir()
    # Only the host's own look calls git with -C and its checkout.
    (broken / "git").write_text(
        "#!/bin/sh\n"
        f'if [ "$2" = "{checkout.resolve()}" ] && [ "$3" = {command} ]; then echo "fatal: broken" >&2; exit 129; fi\n'
        f'exec {real} "$@"\n'
    )
    (broken / "git").chmod(0o755)
    environment = {**handoff_launcher._process_env(), "PATH": f"{broken}:{os.environ['PATH']}"}
    monkeypatch.setattr(handoff_launcher, "_process_env", lambda: environment)
    status, message = run(capsys, action, repo)
    assert status == 2 and "fatal: broken" in message
    assert (checkout / "new").exists()


def detached_commit(checkout, repo):
    git(checkout, "checkout", "--quiet", "--detach")
    commit(checkout, "lost")


def commit_on_another_branch(checkout, repo):
    git(checkout, "checkout", "--quiet", "-b", "aside")
    commit(checkout, "lost")
    git(checkout, "checkout", "--quiet", "roadmap/prices")


def tagged_commit(checkout, repo):
    commit_on_another_branch(checkout, repo)
    git(checkout, "tag", "kept", "aside")
    git(checkout, "branch", "-D", "aside")


def stash(checkout, repo):
    (checkout / "one").write_text("changed")
    git(checkout, "stash")


@pytest.mark.parametrize(("spoil", "reason"), [
    (lambda checkout, repo: (checkout / "new").write_text("x"), "not committed"),
    (lambda checkout, repo: (checkout / "result.db").write_text("x"), "--discard-ignored"),
    (lambda checkout, repo: commit(checkout, "three"), "is not in main"),
    (detached_commit, "not on roadmap/prices"),
    (commit_on_another_branch, "refs/heads/aside"),
    (tagged_commit, "refs/tags/kept"),
    (stash, "stash"),
    (lambda checkout, repo: git(checkout, "worktree", "add", "--quiet", "--detach", str(checkout.parent / "w")), "other worktrees"),
    (lambda checkout, repo: git(checkout, "config", "remoteworktree.item", "other"), "not made by this command"),
    (lambda checkout, repo: git(checkout, "config", "remoteworktree.branch", "other"), "not roadmap/prices"),
    (lambda checkout, repo: git(repo, "checkout", "--quiet", "roadmap/prices"), "is checked out"),
])
def test_remove_refuses_and_deletes_nothing(checkout, repo, capsys, spoil, reason):
    merged(repo, checkout, capsys)
    spoil(checkout, repo)
    status, message = run(capsys, "remove", repo)
    assert status == 2 and reason in message
    assert (checkout / "one").exists()
    assert git(repo, "branch", "--list", "roadmap/prices")


def test_remove_discards_ignored_files_when_told(checkout, repo, capsys):
    merged(repo, checkout, capsys)
    (checkout / "result.db").write_text("x")
    assert run(capsys, "remove", repo, "--discard-ignored")[0] == 0
    assert not checkout.exists()


@pytest.mark.parametrize("link", ["item", "package"])
def test_remove_does_not_follow_a_link(checkout, box, repo, capsys, link):
    merged(repo, checkout, capsys)
    place = checkout.parent if link == "item" else checkout
    real = box / "elsewhere"
    place.rename(real)
    place.symlink_to(real)
    status, message = run(capsys, "remove", repo)
    assert status == 2 and "link" in message
    assert ((real / "package" if link == "item" else real) / "one").exists()


def test_remove_stops_if_something_changed_after_the_check(checkout, repo, capsys, monkeypatch):
    merged(repo, checkout, capsys)
    script = remote_worktree._host_script

    def change_first(host, action, *arguments, **options):
        if action == "delete":
            (checkout / "late").write_text("x")
        return script(host, action, *arguments, **options)

    monkeypatch.setattr(remote_worktree, "_host_script", change_first)
    status, message = run(capsys, "remove", repo)
    assert status == 2 and "changed during the check" in message
    assert (checkout / "late").exists()


def test_a_host_that_does_not_answer(repo, capsys):
    status, message = run(capsys, "create", repo, host="other-box")
    assert status == 6 and "does not answer" in message


def test_create_does_not_write_through_a_link(box, repo, capsys):
    (box / "elsewhere").mkdir()
    (box / "worktrees").mkdir()
    (box / "worktrees" / "prices").symlink_to(box / "elsewhere")
    status, message = run(capsys, "create", repo)
    assert status == 2 and "link" in message
    assert list((box / "elsewhere").iterdir()) == []


@pytest.mark.parametrize("item", ["..", ".", "a/b", "-x", "", "a b"])
def test_an_item_cannot_leave_the_folder(repo, capsys, item):
    try:
        status, _ = run(capsys, "remove", repo, item=item)
    except SystemExit as exc:  # argparse takes "-x" for an option
        status = exc.code
    assert status == 2


def test_the_repo_must_be_a_top_folder(repo, capsys):
    (repo / "inner").mkdir()
    assert run(capsys, "create", repo / "inner")[0] == 2
