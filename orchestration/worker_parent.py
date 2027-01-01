"""Follow verified Herdr parent links to the top-level orchestrator."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher


class NavigationError(Exception):
    """The requested association cannot be established or followed."""


def _state_name(socket):
    server = hashlib.sha256(os.fsencode(socket)).hexdigest()[:24]
    return f"parents-{server}.json"


def _state_file(*, client=False) -> Path:
    socket = os.environ.get("HERDR_SOCKET_PATH")
    if not socket or not client and (
        os.environ.get("HERDR_ENV") != "1" or not os.environ.get("HERDR_PANE_ID")
    ):
        raise NavigationError("Run from a local Herdr pane.")
    # Both the launcher and plugin use this directory. Named servers share it.
    root = Path.home() / ".local/state/herdr/plugins/local.tab-link"
    return root / _state_name(Path(socket).resolve())


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    return _parse_links(path.read_text(), path)


def _parse_links(text, path):
    links = json.loads(text)
    if not isinstance(links, dict) or any(
        not isinstance(link, dict) or not isinstance(link.get("parent"), str)
        or not all(isinstance(link.get(side), str) for side in ("source", "target"))
        for link in links.values()
    ):
        raise NavigationError(f"Invalid parent data in {path}")
    return links


def _machine(binary, profile, host, session):
    # Only use SSH targets from the local saved machine catalog.
    result = handoff_launcher._run([binary, "machine", "list", "--json"])
    matches = [m for m in json.loads(result.stdout) if m["enabled"] and (
        m["id"] == profile if profile else (m["target"], m["session"]) == (host, session)
    )]
    if len(matches) != 1:
        raise NavigationError("Select one enabled Herdr machine with the exact SSH target and session.")
    return matches[0]


def _remote_query(machine, *args):
    def run(argv):
        return handoff_launcher._run_ssh(machine["target"], argv, stdin="", timeout=5)

    return handoff_launcher._herdr_result(
        ["herdr", "--session", machine["session"], *args], run=run,
    )


def _digest(*values):
    return hashlib.sha256(json.dumps(values).encode()).hexdigest()


def _session(pane):
    value = (pane.get("agent_session") or {}).get("value")
    return "session:" + hashlib.sha256(value.encode()).hexdigest() if value else None


def _resume_key(pane):
    session = _session(pane)
    if session and pane.get("agent") and pane.get("cwd"):
        return _digest(session, pane["agent"], pane["cwd"])
    return None


def _remember(link, side, pane):
    # Preserve process checks on the original terminal. Only a new terminal
    # can use the native session recorded after the agent finished starting.
    key = _resume_key(pane)
    if key:
        link.setdefault(side + "_resume", key)
    if location := _location(pane, pane.get("agent")):
        link[side + "_location"] = location


def _restore_local(links, panes, *, targets_only=False):
    """Rebind vanished terminals by unique native session, agent and directory."""
    sessions = {}
    for terminal, pane in panes.items():
        if session := _session(pane):
            sessions.setdefault(session, []).append(terminal)
    candidates = {_resume_key(panes[ids[0]]): ids[0] for ids in sessions.values() if len(ids) == 1}
    candidates.pop(None, None)
    sources = {}
    for child, link in links.items():
        if link["parent"] not in panes:
            target = candidates.get(link.get("target_resume"))
            if target:
                link.update(parent=target, target=_session(panes[target]))
                _remember(link, "target", panes[target])
        if not targets_only and child not in panes:
            source = candidates.get(link.get("source_resume"))
            if source and source not in links:
                sources.setdefault(source, []).append(child)
    for source, old in sources.items():
        if len(old) == 1:
            link = links.pop(old[0])
            link["source"] = _session(panes[source])
            _remember(link, "source", panes[source])
            links[source] = link


def _root(parent, links, get_parent, *, start=None):
    """Walk only recorded edges. Never stop halfway along a broken chain."""
    visited = {start}
    while parent in links:
        if parent in visited:
            raise NavigationError("Parent cycle. Check the worker associations.")
        visited.add(parent)
        parent = get_parent(parent)
        if not parent:
            raise NavigationError("No live parent along the worker chain.")
    return parent


def _view_key(worker, view):
    # These are the fields shared by the CLI and Herdr's frozen client snapshot.
    fields = [view.get(name) for name in ("tab_id", "label", "cwd", "agent")]
    return _digest(worker, *fields) if all(fields) else None


def _location(pane, agent):
    # A tab rename must not resurrect an explicitly detached association.
    # This weaker match can retire vanished records, never grant a return.
    if agent and pane.get("cwd"):
        return _digest(pane["pane_id"], pane["cwd"], agent)
    return None


def _offline_child(links, worker, view):
    fingerprint = _view_key(worker, view)
    boot = view.get("boot", "")
    matches = [key for key, link in links.items() if fingerprint and not link.get("offline_disabled")
               and (link.get("view") == fingerprint or
                    (link.get("boot") == boot and fingerprint in link.get("reviewers", {}).values()))]
    if len(matches) != 1 or not isinstance(boot, str) or not boot:
        raise NavigationError("No unique cached worker for this view.")
    link = links[matches[0]]
    # Before the first online jump, only the CLI has seen the worker. Herdr
    # 0.9.0 boot IDs are PID-startTimeNs. Refuse a newer server's reused pane.
    if link.get("boot"):
        valid = link["boot"] == boot
    else:
        started = boot.partition("-")[2]
        valid = started.isdecimal() and int(started) <= link["observed_ns"]
    if not valid:
        raise NavigationError("Worker server restarted. Verify the restored worker online.")
    return matches[0]


def _remote_links(machine):
    # Ask the selected server for its socket. Read only the same per-socket
    # navigation file that spawn_worker writes on that machine. No remote
    # plugin, commands from the remote state, or guessing by tab position.
    def run(*args):
        return handoff_launcher._run_ssh(machine["target"], list(args), stdin="", timeout=5).stdout

    status = json.loads(run("herdr", "--session", machine["session"], "status", "--json"))
    socket = status["server"]["socket"]
    if not isinstance(socket, str) or not socket.startswith("/"):
        raise NavigationError("Invalid remote server socket.")
    # Match Path.resolve() on the host, including symlinked config directories.
    socket = run("realpath", socket).rstrip("\n")
    name = _state_name(socket)
    text = run("sh", "-c", 'file="$HOME/.local/state/herdr/plugins/local.tab-link/$1"; '
               'if test -f "$file"; then cat "$file"; else echo "{}"; fi', "herdr-parent", name)
    return _parse_links(text, name)


def _remote_worker(machine, origin, all_remote, registered, process_info):
    """Walk a remote reviewer chain only as far as a Mac-registered worker."""
    panes = {p["terminal_id"]: p for p in all_remote}
    links = _remote_links(machine)
    _restore_local(links, panes)
    key = origin["terminal_id"]
    visited = set()
    while "remote:" + key not in registered:
        if key in visited or key not in links:
            return None
        visited.add(key)
        link = links[key]
        for terminal, saved in ((key, link["source"]), (link["parent"], link["target"])):
            pane = panes.get(terminal)
            if not pane or not pane.get("agent"):
                return None
            actual = _session(pane)
            if saved.startswith("group:"):
                actual = "group:" + str(process_info(pane)["foreground_process_group_id"])
            if actual != saved:
                return None
        key = link["parent"]
    return panes.get(key)


def _remote_snapshot(machine, worker, links, view, *, resolving):
    try:
        snapshot = _remote_query(machine, "api", "snapshot")["snapshot"]
    except handoff_launcher.AdapterError as exc:
        # SSH can fail before the client notices a disconnect. Never fall back
        # after a live snapshot, a server rejection, or a malformed response.
        if view and (isinstance(exc.__cause__, subprocess.TimeoutExpired)
                     or str(exc).startswith("remote SSH launch failed (255):")):
            return None, [], {}, None
        raise
    remote = next((p for p in snapshot["panes"] if p["pane_id"] == worker), None)
    if not remote:
        raise NavigationError("The remote pane moved. Check its current ID.")
    labels = {t["tab_id"]: t["label"] for t in snapshot["tabs"]}
    for pane in snapshot["panes"]:
        pane["label"] = labels.get(pane["tab_id"])
    if view and any(view.get(k) != remote.get(k) for k in ("tab_id", "label", "cwd", "agent")):
        raise NavigationError("The remote worker view changed.")
    processes = {}

    def process_info(pane):
        handle = pane["pane_id"]
        if not handoff_launcher.HERDR_PANE_RE.fullmatch(handle):
            raise NavigationError("Invalid remote ancestor pane.")
        if handle not in processes:
            processes[handle] = _remote_query(machine, "pane", "process-info", "--pane", handle)["process_info"]
        return processes[handle]

    reviewer = None
    if resolving and len(snapshot["panes"]) > 1 and "remote:" + remote["terminal_id"] not in links:
        registered = links.copy()
        for pane in snapshot["panes"]:
            _restore_session(registered, "remote:" + pane["terminal_id"], pane, snapshot["panes"])
        if "remote:" + remote["terminal_id"] not in registered and any(
            "remote:" + p["terminal_id"] in registered for p in snapshot["panes"]
        ):
            owner = _remote_worker(machine, remote, snapshot["panes"], registered, process_info)
            if owner:
                reviewer, remote = remote, owner

    key = "remote:" + remote["terminal_id"]
    previous = links.get(key, {}).get("source", "")
    info = {}
    if not _session(remote) or previous.startswith("group:"):
        info = process_info(remote)
    return remote, snapshot["panes"], info, reviewer


def _restore_session(links, child, remote, all_remote):
    # A fresh terminal can inherit a link only from a single vanished instance
    # of this native session. A folder, label or reused pane ID alone cannot.
    session = _session(remote)
    if child in links or not session or not remote.get("cwd") or not remote.get("agent"):
        return
    if sum(_session(p) == session for p in all_remote) != 1:
        return
    previous = [k for k, v in links.items() if v["source"] == session]
    if len(previous) != 1 or any("remote:" + p["terminal_id"] == previous[0] for p in all_remote):
        return
    if links[previous[0]].get("context") == _digest(remote["agent"], remote["cwd"]):
        links[child] = links.pop(previous[0])


def _cache_remote(links, child, remote, live_keys, boot, observed_ns, expected_agent=None,
                  reviewer=None):
    link = links[child]
    if boot and link.get("boot") == boot:
        reviewers = {k: v for k, v in link.get("reviewers", {}).items() if k in live_keys}
    else:
        reviewers = {}
    if reviewer and boot:
        reviewers["remote:" + reviewer["terminal_id"]] = _view_key(reviewer["pane_id"], reviewer)
    if reviewers:
        link["reviewers"] = reviewers
    else:
        link.pop("reviewers", None)
    agent = remote.get("agent") or expected_agent
    link.update(view=_view_key(remote["pane_id"], dict(remote, agent=agent)),
                location=_location(remote, agent),
                context=_digest(agent, remote.get("cwd")), observed_ns=observed_ns, boot=boot)
    link.pop("offline_disabled", None)
    # The launcher may have linked before Herdr published the session ID.
    session = _session(remote)
    if session:
        link["source"] = session
        for old in links.keys() - live_keys:
            if links[old]["source"] == session:
                del links[old]


def navigate(action: str, worker: str | None = None, *, reassign: bool = False,
             binary: str = "herdr", remote_host: str | None = None,
             remote_session: str = "default", profile: str | None = None,
             offline: bool = False, expected_agent: str | None = None) -> dict:
    """Associate a worker with the caller, or navigate from the caller to its parent."""
    resolving = action == "resolve-remote"
    if offline and not resolving:
        raise NavigationError("Only remote return supports offline lookup.")
    view = json.loads(os.environ.get("HERDR_WORKER_VIEW", "{}")) if resolving else {}
    if not isinstance(view, dict):
        raise NavigationError("Invalid worker view.")
    if action not in ("spawn", "adopt", "detach", "show", "jump", "resolve-remote"):
        raise NavigationError("Unknown action.")
    if (action not in ("jump", "show")) != (worker is not None):
        raise NavigationError("Specify a worker pane for adopt, spawn or detach only.")
    if resolving != bool(profile) or (not remote_host and remote_session != "default"):
        raise NavigationError("Use a profile for client lookup or --remote-host for a remote session.")
    local_path = path = _state_file(client=resolving)
    machine = None
    remote = None
    if resolving or remote_host is not None:
        if not worker or not handoff_launcher.HERDR_PANE_RE.fullmatch(worker):
            raise NavigationError("Specify a remote pane ID, e.g. w1:p2.")
        machine = _machine(binary, profile, remote_host, remote_session)
        scope = json.dumps([machine[key] for key in ("id", "target", "session")])
        path = path.with_stem(path.stem + "-" + hashlib.sha256(scope.encode()).hexdigest()[:24])
        if resolving and not path.exists():
            raise NavigationError("No workers linked for this machine.")
        # Never hold the state lock during a network round trip.
        if not offline:
            observed_ns = time.time_ns()
            before = _read(path)
            remote, all_remote, remote_info, reviewer = _remote_snapshot(
                machine, worker, before, view, resolving=resolving)
            offline = remote is None

    def query(*args):
        return handoff_launcher._herdr_result([binary, *args])

    def identity(pane, *, by_group=False, spawning=False):
        # A terminal can outlive the interactive agent launched from its shell.
        session = _session(pane)
        if session and not by_group:
            return session
        info = (remote_info if pane is remote else
                query("pane", "process-info", "--pane", pane["pane_id"])["process_info"])
        # The launcher execs the agent in place of the shell. During shell startup
        # an unrelated command can briefly own the foreground group.
        group = info["shell_pid" if spawning else "foreground_process_group_id"]
        if not group:
            raise NavigationError("Cannot identify the foreground process.")
        return f"group:{group}"

    def live_parent(key, *, check_source=True, graph=None):
        graph = links if graph is None else graph
        link = graph.get(key)
        if not link:
            return None
        # An integration can first publish its session ID after spawn.
        for terminal, side in ((key, "source"), (link["parent"], "target")):
            if not check_source and terminal == key:
                continue
            saved = link[side]
            if terminal not in panes or identity(
                panes[terminal], by_group=saved.startswith("group:")
            ) != saved:
                # Cycle checks during adoption can run before the ancestor
                # publishes its native ID. Keep that edge pending without
                # following it or treating a location as proof of identity.
                if not awaiting_identity(link, side):
                    del graph[key]
                return None
            if panes[terminal] is not remote:
                _remember(link, side, panes[terminal])
        return link["parent"]

    def awaiting_identity(link, side):
        location = link.get(side + "_location")
        return location and location in pending_locations

    def require_owner(owner):
        if owner and owner != current and not (action == "adopt" and reassign):
            raise NavigationError("Another parent owns this worker. Use adopt --reassign to transfer it.")

    def retire_local(child):
        # An explicit detach or adoption supersedes a vanished instance,
        # even before the restored child has reported its native ID.
        pane = panes[child]
        location = _location(pane, pane.get("agent"))
        resume = _resume_key(pane)
        if not location:
            return
        for old in links.keys() - panes.keys():
            link = links[old]
            if link.get("source_location") != location:
                continue
            if resume and link.get("source_resume") not in (None, resume):
                continue
            owner = live_parent(old, check_source=False)
            if not owner and awaiting_identity(link, "target"):
                owner = pending_locations[link["target_location"]]
            require_owner(owner)
            links.pop(old, None)

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as locks:
        locks.enter_context(handoff._lock(path.parent, path.stem, timeout=2))
        links = _read(path)
        current = None if resolving else query("pane", "current", "--current")["pane"]["terminal_id"]
        panes = {p["terminal_id"]: p for p in query("api", "snapshot")["snapshot"]["panes"]}
        pending_locations = {
            location: terminal for terminal, pane in panes.items()
            if not _session(pane) and (location := _location(pane, pane.get("agent")))
        }
        if not resolving and current not in panes:
            raise NavigationError("Caller pane is gone.")
        if resolving:
            locks.enter_context(handoff._lock(local_path.parent, local_path.stem, timeout=2))
        local = _read(local_path) if resolving else links
        if not machine or resolving:
            original = {key: link.copy() for key, link in local.items()}
            _restore_local(local, panes)
        child = current
        if offline:
            _restore_local(links, panes, targets_only=True)
            child = _offline_child(links, worker, view)
        elif machine:
            child = "remote:" + remote["terminal_id"]
            viewed = "remote:" + (reviewer or remote)["terminal_id"]
            live_keys = {"remote:" + p["terminal_id"] for p in all_remote}
            # A positive online observation supersedes every cached route for
            # this view, including a replaced worker with the same pane ID.
            fingerprint = _view_key(remote["pane_id"], remote)
            location = _location(remote, remote.get("agent"))
            matching = {k for k, v in links.items() if fingerprint and v.get("view") == fingerprint}
            session = _session(remote)
            # A concurrent transfer or detach must win over a slow lookup.
            for key in before.keys() | links.keys():
                if before.get(key) == links.get(key):
                    continue
                if key in (viewed, child) or any(
                    (fingerprint and record.get("view") == fingerprint)
                    or (location and record.get("location") == location)
                    or (session and record.get("source") == session)
                    for record in (before.get(key, {}), links.get(key, {}))
                ):
                    raise NavigationError("Worker association changed during lookup. Try again.")
            _restore_local(links, panes, targets_only=True)
            panes[child] = remote
            for record in links.values():
                record.get("reviewers", {}).pop(viewed, None)
            for key in matching | {child}:
                if key not in links:
                    continue
                links[key]["offline_disabled"] = True
            # A restored Codex pane may not report its session until the next
            # turn. Preserve the old record on a lookup, but retire it on an
            # explicit detach or adoption so it cannot later undo that action.
            if action in ("adopt", "detach"):
                retired = {k for k, v in links.items() if location and v.get("location") == location}
                for old in (matching | retired) - live_keys:
                    saved = links[old]["source"]
                    if session and saved.startswith("session:") and saved != session:
                        continue
                    require_owner(live_parent(old, check_source=False))
                    links.pop(old, None)
            _restore_session(links, child, remote, all_remote)
            if not session and links.get(child, {}).get("source", "").startswith("session:"):
                if resolving:
                    handoff._atomic_json(path, links)
                    raise NavigationError("No live parent until the worker session is verified.")
                require_owner(live_parent(child, check_source=False))
        elif worker is not None:
            child = next((key for key, p in panes.items() if p["pane_id"] == worker), None)
            if not child or child == current:
                raise NavigationError("Select a different live worker pane, e.g. w1:p2.")
            if action in ("adopt", "detach"):
                retire_local(child)
                if child in links and awaiting_identity(links[child], "source"):
                    require_owner(live_parent(child, check_source=False))
        parent = live_parent(child, check_source=not offline)

        if action in ("show", "jump", "resolve-remote"):
            if not parent:
                if resolving and not offline:
                    handoff._atomic_json(path, links)
                raise NavigationError("No live parent. Adopt this worker from its orchestrator.")
            parent = _root(parent, local, lambda key: live_parent(key, graph=local), start=child)
            target = panes[parent]
            # During simultaneous recovery the apparent root can itself be
            # waiting for an old edge to rebind. Its location can veto a
            # premature jump, but can never grant one.
            if not _session(target) and any(
                key not in panes and pending_locations.get(link.get("source_location")) == parent
                for key, link in local.items()
            ):
                raise NavigationError("No live parent until the worker session is verified.")
            if local != original:
                handoff._atomic_json(local_path, local)
            if resolving and not offline:
                _cache_remote(links, child, remote, live_keys, view.get("boot"), observed_ns,
                              reviewer=reviewer)
                handoff._atomic_json(path, links)
            if action == "jump":
                query("agent", "focus", target["pane_id"])
                # Herdr 0.9.0 updates server focus but can leave client input in the
                # worker. Explicit tab focus also selects the agent's split there.
                query("tab", "focus", target["tab_id"])
            return {"parent": target["pane_id"], "tab_id": target["tab_id"]}

        if not parent and child in links and awaiting_identity(links[child], "target"):
            require_owner(pending_locations[links[child]["target_location"]])
        require_owner(parent)
        if action == "detach":
            links.pop(child, None)
        else:
            # An exec-launched child can still be starting up when the launcher returns.
            if not panes[current].get("agent") or (action == "adopt" and not panes[child].get("agent")):
                raise NavigationError("Adoption requires live Herdr agents.")
            if not machine:
                ancestor = current
                visited = {child}
                while ancestor:
                    if ancestor in visited:
                        raise NavigationError("Adoption would create a parent cycle.")
                    visited.add(ancestor)
                    ancestor = live_parent(ancestor)
            links[child] = {
                "parent": current,
                "source": identity(panes[child], spawning=action == "spawn"),
                "target": identity(panes[current]),
            }
            _remember(links[child], "target", panes[current])
            if machine:
                _cache_remote(links, child, remote, live_keys, None, observed_ns, expected_agent)
            else:
                _remember(links[child], "source", panes[child])
        # Drop closed terminals when recording changes. No background cleanup.
        handoff._atomic_json(path, {k: v for k, v in links.items()
                                    if (machine or k in panes or v.get("source_resume"))
                                    and (v["parent"] in panes or v.get("target_resume"))})
        location = {"host": machine["target"], "session": machine["session"]} if machine else {}
        return {"worker": worker, "tab_id": panes[child]["tab_id"], **location,
                "parent": None if action == "detach" else panes[current]["pane_id"]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Manage Herdr worker navigation. Outputs JSON.")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, description in (
        ("adopt", "From the orchestrator, associate an existing agent with this pane."),
        ("detach", "From the parent, remove a worker association without closing it."),
        ("show", "Print the top-level orchestrator pane and tab without changing focus."),
        ("jump", "Follow live worker and reviewer links to the top-level orchestrator."),
        ("resolve-remote", "Client lookup only. Return the local parent without changing focus."),
    ):
        example = f"worker_parent.sh {action}"
        if action in ("adopt", "detach"):
            example += " w1:p2"
        if action == "resolve-remote":
            example += " PROFILE_ID w1:p2"
        sub = actions.add_parser(action, help=description, description=description,
                                 epilog=f"Example: {example}")
        if action in ("adopt", "detach"):
            sub.add_argument("--remote-host", help="enabled saved Herdr SSH target, e.g. oci-box")
            sub.add_argument("--remote-session", default="default", help="saved session (default: default)")
        if action == "resolve-remote":
            sub.add_argument("--offline", action="store_true",
                             help="use the frozen HERDR_WORKER_VIEW without SSH")
            sub.add_argument("profile", help="local saved machine ID from herdr machine list --json")
        if action in ("adopt", "detach", "resolve-remote"):
            sub.add_argument("worker", help="worker pane ID on the chosen server from herdr agent list")
        if action == "adopt":
            sub.add_argument("--reassign", action="store_true", help="replace a different live parent")
    args = parser.parse_args(argv)
    binary = os.environ.get("HERDR_BIN_PATH") or "herdr"
    try:
        print(json.dumps(navigate(binary=binary, **vars(args))))
    except (NavigationError, handoff.HandoffError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        if args.action == "jump" and os.environ.get("HERDR_PLUGIN_ID") == "local.tab-link":
            message = str(exc) if isinstance(exc, NavigationError) else "Parent unavailable. Check plugin log."
            handoff_launcher._run([binary, "notification", "show", message, "--sound", "none"], check=False)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
