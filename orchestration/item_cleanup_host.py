"""The part of an item's cleanup that runs on the machine where the item's things are.

It uses nothing but the standard library and git, because ``item_cleanup`` sends this file's source to another
host through ``ssh <host> python3 -c``, where the repository may be an older copy or missing.  On this machine
``item_cleanup`` imports it.  ``remote_worktree`` sends the same source before its own script, so that the last look
before a checkout is deleted is the one that is made here (``guard_faults``).

An item is named by its folder below ``~/worktrees``.  Its record, ``<state>/item_cleanup/<item>.json``, lists what
the item made for its work: a path, its kind, and which object the path was when it was recorded.  Nothing is
deleted that no record names; no name and no age is ever a reason.

A recorded path is deleted whole or stays whole; nothing is deleted out of a folder.  It stays, with every reason, when

1. something on record is not at its place as the recorded object: a backup or a kept path of any item, or any
   path of another item.  Then nothing is deleted on this machine, until a call settles that record (``not_settled``).
   Nobody searches for the missing thing;
2. it is not, for certain, the recorded object;
3. another record or mark names it, something in it, or a folder around it (``named_by_others``);
4. something in it cannot be read, or lies on another file system;
5. a repository in it holds work of its own, or something that is not judged here (``repository_work``); a recorded
   worktree or checkout has its own questions (``worktree_faults``, ``remote_worktree``);
6. it is part of the work of a repository around it (``work_of_a_repository``);
7. a process uses it (``Users``).

What a folder holds that nobody recorded or marked goes with it.  A look that fails keeps the path.

Every path is looked at twice: once for the plan, which a dry run prints, and again right before it is deleted, the
quick questions 1 to 3 last.  The limit: this guards against what was moved before it looks, not against somebody
who changes something inside the folder in the second in which it is deleted.
"""

import contextlib
import ctypes
import datetime
import errno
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
SECOND_PLACES = sys.platform != "darwin"  # the Mac cannot mount a folder a second time, and to ask it takes time
GET_FLAGS, LOCKED_FLAGS = 0x80086601, 0x10 | 0x20  # Linux: FS_IOC_GETFLAGS; immutable, append only
# What lsof writes where it could not look: "/proc/4456/cwd (readlink: Permission denied)".
UNSEEN = re.compile(r" \((?:readlink|opendir|stat|lstat|open|read): [^()]*\)$")
# Services of a login that hide themselves from every other process, and work in no folder of the user's.
# Seen on the box, always these three.  A socket in a folder keeps it all the same, whoever listens there.
HIDDEN_SERVICES = ("(sd-pam)", "sshd", "gnome-keyring-d")
HELPER = re.compile(r"(\d+)@(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)")
MAC_MAIN = "refs/remotes/mac/"  # where a checkout on a host has the main branch of the machine that made it
# Without git's own variables: a caller's GIT_DIR would make every answer that of another repository.
ENVIRONMENT = {**{key: value for key, value in os.environ.items() if not key.startswith("GIT_")}, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull}


class Refused(Exception):
    """The call does not fit; nothing was changed."""


class Unknown(Exception):
    """Something could not be looked at.  It is never taken for nothing: what it concerns is protected."""


def type_of(path):
    """What stands at a path: "folder", "file", "link", "other", or None where nothing is.  An error ends the look."""
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise Unknown("what " + path + " is cannot be looked at: " + str(exc))
    return "folder" if stat.S_ISDIR(mode) else "file" if stat.S_ISREG(mode) else "link" if stat.S_ISLNK(mode) else "other"


def real(path):
    """A path with its links resolved.  Where nothing is, as far as it goes; an error ends the look."""
    try:
        return os.path.realpath(path, strict=True)
    except (FileNotFoundError, NotADirectoryError):
        return os.path.realpath(path)
    except OSError as exc:
        raise Unknown("where " + path + " really is cannot be looked at: " + str(exc))


def lines_of(text):
    """The lines of a program's output.  Not splitlines, which also ends a line at rare characters that a name can have."""
    return [line for line in text.split("\n") if line]


def mounts():
    """What is mounted on this machine: (place, whether it is a second place of what is somewhere else already).

    On Linux a folder can be mounted a second time somewhere else on the same disk (mount --bind), and a whole disk
    too, which no device number shows: what is in it then has two paths.  The first place of a disk is its own.
    """
    if sys.platform == "darwin":
        found = [(match[1], False) for match in (re.search(r" on (/.*) \([^()]*\)$", line) for line in lines_of(run(["/sbin/mount"]).stdout)) if match]
    else:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape", newline="\n") as text:
                fields = [line.split(" ") for line in lines_of(text.read())]  # only the plain space parts them; others are written \040
            found, disks = [], set()
            for one in fields:
                found.append((re.sub(r"\\([0-7]{3})", lambda code: chr(int(code[1], 8)), one[4]), one[3] != "/" or one[2] in disks))
                disks.add(one[2])
        except (OSError, IndexError) as exc:
            raise Unknown("what is mounted on this machine cannot be looked at: " + str(exc))
    if "/" not in [place for place, _ in found]:  # it always is: the list was not understood
        raise Unknown("what is mounted on this machine cannot be looked at")
    return found


def in_a_second_place(path):
    """Say whether a path leads through a folder that is mounted there from somewhere else on the same disk."""
    if not SECOND_PLACES:
        return False
    around = [(len(place), number, part) for number, (place, part) in enumerate(mounts()) if under(path, place)]
    return max(around)[2]


def everything_in(top):
    """Every folder at and below a path with the names in it, for each question that is about all of a folder.

    It goes everywhere that a deletion would, also into the stores of git; no link is followed.  The first thing that
    cannot be read, or that lies on another file system, ends the look: whoever asks then does not know.
    """
    if type_of(top) == "file" and not os.access(top, os.R_OK):
        raise Unknown(top + " could not be read, so what is in it is not known")
    if type_of(top) != "folder":
        return
    # On the Mac the number of the disk is enough, asked of the folder itself here and of every entry below.
    if device(top) != device(os.path.dirname(top)):
        raise Unknown(top + " is on another file system than the folder that it is in: a disk is mounted there")
    mounted = [place for place, _ in mounts() if under(place, top)] if SECOND_PLACES else []
    if mounted:
        raise Unknown(mounted[0] + " in it is on another file system or a second place of another folder: something is mounted there")
    own, pending = device(top), [top]
    while pending:
        folder = pending.pop()
        try:
            names = sorted(os.listdir(folder))
        except OSError as exc:
            raise Unknown(folder + " in it could not be read, so what is in it is not known: " + str(exc))
        for path in [os.path.join(folder, name) for name in names]:
            kind = type_of(path)
            if kind is None:
                raise Unknown(path + " went away while the folder was looked at")
            if device(path) != own:
                raise Unknown(path + " in it is on another file system than " + top)
            if kind == "folder":
                pending.append(path)
            elif kind == "file" and not os.access(path, os.R_OK):
                raise Unknown(path + " in it could not be read, so what is in it is not known")
        yield folder, names


def canonical(path):
    """The path as the file system itself spells it: links resolved, and where the file system ignores case, the true case.

    Two spellings of one path must not be taken for two paths: a record under one and a deletion under another.
    Where something is there and its spelling cannot be read, as for a file that may not be opened, that is not
    guessed: the call ends, and nothing is deleted by it.  A path where nothing is comes back as it was given.
    """
    path = real(path)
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
        done = subprocess.run(argv, cwd=cwd, capture_output=True, env=ENVIRONMENT, timeout=timeout)
        # Decoded here: Python's own reading of text would turn a name that ends with a carriage return into another one.
        done.stdout, done.stderr = (text.decode("utf-8", "surrogateescape") for text in (done.stdout, done.stderr))
        return done
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unknown(argv[0] + " failed: " + str(exc))


def git(path, *arguments, nothing=()):
    """Return git's output.  Only an exit status in "nothing" means that there is none; any other failure ends the look."""
    done = run(["git", "-C", path, "-c", "core.fsmonitor=false", *arguments])
    if done.returncode and done.returncode not in nothing:
        raise Unknown("git " + arguments[0] + " failed in " + path + ": " + (done.stderr or done.stdout).strip())
    return "" if done.returncode else done.stdout


def one_line(text):
    """A path as git printed it, without the line's end.  Not strip: a name can end with a space, and be another one's."""
    return text.removesuffix("\n")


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
    every record would name "another object".  None means that it cannot be told, because one side does not have the
    time, as when the question for it failed.  Who deletes asks for True; who protects takes None for a yes.
    """
    if recorded.get("ino") != seen.get("ino"):
        return False
    if recorded.get("born") is None or seen.get("born") is None:
        return None
    return recorded["born"] == seen["born"]


def same_place(one, other):
    """Say whether two paths are one object now, however they are spelled; what cannot be told counts as yes."""
    try:
        first, second = os.lstat(one), os.lstat(other)
        return first.st_ino == second.st_ino and same_object(identity(one), identity(other)) is not False
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise Unknown("whether " + one + " and " + other + " are one thing cannot be looked at: " + str(exc))


def lies_under(inner, outer):
    """Say whether a path lies somewhere below another, by the folders above it, however they are spelled."""
    above = os.path.dirname(inner)
    while True:
        if same_place(above, outer):
            return True
        parent = os.path.dirname(above)
        if parent == above:
            return False
        above = parent


def identity_to_record(path):
    """The identity of a thing that goes on record; refused where the system does not say when it was made."""
    here = identity(path)
    if here["born"] is None:
        raise Refused("the system does not say when " + path + " was made, so a record could not name it for certain: call again; if it says so again, the file system has no such time, and nothing there can be recorded")
    return here


def device(path):
    """The file system that a path is on."""
    try:
        return os.lstat(path).st_dev
    except OSError as exc:
        raise Unknown("which file system " + path + " is on cannot be looked at: " + str(exc))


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


def plain(path):
    """A path as a caller gave it, whole; one with ".." is refused: behind a link that names another place than it seems to."""
    path = os.path.expanduser(path)
    if not os.path.isabs(path):
        raise Refused(path + " is not an absolute path")
    if ".." in path.split(os.sep):
        raise Refused(path + " has .. in it: write the path that is meant")
    return os.path.normpath(path)


def checked_path(path):
    """Return a path that may be recorded or kept, or refuse it."""
    path = plain(path)
    if type_of(path) is None:
        raise Refused(path + " does not exist: record a thing when it is there")
    if real(path) != path:
        raise Refused(path + " is reached through a link, it is really " + real(path) + ": record the real path")
    path = canonical(path)  # as the file system spells it, whatever case the caller wrote
    if in_a_second_place(path):
        raise Refused(path + " leads through a folder that is mounted there from somewhere else: record the thing where it really is")
    if ".git" in path.split(os.sep):
        raise Refused(path + " lies inside a .git folder")
    own = home()
    roots = [own, state_dir(), os.path.join(own, "skills"), os.path.join(own, "dotfiles"), os.path.join(own, "worktrees")]
    projects = os.path.join(own, "projects")
    if type_of(real(projects)) == "folder":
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
    is_clone = type_of(os.path.join(path, ".git")) == "folder"
    is_worktree = type_of(os.path.join(path, ".git")) == "file"
    if kind in ("worktree", "checkout") and not (repo and branch):
        raise Refused("a " + kind + " is recorded with --repo and --branch: the repository that it belongs to, and the item's branch")
    if kind == "worktree" and not is_worktree:
        raise Refused(path + " is not a git worktree (git worktree add): its .git is not a file")
    if kind == "worktree":
        common = real(os.path.join(path, one_line(git(path, "rev-parse", "--git-common-dir"))))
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
    here = identity_to_record(path)
    another_backup_here = False
    for entry in list(mine["paths"]):
        by_object = is_recorded_object(entry, here)
        by_path = entry["path"] == path or spelled_the_same(entry["path"], path)
        if by_object or by_path:
            if entry["kind"] != kind or (kind in ("worktree", "checkout") and entry.get("branch") != branch):
                raise Refused(path + " is recorded for this item as " + entry["kind"] + (" on " + str(entry.get("branch")) if entry.get("branch") else "") + ": one path has one record")
            if by_object and entry["path"] == path:
                changed = kind in ("worktree", "checkout") and entry.get("repo") != repo
                if changed:  # the same thing, and the caller corrects which repository it belongs to
                    entry.update(repo=repo, recorded_at=now())
                    write_record(mine)
                return {"recorded": path, "kind": kind, "changed": changed}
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
            # The recorded object, at another place or in another spelling now: the record follows it.
            before = entry["path"]
            refuse_nesting(path, kind, [mine] + other_records(item), entry)
            entry.update(path=path, **here, moved_from=before, recorded_at=now(), **({"repo": repo} if repo else {}))
            write_record(mine)
            result = {"recorded": path, "kind": kind, "changed": True, "moved_from": before}
            if kind == "backup":
                misplaced = backup_in_a_recorded_folder(path, [mine] + other_records(item))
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
    refuse_nesting(path, kind, [mine] + other_records(item))
    entry = {"path": path, "kind": kind, **here, "recorded_at": now()}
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
        misplaced = backup_in_a_recorded_folder(path, [mine] + other_records(item))
        if misplaced:
            result["misplaced"] = misplaced
    mine["paths"].append(entry)
    write_record(mine)
    return result


def refuse_nesting(path, kind, records, own=None):
    """Refuse a record inside or around another one: each recorded path goes or stays by itself.

    Only a backup may lie inside a recorded folder: it is recorded there, and keeps that folder until it is moved out.
    """
    for one in records:
        for entry in one["paths"]:
            if entry is own or surely_gone(entry["path"]) or (kind == entry["kind"] == "backup"):
                continue
            inside, around = lies_under(path, entry["path"]), lies_under(entry["path"], path)
            if (inside and kind != "backup") or (around and entry["kind"] != "backup"):
                raise Refused(
                    path + (" lies inside " if inside else " lies around ") + entry["path"] + ", which item " + one["item"] + " has recorded as "
                    + entry["kind"] + ". Records do not lie inside each other: what is in a recorded folder goes with it, a trial copy in "
                    "the item's worktree too (clean --discard-ignored)"
                )


def backup_in_a_recorded_folder(path, records):
    """Say where a backup lies that it should not: inside a folder that a cleanup deletes."""
    around = [e["path"] for r in records for e in r["paths"] if e["kind"] != "backup" and not surely_gone(e["path"]) and lies_under(path, e["path"])]
    if not around:
        return None
    return (
        "it lies inside " + around[0] + ", which the cleanup would delete. That folder stays as long as the backup is in it: move "
        "the backup beside the data that it backs up and record it there"
    )


def spelled_the_same(recorded, path):
    """Say whether a recorded path is this path in another spelling, on a file system that ignores case."""
    return not surely_gone(recorded) and real(recorded) == recorded and canonical(recorded) == path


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


def not_settled(item, records):
    """What is on record and does not stand at its recorded place as the recorded object: [(item, what, path, state)].

    Of every item its backups and kept paths, and of the other items every recorded path.  While there is one,
    nothing is deleted on this machine: it may lie in a folder that would go, and no search can know it for certain,
    because a file that a tool saved anew, or that was moved to another disk, is another object.  A call settles it:
    the thing is recorded or kept where it lies now, or its record is taken out once somebody has said that it is gone.
    The item's own scratch folder, trial copy, worktree or checkout does not count: those are its own to delete.
    """
    found = []
    for one in records:
        for entry in one["paths"] + one["kept"]:
            what = entry.get("kind", "kept path")
            if one["item"] == item and what not in ("backup", "kept path"):
                continue
            state = state_of(entry)
            if state != "there":
                found.append((one["item"], what, entry["path"], state))
    return found


def named_by_others(own, path, records):
    """Which other records and marks name this path, something in it, or a folder around it: reasons.

    Everything on record stands at its place when this counts (``not_settled``), so it is asked from the paths on
    record, by the object: no spelling matters.
    """
    reasons = []
    for one in records:
        for entry in one["paths"] + one["kept"]:
            where = entry["path"]
            if entry is own or surely_gone(where):
                continue
            if same_place(where, path):
                place = ""
            elif lies_under(where, path):
                place = "in it is " + where + ": "
            elif lies_under(path, where):
                place = "it lies in " + where + ": "
            else:
                continue
            if "kind" not in entry:
                reasons.append(place + "kept by item " + one["item"] + ": " + entry["because"])
            elif entry["kind"] == "backup":
                reasons.append(place + "a backup of item " + one["item"] + ", the user's to delete")
            else:
                reasons.append(place + "item " + one["item"] + " has recorded it as " + entry["kind"])
    return reasons


def lies_now(entry, records):
    """Where the object of a record was found in the recorded folders of any item, and which of them were not looked at whole."""
    found, unread = [], []
    for one in records:
        for other in one["paths"]:
            if other["kind"] == "backup":
                continue
            try:
                paths = [other["path"]] if type_of(other["path"]) else []
                for folder, names in everything_in(other["path"]):
                    paths += [os.path.join(folder, name) for name in names]
                found += [path for path in paths if path not in found and os.lstat(path).st_ino == entry.get("ino") and same_object(entry, identity(path)) is not False]
            except (Unknown, OSError) as exc:
                unread.append(other["path"] + " (" + str(exc) + ")")
    return sorted(found), unread


def the_one(entries, made, key, option, path, records):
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
    # A mark is taken back from a thing that stands at its place: that is what --no-longer is for.  A backup inside a
    # recorded folder would go with the folder, also from its recorded place.
    if entry.get("kind") == "backup" or ("kind" not in entry and state_of(entry) != "there"):
        where, unread = lies_now(entry, records)
        if where and state_of(entry) == "there":
            raise Refused(
                path + " keeps this record: the backup lies in a folder that the cleanup deletes, and the record is what keeps it. "
                "Move it out and record it where it lies then, or, if the user no longer wants it, delete the file and call again"
            )
        if where:
            raise Refused(
                path + " keeps this record: its thing lies at " + ", ".join(where[:3]) + " now, and the record is what "
                "protects it. Record or keep it there, and this record follows it"
            )
        if unread:
            raise Refused(
                path + " keeps this record: whether its thing lies in a recorded folder is not known, because not all of this could "
                "be read: " + "; ".join(unread[:3]) + ". Make that readable and call again; do not record that place as the thing"
            )
    return entry


def keep(item, path, because=None, no_longer=False, kept_at=None):
    """Mark a path as still needed, or take that back."""
    with locked(item):
        return _keep(item, path, because, no_longer, kept_at)


def _keep(item, path, because, no_longer, kept_at=None):
    path = plain(path)
    mine = read_record(item)
    if no_longer:
        before = [entry for entry in mine["kept"] if entry["path"] == path]  # as list prints it: no other spelling
        if not before:
            return {"kept": path, "no_longer": True, "changed": False}
        out = the_one(before, kept_at, "at", "--kept-at", path, [mine] + other_records(item))
        mine["kept"] = [entry for entry in mine["kept"] if entry is not out]
        write_record(mine)
        return {"kept": path, "no_longer": True, "changed": True, "kept_at": out.get("at")}
    if not because:
        raise Refused("keep needs --because: what still needs the path, such as a future item")
    path = checked_path(path)
    # A keep is for a path that a cleanup would delete: inside something that an item has recorded, this one or another.
    around = [entry["path"] for one in [mine] + other_records(item) for entry in one["paths"] if entry["kind"] != "backup" and not surely_gone(entry["path"])]
    if not any(same_place(path, folder) or lies_under(path, folder) for folder in around):
        raise Refused(
            path + " is not inside anything that an item has recorded: nothing would delete it there. If a mark of it "
            "stands at the path where it was before, take that out with keep <that path> --no-longer"
        )
    # A keep names one object.  The same object kept again, here or after it was moved, is the same record; another
    # object at a path that was kept before gets a record of its own, and the earlier one stays until it is settled.
    seen = identity_to_record(path)
    kept_now = {"path": path, "because": because, "at": now(), "dev": seen["dev"], "ino": seen["ino"], "born": seen["born"]}
    followed = [entry["path"] for entry in mine["kept"] if is_recorded_object(entry, seen) and entry["path"] != path]
    earlier = [entry for entry in mine["kept"] if (entry["path"] == path or spelled_the_same(entry["path"], path)) and not is_recorded_object(entry, seen)]
    mine["kept"] = [entry for entry in mine["kept"] if not is_recorded_object(entry, seen)] + [kept_now]
    write_record(mine)
    result = {"kept": path, "because": because, "changed": True}
    if followed:
        result["moved_from"] = followed[0]
    if earlier:
        result["also_kept"] = (
            "an earlier mark at this path, which names another object that is not there now. Nothing is deleted on this "
            "machine until that mark is settled: if the earlier thing lies somewhere, keep it there; if it is gone, keep "
            + earlier[0]["path"] + " --no-longer --kept-at \"" + str(earlier[0].get("at")) + "\" takes that mark out and leaves this one"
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
        path = plain(path)
        mine = read_record(item)
        found = [entry for entry in mine["paths"] if entry["path"] == path]
        if not found:
            raise Refused(path + " is not on record for item " + item + ": list shows what is recorded")
        out = the_one(found, recorded_at, "recorded_at", "--recorded-at", path, [mine] + other_records(item))
        mine["paths"] = [entry for entry in mine["paths"] if entry is not out]
        write_record(mine)
        return {"forgotten": path, "kinds": [out["kind"]], "recorded_at": out.get("recorded_at"), "changed": True}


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
    try:
        if seen["is_link"] or real(entry["path"]) != entry["path"]:
            return "reached through a link now"
        if in_a_second_place(entry["path"]):
            return "reached through a folder that is mounted there from somewhere else now"
    except Unknown as exc:
        return "not to be looked at now (" + str(exc) + ")"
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
    for line in lines_of(done.stdout):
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

    Raises Unknown if lsof is missing or fails, and if it could not look into a process: then nobody knows who uses
    what.  Only a few services of a login, which hide themselves always, are left out by their names.
    """
    program = next((name for name in LSOF if os.path.exists(name)), None) or shutil.which("lsof")
    if program is None:
        raise Unknown("there is no lsof on this machine, so nobody knows which process uses a folder")
    done = run([program, "-nP", "-u", str(os.getuid()), "-F", "pcfn"])
    if done.returncode or not done.stdout.startswith("p"):
        raise Unknown("lsof failed (" + str(done.returncode) + "): " + done.stderr.strip()[:200])
    found, unseen, pid, name, descriptor = {}, {}, None, "", None
    for line in lines_of(done.stdout):
        if line.startswith("p"):
            pid = int(line[1:])
            found[pid] = {"cwd": None, "open": []}
        elif line.startswith("c"):
            name = line[1:]
        elif line.startswith("f"):
            descriptor = line[1:]
        elif line.startswith("n") and pid is not None:
            if UNSEEN.search(line) and (descriptor == "cwd" or line.startswith("n/")):
                unseen[pid] = name
            if descriptor == "cwd":
                found[pid]["cwd"] = line[1:]
            else:
                found[pid]["open"].append(line[1:])
    unseen = {pid: name for pid, name in unseen.items() if name not in HIDDEN_SERVICES}
    if unseen:
        raise Unknown("lsof could not look into " + ", ".join("PID " + str(pid) + " " + name for pid, name in sorted(unseen.items())[:4]) + ", so nobody knows which folder it uses")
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
        if not (path.isascii() and path.isprintable()) or "\\" in path:
            # lsof prints such a name in a way of its own, so a user of it would not be recognized.
            raise Unknown("lsof cannot be asked for a path with other characters than plain ASCII: rename it, and record it again")
        users, candidates = [], []
        second = SECOND_PLACES and any(part for _, part in mounts())
        for pid, files in self.files.items():
            if pid == os.getpid():
                continue
            process = self.processes.get(pid, {"command": "?", "group": None, "started": "?"})
            opened = [name for name in files["open"] if under(name, path)]
            if second:  # what it uses by another path can be a thing in this one: it counts as a user of everything
                opened += [name for name in [*files["open"], files["cwd"] or "/"] if name.startswith("/") and in_a_second_place(name)]
            if opened:
                users.append({"pid": pid, "command": process["command"][:160], "uses": "has " + opened[0] + " open"})
            elif files["cwd"] and under(files["cwd"], path) and pid not in self.passed:
                one = {"pid": pid, "command": process["command"][:160], "uses": "has its working folder in " + files["cwd"]}
                users.append(one)
                if self.started_by_a_named_agent(pid):
                    candidates.append({**one, "helper": str(pid) + "@" + process["started"]})
        return users, candidates


# ---- repositories inside what would be deleted


def main_refs(record_paths, main_branch, records, remembered=()):
    """Where a commit counts as merged: the main branch of each repository that the item has a worktree or a checkout of.

    Such a repository stands at its recorded path itself, outside of everything recorded, and has all its objects
    itself: one inside a folder that goes, such as a trial clone that a worktree was made of, or one that borrows from
    such a clone, would answer for commits that go with it.  A checkout answers with its copy of the main branch of
    the machine that made it.  ``remembered`` are the repositories of worktrees that are gone already: a clone that
    was held for another reason is still judged against them by the next call.
    """
    recorded = [entry["path"] for one in records for entry in one["paths"] if entry["kind"] != "backup" and type_of(entry["path"])]

    def goes(path):
        return any(same_place(path, top) or lies_under(path, top) for top in recorded)

    refs = []
    for entry in record_paths + [{"kind": "worktree", "repo": repo} for repo in remembered]:
        if entry["kind"] == "worktree" and is_repository(entry.get("repo")) and not goes(entry["repo"]):
            refs.append((entry["repo"], "refs/heads/" + main_branch))
        elif entry["kind"] == "checkout" and is_repository(entry["path"]):
            refs.append((entry["path"], MAC_MAIN + main_branch))
    return refs


def is_repository(path):
    """Say whether a repository stands at a path itself, not behind a link, git answers for it, and its branches and
    objects are its own (``borrows``): only such a one can say what is kept, and only in such a one is a branch deleted."""
    if not path or type_of(path) != "folder" or real(path) != path or in_a_second_place(path) or type_of(os.path.join(path, ".git")) != "folder":
        return False
    own = os.path.join(path, ".git")
    if SECOND_PLACES and any(under(place, own) for place, _ in mounts()):
        return False  # its store, or a part of it, is mounted there from somewhere else
    return not another_store(path, own) and not borrows(path)


def another_store(path, own):
    """The store that git answers from for a repository, if it is not the one that is meant; or nothing.

    It is another where git finds a repository further up, and where a file "commondir" in the store leads to the
    branches and objects of another one.
    """
    for question in ("--absolute-git-dir", "--git-common-dir"):
        store = os.path.join(path, one_line(git(path, "rev-parse", question)))
        if not same_place(store, own):
            return store
    return ""


def borrows(repo):
    """Say whether a repository's objects or refs lie somewhere else: named in its alternates (git clone --shared), or
    behind a link anywhere in its store.  Only the hooks may be links: they hold nothing of the history."""
    store = os.path.join(repo, ".git")
    if type_of(os.path.join(store, "objects", "info", "alternates")):
        return True
    return any(
        type_of(os.path.join(folder, name)) == "link"
        for folder, names in everything_in(store) if not under(folder, os.path.join(store, "hooks")) for name in names if (folder, name) != (store, "hooks")
    )


def is_worktree_of(path, repo):
    """Say whether a folder is a linked worktree of just this repository, by the store that its .git file leads to."""
    if type_of(os.path.join(path, ".git")) != "file" or not is_repository(repo):
        return False
    return same_place(os.path.join(path, one_line(git(path, "rev-parse", "--git-common-dir"))), os.path.join(repo, ".git"))


def merged(commit, refs):
    """Say whether one of the main branches has the commit."""
    for folder, ref in refs:
        if run(["git", "-C", folder, "cat-file", "-e", commit + "^{commit}"]).returncode != 0:
            continue
        if run(["git", "-C", folder, "merge-base", "--is-ancestor", commit, ref]).returncode == 0:
            return True
    return False


def held(commit, refs):
    """Say whether any ref of the item's repositories still contains a commit."""
    for folder, _ in refs:
        if run(["git", "-C", folder, "cat-file", "-e", commit + "^{commit}"]).returncode == 0:
            if git(folder, "for-each-ref", "--count=1", "--contains", commit, "--format=%(refname)").removesuffix("\n"):
                return True
    return False


def loose_refs(path, refs):
    """The refs of a repository whose commit is in no main branch of the item's repositories.

    Every ref counts, notes and other names too; the stash is asked for by itself.  A remote-tracking ref is a copy
    of its source's: it counts only if no ref of the item's repositories contains the commit any more.
    """
    names = {}
    head = git(path, "rev-parse", "--verify", "--quiet", "HEAD", nothing=(1,)).removesuffix("\n")
    if head:
        names["HEAD"] = head
    for line in lines_of(git(path, "for-each-ref", "--format=%(objectname) %(refname)")):
        commit, name = line.split(" ", 1)
        if name != "refs/stash":
            names[name] = commit
    return [name for name, commit in names.items() if not merged(commit, refs) and not (name.startswith("refs/remotes/") and held(commit, refs))]


UNFINISHED = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "sequencer", "BISECT_LOG")


def not_judged(path, bare=False):
    """What git's status does not tell about a repository, and is not judged here: reasons to leave it."""
    reasons = []
    has_submodules = submodules(path)
    if has_submodules:
        reasons.append(has_submodules)
    store = one_line(git(path, "rev-parse", "--absolute-git-dir"))
    unfinished = [name for name in UNFINISHED if type_of(os.path.join(store, name))]
    if unfinished:
        reasons.append("a git operation in it is not finished (" + ", ".join(unfinished) + ")")
    if bare:
        if type_of(os.path.join(store, "index")):  # work that was staged with a work tree somewhere else
            reasons.append("it has an index, though it is bare: work may be staged in it")
        return reasons
    hidden = [entry[2:] for entry in git(path, "ls-files", "-v", "-z").split("\0") if entry and (entry[0].islower() or entry[0] == "S")]
    if hidden:
        reasons.append("git was told not to report changes to " + str(len(hidden)) + " file(s) in it (assume-unchanged or skip-worktree): " + ", ".join(hidden[:3]))
    return reasons


def submodules(path):
    """Say why a repository with submodules is not the cleanup's to remove, or None if it has none.

    A submodule has a repository of its own, in the outer one's git folder under ``modules``; it stays there, with
    its branches and stashes, also after the submodule's folder was emptied (``git submodule deinit``).  The cleanup
    does not judge those: a repository that has or had submodules stays, and is listed with its size.
    """
    done = run(["git", "-C", path, "rev-parse", "--absolute-git-dir"])
    if done.returncode:
        raise Unknown("git does not say where the git folder of " + path + " is: " + done.stderr.strip())
    store = one_line(done.stdout)
    try:
        inside = os.listdir(os.path.join(store, "modules"))
    except (FileNotFoundError, NotADirectoryError):  # none, for certain
        inside = []
    except OSError as exc:
        raise Unknown("the git folder of " + path + " cannot be read: " + str(exc))
    if inside or type_of(os.path.join(path, ".gitmodules")):
        return "it has submodules (" + (", ".join(sorted(inside)[:3]) or ".gitmodules") + "), which the cleanup does not judge: remove it by hand"
    return None


def own_work_tree(path):
    """End the look if git reports on other files than those in the folder, as with a core.worktree that names another."""
    seen = one_line(git(path, "rev-parse", "--show-toplevel"))
    if not same_place(seen, path):
        raise Unknown("git takes " + seen + " for the files of the repository in " + path)


def repository_work(path, refs, bare=False):
    """Say what a repository holds of its own; an empty list means that it may go with the folder around it."""
    work = []
    own = path if bare else os.path.join(path, ".git")
    if type_of(own) != "folder":
        return ["it is a worktree of another repository (git worktree list there)"]
    store = another_store(path, own)
    if store:
        raise Unknown("git does not take " + own + " for its store and answers for " + store + " instead")
    if not bare:
        own_work_tree(path)
    work += not_judged(path, bare)
    if not bare:
        changed = [entry for entry in git(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--no-renames").split("\0") if entry]
        if changed:
            work.append(str(len(changed)) + " file(s) changed or unknown to git")
    # A stash is a ref of the repository, with or without a work tree: a bare repository keeps the one that a
    # worktree of it made.
    if git(path, "rev-parse", "--verify", "--quiet", "refs/stash", nothing=(1,)).removesuffix("\n"):
        work.append("stashed changes (refs/stash)")
    if git(path, "worktree", "list", "--porcelain").count("worktree ") > 1:
        work.append("worktrees of its own (git worktree list)")
    loose = loose_refs(path, refs)
    if loose:
        work.append("not in any main: " + ", ".join(loose[:5]) + (" and " + str(len(loose) - 5) + " more" if len(loose) > 5 else ""))
    return work


def repository_store(path, names):
    """Say what kind of git store a folder is: "bare", "of a work tree elsewhere", or None if it is none.

    A store is known by what is in it, HEAD, objects and refs, whatever the folder is called: a bare repository, a
    `.git` that was renamed or copied, the store of a clone with its git folder kept apart.  One that git cannot
    read stays.
    """
    if not {"head", "objects", "refs"} <= {name.lower() for name in names}:
        return None
    if not {"HEAD", "objects", "refs"} <= set(names):  # where the file system ignores case, git still takes it for one
        raise Unknown("it looks like a git store with names in another spelling")
    done = run(["git", "--git-dir", path, "rev-parse", "--is-bare-repository"])
    if done.returncode:
        raise Unknown("it looks like a git store, and git cannot read it: " + done.stderr.strip())
    return "bare" if done.stdout.strip() == "true" else "of a work tree elsewhere"


def held_fast(path, seen):
    """Why the system would not let this user delete one thing, beyond the permissions of its folder; or nothing."""
    return "belongs to another user" if seen.st_uid != os.getuid() else locked_against_changes(path, seen)


def locked_against_changes(path, seen):
    """Why nothing can be changed at a thing, or deleted out of it if it is a folder, whoever owns it; or nothing."""
    if hasattr(seen, "st_flags"):  # the Mac: flags in every stat, and access lists, which can forbid a deletion
        if seen.st_flags & (stat.UF_IMMUTABLE | stat.UF_APPEND | stat.SF_IMMUTABLE | stat.SF_APPEND):
            return "is locked against changes"
        return "has an access list, which can forbid it" if has_access_list(path) else ""
    if stat.S_ISREG(seen.st_mode) or stat.S_ISDIR(seen.st_mode):  # Linux: the flags of chattr, asked of the open file
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                flags = int.from_bytes(fcntl.ioctl(descriptor, GET_FLAGS, bytes(8)), sys.byteorder)
            finally:
                os.close(descriptor)
        except OSError as exc:
            if exc.errno in (errno.ENOTTY, errno.EOPNOTSUPP, errno.EINVAL):
                return ""  # this file system has no such flags
            raise Unknown("whether " + path + " is locked cannot be looked at: " + str(exc))
        if flags & LOCKED_FLAGS:
            return "is locked against changes"
    return ""


def has_access_list(path):
    """Say whether a thing on the Mac has an access list (ls -le)."""
    system = ctypes.CDLL(None, use_errno=True)
    system.acl_get_link_np.restype, system.acl_get_link_np.argtypes = ctypes.c_void_p, [ctypes.c_char_p, ctypes.c_int]
    system.acl_free.argtypes = [ctypes.c_void_p]
    ctypes.set_errno(0)
    found = system.acl_get_link_np(os.fsencode(path), 0x100)  # ACL_TYPE_EXTENDED
    if found:
        system.acl_free(found)
        return True
    failed = ctypes.get_errno()
    if failed in (errno.ENOENT, errno.EOPNOTSUPP, errno.ENOTSUP) and type_of(path):  # it is there, and has none
        return False
    raise Unknown("whether " + path + " has an access list cannot be looked at: " + os.strerror(failed))


def not_to_be_deleted(folder, names):
    """What in a folder a deletion would fail at, or must not take: reasons.  It would stop halfway, with the rest gone."""
    reasons = []
    if not os.access(folder, os.W_OK | os.X_OK):
        reasons.append(folder + " may not be changed, so the deletion would stop there")
    for path in [os.path.join(folder, name) for name in names]:
        try:
            seen = os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise Unknown("what " + path + " is cannot be looked at: " + str(exc))
        why = held_fast(path, seen)
        if why:
            reasons.append(path + " " + why + ", so the deletion would stop there")
        if stat.S_ISSOCK(seen.st_mode):
            reasons.append(path + " is a socket: a program may be listening there. If none is, delete it")
    return reasons


def repositories_in(top, refs, itself=True):
    """The repositories at and below a path that hold something of their own: reasons why it must stay.

    They are looked for everywhere that a deletion would go: in folders that a repository around them ignores, in
    caches, in submodules and in the stores of git.  ``itself=False`` leaves out the repository at the path, which is
    a recorded worktree or checkout and has questions of its own.
    """
    above = os.path.dirname(top)
    reasons = not_to_be_deleted(above, [os.path.basename(top)])
    why = locked_against_changes(above, os.lstat(above))
    if why:
        reasons.append(above + " " + why + ", so the deletion would stop there")
    for folder, names in everything_in(top):
        reasons += not_to_be_deleted(folder, names)
        if folder == top and not itself:
            continue
        try:
            if ".git" in names:
                work = repository_work(folder, refs)
            elif ".git" in {name.lower() for name in names}:
                work = ["its .git is spelled otherwise, and is not judged"]
            elif os.path.basename(folder) == ".git":
                continue  # the store of the repository around it, which is judged there
            else:
                store = repository_store(folder, names)
                if store is None:
                    continue
                # A store that is not bare belongs to a work tree somewhere else: that one would be left without it.
                work = repository_work(folder, refs, bare=True) if store == "bare" else ["it is the git store of a work tree that is elsewhere"]
        except (Unknown, OSError) as exc:
            work = ["it could not be looked at: " + str(exc)]
        if work:
            reasons.append(("" if folder == top else "in it, " + folder + ": ") + "a repository with work of its own: " + "; ".join(work))
    return reasons


# ---- the look at one item


def ignored_in(path, caches=False):
    """The entries that git ignores in a work tree; without Python's caches, unless they are asked for."""
    entries = [e for e in git(path, "status", "--porcelain", "-z", "--ignored", "--untracked-files=normal", "--no-renames").split("\0") if e]
    return [
        e[3:].rstrip("/") for e in entries
        if e.startswith("!!") and (caches or (os.path.basename(e[3:].rstrip("/")) not in CACHES and not e.endswith(".pyc")))
    ]


def worktree_faults(entry, main_branch, discard_ignored, refs):
    """Say why a recorded git worktree must stay; an empty list means that git may remove it."""
    path, repo, branch = entry["path"], entry.get("repo"), entry.get("branch")
    faults = []
    if type_of(os.path.join(path, ".git")) != "file":
        return ["it is not a git worktree any more"]
    if not is_repository(repo):
        return ["there is no repository of its own at " + str(repo)]
    listed = git(repo, "worktree", "list", "--porcelain")
    if "worktree " + path + "\n" not in listed + "\n" or not is_worktree_of(path, repo):
        return ["it is not a worktree of " + repo]
    own_work_tree(path)
    on = git(path, "symbolic-ref", "--short", "--quiet", "HEAD", nothing=(1,)).removesuffix("\n")
    if on != branch:
        faults.append("it is on " + (on or "no branch") + ", not on " + str(branch) + ": other work stands in this folder")
    faults += not_judged(path)
    changed = [e for e in git(path, "status", "--porcelain", "-z", "--untracked-files=normal", "--no-renames").split("\0") if e]
    if changed:
        faults.append(str(len(changed)) + " file(s) not committed or unknown to git: " + ", ".join(e[3:] for e in changed[:5]))
    if run(["git", "-C", repo, "merge-base", "--is-ancestor", "refs/heads/" + str(branch), "refs/heads/" + main_branch]).returncode != 0:
        faults.append("its branch " + str(branch) + " is not merged into " + main_branch + " of " + repo)
    ignored = ignored_in(path)
    if ignored and not discard_ignored:
        faults.append(
            "files that git ignores, which --discard-ignored would delete: "
            + ", ".join(name + " (" + str(size(os.path.join(path, name))) + " bytes)" for name in ignored[:8])
        )
    return faults


def work_of_a_repository(path):
    """Say why a recorded folder is part of the work of the repository around it; an empty list if git ignores all of it.

    A scratch folder or trial copy may lie inside a work tree, as a copy of data does in a project's data folder.
    It is disposable there only if git ignores it: a file in it that git tracks, or does not ignore, is that
    repository's work, and deleting it would lose a change that nobody committed.
    """
    # Whether a repository is around it is seen in the folders above, not asked of git: git also fails where a
    # repository is, with an owner or a state that it does not like, and that must not read as "none".  And every one
    # is asked, not only the nearest: that one can ignore what one further up tracks.
    faults, above = [], os.path.dirname(path)
    while True:
        if type_of(os.path.join(above, ".git")) is not None:
            faults += part_of_the_work(path, above)
        parent = os.path.dirname(above)
        if parent == above:
            return faults
        above = parent


def part_of_the_work(path, around):
    """What of a path the repository at a folder above it tracks, or neither tracks nor ignores."""
    done = run(["git", "-C", around, "rev-parse", "--show-toplevel"])
    if done.returncode:
        raise Unknown("there is a .git in " + around + ", and git does not say what it is: " + done.stderr.strip())
    top = canonical(one_line(done.stdout))
    if not same_place(top, around):
        raise Unknown("git does not take " + around + " for a repository and answers for " + top + " instead")
    faults = []
    # In any spelling: after a rename that changes only the case, git still has the old one.
    asked = ":(icase,literal)" + path
    tracked = [name for name in git(top, "ls-files", "-z", "--", asked).split("\0") if name]
    if tracked:
        faults.append(str(len(tracked)) + " file(s) in it that git tracks in " + top + ": " + ", ".join(tracked[:3]))
    loose = [e for e in git(top, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--", asked).split("\0") if e]
    if loose:
        faults.append(str(len(loose)) + " file(s) in it that git neither tracks nor ignores in " + top + ": " + ", ".join(e[3:] for e in loose[:3]))
    return faults


def look(item, idle_sessions=(), helpers=(), discard_ignored=False, main_branch="main", herdr="herdr", only=None):
    """Judge every recorded path of an item: it would be deleted, or it stays and why.  Deletes nothing.

    Each path is judged by itself.  ``only`` returns the judgment of one path, for the second look right before its
    deletion.
    """
    mine = read_record(item)
    records = [mine] + other_records(item)
    refs = main_refs(mine["paths"], main_branch, records, mine.get("repositories", []))
    users = Users(idle_sessions, helpers, herdr)
    judged, candidates = [], []
    for entry in mine["paths"]:
        kind = entry["kind"]
        state = at_first = state_of(entry)
        if kind == "backup":
            if only is None:
                judged.append({"path": entry["path"], "kind": kind, "bytes": size(entry["path"]), "action": "keep", "reason": "a backup: the user's to delete" + ("" if state == "there" else ", and it is " + state)})
            continue
        # As the file system spells it now: a folder renamed only in its case is still the recorded one.
        path = canonical(entry["path"]) if state == "there" else entry["path"]
        if only is not None and path != only:
            continue
        one = {"path": path, "kind": kind}
        if state == "gone":
            judged.append({**one, "action": "gone", "reason": "it is not there any more"})
            continue
        if only is None:
            one["bytes"] = size(path)
        if kind in ("worktree", "checkout"):
            one.update(repo=entry.get("repo"), branch=entry.get("branch"))
        reasons = []
        if state == "there":
            reasons, could = slow_faults({**entry, "path": path}, main_branch, discard_ignored, refs, users)
            candidates += [c for c in could if c not in candidates]
            if kind == "checkout" and only is not None:  # right before it goes: nothing that holds a repository is left beside it
                beside = [other for other in mine["paths"] if other is not entry and other["kind"] != "backup" and not surely_gone(other["path"])]
                reasons += [waits_for(other["path"]) for other in beside if holds_a_repository(other["path"], itself=other["kind"] in EMPTIED)][:1]
        # The quick questions come last: nothing slow stands between them and the deletion.
        try:
            stopped = not_settled(item, records)
            named = named_by_others(entry, path, records)
            state = state_of(entry)
        except (Unknown, OSError) as exc:
            stopped, named = [], ["it could not be looked at: " + str(exc)]
        first = [stop_reason(stopped)] if stopped else []
        if at_first != "there":  # then the slow questions were not asked: whatever it is now, it stays
            first.append("it is " + at_first)
        elif state != "there":
            first.append("it is " + state)
        reasons = first + named + reasons
        if reasons:
            judged.append({**one, "action": "keep", "reason": "; ".join(reasons)})
        else:
            judged.append({**one, "action": {"worktree": "remove worktree", "checkout": "remove checkout"}.get(kind, "delete")})
    if only is None:
        checkouts_go_last(judged)
    # The last word: whoever reads this answer reads one that agrees with itself.
    open_records = not_settled(item, records)
    if open_records:
        for one in judged:
            if one["action"] not in ("keep", "gone"):
                one.update(action="keep", reason=stop_reason(open_records))
    return {
        "item": item, "paths": judged, "helpers_you_could_name": candidates, "notes": users.notes if not users.failed else [users.failed],
        "stopped": bool(open_records),
    }


def holds_a_repository(path, itself):
    """Say whether there is a git repository somewhere below a path; with ``itself``, or at it.  Not to be told is a yes."""
    try:
        for folder, names in everything_in(path):
            lower = {name.lower() for name in names}
            if folder == path and not itself or os.path.basename(folder).lower() == ".git":
                continue
            if ".git" in lower or {"head", "objects", "refs"} <= lower:
                return True
    except (Unknown, OSError):
        return True
    return False


def checkouts_go_last(judged):
    """Keep each checkout in a plan that clones elsewhere are still judged against, because they stay.

    A checkout on a host answers for the clones there, so it goes after every other recorded path that holds one.
    Two checkouts that both hold clones wait for each other: which clone is whose is not asked.
    """
    going = [one for one in judged if one["action"] == "remove checkout"]
    if not going:
        return
    for one in going:
        one["holds"] = holds_a_repository(one["path"], itself=False)
    holders = [one for one in going if one["holds"]]
    staying = [one["path"] for one in judged if one["action"] == "keep" and one["kind"] != "backup" and holds_a_repository(one["path"], itself=one["kind"] in EMPTIED)]
    for one in going:
        first = staying + ([other["path"] for other in holders if other is not one] if one["holds"] or len(holders) > 1 else [])
        if first:
            one.update(action="keep", reason=waits_for(first[0]))


def waits_for(path):
    return "a repository in " + path + " is judged against this checkout: that goes first, or is deleted by hand, then run the command again"


def stop_reason(open_records):
    return (
        "nothing is deleted on this machine while something on record is not at its place: "
        + "; ".join("item " + whose + ", the " + what + " " + where + " (" + state + ")" for whose, what, where, state in open_records[:4])
        + (" and " + str(len(open_records) - 4) + " more" if len(open_records) > 4 else "")
        + ". Settle each: if it lies somewhere, record or keep it there; if it is gone, by the user's word for a backup and by "
        "the word of that item's worker for the rest, take its record out (forget, for a kept path keep --no-longer)"
    )


def slow_faults(entry, main_branch, discard_ignored, refs, users):
    """The questions that ask the processes, git and every folder below: (why the path stays, helpers that could be named)."""
    path, kind, reasons, could = entry["path"], entry["kind"], [], []
    try:
        using, could = users.of(path)
        if using:
            reasons.append("in use: " + "; ".join("PID " + str(u["pid"]) + " " + u["command"] + " " + u["uses"] for u in using[:4]) + (" and " + str(len(using) - 4) + " more" if len(using) > 4 else ""))
    except Unknown as exc:
        reasons.append("the look at the processes failed: " + str(exc))
    try:
        if kind == "worktree":
            reasons += worktree_faults(entry, main_branch, discard_ignored, refs)
        reasons += work_of_a_repository(path)
        # A checkout's files, stashes and every ref are remote_worktree's to judge, against the machine that made it.
    except (Unknown, OSError) as exc:
        reasons.append("it could not be looked at: " + str(exc))
    try:
        reasons += repositories_in(path, refs, itself=kind in EMPTIED)
    except (Unknown, OSError) as exc:
        reasons.append("it could not be looked at: " + str(exc))
    return reasons, could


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
    if (paths[0]["repo"], paths[0]["branch"]) != (guard.get("repo"), guard.get("branch")):
        return ["its record names another repository or branch by now than the one that it was judged against: run the command again"]
    return []


def delete_whole(path):
    if type_of(path) == "folder":
        shutil.rmtree(path)
    else:
        os.unlink(path)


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
            checkouts.append({"path": path, "kind": "checkout", "bytes": one["bytes"], "repo": one.get("repo"), "branch": one.get("branch"), "holds": one["holds"], "guard": {"item": item, "path": path, "repo": one.get("repo"), "branch": one.get("branch"), **{key: identity(path)[key] for key in ("dev", "ino", "born")}, **options}})
            continue
        if dry_run:
            deleted.append({"path": path, "kind": one["kind"], "bytes": one["bytes"], "would": action})
            continue
        # The second look, right before the deletion: the same judgment, or the path stays.
        try:
            again = look(item, herdr=herdr, only=path, **options)["paths"]
        except (Unknown, Refused, OSError) as exc:
            again = [{"action": "keep", "reason": "the second look failed: " + str(exc)}]
        if len(again) != 1 or again[0]["action"] != action:
            why = again[0].get("reason") or again[0]["action"] if again else "it is not recorded any more"
            kept.append({"path": path, "kind": one["kind"], "bytes": one["bytes"], "reason": "it changed between the look and the deletion: " + why + "; run the command again"})
            continue
        try:
            if action == "delete":
                delete_whole(path)
                deleted.append({"path": path, "kind": one["kind"], "bytes": one["bytes"]})
            elif action == "remove worktree":
                judged = store_of(one["repo"])
                done = run(["git", "-C", one["repo"], "worktree", "remove", path])
                if done.returncode != 0:
                    kept.append({"path": path, "kind": "worktree", "bytes": one["bytes"], "reason": "git did not remove it: " + (done.stderr or done.stdout).strip()})
                    continue
                gone = {"path": path, "kind": "worktree", "bytes": one["bytes"]}
                try:
                    why = delete_merged_branch(item, one["repo"], judged, one["branch"], main_branch)
                except (Unknown, OSError) as exc:
                    why = "it could not be looked at: " + str(exc)
                gone["branch_kept_because" if why else "branch_deleted"] = why or True
                deleted.append(gone)
        except OSError as exc:
            kept.append({"path": path, "kind": one["kind"], "bytes": size(path), "reason": "the deletion stopped halfway, and what is left is not whole: " + str(exc)})
    result = {
        "item": item, "dry_run": dry_run, "deleted": deleted, "kept": kept, "checkouts": checkouts,
        "freed_bytes": sum(d["bytes"] for d in deleted), "helpers_you_could_name": plan["helpers_you_could_name"], "notes": plan["notes"],
    }
    checkouts.sort(key=lambda one: not one["holds"])  # those with a clone in them first (checkouts_go_last)
    if not dry_run:
        result.update(_finish(item, idle_sessions, helpers, herdr))
    else:
        result["item_folder"] = folder_left(item, would_go=[d["path"] for d in deleted] + [c["path"] for c in checkouts])
    return result


def store_of(repo):
    """Which object a repository's store is, to know the same repository again after something that takes its time."""
    return identity(os.path.join(repo, ".git"))


def delete_merged_branch(item, repo, judged, branch, main_branch):
    """Delete a branch that the main branch has; return why it stays, or nothing.

    ``judged`` is the ``store_of`` the repository when it was judged: another one that stands there by now is not touched.
    With an item, nothing goes while something on record on this machine is not at its place.

    ``git branch -d`` does it, with its own protections, such as for a branch that a worktree has or rebases.  Asked
    right before it: that this is a branch of its own, and that the main branch has it, because git also takes one
    that only its upstream or the present HEAD has.
    """
    name = "refs/heads/" + branch
    if not is_repository(repo):  # asked here again, because what came before may have taken its time
        return repo + " is no repository of its own any more"
    if same_object(judged, store_of(repo)) is not True:
        return repo + " is another repository by now than the one that was judged"
    open_records = not_settled(item, [read_record(item)] + other_records(item)) if item else []
    if open_records:
        return stop_reason(open_records)
    if branch.lower() == main_branch.lower():  # one name where the file system ignores case
        return "it is the main branch"
    if git(repo, "symbolic-ref", "--quiet", name, nothing=(1,)).removesuffix("\n"):
        return "it only points to another branch"
    if git(repo, "symbolic-ref", "--quiet", "refs/heads/" + main_branch, nothing=(1,)).removesuffix("\n"):
        return main_branch + " only points to another branch, which could be this one"
    if run(["git", "-C", repo, "merge-base", "--is-ancestor", name, "refs/heads/" + main_branch]).returncode != 0:
        return "it is not merged into " + main_branch
    done = run(["git", "-C", repo, "branch", "-d", branch])
    return (done.stderr or done.stdout).strip() if done.returncode else ""


def remember(mine, worktrees):
    """Keep the repositories of worktrees whose records go, as long as the item has a record at all."""
    mine["repositories"] = sorted({*mine.get("repositories", []), *(entry["repo"] for entry in worktrees if entry.get("repo"))})


def hand_over(item, one, main_branch):
    """A worktree's folder stays because other work stands in it now: delete the item's own branch, if it is merged.

    The folder is then no longer this item's, and its record goes, so that the other work's cleanup can take it.
    """
    repo, branch, path = one.get("repo"), one.get("branch"), one["path"]
    try:
        mine = read_record(item)
        its = [entry for entry in mine["paths"] if entry["kind"] == "worktree" and entry.get("branch") == branch and same_place(entry["path"], path)]
        # Only the recorded folder itself, and only as a worktree of the recorded repository: not a stranger at either place.
        if not branch or len(its) != 1 or state_of(its[0]) != "there" or not is_worktree_of(path, repo):
            return {}
        judged = store_of(repo)
        on = git(path, "symbolic-ref", "--short", "--quiet", "HEAD", nothing=(1,)).removesuffix("\n")
    except Unknown:
        return {}
    if not on or on == branch:
        # Still on the item's branch, or on none: it stays for another reason, and so do the branch and the record.
        return {}
    if run(["git", "-C", repo, "merge-base", "--is-ancestor", "refs/heads/" + branch, "refs/heads/" + main_branch]).returncode != 0:
        return {}
    try:
        why = delete_merged_branch(item, repo, judged, branch, main_branch)
    except (Unknown, OSError) as exc:
        why = "it could not be looked at: " + str(exc)
    if why:
        return {"branch_kept_because": why}
    mine["paths"] = [entry for entry in mine["paths"] if entry is not its[0]]
    remember(mine, [its[0]])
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
    # backup or a kept path keeps its record also when its place is empty: that stops the cleanup until somebody
    # settles it.
    remember(mine, [entry for entry in mine["paths"] if entry["kind"] == "worktree" and surely_gone(entry["path"])])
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
        records = other_records(item) + ([read_record(item)] if type_of(record_file(item)) else [])
        open_records = not_settled(item, records)
        if open_records:
            faults.append(stop_reason(open_records))
        faults += named_by_others(None, folder, records)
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
    print(json.dumps(result))  # plain ASCII, so that a name that is no text does not lose the answer
