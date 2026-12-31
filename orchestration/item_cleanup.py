"""Record what a roadmap item made for its work, and delete it by one command when the item is closed.

A worker makes more than commits: a worktree, a scratch folder, trial copies of data, backups.  Left behind, they
pile up.  The orchestrator records each of these for the item when it is made, and ``clean`` deletes what is
recorded when the item is closed, on this machine or on the host where the item's worker ran.

Only what a record names is ever deleted, and never what something still needs: a backup, a path marked with
``keep``, work that is not committed or not merged, a path that a process uses or that another item has recorded.
What stays is listed with its size and the reason.  ``item_cleanup_host`` has those rules and all of the looking and
deleting; it uses only the standard library, and for another host its source is sent there through SSH, so that the
host's own copy of this repository does not matter.

A checkout on a host (``remote_worktree.sh create``) is removed by that module's own code, which checks it against
this machine's ``main``; the cleanup hands it its judgment, and the host looks once more in the run that deletes.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import item_cleanup_host
from agents.orchestration import remote_worktree


KIND_HELP = {
    "worktree": "a git worktree of this machine, with --repo (its repository) and --branch; removed with git, never by force",
    "checkout": "the item's repository of its own on a host (remote_worktree.sh create), with --repo and --branch",
    "scratch": "a folder of files that only the work needed: prompts, scripts, results",
    "trial-data": "a copy of data that was made to try something on",
    "backup": "a backup of live data. Never deleted: the user's. It lies beside the data, not in a recorded folder",
}


def refuse(message: str) -> handoff.HandoffError:
    return handoff.HandoffError(message, 2)


def on_machine(host: str | None, action: str, **arguments: Any) -> dict[str, Any]:
    """Run one action of the host part, here or on a host, and return its result."""
    if host is None:
        try:
            return item_cleanup_host.ACTIONS[action](**arguments)
        except item_cleanup_host.Refused as exc:
            raise refuse(str(exc)) from exc
        except (item_cleanup_host.Unknown, OSError) as exc:
            raise handoff.HandoffError(f"stopped, and nothing more was deleted: {exc}", 6) from exc
    source = Path(item_cleanup_host.__file__).read_text(encoding="utf-8") + "\nmain()\n"
    request = json.dumps({"action": action, "arguments": arguments})
    try:
        out = remote_worktree._on_host(host, ["python3", "-c", source, request], timeout=remote_worktree.TRANSFER_SECONDS)  # noqa: SLF001
        result = json.loads(out)
    except handoff_launcher.AdapterError as exc:
        raise handoff.HandoffError(f"{exc}. Nothing is known of what was deleted on {host}: run list there", 6) from exc
    except ValueError as exc:
        raise handoff.HandoffError(f"{host} answered something that is no result: {out[:300]!r}", 6) from exc
    if "refused" in result:
        raise refuse(f"on {host}: {result['refused']}")
    if "unknown" in result:
        raise handoff.HandoffError(f"stopped on {host}, and nothing more was deleted: {result['unknown']}", 6)
    return result


def clean(
    item: str, *, host: str | None = None, idle_sessions: list[str] | None = None, helpers: list[str] | None = None,
    discard_ignored: bool = False, main_branch: str = "main", dry_run: bool = False,
) -> dict[str, Any]:
    """Delete what the item has recorded on one machine; a host's checkout goes through ``remote_worktree``.

    Each checkout is removed with the repository and the branch of its own record, and the removal is of the very
    path that the cleanup judged: an item can have several checkouts, and one's judgment must not delete another.
    """
    result = on_machine(
        host, "clean", item=item, idle_sessions=idle_sessions or [], helpers=helpers or [],
        discard_ignored=discard_ignored, main_branch=main_branch, dry_run=dry_run,
    )
    removed, holding = False, ""
    for checkout in result.pop("checkouts"):
        entry = {key: checkout[key] for key in ("path", "kind", "bytes")}
        its_repo = Path(checkout["repo"]).expanduser() if checkout.get("repo") else None
        its_branch = checkout.get("branch")
        stays = len(result["kept"])
        if holding:  # what the real call's last look on the host would say; a dry run has none
            result["kept"].append({**entry, "reason": item_cleanup_host.waits_for(holding)})
        elif host is None:
            result["kept"].append({**entry, "reason": "a checkout is on a host: clean it from the machine that has its repository, with --remote-host"})
        elif its_repo is None or not its_repo.is_absolute() or its_repo.resolve() != its_repo or not its_repo.is_dir() or not its_branch:
            result["kept"].append({**entry, "reason": f"this machine's repository of it is not at {its_repo}, as its record says: record the checkout again with --repo and --branch"})
        else:
            try:
                outcome = remote_worktree.remove(
                    host, its_repo.resolve(), item, its_branch, main_branch, discard_ignored,
                    guard=checkout["guard"], dry_run=dry_run,
                )
            except handoff.HandoffError as exc:
                result["kept"].append({**entry, "reason": str(exc)})
            except handoff_launcher.AdapterError as exc:
                result["kept"].append({**entry, "reason": f"its removal failed: {exc}"})
            else:
                removed = removed or not dry_run
                result["deleted"].append({**entry, **({"would": "remove checkout"} if dry_run else outcome)})
        if checkout["holds"] and len(result["kept"]) > stays:
            holding = checkout["path"]
    if removed:
        result.update(on_machine(host, "finish", item=item, idle_sessions=idle_sessions or [], helpers=helpers or []))
    result["freed_bytes"] = sum(entry["bytes"] for entry in result["deleted"])
    return {**({"host": host} if host else {}), **result}


def human(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:,.0f} {unit}" if unit in ("bytes", "KB") else f"{value:,.1f} {unit}"
        value /= 1024
    return f"{size} bytes"


def as_text(action: str, result: dict[str, Any]) -> str:
    where = f" on {result['host']}" if result.get("host") else ""
    if action == "record":
        line = f"{'recorded' if result['changed'] else 'already recorded'}{where}: {result['kind']} {result['recorded']}"
        if result.get("moved_from"):
            line += f" (it was recorded as {result['moved_from']}, and has moved)"
        if result.get("also_on_record"):
            line += f"\nalso on record: {result['also_on_record']}"
        return line + (f"\nmisplaced: {result['misplaced']}" if result.get("misplaced") else "")
    if action == "keep":
        line = f"{'kept no longer' if result.get('no_longer') else 'kept'}{where}: {result['kept']}" + (f" ({result['because']})" if result.get("because") else "")
        if result.get("no_longer"):
            line += f" (the mark made at {result['kept_at']})" if result["changed"] else " (it had no mark)"
        if result.get("moved_from"):
            line += f" (it was kept as {result['moved_from']}, and has moved)"
        return line + (f"\nalso kept: {result['also_kept']}" if result.get("also_kept") else "")
    if action == "forget":
        return f"forgotten{where}: {result['forgotten']} ({', '.join(result['kinds'])}, recorded at {result['recorded_at']})"
    if action == "list":
        lines = []
        for item in result["items"]:
            lines.append(f"item {item['item']}{where}:")
            lines += [
                f"  {path['kind']:<10} {path['path']}  {path['state']}" + (f"  {human(path['bytes'])}" if "bytes" in path else "")
                + (f"  on {path['branch']}" if path.get("branch") else "") + (f"  (recorded at {path['recorded_at']})" if path["kind"] == "backup" else "")
                for path in item["paths"]
            ]
            lines += [f"  kept       {kept['path']}  {kept['state']}  ({kept['because']}; kept at {kept.get('at')})" for kept in item["kept"]]
        return "\n".join(lines) or f"nothing is recorded{where}"
    dry = result["dry_run"]
    lines = [f"{'dry run, nothing is deleted' if dry else 'cleaned'}: item {result['item']}{where}"]
    lines.append(f"{'would delete' if dry else 'deleted'} {len(result['deleted'])} path(s), {human(result['freed_bytes'])}:")
    for one in result["deleted"]:
        more = "; ".join(
            text for text in (
                f"branch {one['branch_deleted']} deleted" if isinstance(one.get("branch_deleted"), str) else "its branch deleted" if one.get("branch_deleted") else "",
                f"its branch stays: {one['branch_kept_because']}" if one.get("branch_kept_because") else "",
            ) if text
        )
        lines.append(f"  {one['kind']:<10} {one['path']}  {human(one['bytes'])}" + (f"  ({more})" if more else ""))
    lines.append(f"kept {len(result['kept'])} path(s), {human(sum(one['bytes'] for one in result['kept']))}:")
    for one in result["kept"]:
        lines.append(f"  {one['kind']:<10} {one['path']}  {human(one['bytes'])}: {one['reason']}")
        if one.get("branch_deleted"):
            lines.append(f"             its branch {one['branch_deleted']} is deleted, and its record with it: {one['record_dropped']}")
    folder = result.get("item_folder") or {}
    if folder.get("removed"):
        lines.append(f"the item's folder {folder['path']} is removed")
    if folder.get("kept_because"):
        lines.append(f"the item's folder {folder['path']} is empty and stays: {folder['kept_because']}")
    for left in folder.get("not_recorded", []):
        lines.append(f"not recorded, and so not touched: {left['path']}  {human(left['bytes'])}")
    if result.get("helpers_you_could_name"):
        lines.append("processes that a named session's agent started sit there. Name each that is the session's helper, and no job of the worker:")
        lines += [f"  --helper {could['helper']}   {could['command']}" for could in result["helpers_you_could_name"]]
    lines += [f"note: {note}" for note in result.get("notes", [])]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="item_cleanup.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Record what a roadmap item made for its work, and delete it when the item is closed. An item is named by\n"
            "its folder below ~/worktrees. Each action prints one JSON object, or plain lines with --text; with\n"
            "--remote-host it acts on that host, through SSH."
        ),
        epilog=(
            "kinds:\n" + "\n".join(f"  {kind:<11} {text}" for kind, text in KIND_HELP.items())
            + "\n\nclean deletes a recorded path whole, or leaves it whole and lists it with its size and every reason. It stays\n"
            "while something on record is not at its place (a backup or kept path of any item, any path of another item:\n"
            "then nothing is deleted on the machine, and each is named); while it is not for certain the recorded thing;\n"
            "while another record or a mark names it or something in it; while something in it cannot be read or is on\n"
            "another disk; while a repository in it has work of its own, submodules or an unfinished operation, and a\n"
            "worktree or checkout work that is not committed or not merged; while git around it does not ignore all of it;\n"
            "and while a process uses it. What must outlive the item is moved out first; what a folder holds that nobody\n"
            "recorded or marked goes with it. Run it with --dry-run first and read what it says.\n"
            "\nTo settle a record: record or keep the thing where it lies now, or, once somebody has said that it is gone,\n"
            "take its record out with forget (a kept path: keep --no-longer).\n"
            "\nThe limit: clean guards against what was moved before it looks, not against somebody who changes something\n"
            "inside a folder in the second in which it is deleted.\n"
            "\nexit status: 0 with a result, also when paths were kept; 2 for a refusal or a wrong argument, with the\n"
            "reason on standard error; 6 if a look failed (then nothing more was deleted).\n"
            "\nexamples:\n"
            "  item_cleanup.sh record prices ~/worktrees/prices/shop --kind worktree --repo ~/projects/shop --branch roadmap/prices\n"
            "  item_cleanup.sh record prices ~/worktrees/prices/scratch --kind scratch\n"
            "  item_cleanup.sh clean prices --idle-session 2bc1c8c5-3e6f-4d32-883e-0b78e4bc3b2a --dry-run --text\n"
            "  item_cleanup.sh clean prices --remote-host oci-box --idle-session <ID> --text    (each checkout with its record's repo and branch)\n"
        ),
    )
    actions = parser.add_subparsers(dest="action", required=True, metavar="{record,keep,forget,list,clean}")

    def action(name: str, text: str, item: bool = True) -> argparse.ArgumentParser:
        sub = actions.add_parser(name, help=text, description=text, formatter_class=argparse.RawDescriptionHelpFormatter)
        if item:
            sub.add_argument("item", help="the item's folder name below ~/worktrees")
        sub.add_argument("--remote-host", help="SSH host or alias where the item's things are; default: this machine")
        sub.add_argument("--text", action="store_true", help="print plain lines instead of JSON")
        return sub

    record = action(
        "record",
        "Note that the item made this path. Refused: a path that does not exist or is reached through a link; the home\n"
        "folder, a project's main checkout or a folder around one; a path inside a .git; a path that another item\n"
        "has (except a worktree that two items share, each with its branch). The same call again changes nothing.\n"
        "fields: recorded, kind, changed; misplaced for a backup that lies inside a recorded folder",
    )
    record.add_argument("path", help="the path, absolute or with ~; on a host, its path there")
    record.add_argument("--kind", required=True, choices=item_cleanup_host.KINDS, help="what it is; --help of the command lists the kinds")
    record.add_argument("--repo", help="for a worktree or a checkout: this machine's repository that it belongs to")
    record.add_argument("--branch", help="for a worktree or a checkout: the item's branch")
    record.add_argument("--note", help="a word for a later reader, such as what it is a copy of")
    keep = action(
        "keep",
        "Mark a path inside something recorded as still needed; clean leaves it and says why. The mark names the\n"
        "object that stands there. While a kept path is not at its place as that object, nothing is deleted on the\n"
        "machine: keep it again where it lies now, or take the mark back with --no-longer once it is not needed.\n"
        "A mark follows its object: kept again where it was moved to, it is the same mark (moved_from). The path lies\n"
        "inside something that an item has recorded, this one or another. --no-longer takes out one mark, as forget\n"
        "takes out one record: where a path has several, name it with --kept-at; the mark of a thing that lies in a\n"
        "recorded folder is refused (keep it there).\n"
        "fields: kept, because, changed; moved_from; also_kept if an earlier mark at the path names another object;\n"
        "with --no-longer: kept, no_longer, changed, kept_at",
    )
    keep.add_argument("path")
    needed = keep.add_mutually_exclusive_group(required=True)
    needed.add_argument("--because", help="what still needs it, such as a future item with its number")
    needed.add_argument("--no-longer", action="store_true", help="take the mark back")
    keep.add_argument("--kept-at", metavar="TIME", help='with --no-longer, where the path has several marks: when the one was made, as list shows it ("2026-12-30 15:01:02.123456")')
    forgotten = action(
        "forget",
        "Take one record of a path out. For a backup that the user has deleted or no longer wants protected: a\n"
        "backup's record never goes by itself, and while a backup is not at its recorded place, nothing is deleted on\n"
        "the machine. And for a path where another thing stands now than what was recorded: record it again\n"
        "afterwards if it is the item's. One record names one thing, and a path that was used again has several:\n"
        "then the call is refused and lists them with their times and whether each thing is there; name the one with\n"
        "--recorded-at. The record of a backup that lies in a recorded folder is refused: record the backup there,\n"
        "and the record follows it. Before the call, the user has said that this backup is gone or no longer wanted:\n"
        "a backup that was saved anew and then moved is known to no record.\n"
        "fields: forgotten, kinds, recorded_at, changed",
    )
    forgotten.add_argument("path", help="the path as list shows it")
    forgotten.add_argument("--recorded-at", metavar="TIME", help='where the path has several records: when the one was made, as list shows it ("2026-12-30 15:01:02.123456")')
    listed = action("list", "Print what is recorded, for one item or for all.\nfields: items, each with item, paths (path, kind, state, ...), kept", item=False)
    listed.add_argument("item", nargs="?", help="one item; default: all")
    listed.add_argument("--sizes", action="store_true", help="also measure each path (bytes)")
    cleaned = action(
        "clean",
        "Delete what the item has recorded and nothing protects. Run by the orchestrator when it closes the item.\n"
        "fields: item, dry_run, deleted and kept (each path, kind, bytes; kept also reason), freed_bytes,\n"
        "item_folder (path, there, removed, not_recorded), helpers_you_could_name, notes, still_recorded",
    )
    cleaned.add_argument(
        "--idle-session", action="append", default=[], metavar="ID",
        help="the session ID of the item's worker, whose tab stays open: its idle agent and its pane's shell do not count as users of a folder. Repeatable",
    )
    cleaned.add_argument(
        "--helper", action="append", default=[], metavar="PID@START",
        help=(
            "a helper process that such a session's agent started (an MCP server, its watchdog), as --dry-run prints it; "
            "never a command that the worker runs for a task. Any other process keeps its folder. Repeatable"
        ),
    )
    cleaned.add_argument("--dry-run", action="store_true", help="delete nothing; print what a call would delete and keep")
    cleaned.add_argument("--discard-ignored", action="store_true", help="a worktree or checkout may go with the files that git ignores in it")
    cleaned.add_argument("--main-branch", default="main", help="the branch that must have every commit (default: main)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        host = handoff_launcher._remote_host(args.remote_host) if args.remote_host else None  # noqa: SLF001
        if args.action == "record":
            path = args.path if host else str(Path(args.path).expanduser())
            repo = str(Path(args.repo).expanduser().resolve()) if args.repo else None  # whole: it is used from anywhere later
            if repo and args.kind == "checkout" and not ((Path(repo) / ".git").is_dir() and Path(repo).name == Path(path).name):
                raise refuse(f"{repo} is not this machine's repository of {path}: --repo names the clone here that remote_worktree.sh create was given")
            result = on_machine(host, "record", item=args.item, path=path, kind=args.kind, repo=repo, branch=args.branch, note=args.note)
        elif args.action == "keep":
            path = args.path if host else str(Path(args.path).expanduser())
            result = on_machine(host, "keep", item=args.item, path=path, because=args.because, no_longer=args.no_longer, kept_at=args.kept_at)
        elif args.action == "forget":
            path = args.path if host else str(Path(args.path).expanduser())
            result = on_machine(host, "forget", item=args.item, path=path, recorded_at=args.recorded_at)
        elif args.action == "list":
            result = on_machine(host, "list", item=args.item, sizes=args.sizes)
        else:
            result = clean(
                args.item, host=host, idle_sessions=args.idle_session, helpers=args.helper, discard_ignored=args.discard_ignored,
                main_branch=args.main_branch, dry_run=args.dry_run,
            )
        if host and "host" not in result:
            result = {"host": host, **result}
    except handoff.HandoffError as exc:
        print(f"item_cleanup: {exc}", file=sys.stderr)
        return exc.exit_code
    said = as_text(args.action, result) if args.text else json.dumps(result, ensure_ascii=False)
    print(said.encode("utf-8", "backslashreplace").decode("utf-8"))  # a file name need not be text
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
