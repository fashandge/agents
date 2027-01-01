import json
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor

import pytest

from agents.orchestration import handoff_launcher
from agents.orchestration import worker_parent


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(tmp_path / "herdr.sock"))
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:pA")
    panes = {
        f"w{i}:pA": dict(pane_id=f"w{i}:pA", tab_id=f"w{i}:tB", terminal_id=f"term_{i}",
                         agent="codex", agent_session={"value": f"mock-session-{i}"}, group=i)
        for i in range(1, 6)
    }
    focused = []

    def result(argv):
        _, kind, method, *args = argv
        if (kind, method) == ("pane", "current"):
            assert args == ["--current"]
            return {"pane": panes[worker_parent.os.environ["HERDR_PANE_ID"]]}
        if kind == "api" and method == "snapshot":
            return {"snapshot": {"panes": list(panes.values())}}
        if method == "process-info":
            pane = panes[args[1]]
            return {"process_info": {"foreground_process_group_id": pane["group"],
                                     "shell_pid": pane.get("shell", pane["group"])}}
        if (kind, method) == ("tab", "focus"):
            assert panes[focused[-1]]["tab_id"] == args[0]
            return {}
        assert (kind, method) == ("agent", "focus")
        focused.append(args[0])
        return {}

    monkeypatch.setattr(handoff_launcher, "_herdr_result", result)
    return panes, focused


def test_adopt_move_reassign_and_detach(server, monkeypatch):
    panes, focused = server
    navigate = worker_parent.navigate
    assert navigate("adopt", "w2:pA")["tab_id"] == "w2:tB"
    navigate("adopt", "w2:pA")
    panes["w4:pC"] = panes.pop("w1:pA")
    panes["w4:pC"].update(pane_id="w4:pC", tab_id="w4:t7")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    assert navigate("show") == {"parent": "w4:pC", "tab_id": "w4:t7"}
    assert not focused
    navigate("jump")
    assert focused == ["w4:pC"]
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    for action in ("adopt", "detach"):
        with pytest.raises(worker_parent.NavigationError, match="Another parent"):
            navigate(action, "w2:pA")
    navigate("adopt", "w2:pA", reassign=True)
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("jump")
    assert focused[-1] == "w3:pA"
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    navigate("detach", "w2:pA")
    navigate("detach", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("jump")
    assert len(focused) == 2


@pytest.mark.parametrize("change", ["session", "reuse", "close", "worker", "server"])
def test_stale_identity_never_focuses(server, monkeypatch, change):
    panes, focused = server
    worker_parent.navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    if change == "close":
        del panes["w1:pA"]
    elif change == "reuse":
        panes["w1:pA"]["terminal_id"] = "different"
    elif change == "server":
        monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/other-example.sock")
    else:
        panes["w2:pA" if change == "worker" else "w1:pA"]["agent_session"]["value"] = "replacement"
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        worker_parent.navigate("jump")
    assert not focused


def test_spawn_before_detection_and_process_replacement(server, monkeypatch):
    panes, focused = server
    pane = panes["w2:pA"]
    pane.update(agent_session=None, agent=None, shell=79)
    with pytest.raises(worker_parent.NavigationError, match="live Herdr agents"):
        worker_parent.navigate("adopt", "w2:pA")
    worker_parent.navigate("spawn", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    pane.update(agent="codex", group=79, agent_session={"value": "newly-detected"})
    worker_parent.navigate("jump")
    pane["group"] += 1
    with pytest.raises(worker_parent.NavigationError):
        worker_parent.navigate("jump")
    assert focused == ["w1:pA"]


def test_parallel_spawns_and_no_cycles(server, monkeypatch):
    panes, _ = server
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda worker: worker_parent.navigate("spawn", worker), list(panes)[1:]))
    for worker in list(panes)[1:]:
        monkeypatch.setenv("HERDR_PANE_ID", worker)
        assert worker_parent.navigate("show")["parent"] == "w1:pA"
    with pytest.raises(worker_parent.NavigationError, match="cycle"):
        worker_parent.navigate("adopt", "w1:pA")
    with pytest.raises(worker_parent.NavigationError, match="different"):
        worker_parent.navigate("adopt", "w5:pA")


def test_cli_fails_outside_herdr(server, monkeypatch, capsys):
    monkeypatch.delenv("HERDR_ENV")
    assert worker_parent.main(["show"]) == 1
    assert "local Herdr" in json.loads(capsys.readouterr().err)["error"]


def test_unlinked_plugin_jump_notifies_without_switching(server, monkeypatch):
    sent = []
    monkeypatch.setenv("HERDR_PLUGIN_ID", "local.tab-link")
    monkeypatch.setattr(handoff_launcher, "_run", lambda cmd, **kw: sent.append(cmd))
    assert worker_parent.main(["jump"]) == 1
    assert not server[1]
    assert sent[0][1:3] == ["notification", "show"]
    assert "No live parent" in sent[0][3]


@pytest.fixture
def saved_machines(server, monkeypatch):
    machines = [
        dict(id=f"profile-{i}", enabled=True, target=host, session=session)
        for i, (host, session) in enumerate([
            ("test-box", "default"), ("test-box", "build"), ("second-box", "default"),
        ])
    ]
    # Deliberately overlap every ID, even the terminal and native agent session.
    remote = dict(server[0]["w1:pA"], cwd="/test/project", label="worker")
    calls = []

    def catalog(argv):
        assert argv == ["herdr", "machine", "list", "--json"]
        return SimpleNamespace(stdout=json.dumps(machines))

    def ssh(host, argv, *, stdin, timeout):
        assert not stdin and timeout == 5
        if argv == ["realpath", "/test/remote.sock"]:
            return SimpleNamespace(stdout="/resolved/remote.sock\n")
        if argv[:2] == ["sh", "-c"]:
            assert argv[-1] == worker_parent._state_name("/resolved/remote.sock")
            calls.append((host, "links", argv[-1]))
            return SimpleNamespace(stdout=json.dumps(remote.get("links", {})))
        assert argv[:2] == ["herdr", "--session"]
        calls.append((host, argv[2], argv[3:]))
        if argv[3:] == ["status", "--json"]:
            return SimpleNamespace(stdout=json.dumps({"server": {"socket": "/test/remote.sock"}}))
        if argv[3:] == ["api", "snapshot"]:
            panes = [remote, *remote.get("others", [])]
            return {"snapshot": {"panes": panes, "tabs": [
                {"tab_id": p["tab_id"], "label": p["label"]} for p in panes]}}
        assert argv[3:] == ["pane", "process-info", "--pane", "w1:pA"]
        return {"process_info": dict(shell_pid=42, foreground_process_group_id=remote["group"])}

    local = handoff_launcher._herdr_result
    monkeypatch.setattr(handoff_launcher, "_run", catalog)
    monkeypatch.setattr(handoff_launcher, "_run_ssh", ssh)
    monkeypatch.setattr(handoff_launcher, "_herdr_result",
                        lambda argv, run=None: run(argv) if run else local(argv))
    return machines, remote, calls


def test_remote_adopt_isolated_by_host_session_and_socket(server, saved_machines, monkeypatch):
    machines, remote, calls = saved_machines
    navigate = worker_parent.navigate
    result = navigate("adopt", "w1:pA", remote_host="test-box", remote_session="build")
    assert result == dict(worker="w1:pA", parent="w1:pA", host="test-box",
                          session="build", tab_id="w1:tB")
    assert calls == [("test-box", "build", ["api", "snapshot"])]
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("show")
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_PANE_ID")
    for profile in ("profile-0", "profile-2"):
        with pytest.raises(worker_parent.NavigationError, match="No workers"):
            navigate("resolve-remote", "w1:pA", profile=profile)
    assert len(calls) == 1
    assert navigate("resolve-remote", "w1:pA", profile="profile-1")["parent"] == "w1:pA"
    remote["agent_session"] = {"value": "replacement"}
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("resolve-remote", "w1:pA", profile="profile-1")
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/other-example.sock")
    with pytest.raises(worker_parent.NavigationError, match="No workers"):
        navigate("resolve-remote", "w1:pA", profile="profile-1")
    assert not server[1]


def test_remote_spawn_reassign_and_detach(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    remote.update(agent_session=None, agent=None, group=99)
    navigate = worker_parent.navigate
    navigate("spawn", "w1:pA", remote_host="test-box")
    remote.update(agent_session={"value": "detected"}, agent="claude", group=42)
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w1:pA"
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    for action in ("adopt", "detach"):
        with pytest.raises(worker_parent.NavigationError, match="Another parent"):
            navigate(action, "w1:pA", remote_host="test-box")
    navigate("adopt", "w1:pA", remote_host="test-box", reassign=True)
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w2:pA"
    navigate("detach", "w1:pA", remote_host="test-box")
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("resolve-remote", "w1:pA", profile="profile-0")


def test_remote_invalid_target_never_uses_ssh(saved_machines):
    machines, _, calls = saved_machines
    machines[0]["enabled"] = False
    for host in ("test-box", "unknown"):
        with pytest.raises(worker_parent.NavigationError, match="enabled"):
            worker_parent.navigate("adopt", "w1:pA", remote_host=host)
    machines.append(dict(machines[-1], id="duplicate"))
    with pytest.raises(worker_parent.NavigationError, match="enabled"):
        worker_parent.navigate("adopt", "w1:pA", remote_host="second-box")
    with pytest.raises(worker_parent.NavigationError, match="pane ID"):
        worker_parent.navigate("resolve-remote", "--help", profile="profile-1")
    assert not calls


def set_worker_view(monkeypatch, pane, boot="50-100"):
    view = {key: pane[key] for key in ("tab_id", "cwd", "agent", "label")}
    monkeypatch.setenv("HERDR_WORKER_VIEW", json.dumps(dict(view, boot=boot)))


def test_disconnect_returns_without_ssh_and_validates_local_process(server, saved_machines, monkeypatch):
    local, focused = server
    _, remote, calls = saved_machines
    local["w1:pA"]["agent_session"] = None
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    set_worker_view(monkeypatch, remote)
    monkeypatch.delenv("HERDR_PANE_ID")
    monkeypatch.delenv("HERDR_ENV")
    calls.clear()
    assert navigate("resolve-remote", "w1:pA", profile="profile-0", offline=True) == {
        "parent": "w1:pA", "tab_id": "w1:tB",
    }
    local["w1:pA"]["group"] += 1
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("resolve-remote", "w1:pA", profile="profile-0", offline=True)
    assert not calls and not focused


@pytest.mark.parametrize("field", ["tab_id", "cwd", "agent", "label", "boot"])
def test_offline_rejects_reused_location(saved_machines, monkeypatch, field):
    _, remote, calls = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    set_worker_view(monkeypatch, remote)
    navigate("resolve-remote", "w1:pA", profile="profile-0")
    calls.clear()
    set_worker_view(monkeypatch, dict(remote, **{field: "other"}),
                    boot="51-200" if field == "boot" else "50-100")
    with pytest.raises(worker_parent.NavigationError):
        navigate("resolve-remote", "w1:pA", profile="profile-0", offline=True)
    assert not calls


def test_new_server_before_first_return_requires_online_verification(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    set_worker_view(monkeypatch, remote, boot="53-9999999999999999999")
    with pytest.raises(worker_parent.NavigationError, match="restarted"):
        navigate("resolve-remote", "w1:pA", profile="profile-0", offline=True)


def test_network_loss_before_client_disconnect(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    set_worker_view(monkeypatch, remote)

    def fail(*args):
        raise handoff_launcher.AdapterError(message)

    monkeypatch.setattr(worker_parent, "_remote_query", fail)
    message = "remote SSH launch failed (255): connection lost"
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w1:pA"
    message = "remote SSH launch failed (1): invalid request"
    with pytest.raises(handoff_launcher.AdapterError):
        navigate("resolve-remote", "w1:pA", profile="profile-0")


def test_restored_session_relinks_new_terminal_and_pane_then_detaches(saved_machines, monkeypatch):
    _, remote, calls = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    remote.update(terminal_id="restored", pane_id="w3:pB", tab_id="w3:tD")
    set_worker_view(monkeypatch, remote, boot="52-300")
    assert navigate("resolve-remote", "w3:pB", profile="profile-0")["parent"] == "w1:pA"
    calls.clear()
    assert navigate("resolve-remote", "w3:pB", profile="profile-0", offline=True)["parent"] == "w1:pA"
    assert not calls
    navigate("detach", "w3:pB", remote_host="test-box")
    remote.update(terminal_id="another-restart")
    for offline in (True, False):
        with pytest.raises(worker_parent.NavigationError):
            navigate("resolve-remote", "w3:pB", profile="profile-0", offline=offline)


@pytest.mark.parametrize("change", ["session", "duplicate", "old_terminal", "agent", "cwd", "missing"])
def test_never_relink_ambiguous_or_replacement_worker(saved_machines, monkeypatch, change):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    remote["terminal_id"] = "restarted"
    if change == "session":
        remote["agent_session"] = {"value": "different"}
    elif change == "missing":
        remote["agent_session"] = None
    elif change == "duplicate":
        remote["others"] = [dict(remote, terminal_id="duplicate", pane_id="w3:p4")]
    elif change == "old_terminal":
        remote["others"] = [dict(remote, terminal_id="term_1", pane_id="w3:p4", agent_session=None)]
    else:
        remote[change] = "different"
    set_worker_view(monkeypatch, remote)
    for offline in (False, True):
        with pytest.raises(worker_parent.NavigationError):
            navigate("resolve-remote", "w1:pA", profile="profile-0", offline=offline)


def test_early_spawn_uses_expected_agent_then_upgrades_verified_session(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    remote.update(agent_session=None, agent=None, group=42)
    navigate = worker_parent.navigate
    navigate("spawn", "w1:pA", remote_host="test-box", expected_agent="codex")
    remote.update(agent="codex", agent_session={"value": "stable"})
    set_worker_view(monkeypatch, remote)
    for offline in (True, False):
        assert navigate("resolve-remote", "w1:pA", profile="profile-0", offline=offline)["parent"] == "w1:pA"
    remote.update(terminal_id="new", group=99)
    set_worker_view(monkeypatch, remote, boot="54-800")
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w1:pA"


@pytest.mark.parametrize("renamed", [True, False])
@pytest.mark.parametrize("action", ["detach", "adopt", "transfer", "adopt-then-detach"])
def test_restart_before_codex_publishes_id_never_revives_former_parent(
        saved_machines, monkeypatch, action, renamed):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    session = remote.pop("agent_session")
    remote.update(terminal_id="restored", group=81)
    if renamed:
        remote["label"] = "renamed-worker"
    set_worker_view(monkeypatch, remote)
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("resolve-remote", "w1:pA", profile="profile-0")
    if action == "transfer":
        monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
        for verb in ("adopt", "detach"):
            with pytest.raises(worker_parent.NavigationError, match="Another parent"):
                navigate(verb, "w1:pA", remote_host="test-box")
        navigate("adopt", "w1:pA", remote_host="test-box", reassign=True)
    elif action == "detach":
        navigate("detach", "w1:pA", remote_host="test-box")
    else:
        navigate("adopt", "w1:pA", remote_host="test-box")
    remote["agent_session"] = session
    if action != "detach":
        assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == (
            "w2:pA" if action == "transfer" else "w1:pA")
    if action == "adopt-then-detach":
        navigate("detach", "w1:pA", remote_host="test-box")
    if "detach" in action:
        with pytest.raises(worker_parent.NavigationError, match="No live parent"):
            navigate("resolve-remote", "w1:pA", profile="profile-0")
    remote.update(terminal_id="second-restart", group=82)
    if "detach" in action:
        with pytest.raises(worker_parent.NavigationError, match="No live parent"):
            navigate("resolve-remote", "w1:pA", profile="profile-0")
    else:
        assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == (
            "w2:pA" if action == "transfer" else "w1:pA")


def test_missing_session_without_management_action_keeps_recovery_possible(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    session = remote.pop("agent_session")
    remote.update(terminal_id="restored")
    set_worker_view(monkeypatch, remote)
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("resolve-remote", "w1:pA", profile="profile-0")
    remote["agent_session"] = session
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w1:pA"


def test_late_session_after_move_retires_vanished_duplicate(saved_machines, monkeypatch):
    _, remote, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    session = remote.pop("agent_session")
    remote.update(terminal_id="restored", tab_id="w1:tC")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w1:pA", remote_host="test-box", reassign=True)
    remote["agent_session"] = session
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w2:pA"
    remote.update(terminal_id="second-restart")
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w2:pA"


def test_late_lookup_does_not_undo_concurrent_transfer(saved_machines, monkeypatch):
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    snapshot = worker_parent._remote_snapshot

    def delayed(*args, **kwargs):
        result = snapshot(*args, **kwargs)
        monkeypatch.setattr(worker_parent, "_remote_snapshot", snapshot)
        monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
        navigate("adopt", "w1:pA", remote_host="test-box", reassign=True)
        return result

    monkeypatch.setattr(worker_parent, "_remote_snapshot", delayed)
    with pytest.raises(worker_parent.NavigationError, match="changed during lookup"):
        navigate("resolve-remote", "w1:pA", profile="profile-0")
    assert navigate("resolve-remote", "w1:pA", profile="profile-0")["parent"] == "w2:pA"


def test_nested_reviewers_follow_late_adoption_and_transfer(server, monkeypatch):
    panes, focused = server
    navigate = worker_parent.navigate
    # A reviewer in the same split and its own reviewer in another tab.
    panes["w3:pA"]["tab_id"] = panes["w2:pA"]["tab_id"]
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("spawn", "w3:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    navigate("spawn", "w4:pA")
    assert navigate("show")["parent"] == "w2:pA"
    for parent in ("w1:pA", "w5:pA"):
        monkeypatch.setenv("HERDR_PANE_ID", parent)
        navigate("adopt", "w2:pA", reassign=parent == "w5:pA")
        for caller in ("w2:pA", "w3:pA", "w4:pA"):
            monkeypatch.setenv("HERDR_PANE_ID", caller)
            assert navigate("show")["parent"] == parent
            navigate("jump")
    assert focused == ["w1:pA"] * 3 + ["w5:pA"] * 3
    monkeypatch.setenv("HERDR_PANE_ID", "w5:pA")
    with pytest.raises(worker_parent.NavigationError, match="Another parent"):
        navigate("detach", "w3:pA")
    navigate("detach", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w4:pA")
    assert navigate("show")["parent"] == "w2:pA"


def test_reviewer_closes_early_or_is_replaced(server, monkeypatch):
    panes, focused = server
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("spawn", "w3:pA")
    panes["w3:pA"]["agent_session"] = {"value": "replacement"}
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    with pytest.raises(worker_parent.NavigationError, match="No live parent"):
        navigate("jump")
    del panes["w3:pA"]
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("jump")
    assert focused == ["w1:pA"]


@pytest.mark.parametrize("fault", ["stale-root", "cycle", "missing-worker"])
def test_bad_chain_never_focuses_an_intermediate_worker(server, monkeypatch, fault):
    panes, focused = server
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w3:pA")
    if fault == "cycle":
        path = worker_parent._state_file()
        links = json.loads(path.read_text())
        links["term_1"] = dict(parent="term_2", source=links["term_2"]["target"],
                               target=links["term_2"]["source"])
        path.write_text(json.dumps(links))
    elif fault == "missing-worker":
        del panes["w2:pA"]
    else:
        panes["w1:pA"]["agent_session"] = {"value": "replacement"}
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    with pytest.raises(worker_parent.NavigationError):
        navigate("jump")
    assert not focused


@pytest.mark.parametrize("change", ["restore", "duplicate", "folder", "agent", "different-session"])
def test_restart_rebinds_only_verified_local_sessions(server, monkeypatch, change):
    panes, focused = server
    navigate = worker_parent.navigate
    for pane in panes.values():
        pane["cwd"] = "/test/project"
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("spawn", "w3:pA")
    for i in range(1, 4):
        pane = panes.pop(f"w{i}:pA")
        pane.update(terminal_id=f"new_{i}", pane_id=f"w{i}:pB", tab_id=f"w{i}:tC")
        panes[pane["pane_id"]] = pane
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pB")
    if change == "restore":
        assert navigate("jump") == {"parent": "w1:pB", "tab_id": "w1:tC"}
        assert focused == ["w1:pB"]
        monkeypatch.setenv("HERDR_PANE_ID", "w2:pB")
        navigate("detach", "w3:pB")
        monkeypatch.setenv("HERDR_PANE_ID", "w3:pB")
    elif change == "duplicate":
        panes["w4:pA"]["agent_session"] = panes["w2:pB"]["agent_session"]
    elif change == "folder":
        panes["w3:pB"]["cwd"] = "/different"
    elif change == "agent":
        panes["w1:pB"]["agent"] = "claude"
    else:
        panes["w2:pB"]["agent_session"] = {"value": "different"}
    with pytest.raises(worker_parent.NavigationError):
        navigate("jump")
    assert len(focused) == (1 if change == "restore" else 0)


def test_remote_reviewers_cross_remote_and_local_chains(server, saved_machines, monkeypatch):
    local, focused = server
    _, worker, calls = saved_machines
    navigate = worker_parent.navigate
    for pane in local.values():
        pane["cwd"] = "/local"
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w1:pA", remote_host="test-box", remote_session="build")
    reviewer = dict(worker, terminal_id="term_2", pane_id="w1:pB", agent_session={"value": "review"})
    nested = dict(reviewer, terminal_id="term_3", pane_id="w1:pC", agent_session={"value": "nested"})
    worker["others"] = [reviewer, nested]
    worker["links"] = {
        "term_2": dict(parent="term_1", source=worker_parent._session(reviewer),
                       target=worker_parent._session(worker)),
        "term_3": dict(parent="term_2", source=worker_parent._session(nested),
                       target=worker_parent._session(reviewer)),
    }
    monkeypatch.delenv("HERDR_PANE_ID")
    monkeypatch.delenv("HERDR_ENV")
    for pane in [worker, reviewer, nested]:
        set_worker_view(monkeypatch, pane)
        assert navigate("resolve-remote", pane["pane_id"], profile="profile-1")["parent"] == "w1:pA"
    assert any(call[1:] == ("build", ["status", "--json"]) for call in calls)
    calls.clear()
    for pane in [worker, reviewer, nested]:
        set_worker_view(monkeypatch, pane)
        assert navigate("resolve-remote", pane["pane_id"], profile="profile-1",
                        offline=True)["parent"] == "w1:pA"
    assert not calls and not focused
    # An early reviewer exit cannot damage the worker's own route.
    worker["others"] = []
    set_worker_view(monkeypatch, worker)
    assert navigate("resolve-remote", "w1:pA", profile="profile-1")["parent"] == "w1:pA"
    set_worker_view(monkeypatch, reviewer)
    with pytest.raises(worker_parent.NavigationError):
        navigate("resolve-remote", reviewer["pane_id"], profile="profile-1", offline=True)


def test_remote_reviewers_never_inherit_by_tab_or_directory(saved_machines, monkeypatch):
    _, worker, _ = saved_machines
    navigate = worker_parent.navigate
    navigate("adopt", "w1:pA", remote_host="test-box")
    reviewer = dict(worker, terminal_id="term_2", pane_id="w1:pB", agent_session={"value": "review"})
    worker["others"] = [reviewer]
    set_worker_view(monkeypatch, reviewer)
    for links in [{}, {"term_2": dict(parent="term_1", source="session:stale",
                                      target=worker_parent._session(worker))}]:
        worker["links"] = links
        with pytest.raises(worker_parent.NavigationError):
            navigate("resolve-remote", "w1:pB", profile="profile-0")


def test_remote_review_chain_recovers_across_both_server_restarts(server, saved_machines, monkeypatch):
    local, _ = server
    _, worker, _ = saved_machines
    navigate = worker_parent.navigate
    for pane in local.values():
        pane["cwd"] = "/local"
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w1:pA", remote_host="test-box")
    reviewer = dict(worker, terminal_id="term_2", pane_id="w1:pB", agent_session={"value": "review"})
    worker["links"] = {"term_2": dict(parent="term_1", source=worker_parent._session(reviewer),
                                     target=worker_parent._session(worker),
                                     source_resume=worker_parent._resume_key(reviewer),
                                     target_resume=worker_parent._resume_key(worker))}
    worker["others"] = [reviewer]
    set_worker_view(monkeypatch, reviewer)
    assert navigate("resolve-remote", "w1:pB", profile="profile-0")["parent"] == "w1:pA"
    reviewer.update(terminal_id="new-review", pane_id="w4:pC", tab_id="w4:tD")
    worker.update(terminal_id="new-worker", pane_id="w4:pA", tab_id="w4:tD")
    for pane in local.values():
        pane["terminal_id"] = "new-" + pane["terminal_id"]
    set_worker_view(monkeypatch, reviewer, boot="99-888")
    with pytest.raises(worker_parent.NavigationError):
        navigate("resolve-remote", "w4:pC", profile="profile-0", offline=True)
    assert navigate("resolve-remote", "w4:pC", profile="profile-0")["parent"] == "w1:pA"
    assert navigate("resolve-remote", "w4:pC", profile="profile-0", offline=True)["parent"] == "w1:pA"
    navigate("detach", "w4:pA", remote_host="test-box")
    for offline in (True, False):
        with pytest.raises(worker_parent.NavigationError):
            navigate("resolve-remote", "w4:pC", profile="profile-0", offline=offline)


@pytest.mark.parametrize("action", ["detach", "transfer", "adopt", "adopt-then-detach"])
def test_local_management_before_restored_worker_reports_session(server, monkeypatch, action):
    panes, _ = server
    for pane in panes.values():
        pane["cwd"] = "/test"
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    child = panes["w2:pA"]
    native = child.pop("agent_session")
    child.update(terminal_id="second", group=19)
    if action == "transfer":
        monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
        for verb in ("adopt", "detach"):
            with pytest.raises(worker_parent.NavigationError, match="Another parent"):
                navigate(verb, "w2:pA")
        navigate("adopt", "w2:pA", reassign=True)
    elif action == "detach":
        navigate("detach", "w2:pA")
    else:
        navigate("adopt", "w2:pA")
    child["agent_session"] = native
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    destination = "w3:pA" if action == "transfer" else "w1:pA"
    if action != "detach":
        assert navigate("show")["parent"] == destination
    if action == "adopt-then-detach":
        monkeypatch.setenv("HERDR_PANE_ID", "w1:pA")
        navigate("detach", "w2:pA")
        monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    child.update(terminal_id="third", group=20)
    if "detach" in action:
        with pytest.raises(worker_parent.NavigationError, match="No live parent"):
            navigate("show")
    else:
        assert navigate("show")["parent"] == destination


@pytest.mark.parametrize("new_terminal", [True, False])
def test_reviewer_recovery_before_orchestrator_reports_session(server, monkeypatch, new_terminal):
    panes, focused = server
    for pane in panes.values():
        pane["cwd"] = "/test"
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w3:pA")
    if new_terminal:
        for pane in panes.values():
            pane["terminal_id"] = "new-" + pane["terminal_id"]
    session = panes["w1:pA"].pop("agent_session")
    navigate("adopt", "w3:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    with pytest.raises(worker_parent.NavigationError):
        navigate("jump")
    assert not focused
    panes["w1:pA"]["agent_session"] = session
    assert navigate("jump")["parent"] == "w1:pA"
    assert focused == ["w1:pA"]


def test_closed_ancestor_does_not_block_new_orchestration(server, monkeypatch):
    panes, _ = server
    for pane in panes.values():
        pane["cwd"] = "/test"
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    del panes["w1:pA"]
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("spawn", "w3:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    assert navigate("show")["parent"] == "w2:pA"


def test_no_intermediate_jump_when_all_sessions_are_pending(server, monkeypatch):
    panes, focused = server
    for pane in panes.values():
        pane["cwd"] = "/test"
    navigate = worker_parent.navigate
    navigate("adopt", "w2:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w2:pA")
    navigate("adopt", "w3:pA")
    sessions = {}
    for handle, pane in panes.items():
        sessions[handle] = pane.pop("agent_session")
        pane["terminal_id"] = "new-" + pane["terminal_id"]
    navigate("adopt", "w3:pA")
    monkeypatch.setenv("HERDR_PANE_ID", "w3:pA")
    with pytest.raises(worker_parent.NavigationError, match="until the worker session"):
        navigate("jump")
    assert not focused
    for handle, pane in panes.items():
        pane["agent_session"] = sessions[handle]
    assert navigate("jump")["parent"] == "w1:pA"
    assert focused == ["w1:pA"]
