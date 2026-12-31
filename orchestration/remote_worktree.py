"""Keep an item's checkout on a remote host, filled from and brought back to this machine's repository.

A roadmap's item can have its worker on another machine.  Its checkout there is a repository of its own,
``~/worktrees/<item>/<package>``, not a git worktree of the host's own checkout of the project: that one may be
what a nightly job runs, its ``main`` lacks merges that this machine has not pushed, and every git command of
the worker would touch the same ``.git``.  The new repository has no remote, so a bare ``git push`` goes nowhere.

Commits travel only on request of this machine, straight over SSH: ``create`` and ``send`` push a branch from here to
``refs/remotes/mac/<branch>`` there, ``fetch`` takes the item's branch back.  All of it is fast-forward only.

``remove`` deletes a folder with everything in it.  So it checks both machines first, and hands what it saw to the
deletion, which looks again and does nothing if anything has changed.  ``create`` leaves a mark in the repository's
git config, and no other folder is ever touched.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import item_cleanup_host


ITEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SENT = "refs/remotes/mac/"
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
SSH_FAILED = 255
SECONDS = 60
TRANSFER_SECONDS = 600
# Runs on the host with its own python3, so it uses nothing but the standard library.  argv: the action, the item, the
# package, and for "make" the branch, for "delete" what "inspect" printed before.  What it cannot see it does not take
# for nothing: a git command that fails unexpectedly ends the action before anything is made or deleted.
HOST_SCRIPT = r'''
import json, os, shutil, subprocess, sys
for name in [name for name in os.environ if name.startswith("GIT_")]:
    del os.environ[name]  # a caller's GIT_DIR or GIT_INDEX_FILE would make git answer for something else
os.environ.update(GIT_NO_REPLACE_OBJECTS="1", GIT_GRAFT_FILE=os.devnull)  # history as it was made, not as somebody patched it
os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false")  # git looks at the files itself
action, item, package = sys.argv[1:4]
CACHES = ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache")
home = os.path.realpath(os.path.expanduser("~"))
folder = os.path.join(home, "worktrees", item)
path = os.path.join(folder, package)

class Unknown(Exception):
    pass

def git(*arguments, nothing=()):
    """Return the output.  Only an exit status in "nothing" means that there is none; any other failure ends the look."""
    done = subprocess.run(["git", "-C", path, *arguments], capture_output=True)
    done.stdout, done.stderr = (text.decode("utf-8", "surrogateescape") for text in (done.stdout, done.stderr))  # names as they are
    if done.returncode and done.returncode not in nothing:
        raise Unknown("git " + arguments[0] + " failed in " + path + ": " + done.stderr.strip())
    return "" if done.returncode else done.stdout

def size(name):
    total = 0
    top = os.path.join(path, name)
    if os.path.islink(top) or not os.path.isdir(top):
        return os.lstat(top).st_size
    for root, _, files in os.walk(top):
        total += sum(os.lstat(os.path.join(root, file)).st_size for file in files)
    return total

def inspect():
    if os.path.realpath(folder) != folder:
        raise Unknown(folder + " is reached through a link, it is really " + os.path.realpath(folder))
    if not os.path.lexists(path):
        return {"path": path, "exists": False}
    seen = {"path": path, "exists": True, "real_path": os.path.realpath(path)}
    top = git("rev-parse", "--show-toplevel", nothing=(128,)).removesuffix("\n") if os.path.isdir(os.path.join(path, ".git")) else ""
    seen["repository"] = bool(top) and os.path.realpath(top) == seen["real_path"]
    if not seen["repository"] or seen["real_path"] != path:
        return seen
    seen["mark"] = {key: git("config", "--local", "remoteworktree." + key, nothing=(1,)).removesuffix("\n") for key in ("item", "package", "branch")}
    seen["head"] = git("rev-parse", "--verify", "--quiet", "HEAD", nothing=(1,)).removesuffix("\n")
    seen["head_branch"] = git("symbolic-ref", "--short", "--quiet", "HEAD", nothing=(1,)).removesuffix("\n")
    refs = git("for-each-ref", "--format=%(objectname) %(refname)").split("\n")  # every ref: notes and copies too
    seen["refs"] = {name: commit for commit, name in (line.split(" ", 1) for line in refs if line) if name != "refs/stash"}
    # By its ref too: without a reflog the list is empty, and the stash is still there.
    seen["stashes"] = len([line for line in git("stash", "list").split("\n") if line]) or int(bool(git("rev-parse", "--verify", "--quiet", "refs/stash", nothing=(1,)).removesuffix("\n")))
    seen["worktrees"] = git("worktree", "list", "--porcelain").count("worktree ")
    entries = [e for e in git("status", "--porcelain", "-z", "--ignored", "--untracked-files=normal", "--no-renames").split("\0") if e]
    seen["uncommitted"] = [e for e in entries if not e.startswith("!!")]
    ignored = [e[3:] for e in entries if e.startswith("!!")]
    kept = [name for name in ignored if os.path.basename(name.rstrip("/")) not in CACHES and not name.endswith(".pyc")]
    seen["ignored"] = [{"path": name, "bytes": size(name)} for name in kept]
    if checks:  # for a removal: what git's status does not tell
        try:
            other = checks["another_store"](path, os.path.join(path, ".git"))
            if other:
                raise Unknown("git answers for " + path + " from another store, " + other + ": what its own holds is not known")
            seen["not_judged"] = checks["not_judged"](path)
        except checks["Unknown"] as exc:
            raise Unknown(str(exc))
    return seen

def make(branch):
    """Make an empty repository with its mark.  The mark's last part comes last, so a whole mark is a whole repository."""
    os.makedirs(folder, exist_ok=True)
    os.mkdir(path)
    git("init", "--quiet")
    for key, value in (("item", item), ("package", package), ("branch", branch)):
        git("config", "remoteworktree." + key, value)

try:
    seen = inspect()
    if action == "make" and not seen["exists"]:
        make(sys.argv[4])
        seen = inspect()
except (OSError, Unknown) as exc:
    print(json.dumps({"unknown": str(exc)}))
    sys.exit(0)
if action == "delete":
    if seen != json.loads(sys.argv[4]):
        print(json.dumps({"deleted": False, "now": seen}))
        sys.exit(0)
    if len(sys.argv) > 5:
        # The cleanup's own last look, in the run that deletes: the same object, nothing protected in it, nobody using it.
        # The cleanup's lock is held from here until the folder is gone, so that no record or keep can come between;
        # and what git says of the checkout is asked once more under it, because the wait for the lock took time.
        guard = json.loads(sys.argv[5])
        with checks["locked"](guard["item"]):
            try:
                again = inspect()
            except (OSError, Unknown) as exc:
                print(json.dumps({"unknown": str(exc)}))
                sys.exit(0)
            if again != seen:
                print(json.dumps({"deleted": False, "now": again}))
                sys.exit(0)
            faults = guard_faults(guard) if guard.get("path") == path else ["the cleanup judged " + str(guard.get("path")) + ", not " + path]
            if faults:
                print(json.dumps({"deleted": False, "guard": faults}))
                sys.exit(0)
            shutil.rmtree(path)
            # The item's folder, if it is empty now, goes under the same lock and only if nothing protects it.
            left = sorted(os.listdir(folder))
            kept = [] if left else checks["folder_faults"](guard["item"], guard.get("idle_sessions", ()), guard.get("helpers", ()))
            if not left and not kept:
                os.rmdir(folder)
            print(json.dumps({"deleted": True, "left_in_item_folder": left, **({"item_folder_kept_because": kept} if kept else {})}))
            sys.exit(0)
    shutil.rmtree(path)
    left = sorted(os.listdir(folder))
    if not left:
        os.rmdir(folder)
    print(json.dumps({"deleted": True, "left_in_item_folder": left}))
else:
    print(json.dumps(seen))
'''


def refuse(message: str) -> handoff.HandoffError:
    return handoff.HandoffError(message, 2)


def _run(argv: list[str], *, timeout: float = SECONDS, stdin: str = "") -> subprocess.CompletedProcess[str]:
    # Without the caller's own git variables: a GIT_DIR would make every answer that of another repository.
    inherited = {name: value for name, value in handoff_launcher._process_env().items() if not name.startswith("GIT_")}  # noqa: SLF001
    environment = {**inherited, "GIT_SSH_COMMAND": " ".join(SSH), "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}
    try:
        done = subprocess.run(argv, input=stdin.encode(), capture_output=True, env=environment, timeout=timeout)
        done.stdout, done.stderr = (text.decode("utf-8", "surrogateescape") for text in (done.stdout, done.stderr))  # names as they are
        return done
    except (OSError, subprocess.SubprocessError) as exc:
        raise handoff_launcher.AdapterError(f"{argv[0]} failed: {exc}") from exc


def _on_host(host: str, argv: list[str], *, timeout: float = SECONDS) -> str:
    done = _run([*SSH, host, shlex.join(argv)], timeout=timeout)
    if done.returncode == SSH_FAILED:
        raise handoff_launcher.AdapterError(f"{host} does not answer: {done.stderr.strip()} (is it running?)")
    if done.returncode != 0:
        raise handoff_launcher.AdapterError(f"{' '.join(argv[:2])} failed on {host}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def _git(repo: Path, *arguments: str, timeout: float = SECONDS) -> str:
    done = _run(["git", "-C", str(repo), *arguments], timeout=timeout)
    if done.returncode != 0:
        raise handoff_launcher.AdapterError(f"git {arguments[0]} failed in {repo}: {(done.stderr or done.stdout).strip()}")
    return done.stdout.removesuffix("\n")


def _commit(repo: Path, branch: str) -> str | None:
    done = _run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
    return done.stdout.strip() if done.returncode == 0 else None


def _is_in(repo: Path, commit: str, branch: str) -> bool:
    """Say whether this machine's branch holds the commit.  A commit that is unknown here is not in it."""
    return _run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, f"refs/heads/{branch}"]).returncode == 0


def _top_of_a_repository(repo: Path) -> None:
    """Refuse a folder that is no repository itself: git would answer for one around it."""
    if not repo.is_dir() or os.path.realpath(_git(repo, "rev-parse", "--show-toplevel")) != str(repo):
        raise refuse(f"{repo} is not the top folder of a git repository")


def _unsettled_here(item: str) -> str:
    """What stops a cleanup on this machine: something on record here that is not at its place.  Empty if nothing does."""
    try:
        open_records = item_cleanup_host.not_settled(item, [item_cleanup_host.read_record(item), *item_cleanup_host.other_records(item)])
    except (item_cleanup_host.Unknown, item_cleanup_host.Refused, OSError) as exc:
        return f"the records of this machine cannot be looked at: {exc}"
    return item_cleanup_host.stop_reason(open_records) if open_records else ""


def _is_held(repo: Path, commit: str) -> bool:
    """Say whether any ref of this machine's repository contains the commit."""
    done = _run(["git", "-C", str(repo), "for-each-ref", "--count=1", f"--contains={commit}", "--format=%(refname)"])
    return done.returncode == 0 and bool(done.stdout.strip())


def _host_script(host: str, *arguments: str, removing: bool = False) -> dict[str, Any]:
    """Run the host's script.  For a removal the cleanup's own checks go with it, in a namespace of their own."""
    prelude = "checks = {}\n"
    if removing:
        source = Path(item_cleanup_host.__file__).read_text(encoding="utf-8")
        prelude = f"CHECKS = {source!r}\nchecks = {{'__name__': 'checks'}}\nexec(CHECKS, checks)\nguard_faults = checks['guard_faults']\n"
    # Looking at a large checkout and deleting it can take minutes, and a deletion that is under way is not to be left.
    seen = json.loads(_on_host(host, ["python3", "-c", prelude + HOST_SCRIPT, *arguments], timeout=TRANSFER_SECONDS))
    if "unknown" in seen:
        raise refuse(f"stopped on {host}, and nothing was deleted: {seen['unknown']}")
    return seen


def _own(seen: dict[str, Any], item: str, package: str, branch: str | None) -> dict[str, Any]:
    """Refuse a folder that ``create`` did not make for this item, package and branch."""
    if not seen["exists"]:
        raise refuse(f"{seen['path']} does not exist on the host: create it first")
    if seen["real_path"] != seen["path"]:
        raise refuse(f"{seen['path']} is reached through a link, it is really {seen['real_path']}: not touched")
    mark = seen.get("mark") or {}
    if not seen["repository"] or (mark.get("item"), mark.get("package")) != (item, package):
        raise refuse(f"{seen['path']} was not made by this command for item {item}: not touched")
    if branch is not None and mark.get("branch") != branch:
        raise refuse(f"the branch of {seen['path']} is {mark.get('branch') or 'unknown'}, not {branch}")
    return seen


def _url(host: str, item: str, package: str) -> str:
    return f"{host}:worktrees/{item}/{package}"


def _push(repo: Path, url: str, branch: str) -> str:
    commit = _commit(repo, branch)
    if commit is None:
        raise refuse(f"{repo} has no branch {branch}")
    # The commit, not the branch's name: another session may move the branch while this runs.
    _git(repo, "push", "--quiet", url, f"{commit}:{SENT}{branch}", timeout=TRANSFER_SECONDS)
    return commit


def create(host: str, repo: Path, item: str, branch: str, source: str) -> dict[str, Any]:
    package = repo.name
    if _run(["git", "check-ref-format", "--branch", branch]).returncode != 0:
        raise refuse(f"{branch} is not a valid branch name")
    if _commit(repo, branch) is not None:
        raise refuse(f"{repo} already has a branch {branch}")
    if _commit(repo, source) is None:
        raise refuse(f"{repo} has no branch {source}")
    seen = _host_script(host, "inspect", item, package)
    if seen["exists"]:
        # An earlier call that broke off before the checkout left a marked repository without a commit: go on with it.
        if _own(seen, item, package, branch)["head"] or seen["uncommitted"]:
            raise refuse(f"{seen['path']} already exists on {host}")
    else:
        _own(_host_script(host, "make", item, package, branch), item, package, branch)
    commit = _push(repo, _url(host, item, package), source)
    _on_host(host, ["git", "-C", f"worktrees/{item}/{package}", "checkout", "--quiet", "--no-track", "-b", branch, commit])
    return {"path": seen["path"], "branch": branch, "commit": commit, "from": f"mac/{source}"}


def send(host: str, repo: Path, item: str, source: str) -> dict[str, Any]:
    seen = _own(_host_script(host, "inspect", item, repo.name), item, repo.name, None)
    return {"path": seen["path"], "sent": f"mac/{source}", "commit": _push(repo, _url(host, item, repo.name), source)}


def fetch(host: str, repo: Path, item: str, branch: str) -> dict[str, Any]:
    seen = _own(_host_script(host, "inspect", item, repo.name), item, repo.name, branch)
    before = _commit(repo, branch)
    _git(repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", _url(host, item, repo.name),
         f"refs/heads/{branch}:refs/heads/{branch}", timeout=TRANSFER_SECONDS)
    commit = _commit(repo, branch)
    return {
        "path": seen["path"], "branch": branch, "before": before, "commit": commit,
        # With a file that is not committed, or on another commit, the tests there ran on something else than this commit.
        "ready_to_merge": seen["head_branch"] == branch and seen["head"] == commit and not seen["uncommitted"],
        "host_is_on": seen["head_branch"] or "no branch",
        "uncommitted_on_host": seen["uncommitted"], "ignored_on_host": seen["ignored"],
    }


def remove(
    host: str, repo: Path, item: str, branch: str, main_branch: str, discard_ignored: bool,
    guard: dict[str, Any] | None = None, dry_run: bool = False,
) -> dict[str, Any]:
    """Delete an item's checkout on a host and this machine's branch, if everything in it is in this machine's main.

    ``guard`` is the cleanup's judgment of the checkout (``item_cleanup``): the host's script then looks once more,
    in the run that deletes, whether the path is still the recorded object, holds nothing protected and is used by
    nobody.  ``dry_run`` makes every check and deletes nothing.
    """
    _top_of_a_repository(repo)
    try:
        if not item_cleanup_host.is_repository(str(repo)):
            raise refuse(f"nothing was deleted: {repo} is no repository with branches and objects of its own, so it cannot say what is kept here")
        judged = item_cleanup_host.store_of(str(repo))
    except item_cleanup_host.Unknown as exc:
        raise refuse(f"nothing was deleted: {exc}") from exc
    if guard is not None and (stopped := _unsettled_here(item)):
        raise refuse(f"nothing was deleted: the branch {branch} of {repo} would go with the checkout, and {stopped}")
    seen = _own(_host_script(host, "inspect", item, repo.name, removing=True), item, repo.name, branch)
    faults = []
    if seen["head_branch"] != branch:
        faults.append(f"it is on {seen['head_branch'] or 'no branch'}, not on {branch}")
    if seen["uncommitted"]:
        faults.append(f"files that are not committed: {', '.join(seen['uncommitted'])}")
    if seen["stashes"]:
        faults.append(f"{seen['stashes']} stash(es)")
    if seen["worktrees"] > 1:
        faults.append("other worktrees that belong to it (git worktree list)")
    for name, commit in {"HEAD": seen["head"], **seen["refs"]}.items():
        # A remote-tracking ref is a copy, such as the one that ``send`` made: it may go while any ref here has its commit.
        copy = name.startswith("refs/remotes/")
        if not commit or not (_is_in(repo, commit, main_branch) or copy and _is_held(repo, commit)):
            faults.append(f"{name} ({commit[:9] or 'no commit'}) is not in {'any ref' if copy else main_branch} of {repo}")
    faults += seen["not_judged"]
    if seen["ignored"] and not discard_ignored:
        listed = ", ".join(f"{entry['path']} ({entry['bytes']} bytes)" for entry in seen["ignored"])
        faults.append(f"files that git ignores, which --discard-ignored would delete: {listed}")
    here = _commit(repo, branch)
    if here is not None:
        if not _is_in(repo, here, main_branch):
            faults.append(f"{branch} of {repo} is not in its {main_branch}")
        if f"branch refs/heads/{branch}" in _git(repo, "worktree", "list", "--porcelain").split("\n"):
            faults.append(f"{branch} is checked out in a worktree of {repo}")
    if faults:
        raise refuse(f"nothing was deleted, {seen['path']} on {host} has: " + "; ".join(faults))
    # The look at the host took its time: what was asked here has to have come from the repository that is meant.
    if not item_cleanup_host.is_repository(str(repo)) or item_cleanup_host.same_object(judged, item_cleanup_host.store_of(str(repo))) is not True:
        raise refuse(f"nothing was deleted: {repo} is another repository by now than at the beginning, run the command again")
    if guard is not None and guard.get("path") != seen["path"]:
        raise refuse(f"nothing was deleted: the cleanup judged {guard.get('path')}, and this removal is of {seen['path']} on {host}")
    if dry_run:
        return {"would_remove": seen["path"]}
    result = _host_script(host, "delete", item, repo.name, json.dumps(seen), *([json.dumps(guard)] if guard is not None else []), removing=True)
    if result.get("guard"):
        raise refuse(f"nothing was deleted: {seen['path']} on {host} must stay: " + "; ".join(result["guard"]))
    if not result["deleted"]:
        raise refuse(f"nothing was deleted: {seen['path']} on {host} changed during the check, run the command again")
    outcome = {"removed": seen["path"], "left_in_item_folder": result["left_in_item_folder"], "branch_deleted": False}
    if result.get("item_folder_kept_because"):
        outcome["item_folder_kept_because"] = result["item_folder_kept_because"]
    if here is not None:
        # The removal on the host took its time: everything about the branch is asked once more, right before it goes.
        try:
            why = item_cleanup_host.delete_merged_branch(item if guard is not None else None, str(repo), judged, branch, main_branch)
        except (item_cleanup_host.Unknown, item_cleanup_host.Refused, OSError) as exc:
            why = str(exc)
        outcome.update({"branch_kept_because": why} if why else {"branch_deleted": True})
    return outcome


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="remote_worktree.sh", formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Keep an item's checkout on a remote host: ~/worktrees/<item>/<name of the repo's folder>, a repository of its\n"
            "own without a remote. Commits travel between it and --repo on this machine over SSH, fast-forward only.\n"
            "Prints one JSON object."
        ),
        epilog=(
            "exit status: 0 done; 2 refused, nothing was changed (the reason is on standard error); 6 SSH or git failed.\n"
            "A create that broke off can be run again with the same arguments.\n\n"
            "examples:\n"
            "  remote_worktree.sh create prices --repo ~/projects/shop --branch roadmap/prices --remote-host oci-box\n"
            "  remote_worktree.sh send prices --repo ~/projects/shop --remote-host oci-box\n"
            "  remote_worktree.sh fetch prices --repo ~/projects/shop --branch roadmap/prices --remote-host oci-box\n"
            "  remote_worktree.sh remove prices --repo ~/projects/shop --branch roadmap/prices --remote-host oci-box\n"
        ),
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    helps = {
        "create": "make the checkout on a new branch; refused if it exists there, or the branch exists here",
        "send": "send this machine's main, or another branch, to refs/remotes/mac/<branch> there, for the worker to merge",
        "fetch": (
            "take the item's branch into this machine's repository. ready_to_merge says whether the host is on that branch at "
            "exactly this commit with no other file, so that tests run there were tests of this commit; "
            "uncommitted_on_host and ignored_on_host (without Python's caches) list what stays on the host"
        ),
        "remove": (
            "delete the checkout, the item's folder if nothing else is in it, and this machine's branch. Refused if the "
            "checkout has anything that this machine's main lacks, or ignored files; what else is in the item's folder "
            "stays and is listed as left_in_item_folder"
        ),
    }
    for name, text in helps.items():
        action = actions.add_parser(name, help=text, description=text)
        action.add_argument("item", help="the item's folder name below ~/worktrees on the host")
        action.add_argument("--repo", type=Path, required=True, help="this machine's repository; its folder name is the package's")
        action.add_argument("--remote-host", required=True, help="SSH host or alias")
        if name != "send":
            action.add_argument("--branch", required=True, help="the item's branch")
        if name in ("create", "send"):
            action.add_argument("--from", dest="source", default="main", metavar="BRANCH", help="branch of this machine (default: main)")
        if name == "remove":
            action.add_argument("--main-branch", default="main", help="the branch that must have every commit (default: main)")
            action.add_argument("--discard-ignored", action="store_true", help="also delete the files that git ignores there")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        host = handoff_launcher._remote_host(args.remote_host)  # noqa: SLF001
        if not ITEM.fullmatch(args.item):
            raise refuse(f"the item {args.item!r} must be a folder name of letters, digits, dots, - and _")
        repo = args.repo.expanduser().resolve()
        if not ITEM.fullmatch(repo.name):
            raise refuse(f"the folder name of {repo} must be of letters, digits, dots, - and _")
        _top_of_a_repository(repo)
        if args.action == "create":
            result = create(host, repo, args.item, args.branch, args.source)
        elif args.action == "send":
            result = send(host, repo, args.item, args.source)
        elif args.action == "fetch":
            result = fetch(host, repo, args.item, args.branch)
        else:
            result = remove(host, repo, args.item, args.branch, args.main_branch, args.discard_ignored)
        print(json.dumps({"action": args.action, "host": host, "item": args.item, **result}, ensure_ascii=False))
        return 0
    except handoff.HandoffError as exc:
        print(f"remote_worktree: {exc}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
