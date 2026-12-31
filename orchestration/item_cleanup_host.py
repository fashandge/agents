"""The part of an item's cleanup that runs on the machine where the item's things are.

It uses nothing but the standard library and git, because ``item_cleanup`` sends this file's source to another
host through ``ssh <host> python3 -c``, where the repository may be an older copy or missing.  On this machine
``item_cleanup`` imports it.  ``remote_worktree`` sends the same source before its own script, so that the last look
before a checkout is deleted is the one that is made here (``guard_faults``).

An item is named by its folder below ``~/worktrees``.  Its record, ``<state>/item_cleanup/<item>.json``, lists what
the item made for its work: a path, its kind, and which object the path was when it was recorded.  Nothing is
deleted that no record names; no name and no age is ever a reason.

What ``clean`` never deletes, it protects: a backup; a path marked with ``keep``; a path that is another object
than the one recorded, or is reached through a link; a path that another item has recorded; a path that a
process uses; a worktree with work that is not committed or not merged; a repository, found anywhere inside what
would be deleted, that holds work of its own.  Protection covers everything below a protected path, and reaches the
folders around it: a folder that contains one is emptied around it, and a worktree that contains one stays whole.
A look that fails protects: what cannot be seen is never taken for nothing.

Where it cannot know, it stops, and does not search.  While a backup or a kept path on record, of any item on this
machine, does not stand at its recorded place as the recorded object, nothing is deleted here (``not_settled``): it
may have been saved anew, which makes it another object, and moved into a folder that would go.  A call settles
it.  And a repository that has or had submodules is never removed (``submodules``).

Every path is looked at twice: once for the plan, which a dry run prints, and again right before it is deleted.
"""

import contextlib
import datetime
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time

VERSION = 1
FOLDER = "item_cleanup"
ITEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
KINDS = ("worktree", "checkout", "scratch", "trial-data", "backup")
EMPTIED = ("scratch", "trial-data")  # kinds whose folder goes with what is in it
CACHES = ("__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache")
LSOF = ("/usr/sbin/lsof", "/usr/bin/lsof")
HELPER = re.compile(r"(\d+)@(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")
MAC_MAIN = "refs/remotes/mac/"  # where a checkout on a host has the main branch of the machine that made it
ENVIRONMENT = {**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}


class Refused(Exception):
    """The call does not fit; nothing was changed."""


class Unknown(Exception):
    """Something could not be looked at.  It is never taken for nothing: what it concerns is protected."""


def canonical(path):
    """The path as the file system itself spells it: links resolved, and where the file system ignores case, the true case.

    Two spellings of one path must not be taken for two paths: a record under one and a deletion under another.
    Where something is there and its spelling cannot be read, as for a file that may not be opened, that is not
    guessed: the call ends, and nothing is deleted by it.  A path where nothing is comes back as it was given.
    """
    path = os.path.realpath(path)
    if hasattr(fcntl, "F_GETPATH"):  # macOS, whose file systems usually ignore case
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except (FileNotFoundError, NotADirectoryError):
            return path
        except OSError as exc:
            raise Unknown("how the file system spells " + path + " cannot be read: " + str(exc))
        try:
            spelled = os.fsdecode(fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0])
        except OSError as exc:
            raise Unknown("how the file system spells " + path + " cannot be read: " + str(exc))
        finally:
            os.close(descriptor)
        if not spelled:
            raise Unknown("how the file system spells " + path + " cannot be read")
        return spelled
    return path


def home():
    return canonical(os.path.expanduser("~"))


@contextlib.contextmanager
def locked(item):
    """Hold this machine's one lock of the cleanup while a record is changed or anything is judged and deleted.

    It is one lock for all items, not one for each: a cleanup judges its paths against every other item's record,
    so another item's ``record`` or ``keep`` must not come between that judgment and the deletion.
    """
    record_file(item)  # refuses a name that is no item's
    os.makedirs(state_dir(), exist_ok=True)
    with open(os.path.join(state_dir(), "cleanup.lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def state_dir():
    return os.path.join(os.environ.get("AGENTS_STATE_DIR") or os.path.join(home(), ".local/state/agents"), FOLDER)


def now():
    """The time as text, fine enough to name one of two records that were made one right after the other."""
    return datetime.datetime.now().isoformat(sep=" ", timespec="microseconds")


def run(argv, cwd=None, timeout=120):
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, env=ENVIRONMENT, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unknown(argv[0] + " failed: " + str(exc))


def git(path, *arguments, nothing=()):
    """Return git's output.  Only an exit status in "nothing" means that there is none; any other failure ends the look."""
    done = run(["git", "-C", path, *arguments])
    if done.returncode and done.returncode not in nothing:
        raise Unknown("git " + arguments[0] + " failed in " + path + ": " + (done.stderr or done.stdout).strip())
    return "" if done.returncode else done.stdout


def under(path, top):
    """Say whether path is top or lies below it."""
    return path == top or path.startswith(top.rstrip(os.sep) + os.sep)


def surely_gone(path):
    """Say whether a path does not exist, for certain.  A path that cannot be looked at now is not gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def born(path, seen):
    """When the object at a path was made, or None where the system does not say.

    The Mac has it in every stat.  Linux has it for GNU stat, not for Python: ``%.9W`` prints it with its fraction,
    as text, which is what the record holds there; whole seconds would not tell an inode number apart that the file
    system handed out again within the same second.  It is asked for only where an inode number has already matched.
    None also where the question failed: ``same_object`` then says that it cannot tell.
    """
    if hasattr(seen, "st_birthtime"):
        return round(seen.st_birthtime, 6)
    try:
        done = subprocess.run(["stat", "-c", "%.9W", path], capture_output=True, text=True, env=ENVIRONMENT, timeout=10)
        value = done.stdout.strip()
        known = float(value) > 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return value if done.returncode == 0 and known else None


def identity(path):
    """Which object a path is: its inode, when it was made, its device, and whether it is a folder.  A link is the link itself."""
    seen = os.lstat(path)
    return {
        "dev": seen.st_dev, "ino": seen.st_ino, "born": born(path, seen),
        "is_dir": stat.S_ISDIR(seen.st_mode), "is_link": stat.S_ISLNK(seen.st_mode),
    }


def same_object(recorded, seen):
    """Say whether a record's identity and an object that is seen now are one object: True, False, or None.

    The inode number and the time when the object was made name it, where both know that time.  The device number
    is no part of it then: the Mac gives a disk another device number at some of its starts, so after a restart
    every record would name "another object".  Only where neither knows the time, on a file system that has none,
    does the device number count.  None means that it cannot be told: one side knows the time and the other does
    not, as when the question for it failed.  Who deletes asks for True; who protects takes None for a yes.
    """
    if recorded.get("ino") != seen.get("ino"):
        return False
    known, now_known = recorded.get("born") is not None, seen.get("born") is not None
    if known and now_known:
        return recorded["born"] == seen["born"]
    if known or now_known:
        return None
    return recorded.get("dev") == seen.get("dev")


def device(path):
    """The file system that a path is on."""
    return os.lstat(path).st_dev


def size(path):
    """The bytes that a path takes on disk, without following a link."""
    try:
        seen = os.lstat(path)
    except OSError:
        return 0
    total = seen.st_blocks * 512
    if stat.S_ISDIR(seen.st_mode):
        for root, folders, files in os.walk(path):
            for name in folders + files:
                try:
                    total += os.lstat(os.path.join(root, name)).st_blocks * 512
                except OSError:
                    pass
    return total


# ---- the records


def record_file(item):
    if not ITEM.fullmatch(item or ""):
        raise Refused("the item " + repr(item) + " must be a folder name of letters, digits, dots, - and _, as below ~/worktrees")
    return os.path.join(state_dir(), item + ".json")


def read_record(item):
    path = record_file(item)
    try:
        with open(path, encoding="utf-8") as lines:
            record = json.load(lines)
    except FileNotFoundError:
        return {"version": VERSION, "item": item, "paths": [], "kept": []}
    except (OSError, ValueError) as exc:
        raise Unknown("the record " + path + " cannot be read: " + str(exc))
    if not isinstance(record, dict) or record.get("version") != VERSION:
        raise Unknown("the record " + path + " is not one of this command's (version " + str(VERSION) + ")")
    if record.get("item") != item:  # a file system that ignores case finds "Prices" for "prices"
        raise Refused("the item is recorded as " + repr(record.get("item")) + ", not " + repr(item) + ": write its name as it is recorded")
    return record


def write_record(record):
    path = record_file(record["item"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + "." + str(os.getpid()) + ".tmp"
    with open(temporary, "w", encoding="utf-8") as lines:
        json.dump(record, lines, ensure_ascii=False, indent=1)
        lines.write("\n")
    os.replace(temporary, path)


def other_records(item):
    """Every other item's record on this machine.  One that cannot be read ends the look."""
    found = []
    try:
        names = sorted(os.listdir(state_dir()))
    except FileNotFoundError:
        return found
    for name in names:
        if name.endswith(".json") and name[:-5] != item and ITEM.fullmatch(name[:-5]):
            found.append(read_record(name[:-5]))
    return found


def checked_path(path):
    """Return a path that may be recorded or kept, or refuse it."""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        raise Refused(path + " is not an absolute path")
    path = os.path.normpath(path)
    if not os.path.lexists(path):
        raise Refused(path + " does not exist: record a thing when it is there")
    if os.path.realpath(path) != path:
        raise Refused(path + " is reached through a link, it is really " + os.path.realpath(path) + ": record the real path")
    path = canonical(path)  # as the file system spells it, whatever case the caller wrote
    if ".git" in path.split(os.sep):
        raise Refused(path + " lies inside a .git folder")
    own = home()
    roots = [own, state_dir(), os.path.join(own, "skills"), os.path.join(own, "dotfiles"), os.path.join(own, "worktrees")]
    projects = os.path.join(own, "projects")
    if os.path.isdir(projects):
        roots += [projects] + [os.path.join(projects, name) for name in os.listdir(projects)]
    for root in roots:
        if under(root, path):
            raise Refused(path + " is " + root + " or a folder around it: that is never an item's to delete")
    return path


def record(item, path, kind, repo=None, branch=None, note=None):
    """Note that the item made this path.  The same call a second time changes nothing."""
    with locked(item):
        return _record(item, path, kind, repo, branch, note)


def _record(item, path, kind, repo, branch, note):
    if kind not in KINDS:
        raise Refused("the kind " + repr(kind) + " is not one of " + ", ".join(KINDS))
    path = checked_path(path)
    is_clone = os.path.isdir(os.path.join(path, ".git"))
    is_worktree = os.path.isfile(os.path.join(path, ".git"))
    if kind in ("worktree", "checkout") and not (repo and branch):
        raise Refused("a " + kind + " is recorded with --repo and --branch: the repository that it belongs to, and the item's branch")
    if kind == "worktree" and not is_worktree:
        raise Refused(path + " is not a git worktree (git worktree add): its .git is not a file")
    if kind == "worktree":
        common = os.path.realpath(os.path.join(path, git(path, "rev-parse", "--git-common-dir").strip()))
        if canonical(common) != os.path.join(canonical(os.path.expanduser(repo)), ".git"):
            raise Refused(path + " is a worktree of " + os.path.dirname(common) + ", not of " + repo)
        repo = canonical(os.path.expanduser(repo))
    if kind == "checkout" and not is_clone:
        raise Refused(path + " is not a repository of its own (remote_worktree.sh create)")
    if kind in EMPTIED and (is_clone or is_worktree):
        raise Refused(
            path + " is a repository: record a worktree as worktree and a host's checkout as checkout. A clone that a worker made "
            "for a trial is recorded with the folder that holds it, and goes only when it holds no work of its own"
        )
    mine = read_record(item)
    here = identity(path)
    another_backup_here = False
    for entry in list(mine["paths"]):
        by_object = is_recorded_object(entry, here)
        by_path = entry["path"] == path or spelled_the_same(entry["path"], path)
        if by_object or by_path:
            if entry["kind"] != kind or (kind in ("worktree", "checkout") and entry.get("branch") != branch):
                raise Refused(path + " is recorded for this item as " + entry["kind"] + (" on " + str(entry.get("branch")) if entry.get("branch") else "") + ": one path has one record")
            if by_object and entry["path"] == path:
                return {"recorded": path, "kind": kind, "changed": False}
            if not by_object and kind == "backup":
                # Another object stands at this path than the backup that was recorded: that one was moved or is
                # gone.  Both are backups, each with a record of its own, and the earlier one's record stops every
                # deletion until somebody settles it: records it where it lies now, or takes it out with forget.
                another_backup_here = True
                continue
            if not by_object:
                raise Refused(
                    path + " is recorded for this item as " + kind + ", and another object stands there now than the one that was "
                    "recorded: nothing there is deleted. If what stands there now is the item's too, take the old record out with "
                    "forget, then record it again"
                )
            # The recorded object, at another place or in another spelling now: the record follows it.  A backup or
            # kept path that another record names inside the old place moved with it and is not at its place now:
            # that stops every deletion until each of them is recorded or kept where it lies.
            before = entry["path"]
            refuse_to_expose(item, before, [mine] + other_records(item))
            entry.update(path=path, **here, moved_from=before, recorded_at=now())
            write_record(mine)
            result = {"recorded": path, "kind": kind, "changed": True, "moved_from": before}
            if kind == "backup":
                misplaced = backup_in_an_emptied_folder(path, [mine] + other_records(item))
                if misplaced:
                    result["misplaced"] = misplaced
            return result
    for other in other_records(item):
        for entry in other["paths"]:
            if same_path(entry, path) and not (kind == entry["kind"] == "worktree" and entry.get("branch") != branch):
                raise Refused(
                    path + " is recorded for item " + other["item"] + " as " + entry["kind"]
                    + ": only a worktree can be two items', each with its own branch"
                )
    entry = {"path": path, "kind": kind, **identity(path), "recorded_at": now()}
    for key, value in (("repo", repo), ("branch", branch), ("note", note)):
        if value:
            entry[key] = value
    result = {"recorded": path, "kind": kind, "changed": True}
    if another_backup_here:
        result["also_on_record"] = (
            "an earlier backup that was recorded at this path, which is another object and is not there now. Nothing is "
            "deleted on this machine until that record is settled: if the earlier backup lies somewhere, record it there; "
            "if the user says that it is gone, forget " + path + " --recorded-at \"<when it was recorded, as list shows>\" "
            "takes its record out and leaves this one"
        )
    if kind == "backup":
        misplaced = backup_in_an_emptied_folder(path, [mine] + other_records(item))
        if misplaced:
            result["misplaced"] = misplaced
    mine["paths"].append(entry)
    write_record(mine)
    return result


def backup_in_an_emptied_folder(path, records):
    """Say where a backup lies that it should not: inside a folder that a cleanup empties."""
    around = [
        e["path"] for r in records for e in r["paths"]
        if e["kind"] in EMPTIED + ("worktree", "checkout") and e["path"] != path and under(path, e["path"])
    ]
    if not around:
        return None
    return (
        "it lies inside " + around[0] + ", which the cleanup empties. It is protected there; move it beside the data "
        "that it backs up and record it again"
    )


def spelled_the_same(recorded, path):
    """Say whether a recorded path is this path in another spelling, on a file system that ignores case."""
    return not surely_gone(recorded) and os.path.realpath(recorded) == recorded and canonical(recorded) == path


def is_recorded_object(entry, seen):
    """Say whether what is seen now is, for certain, the object of a record.  One record names one object."""
    return same_object(entry, seen) is True


def same_path(entry, path):
    """Say whether a record names this path: the same spelling, another spelling of it, or the recorded object moved here."""
    if entry["path"] == path or spelled_the_same(entry["path"], path):
        return True
    try:
        return is_recorded_object(entry, identity(path))
    except OSError:
        return False


def not_settled(records):
    """Each backup and each kept path on record that does not stand at its recorded place as the recorded object.

    Returns [(item, what, path, state)].  A backup or kept file that somebody moved is found again by its inode,
    but one that a tool saved anew (a new object) and that was then moved is not: no search can know it.  So the
    cleanup does not search for those at all.  While one such record on this machine is not settled, of any item,
    nothing is deleted here; a call settles it: the thing is recorded or kept where it lies now, or its record
    is taken out (forget, keep --no-longer) once the user says that it is gone.
    """
    found = []
    for one in records:
        for what, entry in [("backup", e) for e in one["paths"] if e["kind"] == "backup"] + [("kept path", e) for e in one["kept"]]:
            state = state_of(entry)
            if state != "there":
                found.append((one["item"], what, entry["path"], state))
    return found


def lies_now(entry, records):
    """Where the object of a record lies now, in, at or around the folders that any item has recorded: paths.

    Also what could not be read there, because the object may be in it.
    """
    if "ino" not in entry:
        return []
    wanted = {entry["ino"]: [(entry, "the recorded object")]}
    found = []
    for one in records:
        for other in one["paths"]:
            if other["kind"] != "backup" and not surely_gone(other["path"]):
                found += [where for where in moved_here(other["path"], wanted) if where not in found]
    return sorted(found)


def refuse_to_expose(item, path, records):
    """Refuse to take a record away from a path where something stands that only this record keeps from a deletion.

    While a record names a path and another thing stands there, that thing stays, also inside a folder that is
    emptied.  If the record goes, or follows its own thing to another place, the other thing would go with the
    folder around it, and nobody has said that it may.
    """
    try:
        there = identity(path)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:
        raise Unknown("what stands at " + path + " cannot be looked at: " + str(exc))
    entries = [entry for one in records for entry in one["paths"] + one["kept"]]
    if any(entry["path"] == path and same_object(entry, there) is True for entry in entries):
        return  # a record or a keep of its own names it, or it is the very thing whose record this is
    around = [entry["path"] for entry in entries if entry.get("kind", "backup") != "backup" and entry["path"] != path and under(path, entry["path"])]
    if around:
        raise Refused(
            "something else stands at " + path + " now than what was recorded there, inside " + around[0] + ", which the cleanup "
            "deletes; the record at that path is all that keeps it. If it is needed, mark it first: keep " + item + " " + path
            + " --because <...>. If not, delete it or move it away. Then call again"
        )


def the_one(item, entries, made, key, option, path, records):
    """The one record at a path that a forget or a keep --no-longer takes out; anything unclear is refused.

    A path that was used again has a record for each object that stood there.  One call takes out one of them,
    and where there are several the caller names it by the time when it was made: none is chosen for the caller.
    The record of a backup or a kept thing that lies in a recorded folder is not taken out at all: it is what
    stops the cleanup from deleting that thing, and it is settled by recording the thing where it lies.
    """
    chosen = entries if made is None else [entry for entry in entries if entry.get(key) == made]
    if len(chosen) != 1:
        raise Refused(
            path + " has " + str(len(entries)) + " records, one for each thing that stood there"
            + (", and " + str(len(chosen)) + " of them were made at " + made if made is not None else "")
            + ". One call takes out one: name it with " + option + ' "<time>". They were made at: '
            + "; ".join(str(entry.get(key)) + " (its thing is " + state_of(entry) + ")" for entry in entries)
        )
    entry = chosen[0]
    if entry.get("kind", "backup") == "backup" and state_of(entry) != "there":  # a keep has no kind
        where = lies_now(entry, records)
        if where:
            raise Refused(
                path + " keeps this record: its thing lies at " + ", ".join(where[:3]) + " now, and the record is what "
                "protects it. Record or keep it there, and this record follows it"
            )
    refuse_to_expose(item, path, records)
    return entry


def keep(item, path, because=None, no_longer=False, kept_at=None):
    """Mark a path as still needed, or take that back."""
    with locked(item):
        return _keep(item, path, because, no_longer, kept_at)


def _keep(item, path, because, no_longer, kept_at=None):
    path = os.path.normpath(os.path.expanduser(path))
    if os.path.lexists(path) and os.path.realpath(path) == path:
        path = canonical(path)
    mine = read_record(item)
    before = [entry for entry in mine["kept"] if entry["path"] == path]
    if no_longer:
        if not before:
            return {"kept": path, "no_longer": True, "changed": False}
        out = the_one(item, before, kept_at, "at", "--kept-at", path, [mine] + other_records(item))
        mine["kept"] = [entry for entry in mine["kept"] if entry is not out]
        write_record(mine)
        return {"kept": path, "no_longer": True, "changed": True, "kept_at": out.get("at")}
    if not because:
        raise Refused("keep needs --because: what still needs the path, such as a future item")
    path = checked_path(path)
    # A keep is for a path that a cleanup would delete: inside something that an item has recorded, this one or another.
    if not any(under(path, entry["path"]) for one in [mine] + other_records(item) for entry in one["paths"]):
        raise Refused(
            path + " is not inside anything that an item has recorded: nothing would delete it there. If a mark of it "
            "stands at the path where it was before, take that out with keep <that path> --no-longer"
        )
    # A keep names one object.  The same object kept again, here or after it was moved, is the same record; another
    # object at a path that was kept before gets a record of its own, and the earlier one stays until it is settled.
    seen = identity(path)
    kept_now = {"path": path, "because": because, "at": now(), "dev": seen["dev"], "ino": seen["ino"], "born": seen["born"]}
    followed = [entry["path"] for entry in mine["kept"] if is_recorded_object(entry, seen) and entry["path"] != path]
    for old in followed:
        refuse_to_expose(item, old, [mine] + other_records(item))
    earlier = [entry for entry in mine["kept"] if entry["path"] == path and not is_recorded_object(entry, seen)]
    mine["kept"] = [entry for entry in mine["kept"] if not is_recorded_object(entry, seen)] + [kept_now]
    write_record(mine)
    result = {"kept": path, "because": because, "changed": True}
    if followed:
        result["moved_from"] = followed[0]
    if earlier:
        result["also_kept"] = (
            "an earlier mark at this path, which names another object that is not there now. Nothing is deleted on this "
            "machine until that mark is settled: if the earlier thing lies somewhere, keep it there; if it is gone, keep "
            + path + " --no-longer --kept-at \"" + str(earlier[0].get("at")) + "\" takes that mark out and leaves this one"
        )
    return result


def forget(item, path, recorded_at=None):
    """Take one record of a path out of the item's record.

    For a backup that the user has deleted or no longer wants protected: a backup's record never goes by itself,
    and while the backup is not at its place nothing is deleted on this machine.  And for a path where another
    thing stands now than what was recorded: without its record it is not the item's to delete, until it is
    recorded again.  ``the_one`` says which record goes, and refuses where that is not clear.
    """
    with locked(item):
        path = os.path.normpath(os.path.expanduser(path))
        mine = read_record(item)
        found = [entry for entry in mine["paths"] if entry["path"] == path]
        if not found:
            raise Refused(path + " is not on record for item " + item + ": list shows what is recorded")
        out = the_one(item, found, recorded_at, "recorded_at", "--recorded-at", path, [mine] + other_records(item))
        mine["paths"] = [entry for entry in mine["paths"] if entry is not out]
        write_record(mine)
        return {"forgotten": path, "kinds": [out["kind"]], "recorded_at": out.get("recorded_at"), "changed": True}


def protected_objects(item, others):
    """Which objects of other items are protected wherever they lie: inode number -> [(the recorded identity, why)].

    A folder that another item recorded can be moved into, onto or around one of this item's paths; the record
    still names the old place, the object is the same, and it stays.  Backups and kept paths are not in here: they
    are not searched for.  One that is not at its place stops every deletion instead (``not_settled``).
    """
    wanted = {}
    for one in others:
        if one["item"] == item:
            continue
        for entry in one["paths"]:
            if entry["kind"] != "backup" and "ino" in entry:
                wanted.setdefault(entry["ino"], []).append((entry, "item " + one["item"] + " recorded it as " + entry["path"]))
    return wanted


def protected_here(path, seen, wanted):
    """Say why the object at a path is one that a record protects, or None."""
    candidates = wanted.get(seen.st_ino)
    if not candidates:
        return None
    here = {"dev": seen.st_dev, "ino": seen.st_ino, "born": born(path, seen)}
    # Who protects takes "cannot be told" for a yes.
    return next((why for recorded, why in candidates if same_object(recorded, here) is not False), None)


def moved_here(top, wanted):
    """Find what a record protects under another path, in, at or around a folder that would be deleted: path -> reason.

    The folder itself and each folder above it are looked at, and everything below it.  What cannot be looked at
    is not taken for nothing: a folder or a file that cannot be read stays, with what is in it.
    """
    found = {}
    if not wanted:
        return found
    above = top
    while True:  # the path itself and the folders around it
        try:
            why = protected_here(above, os.lstat(above), wanted)
            if why:
                found[above] = why + (", which was moved here" if above != top else ", which is this path now")
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError as exc:
            found[above] = "it could not be looked at: " + str(exc)
        parent = os.path.dirname(above)
        if parent == above:
            break
        above = parent
    if not os.path.isdir(top) or os.path.islink(top):
        return found

    def unreadable(error):
        found[error.filename or top] = "it could not be read, so what is in it is not known: " + str(error)

    for root, folders, files in os.walk(top, followlinks=False, onerror=unreadable):
        for name in folders + files:
            path = os.path.join(root, name)
            try:
                why = protected_here(path, os.lstat(path), wanted)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                found[path] = "it could not be looked at: " + str(exc)
                continue
            if why:
                found[path] = why + ", which was moved here"
        folders[:] = [name for name in folders if os.path.join(root, name) not in found]
    return found


def listing(item=None, sizes=False):
    """What is recorded, whether it is there and still the same object."""
    records = [read_record(item)] if item else [read_record(name[:-5]) for name in sorted(os.listdir(state_dir())) if name.endswith(".json")] if os.path.isdir(state_dir()) else []
    items = []
    for one in records:
        paths = []
        for entry in one["paths"]:
            shown = {key: entry[key] for key in ("path", "kind", "repo", "branch", "note", "recorded_at") if key in entry}
            shown["state"] = state_of(entry)
            if sizes:
                shown["bytes"] = size(entry["path"])
            paths.append(shown)
        items.append({"item": one["item"], "paths": paths, "kept": [{**kept, "state": state_of(kept)} for kept in one["kept"]]})
    return {"items": items}


def state_of(entry):
    """Say whether a recorded path is there as the object that was recorded; anything else is said in words.

    "gone" is only what is certainly not there.  A path that cannot be looked at now, as after a permission was
    taken away or while a disk is not mounted, is not gone: its record stays, and it is protected.
    """
    try:
        seen = identity(entry["path"])
    except (FileNotFoundError, NotADirectoryError):
        return "gone"
    except OSError as exc:
        return "not to be looked at now (" + str(exc) + ")"
    if seen["is_link"] or os.path.realpath(entry["path"]) != entry["path"]:
        return "reached through a link now"
    same = same_object(entry, seen)
    if same is None:
        return "not known to be the recorded object (the time when it was made cannot be compared)"
    if not same:
        return "another object than the one recorded"
    return "there"


# ---- who uses a path


def processes():
    """Every process: its parent, its group, its start as a time of day, and its command."""
    done = run(["ps", "-Ao", "pid=,ppid=,pgid=,lstart=,command="])
    if done.returncode:
        raise Unknown("ps failed: " + done.stderr.strip())
    found = {}
    for line in done.stdout.splitlines():
        fields = line.split(None, 8)
        if len(fields) < 9:
            continue
        try:
            started = time.strftime("%Y-%m-%dT%H:%M:%S", time.strptime(" ".join(fields[3:8]), "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            continue
        found[int(fields[0])] = {"parent": int(fields[1]), "group": int(fields[2]), "started": started, "command": fields[8]}
    return found


def open_files():
    """For each of the user's processes, its working folder and the files that it has open.

    Raises Unknown if lsof is missing or fails: then nobody knows who uses what.
    """
    program = next((name for name in LSOF if os.path.exists(name)), None) or shutil.which("lsof")
    if program is None:
        raise Unknown("there is no lsof on this machine, so nobody knows which process uses a folder")
    done = run([program, "-nP", "-u", str(os.getuid()), "-F", "pfn"])
    if done.returncode or not done.stdout.startswith("p"):
        raise Unknown("lsof failed (" + str(done.returncode) + "): " + done.stderr.strip()[:200])
    found, pid, descriptor = {}, None, None
    for line in done.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
            found[pid] = {"cwd": None, "open": []}
        elif line.startswith("f"):
            descriptor = line[1:]
        elif line.startswith("n") and pid is not None:
            if descriptor == "cwd":
                found[pid]["cwd"] = line[1:]
            else:
                found[pid]["open"].append(line[1:])
    return found


def idle_agents(sessions, herdr="herdr"):
    """Return, for each named session that herdr has idle in a pane, its agent's PID; and what was wrong with the others."""
    agents, faults = {}, []
    if not sessions:
        return agents, faults
    done = run([herdr, "agent", "list"])
    try:
        listed = json.loads(done.stdout)["result"]["agents"]
    except (ValueError, KeyError, TypeError):
        return agents, ["herdr does not answer (herdr agent list), so no session's processes are passed over"]
    for session in sessions:
        found = [a for a in listed if ((a.get("agent_session") or {}).get("value")) == session]
        if not found:
            continue  # its tab is closed: it has no process to pass over
        for agent in found:
            if agent.get("agent_status") not in ("idle", "done"):
                faults.append("the session " + session + " is " + str(agent.get("agent_status")) + " in " + agent["pane_id"] + ", not idle: its processes count as users")
                continue
            info = run([herdr, "pane", "process-info", "--pane", agent["pane_id"]])
            try:
                agents[session] = int(json.loads(info.stdout)["result"]["process_info"]["foreground_process_group_id"])
            except (ValueError, KeyError, TypeError):
                faults.append("herdr does not say which process the session " + session + " is: its processes count as users")
    return agents, faults


class Users:
    """Who uses which path, looked up once for a whole look: the processes, their open files, and who is passed over."""

    def __init__(self, idle_sessions=(), helpers=(), herdr="herdr"):
        self.failed = None
        self.notes = []
        try:
            self.processes = processes()
            self.files = open_files()
            agents, self.notes = idle_agents(list(idle_sessions), herdr)
        except Unknown as exc:
            self.failed = str(exc)
            return
        # Passed over, if they only have their working folder in a path: a named idle agent and its pane's shell ...
        self.passed = set()
        self.agents = set()
        for pid in agents.values():
            process = self.processes.get(pid)
            if process is not None:
                self.passed |= {pid, process["parent"]}
                self.agents.add(pid)
        # ... and a process that the caller named as a helper, if it is that process and such an agent started it,
        # itself or through its children.  A session's helpers are not all in its process group: the watchdog of an
        # MCP server makes a group of its own.
        for word in helpers:
            match = HELPER.fullmatch(word)
            process = self.processes.get(int(match[1])) if match else None
            if match is None:
                self.notes.append("--helper " + word + " is not <PID>@<start> as the dry run prints it: not passed over")
            elif process is None or process["started"] != match[2]:
                self.notes.append("--helper " + word + ": no process with that PID and that start is there now: not passed over")
            elif not self.started_by_a_named_agent(int(match[1])):
                self.notes.append("--helper " + word + " was not started by a named idle session's agent: not passed over")
            else:
                self.passed.add(int(match[1]))

    def started_by_a_named_agent(self, pid):
        """Say whether a process descends from the agent of a named idle session."""
        seen = set()
        while pid in self.processes and pid not in seen:
            seen.add(pid)
            pid = self.processes[pid]["parent"]
            if pid in self.agents:
                return True
        return False

    def of(self, path):
        """Return the processes that use a path, and those of a named agent's group that the caller could name as helpers."""
        if self.failed:
            raise Unknown(self.failed)
        users, candidates = [], []
        for pid, files in self.files.items():
            if pid == os.getpid():
                continue
            process = self.processes.get(pid, {"command": "?", "group": None, "started": "?"})
            opened = [name for name in files["open"] if under(name, path)]
            if opened:
                users.append({"pid": pid, "command": process["command"][:160], "uses": "has " + opened[0] + " open"})
            elif files["cwd"] and under(files["cwd"], path) and pid not in self.passed:
                one = {"pid": pid, "command": process["command"][:160], "uses": "has its working folder in " + files["cwd"]}
                users.append(one)
                if self.started_by_a_named_agent(pid):
                    candidates.append({**one, "helper": str(pid) + "@" + process["started"]})
        return users, candidates


# ---- repositories inside what would be deleted


def main_refs(record_paths, main_branch):
    """Where a commit counts as merged: the main branch of each repository that the item has a worktree or a checkout of."""
    refs = []
    for entry in record_paths:
        if entry["kind"] == "worktree" and entry.get("repo"):
            refs.append((entry["repo"], "refs/heads/" + main_branch))
        elif entry["kind"] == "checkout":
            refs.append((entry["path"], MAC_MAIN + main_branch))
    return refs


def merged(commit, refs):
    """Say whether one of the main branches has the commit."""
    for folder, ref in refs:
        if not os.path.isdir(folder):
            continue
        if run(["git", "-C", folder, "cat-file", "-e", commit + "^{commit}"]).returncode != 0:
            continue
        if run(["git", "-C", folder, "merge-base", "--is-ancestor", commit, ref]).returncode == 0:
            return True
    return False


def submodules(path):
    """Say why a repository with submodules is not the cleanup's to remove, or None if it has none.

    A submodule has a repository of its own, in the outer one's git folder under ``modules``; it stays there, with
    its branches and stashes, also after the submodule's folder was emptied (``git submodule deinit``).  The cleanup
    does not judge those: a repository that has or had submodules stays, and is listed with its size.
    """
    done = run(["git", "-C", path, "rev-parse", "--absolute-git-dir"])
    if done.returncode:
        raise Unknown("git does not say where the git folder of " + path + " is: " + done.stderr.strip())
    store = done.stdout.strip()
    try:
        inside = os.listdir(os.path.join(store, "modules"))
    except (FileNotFoundError, NotADirectoryError):
        inside = []
    except OSError as exc:
        raise Unknown("the git folder of " + path + " cannot be read: " + str(exc))
    if inside or os.path.lexists(os.path.join(path, ".gitmodules")):
        return "it has submodules (" + (", ".join(sorted(inside)[:3]) or ".gitmodules") + "), which the cleanup does not judge: remove it by hand"
    return None


def repository_work(path, refs, bare=False):
    """Say what a repository holds of its own; an empty list means that it may go with the folder around it."""
    work = []
    if not bare and os.path.isfile(os.path.join(path, ".git")):
        return ["it is a worktree of another repository (git worktree list there)"]
    has_submodules = submodules(path)
    if has_submodules:
        work.append(has_submodules)
    if not bare:
        changed = [entry for entry in git(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--no-renames").split("\0") if entry]
        if changed:
            work.append(str(len(changed)) + " file(s) changed or unknown to git")
        # What its own status does not report: a repository in a folder that it ignores, and the work in a submodule.
        nested = repositories_below(path, refs)
        if nested:
            work.append("inside it: " + "; ".join(inside + " (" + why + ")" for inside, why in sorted(nested.items())))
    # A stash is a ref of the repository, with or without a work tree: a bare repository keeps the one that a
    # worktree of it made.
    if git(path, "rev-parse", "--verify", "--quiet", "refs/stash", nothing=(1,)).strip():
        work.append("stashed changes (refs/stash)")
    if git(path, "worktree", "list", "--porcelain").count("worktree ") > 1:
        work.append("worktrees of its own (git worktree list)")
    names = {}
    head = git(path, "rev-parse", "--verify", "--quiet", "HEAD", nothing=(1,)).strip()
    if head:
        names["HEAD"] = head
    for line in git(path, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags").splitlines():
        commit, name = line.split(" ", 1)
        names[name] = commit
    loose = [name for name, commit in names.items() if not merged(commit, refs)]
    if loose:
        work.append("not in any main: " + ", ".join(loose[:5]) + (" and " + str(len(loose) - 5) + " more" if len(loose) > 5 else ""))
    return work


def repository_store(path, names):
    """Say what kind of git store a folder is: "bare", "of a work tree elsewhere", or None if it is none.

    A store is known by what is in it, HEAD, objects and refs, whatever the folder is called: a bare repository, a
    `.git` that was renamed or copied, the store of a clone with its git folder kept apart.  One that git cannot
    read stays.
    """
    if not {"HEAD", "objects", "refs"} <= set(names):
        return None
    done = run(["git", "-C", path, "rev-parse", "--is-bare-repository"])
    if done.returncode:
        raise Unknown("it looks like a git store, and git cannot read it: " + done.stderr.strip())
    return "bare" if done.stdout.strip() == "true" else "of a work tree elsewhere"


def repositories_in(top, refs, own=None):
    """Walk a folder that would be deleted with what is in it, and return what must stay: path -> reason.

    A repository in each of its forms, if it holds work of its own, and a folder on another file system.  No link is
    followed.  The walk does not go into a repository: what is in it is judged by its own git.  ``own`` is the file
    system of the recorded path that the walk is made for; without it, that of ``top``, which is then that path.
    """
    stay = {}
    own = device(top) if own is None else own

    def unreadable(error):
        stay[error.filename or top] = "it could not be read, so what is in it is not known: " + str(error)

    for root, folders, files in os.walk(top, followlinks=False, onerror=unreadable):
        if device(root) != own:
            stay[root] = "it is on another file system than " + top
            folders[:] = []
            continue
        try:
            if ".git" in folders or ".git" in files:
                work = repository_work(root, refs)
                folders[:] = []
            else:
                store = repository_store(root, folders + files)
                if store is None:
                    continue
                # A store that is not bare belongs to a work tree somewhere else: that one would be left without it.
                work = repository_work(root, refs, bare=True) if store == "bare" else ["it is the git store of a work tree that is elsewhere"]
                folders[:] = []
        except Unknown as exc:
            work = ["it could not be looked at: " + str(exc)]
            folders[:] = []
        if work:
            stay[root] = "a repository with work of its own: " + "; ".join(work)
    return stay


# ---- the look at one item


def ignored_in(path, caches=False):
    """The entries that git ignores in a work tree; without Python's caches, unless they are asked for."""
    entries = [e for e in git(path, "status", "--porcelain", "-z", "--ignored", "--untracked-files=normal", "--no-renames").split("\0") if e]
    return [
        e[3:].rstrip("/") for e in entries
        if e.startswith("!!") and (caches or (os.path.basename(e[3:].rstrip("/")) not in CACHES and not e.endswith(".pyc")))
    ]


def repositories_below(path, refs):
    """What must stay inside a work tree that goes whole: path -> reason.

    Every folder below it is walked, not only what git ignores there: a repository with work of its own can sit among
    the ignored files, among Python's caches, and as a submodule among the tracked ones, whose work the outer
    status does not show.  A folder on another file system than the work tree stays too: an ignored folder can be
    where another disk is mounted.
    """
    stay = {}
    own = device(path)
    for name in sorted(os.listdir(path)):
        whole = os.path.join(path, name)
        if name != ".git" and os.path.isdir(whole) and not os.path.islink(whole):
            stay.update(repositories_in(whole, refs, own))
    return stay


def worktree_faults(entry, main_branch, discard_ignored, recorded, refs):
    """Say why a recorded git worktree must stay; an empty list means that git may remove it."""
    path, repo, branch = entry["path"], entry.get("repo"), entry.get("branch")
    faults = []
    if not os.path.isfile(os.path.join(path, ".git")):
        return ["it is not a git worktree any more"]
    if not repo or not os.path.isdir(repo):
        return ["its repository " + str(repo) + " is not there"]
    listed = git(repo, "worktree", "list", "--porcelain")
    if "worktree " + path + "\n" not in listed + "\n":
        return ["it is not a worktree of " + repo]
    on = git(path, "symbolic-ref", "--short", "--quiet", "HEAD", nothing=(1,)).strip()
    if on != branch:
        faults.append("it is on " + (on or "no branch") + ", not on " + str(branch) + ": other work stands in this folder")
    has_submodules = submodules(path)
    if has_submodules:
        faults.append(has_submodules)
    changed = [e for e in git(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--no-renames").split("\0") if e]
    if changed:
        faults.append(str(len(changed)) + " file(s) not committed or unknown to git: " + ", ".join(e[3:] for e in changed[:5]))
    if run(["git", "-C", repo, "merge-base", "--is-ancestor", "refs/heads/" + str(branch), "refs/heads/" + main_branch]).returncode != 0:
        faults.append("its branch " + str(branch) + " is not merged into " + main_branch + " of " + repo)
    # What the item recorded inside the worktree, such as a trial copy, is judged by its own record.
    ignored = [
        name for name in ignored_in(path)
        if not any(other != path and under(other, path) and under(os.path.join(path, name), other) for other in recorded)
    ]
    if ignored and not discard_ignored:
        faults.append(
            "files that git ignores, which --discard-ignored would delete: "
            + ", ".join(name + " (" + str(size(os.path.join(path, name))) + " bytes)" for name in ignored[:8])
        )
    # git removes a worktree with everything that it ignores there, caches too: a repository among it must hold nothing.
    for inside, reason in sorted(repositories_below(path, refs).items()):
        faults.append(inside + " inside it is " + reason)
    return faults


def work_of_a_repository(path):
    """Say why a recorded folder is part of the work of the repository around it; an empty list if git ignores all of it.

    A scratch folder or trial copy may lie inside a work tree, as a copy of data does in a project's data folder.
    It is disposable there only if git ignores it: a file in it that git tracks, or does not ignore, is that
    repository's work, and deleting it would lose a change that nobody committed.
    """
    where = path if os.path.isdir(path) and not os.path.islink(path) else os.path.dirname(path)
    # Whether a repository is around it is seen in the folders above, not asked of git: git also fails where a
    # repository is, with an owner or a state that it does not like, and that must not read as "none".
    above = where
    while True:
        try:
            os.lstat(os.path.join(above, ".git"))
            break
        except (FileNotFoundError, NotADirectoryError):
            pass
        except OSError as exc:
            raise Unknown("whether " + above + " is a repository cannot be looked at: " + str(exc))
        parent = os.path.dirname(above)
        if parent == above:
            return []  # no work tree around it
        above = parent
    done = run(["git", "-C", where, "rev-parse", "--show-toplevel"])
    if done.returncode:
        raise Unknown("there is a .git in " + above + ", and git does not say which repository " + where + " belongs to: " + done.stderr.strip())
    top = canonical(done.stdout.strip())
    if top == path:
        return []
    faults = []
    tracked = [name for name in git(top, "ls-files", "-z", "--", path).split("\0") if name]
    if tracked:
        faults.append(str(len(tracked)) + " file(s) in it that git tracks in " + top + ": " + ", ".join(tracked[:3]))
    loose = [e for e in git(top, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--", path).split("\0") if e]
    if loose:
        faults.append(str(len(loose)) + " file(s) in it that git neither tracks nor ignores in " + top + ": " + ", ".join(e[3:] for e in loose[:3]))
    return faults


def look(item, idle_sessions=(), helpers=(), discard_ignored=False, main_branch="main", herdr="herdr", only=None):
    """Judge every recorded path of an item: what would be deleted, and what stays and why.  Deletes nothing.

    First everything that is protected is found, for all of the item's paths: what the records say, and what only a
    look shows, such as a process in a folder or a repository with work in it.  Then each path is judged against
    all of it: a path inside a protected one stays, whatever its own record, and a folder around one is emptied
    around it.  ``only`` returns the judgment of one path, for the second look right before its deletion; it is
    made from the same whole picture.
    """
    def spelled(path):
        """The path as the file system spells it now: a file renamed only in its case is still the recorded one."""
        return canonical(path) if os.path.lexists(path) and os.path.realpath(path) == path else path

    mine = read_record(item)
    others = other_records(item)
    recorded = {spelled(entry["path"]): entry for entry in mine["paths"]}
    refs = main_refs(mine["paths"], main_branch)
    users = Users(idle_sessions, helpers, herdr)
    protected = {}  # path -> reason; nothing at or below such a path is deleted
    for entry in mine["kept"]:
        protected[spelled(entry["path"])] = "kept: " + entry["because"]
    for other in others:
        for entry in other["paths"]:
            theirs = spelled(entry["path"])
            if not surely_gone(theirs) and any(under(theirs, path) or under(path, theirs) for path in recorded):
                protected.setdefault(theirs, "item " + other["item"] + " has recorded it")
        for entry in other["kept"]:
            protected.setdefault(spelled(entry["path"]), "kept by item " + other["item"] + ": " + entry["because"])
    for path, entry in recorded.items():
        state = state_of(entry)
        if entry["kind"] == "backup":
            protected[path] = "a backup: the user's to delete"
        elif state not in ("there", "gone"):
            protected[path] = "it is " + state
    # Another item's recorded thing is protected where it lies now, by the object that was recorded: moved into, onto
    # or around one of this item's paths.
    wanted = protected_objects(item, others)
    for path, entry in recorded.items():
        if entry["kind"] != "backup" and state_of(entry) == "there":
            for where, why in moved_here(path, wanted).items():
                protected.setdefault(where, why)
    # A backup or a kept path that is not at its place as the recorded object, of any item on this machine: it may
    # lie in a folder that would go, as an object that no record knows (saved anew, then moved).  Nothing is deleted
    # until a call settles it.
    open_records = not_settled([mine] + others)
    if open_records:
        why = (
            "nothing is deleted on this machine while a backup or kept path on record is not at its place: "
            + "; ".join("item " + whose + ", the " + what + " " + where + " (" + state + ")" for whose, what, where, state in open_records[:4])
            + (" and " + str(len(open_records) - 4) + " more" if len(open_records) > 4 else "")
            + ". Settle each: if it lies somewhere, record or keep it there; if the user says that it is gone, take its record "
            "out (forget for a backup, keep --no-longer for a kept path)"
        )
        for path, its in recorded.items():
            if its["kind"] != "backup":
                protected[path] = why
    candidates = []
    for path, entry in recorded.items():
        if path in protected or state_of(entry) != "there":
            continue
        kind, reasons = entry["kind"], []
        try:
            using, could = users.of(path)
        except Unknown as exc:
            using, could = [{"pid": None, "command": "", "uses": "the look at the processes failed: " + str(exc)}], []
        candidates += [c for c in could if c not in candidates]
        if using:
            reasons.append("in use: " + "; ".join(
                (("PID " + str(u["pid"]) + " " + u["command"] + " ") if u["pid"] else "") + u["uses"] for u in using[:4]
            ) + (" and " + str(len(using) - 4) + " more" if len(using) > 4 else ""))
        try:
            if kind == "worktree":
                reasons += worktree_faults({**entry, "path": path}, main_branch, discard_ignored, list(recorded), refs)
            elif kind == "checkout":
                # Its removal deletes what git ignores in it, caches always: a repository among that must hold nothing.
                found = repositories_below(path, refs)
                has_submodules = submodules(path)
                if has_submodules:
                    reasons.append(has_submodules)
            elif kind in EMPTIED:
                reasons += work_of_a_repository(path)
                found = repositories_in(path, refs) if os.path.isdir(path) and not os.path.islink(path) else {}
            else:
                found = {}
            if kind != "worktree":
                for inside, why in found.items():
                    # A worktree or checkout that the item recorded is judged by its own record, below.
                    if recorded.get(inside, {}).get("kind") not in ("worktree", "checkout"):
                        protected.setdefault(inside, why)
        except Unknown as exc:
            reasons.append("it could not be looked at: " + str(exc))
        if reasons:
            protected[path] = "; ".join(reasons)
    # A worktree or checkout leaves only whole.  If it contains anything protected it stays, and then it is protected
    # itself, with everything in it: until nothing changes, because one such repository can lie in another's folder.
    changed = True
    while changed:
        changed = False
        for path, entry in recorded.items():
            if entry["kind"] in ("worktree", "checkout") and path not in protected:
                inside = sorted(top for top in protected if top != path and under(top, path) and not surely_gone(top))
                if inside:
                    protected[path] = "it contains " + "; ".join(top + " (" + protected[top] + ")" for top in inside[:4])
                    changed = True
    # Two records that are one path now, after a rename that changed only its case, must not decide differently.
    spellings = {}
    for entry in mine["paths"]:
        spellings.setdefault(spelled(entry["path"]), []).append(entry)
    for path, entries in spellings.items():
        if len(entries) > 1:
            protected[path] = "two records name this path (" + ", ".join(e["kind"] + " " + e["path"] for e in entries) + "): nothing is deleted until one is taken out"

    judged = []
    for path, entry in sorted(recorded.items(), key=lambda one: (-len(one[0]), one[0])):  # what lies inside comes first
        if only is not None and path != only:
            continue
        kind = entry["kind"]
        one = {"path": path, "kind": kind}
        state = state_of(entry)  # once more: the looks above took time, and somebody may have put another thing there
        if state == "gone":
            judged.append({**one, "action": "gone", "reason": "it is not there any more"})
            continue
        if only is None:
            one["bytes"] = size(path)
        if state != "there":
            judged.append({**one, "action": "keep", "reason": "it is " + state})
            continue
        more = {"repo": entry.get("repo"), "branch": entry.get("branch")} if kind in ("worktree", "checkout") else {}
        around = [top for top in protected if top != path and under(path, top)]
        inside = {top: why for top, why in protected.items() if top != path and under(top, path) and not surely_gone(top)}
        # A worktree or checkout of the item's own inside this path must be gone by the time this path goes: it
        # leaves through git, never with the folder around it.  In the plan it counts if it stays; right before
        # the deletion it counts if it is still there at all.
        for child, its in recorded.items():
            if child != path and under(child, path) and its["kind"] in ("worktree", "checkout") and not surely_gone(child):
                if only is not None:
                    inside.setdefault(child, "the item's own " + its["kind"] + ", which is still there")
        if path in protected:
            judged.append({**one, **more, "action": "keep", "reason": protected[path]})
        elif around:
            judged.append({**one, **more, "action": "keep", "reason": "it lies inside " + around[0] + ", which is protected (" + protected[around[0]] + ")"})
        elif inside and kind in ("worktree", "checkout"):
            judged.append({**one, **more, "action": "keep", "reason": "it contains " + "; ".join(top + " (" + why + ")" for top, why in sorted(inside.items()))})
        elif inside:
            judged.append({**one, "action": "empty", "around": [{"path": top, "reason": why, "bytes": size(top)} for top, why in sorted(inside.items())]})
        elif kind == "checkout":
            judged.append({**one, **more, "action": "remove checkout"})
        else:
            judged.append({**one, **more, "action": "remove worktree" if kind == "worktree" else "delete"})
    return {
        "item": item, "paths": judged, "helpers_you_could_name": candidates, "notes": users.notes if not users.failed else [users.failed],
        "stopped": bool(open_records),
    }


def guard_faults(guard):
    """The last look before a host's checkout is deleted: say why it must stay after all.

    ``guard`` is what ``look`` judged: the item, the path, and the options of that look.
    """
    try:
        now_there = identity(guard["path"])
        if same_object(guard, now_there) is not True:
            return ["it is not, for certain, the object that the cleanup judged: somebody may have removed that one and made this"]
        again = look(
            guard["item"], guard.get("idle_sessions", ()), guard.get("helpers", ()), guard.get("discard_ignored", False),
            guard.get("main_branch", "main"), only=guard["path"],
        )
    except (Unknown, Refused, OSError) as exc:
        return ["the last look failed: " + str(exc)]
    paths = again["paths"]
    if len(paths) != 1 or paths[0]["action"] != "remove checkout":
        return [paths[0].get("reason", "it is not recorded as this item's checkout any more") if paths else "it is not recorded for this item any more"]
    return last_moment_faults(guard["item"], guard["path"])


def still_recorded_object(item, path):
    """Say whether a path is, at this moment, the object that the item recorded under it."""
    for entry in read_record(item)["paths"]:
        if os.path.lexists(entry["path"]) and os.path.realpath(entry["path"]) == entry["path"] and canonical(entry["path"]) == path:
            return state_of(entry) == "there"
    return False


def last_moment_faults(item, path):
    """Right before a deletion, with nothing more between: say why the path must stay after all.

    The look before it took its time with git and the processes.  A backup that was moved meanwhile is not at its
    place now, and may lie in this very path: so every backup and kept path on record is looked at once more.
    """
    try:
        open_records = not_settled([read_record(item)] + other_records(item))
        if open_records:
            return ["a backup or kept path on record is not at its place any more: " + "; ".join("item " + whose + ", " + where for whose, _, where, _ in open_records[:3]) + "; run the command again"]
        if not still_recorded_object(item, path):
            return ["it is not the recorded object any more; run the command again"]
    except (Unknown, Refused, OSError) as exc:
        return ["the last look failed: " + str(exc)]
    return []


def delete_whole(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def empty_around(top, stay):
    """Delete what is in a folder except the paths that stay, and the folders that lead to them."""
    def needed(path):
        return any(under(keep_path, path) for keep_path in stay)

    for name in sorted(os.listdir(top)):
        path = os.path.join(top, name)
        if any(under(path, keep_path) for keep_path in stay):
            continue  # the path that stays itself, with all that is below it
        if needed(path) and os.path.isdir(path) and not os.path.islink(path):
            empty_around(path, stay)
        else:
            delete_whole(path)


def clean(item, idle_sessions=(), helpers=(), discard_ignored=False, main_branch="main", dry_run=False, herdr="herdr"):
    """Delete what the item has recorded and nothing protects; say what was deleted and what stays, with sizes."""
    with locked(item):
        return _clean(item, idle_sessions, helpers, discard_ignored, main_branch, dry_run, herdr)


def _clean(item, idle_sessions, helpers, discard_ignored, main_branch, dry_run, herdr):
    options = {"idle_sessions": list(idle_sessions), "helpers": list(helpers), "discard_ignored": discard_ignored, "main_branch": main_branch}
    plan = look(item, herdr=herdr, **options)
    deleted, kept, checkouts = [], [], []
    for one in plan["paths"]:
        path, action = one["path"], one["action"]
        if action == "gone":
            continue
        if action == "keep":
            stays = {"path": path, "kind": one["kind"], "bytes": one["bytes"], "reason": one["reason"]}
            if one["kind"] == "worktree" and not dry_run and not plan["stopped"]:
                stays.update(hand_over(item, one, main_branch))
            kept.append(stays)
            continue
        if action == "remove checkout":
            # Its removal belongs to the machine that has the repository: it is handed the guard for the last look.
            checkouts.append({"path": path, "kind": "checkout", "bytes": one["bytes"], "repo": one.get("repo"), "branch": one.get("branch"), "guard": {"item": item, "path": path, **{key: identity(path)[key] for key in ("dev", "ino", "born")}, **options}})
            continue
        if dry_run:
            would = {"path": path, "kind": one["kind"], "bytes": one["bytes"] - sum(a["bytes"] for a in one.get("around", [])), "would": action}
            deleted.append(would)
            kept += [{"path": a["path"], "kind": "inside " + one["kind"], "bytes": a["bytes"], "reason": a["reason"]} for a in one.get("around", [])]
            continue
        # The second look, right before the deletion: the same judgment, or the path stays.
        try:
            again = look(item, herdr=herdr, only=path, **options)["paths"]
        except (Unknown, Refused, OSError) as exc:
            again = [{"action": "keep", "reason": "the second look failed: " + str(exc)}]
        second = again[0] if again else {"action": "keep", "reason": "it is not recorded any more"}
        if second["action"] != action or [a["path"] for a in second.get("around", [])] != [a["path"] for a in one.get("around", [])]:
            kept.append({"path": path, "kind": one["kind"], "bytes": one["bytes"], "reason": "it changed between the look and the deletion: " + str(second.get("reason") or second["action"]) + "; run the command again"})
            continue
        stays = last_moment_faults(item, path)  # nothing stands between this and the deletion
        if stays:
            kept.append({"path": path, "kind": one["kind"], "bytes": one["bytes"], "reason": stays[0]})
            continue
        try:
            if action == "delete":
                delete_whole(path)
                deleted.append({"path": path, "kind": one["kind"], "bytes": one["bytes"]})
            elif action == "empty":
                stay = [a["path"] for a in one["around"]]
                empty_around(path, stay)
                deleted.append({"path": path, "kind": one["kind"], "bytes": one["bytes"] - size(path), "emptied": True})
                kept += [{"path": a["path"], "kind": "inside " + one["kind"], "bytes": a["bytes"], "reason": a["reason"]} for a in one["around"]]
            elif action == "remove worktree":
                done = run(["git", "-C", one["repo"], "worktree", "remove", path])
                if done.returncode != 0:
                    kept.append({"path": path, "kind": "worktree", "bytes": one["bytes"], "reason": "git did not remove it: " + (done.stderr or done.stdout).strip()})
                    continue
                gone = {"path": path, "kind": "worktree", "bytes": one["bytes"]}
                branch = run(["git", "-C", one["repo"], "branch", "-d", one["branch"]])
                gone["branch_deleted" if branch.returncode == 0 else "branch_kept_because"] = True if branch.returncode == 0 else (branch.stderr or branch.stdout).strip()
                deleted.append(gone)
        except OSError as exc:
            kept.append({"path": path, "kind": one["kind"], "bytes": size(path), "reason": "the deletion stopped: " + str(exc)})
    result = {
        "item": item, "dry_run": dry_run, "deleted": deleted, "kept": kept, "checkouts": checkouts,
        "freed_bytes": sum(d["bytes"] for d in deleted), "helpers_you_could_name": plan["helpers_you_could_name"], "notes": plan["notes"],
    }
    if not dry_run:
        result.update(_finish(item, idle_sessions, helpers, herdr))
    else:
        result["item_folder"] = folder_left(item, would_go=[d["path"] for d in deleted] + [c["path"] for c in checkouts])
    return result


def hand_over(item, one, main_branch):
    """A worktree's folder stays because other work stands in it now: delete the item's own branch, if it is merged.

    The folder is then no longer this item's, and its record goes, so that the other work's cleanup can take it.
    """
    repo, branch, path = one.get("repo"), one.get("branch"), one["path"]
    if not repo or not branch or not os.path.isdir(repo) or not os.path.isfile(os.path.join(path, ".git")):
        return {}
    try:
        on = git(path, "symbolic-ref", "--short", "--quiet", "HEAD", nothing=(1,)).strip()
    except Unknown:
        return {}
    if not on or on == branch:
        # Still on the item's branch, or on none: it stays for another reason, and so do the branch and the record.
        return {}
    if run(["git", "-C", repo, "merge-base", "--is-ancestor", "refs/heads/" + branch, "refs/heads/" + main_branch]).returncode != 0:
        return {}
    done = run(["git", "-C", repo, "branch", "-d", branch])
    if done.returncode != 0:
        return {"branch_kept_because": (done.stderr or done.stdout).strip()}
    mine = read_record(item)
    mine["paths"] = [entry for entry in mine["paths"] if entry["path"] != path]
    write_record(mine)
    return {"branch_deleted": branch, "record_dropped": "the folder is on " + (on or "no branch") + " now and is other work's"}


def folder_left(item, would_go=()):
    """What lies in the item's folder without a record, and whether the folder is empty."""
    folder = os.path.join(home(), "worktrees", item)
    if not os.path.isdir(folder) or os.path.islink(folder):
        return {"path": folder, "there": os.path.lexists(folder), "not_recorded": []}
    recorded = [entry["path"] for entry in read_record(item)["paths"]]
    left = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if path in would_go:
            continue
        if not any(under(path, one) or under(one, path) for one in recorded):
            left.append({"path": path, "bytes": size(path)})
    return {"path": folder, "there": True, "not_recorded": left}


def finish(item, idle_sessions=(), helpers=(), herdr="herdr"):
    """After the deletions: forget the records of what is gone, and remove the item's folder if nothing is in it."""
    with locked(item):
        return _finish(item, idle_sessions, helpers, herdr)


def _finish(item, idle_sessions=(), helpers=(), herdr="herdr"):
    mine = read_record(item)
    # Only what is certainly gone leaves the record: a path that cannot be looked at now keeps its record.  And a
    # backup or a kept path keeps its record also when its place is empty: while it is not at its place nothing is
    # deleted on this machine, until somebody settles it (forget and keep --no-longer take such a record out).
    mine["paths"] = [entry for entry in mine["paths"] if entry["kind"] == "backup" or not surely_gone(entry["path"])]
    mine.setdefault("cleaned", []).append(now())
    write_record(mine)
    left = folder_left(item)
    if not mine["paths"] and not mine["kept"]:
        os.unlink(record_file(item))  # nothing is recorded any more: the item is done here
    folder = left["path"]
    if left["there"] and not os.path.islink(folder) and not os.listdir(folder):
        stays = folder_faults(item, idle_sessions, helpers, herdr)
        if stays:
            left["kept_because"] = "; ".join(stays)
        else:
            os.rmdir(folder)
            left["there"] = False
            left["removed"] = True
    return {"item_folder": left, "still_recorded": [{"path": entry["path"], "kind": entry["kind"]} for entry in mine["paths"]]}


def folder_faults(item, idle_sessions=(), helpers=(), herdr="herdr"):
    """Say why the item's own folder, though empty, must stay: somebody recorded or kept it, or a process sits in it.

    The sessions and helpers that the cleanup was told to pass over are passed over here too: the item's idle worker
    still has the worktree that is gone as its working folder.
    """
    folder = os.path.join(home(), "worktrees", item)
    faults = []
    try:
        folder = canonical(folder)  # as the file system spells it: "Prices" and "prices" can be one folder
        records = [read_record(item)] + other_records(item) if os.path.exists(record_file(item)) else other_records(item)
        for one in records:
            for entry in one["paths"] + one["kept"]:
                if surely_gone(entry["path"]):
                    continue  # a record of something that is not there cannot be in this folder
                theirs = entry["path"] if os.path.realpath(entry["path"]) != entry["path"] else canonical(entry["path"])
                if under(theirs, folder) or under(folder, theirs):
                    faults.append("item " + one["item"] + " has " + entry["path"] + " on record")
        # The folder may itself be another item's recorded thing, moved here: known by the object, not by its path.
        for where, why in moved_here(folder, protected_objects(item, other_records(item))).items():
            faults.append(where + " is " + why)
        # Or a backup or a kept folder that is not at its place: nobody searches for those, so the folder stays.
        open_records = not_settled(records)
        if open_records:
            faults.append("a backup or kept path on record is not at its place: " + "; ".join("item " + whose + ", " + where for whose, _, where, _ in open_records[:3]))
        using, _ = Users(idle_sessions, helpers, herdr).of(folder)
        if using:
            faults.append("in use: " + "; ".join("PID " + str(u["pid"]) + " " + u["command"] + " " + u["uses"] for u in using[:3]))
    except (Unknown, Refused, OSError) as exc:
        faults.append("it could not be looked at: " + str(exc))
    return faults


ACTIONS = {"record": record, "keep": keep, "forget": forget, "list": listing, "look": look, "clean": clean, "finish": finish}


def main():
    """Run one action that was sent as JSON in the first argument, and print its result or its refusal as JSON."""
    request = json.loads(sys.argv[1])
    try:
        result = ACTIONS[request["action"]](**request.get("arguments", {}))
    except Refused as exc:
        result = {"refused": str(exc)}
    except (Unknown, OSError) as exc:
        result = {"unknown": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
