import json
import os
import stat
from pathlib import Path

import pytest

from agents.orchestration import handoff
from agents.orchestration import handoff_launcher
from agents.orchestration import handoff_registry


@pytest.fixture(autouse=True)
def isolate_handoff_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("HANDOFF_REGISTRY_FILE", str(tmp_path / "registry.json"))
    # Backend autoselection reads the session's own multiplexer environment, so
    # a suite run from inside cmux or herdr would otherwise select a backend the
    # test never asked for.  Each test opts back in to exactly what it needs.
    for name in ("HERDR_ENV", "HERDR_WORKSPACE_ID", "HERDR_PANE_ID", "CMUX_WORKSPACE_ID"):
        monkeypatch.delenv(name, raising=False)


class Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_agent_argv_preserves_kickoff_metacharacters_as_one_literal_arg(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff ; weird"
    payload = "$(touch SHOULD_NOT_EXIST); 'quoted' $HOME"
    kickoff.write_text(payload)
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/codex")
    argv = handoff_launcher._agent_argv(
        {"agent": "codex", "model": "m", "effort": "xhigh", "pmode": "bypassPermissions", "kickoff": str(kickoff)},
        {"PATH": "/bin"},
    )
    assert argv[-1] == payload
    assert argv[0] == "/bin/codex"
    assert all("sh -c" not in item for item in argv)
    assert not (tmp_path / "SHOULD_NOT_EXIST").exists()


def test_claude_argv_sets_concise_output_style_only_for_bare_opus(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/claude")
    base = {"agent": "claude", "effort": "medium", "pmode": "bypassPermissions", "kickoff": str(kickoff)}

    argv = handoff_launcher._agent_argv({**base, "model": "opus"}, {"PATH": "/bin"})
    assert argv == [
        "/bin/claude", "--model", "opus", "--effort", "medium",
        "--settings", '{"outputStyle": "Concise"}',
        "--permission-mode", "bypassPermissions", "task",
    ]

    for model in ("claude-opus-4-8[1m]", "fable"):
        argv = handoff_launcher._agent_argv({**base, "model": model}, {"PATH": "/bin"})
        assert "--settings" not in argv


def test_kimi_argv_passes_explicit_default_without_putting_kickoff_on_argv(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("literal $(touch SHOULD_NOT_EXIST)")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/kimi")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "kimi",
            "model": "kimi-code/k3",
            "effort": "max",
            "pmode": "bypassPermissions",
            "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert argv == ["/bin/kimi", "-m", "kimi-code/k3", "--yolo"]
    assert kickoff.read_text() not in argv


def test_kimi_argv_accepts_explicit_configured_k3_alias(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/kimi")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "kimi", "model": "kimi-code/k3", "effort": "max",
            "pmode": "auto", "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert argv == ["/bin/kimi", "-m", "kimi-code/k3", "--auto"]


def test_pi_argv_pins_model_and_thinking_and_resolves_project_trust(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff ; weird"
    payload = "$(touch SHOULD_NOT_EXIST); 'quoted' $HOME"
    kickoff.write_text(payload)
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/pi")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "pi",
            "model": "deepseek/deepseek-v4-flash",
            "effort": "max",
            "pmode": "bypassPermissions",
            "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert argv == [
        "/bin/pi", "--model", "deepseek/deepseek-v4-flash",
        "--thinking", "max", "--approve", payload,
    ]
    assert not (tmp_path / "SHOULD_NOT_EXIST").exists()


def test_pi_argv_declines_project_trust_outside_bypass_mode(tmp_path, monkeypatch):
    # Either way the trust decision is made on the command line: pi's trust
    # dialog blocks below the agent loop, so an unattended worker must never
    # be able to reach it.
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/pi")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "pi", "model": "deepseek/deepseek-v4-flash", "effort": "max",
            "pmode": "auto", "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert argv[-2:] == ["--no-approve", "task"]


def test_gemini_argv_resolves_agy_binary_and_pins_model_effort(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff ; weird"
    payload = "$(touch SHOULD_NOT_EXIST); 'quoted' $HOME"
    kickoff.write_text(payload)
    which_calls = []

    def fake_which(name, path=None):
        which_calls.append(name)
        return "/bin/agy"

    monkeypatch.setattr(handoff_launcher.shutil, "which", fake_which)

    argv = handoff_launcher._agent_argv(
        {
            "agent": "gemini",
            "model": "gemini-4-neon",
            "effort": "high",
            "pmode": "bypassPermissions",
            "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    # The gemini agent's binary is agy; resolving "gemini" would find nothing
    # (or the wrong tool) on a host that has both installed.
    assert which_calls == ["agy"]
    assert argv == [
        "/bin/agy", "--model", "gemini-4-neon", "--effort", "high",
        "--dangerously-skip-permissions", "-i", payload,
    ]
    assert not (tmp_path / "SHOULD_NOT_EXIST").exists()


def test_gemini_argv_omits_redundant_effort_for_suffixed_model(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/agy")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "gemini", "model": "gemini-4-neon-xhigh", "effort": "xhigh",
            "pmode": "bypassPermissions", "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert argv == [
        "/bin/agy", "--model", "gemini-4-neon-xhigh",
        "--dangerously-skip-permissions", "-i", "task",
    ]


def test_gemini_argv_outside_bypass_mode_keeps_permission_prompts(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/agy")

    argv = handoff_launcher._agent_argv(
        {
            "agent": "gemini", "model": "gemini-4-neon", "effort": "high",
            "pmode": "auto", "kickoff": str(kickoff),
        },
        {"PATH": "/bin"},
    )

    assert "--dangerously-skip-permissions" not in argv
    assert argv[-2:] == ["-i", "task"]


def test_gemini_probe_matches_agy_process_not_agent_name():
    inventory = "w1:p2\tagy\t/Users/w/.local/bin/agy --model gemini-4-neon\n"
    assert handoff_launcher._agent_token_present(inventory, "gemini")
    # "agy" must still be matched as a whole token, not a fragment.
    assert not handoff_launcher._agent_token_present("w1:p2\tzsh\t/bin/magyar\n", "gemini")


def test_private_wrapper_exec_sets_only_protected_handoff_environment(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"; kickoff.write_text("literal prompt")
    config = {
        "agent": "claude", "model": "opus", "effort": "high", "pmode": "bypassPermissions",
        "cwd": str(tmp_path), "run_dir": "/state/run ; x", "worker_token_file": "/private/token ; x",
        "kickoff": str(kickoff),
    }
    path = tmp_path / "config"; path.write_text(json.dumps(config))
    monkeypatch.setattr(handoff_launcher, "_process_env", lambda: {"PATH": "/bin", "BASE": "yes"})
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/claude")
    captured = {}
    monkeypatch.setattr(handoff_launcher.os, "chdir", lambda value: captured.setdefault("cwd", value))
    monkeypatch.setattr(handoff_launcher.os, "execvpe", lambda executable, argv, env: captured.update(executable=executable, argv=argv, env=env))
    handoff_launcher.exec_from_config(str(path))
    assert captured["argv"][-1] == "literal prompt"
    assert captured["env"]["HANDOFF_RUN_DIR"] == "/state/run ; x"
    assert captured["env"]["HANDOFF_WORKER_TOKEN_FILE"] == "/private/token ; x"


def test_private_wrapper_sets_kimi_effort_environment(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("literal prompt")
    config = {
        "agent": "kimi", "model": "kimi-code/k3", "effort": "max", "pmode": "bypassPermissions",
        "cwd": str(tmp_path), "run_dir": "/state/run", "worker_token_file": "/private/token",
        "kickoff": str(kickoff),
    }
    path = tmp_path / "config"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(handoff_launcher, "_process_env", lambda: {"PATH": "/bin"})
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/bin/kimi")
    captured = {}
    monkeypatch.setattr(handoff_launcher.os, "chdir", lambda value: None)
    monkeypatch.setattr(
        handoff_launcher.os,
        "execvpe",
        lambda executable, argv, env: captured.update(executable=executable, argv=argv, env=env),
    )

    handoff_launcher.exec_from_config(str(path))

    assert captured["env"]["KIMI_MODEL_THINKING_EFFORT"] == "max"


def test_tmux_launch_and_probe_use_literal_argv_and_reject_stuck_tui(monkeypatch, tmp_path):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1] == "has-session": return Completed(returncode=1 if len(calls) == 1 else 0)
        if argv[1] == "list-panes": return Completed(stdout="0\t123\tzsh\n")
        if argv[0] == "ps": return Completed(stdout="folder-trust-ui")
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.TmuxAdapter("tmux")
    command = "exec '/private/wrapper ; x' '/private/config $(x)'"
    handle = adapter.launch("name ; x", tmp_path, command)
    assert handle == "name ; x"
    assert ["tmux", "send-keys", "-t", "name ; x", "-l", command] in calls
    assert not adapter.probe(handle, "codex")


def test_tmux_probe_accepts_expected_agent_process(monkeypatch):
    def fake_run(argv, check=True):
        if argv[1] == "has-session": return Completed()
        if argv[1] == "list-panes": return Completed(stdout="0\t123\tnode\n")
        if argv[0] == "ps": return Completed(stdout="node /private/codex/bin/codex.js")
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    assert handoff_launcher.TmuxAdapter().probe("worker", "codex")


def test_cmux_probe_requires_surface_and_expected_process(monkeypatch):
    handle = "123e4567-e89b-42d3-a456-426614174000"
    outputs = {
        "list-pane-surfaces": Completed(stdout=f"surface {handle}\n"),
        "top": Completed(stdout=f"{handle}\tpython\tclaude --model opus\n"),
    }
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        command = "list-pane-surfaces" if "list-pane-surfaces" in argv else "top"
        return outputs[command]

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    assert adapter.probe(handle, "claude")
    assert ["cmux", "--id-format", "both", "list-pane-surfaces"] in calls
    assert [
        "cmux", "--id-format", "both", "top", "--all", "--processes",
        "--flat", "--format", "tsv",
    ] in calls
    outputs["top"] = Completed(stdout=f"{handle}\tzsh\tfolder trust\n")
    assert not adapter.probe(handle, "claude")


def test_probes_match_a_short_agent_name_as_a_whole_token(monkeypatch):
    # `pi` is a fragment of ordinary words and paths, so a plain substring test
    # would report a live worker for almost any process inventory.
    handle = "123e4567-e89b-42d3-a456-426614174000"
    inventory = {"stdout": f"{handle}\tzsh\tpip install rapid-things\n"}

    def fake_run(argv, check=True):
        if "list-pane-surfaces" in argv:
            return Completed(stdout=f"surface {handle}\n")
        return Completed(stdout=inventory["stdout"])

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    assert not adapter.probe(handle, "pi")
    inventory["stdout"] = f"{handle}\tpi\t/home/w/.hermes/node/bin/pi --model x\n"
    assert adapter.probe(handle, "pi")


def test_tmux_probe_matches_pi_pane_leader_without_matching_pip(monkeypatch):
    panes = {"stdout": "0\t123\tnode\n"}
    ps_output = {"stdout": "pip install something"}

    def fake_run(argv, check=True):
        if argv[1] == "has-session":
            return Completed()
        if argv[1] == "list-panes":
            return Completed(stdout=panes["stdout"])
        if argv[0] == "ps":
            return Completed(stdout=ps_output["stdout"])
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    assert not handoff_launcher.TmuxAdapter().probe("worker", "pi")
    ps_output["stdout"] = "pi"  # pi rewrites its process title to a bare name
    assert handoff_launcher.TmuxAdapter().probe("worker", "pi")


def test_cmux_launch_uses_the_inherited_orchestrator_workspace(monkeypatch, tmp_path):
    inherited_workspace = "CFE4746A-1D2E-4AB9-AA16-C4EFC3AA3336"
    handle = "123e4567-e89b-42d3-a456-426614174000"
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if "new-surface" in argv:
            return Completed(stdout=f"surface {handle}\n")
        return Completed()

    monkeypatch.setenv("CMUX_WORKSPACE_ID", inherited_workspace)
    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")

    assert adapter.launch("worker", tmp_path, "exec /private/wrapper") == handle
    adapter.send_literal(handle, "Read the kickoff")

    assert [
        "cmux", "--id-format", "both", "new-surface", "--type", "terminal",
        "--workspace", inherited_workspace, "--focus", "false",
    ] in calls
    assert [
        "cmux", "send", "--workspace", inherited_workspace, "--surface", handle,
        "exec /private/wrapper",
    ] in calls
    assert [
        "cmux", "send", "--workspace", inherited_workspace, "--surface", handle,
        "Read the kickoff",
    ] in calls
    assert ["cmux", "current-workspace"] not in calls


def test_cmux_workspace_notification_omits_an_unwritable_surface(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:9"

    adapter.notify(
        None,
        title="Handoff orchestrator pending",
        body="Worker updates are ready for orchestrator review.",
    )

    assert calls == [[
        "cmux", "notify", "--title", "Handoff orchestrator pending", "--body",
        "Worker updates are ready for orchestrator review.", "--workspace", "workspace:9",
    ]]


def test_cmux_orchestrator_doorbell_uses_visible_notification_not_terminal_input(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:9"

    adapter.orchestrator_doorbell(
        "surface-uuid", "b071b964-8bc9-4af3-bbe7-46d6c36e27f9",
    )

    assert calls == [[
        "cmux", "notify", "--title", "Handoff orchestrator pending",
        "--body",
        "Check handoff orchestrator b071b964-8bc9-4af3-bbe7-46d6c36e27f9; "
        "pending worker outbox events are recorded.",
        "--workspace", "workspace:9", "--surface", "surface-uuid",
    ]]


def test_cmux_orchestrator_doorbell_input_requires_visible_echo(monkeypatch):
    body = (
        "Check handoff orchestrator b071b964-8bc9-4af3-bbe7-46d6c36e27f9; "
        "pending worker outbox events are recorded."
    )
    filler = "\n".join(f"transcript line {index}" for index in range(12))
    screens = {"value": f"> {body}\n{filler}\n"}
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1] == "read-screen":
            return Completed(stdout=screens["value"])
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:9"

    confirmed = adapter.orchestrator_doorbell_input(
        "surface-uuid", "b071b964-8bc9-4af3-bbe7-46d6c36e27f9",
    )
    assert confirmed is True
    assert [
        "cmux", "send", "--workspace", "workspace:9", "--surface", "surface-uuid", body,
    ] in calls

    # A code-mode surface accepts the write but never echoes the text.
    screens["value"] = "desktop surface without an input transcript\n"
    dropped = adapter.orchestrator_doorbell_input(
        "surface-uuid", "b071b964-8bc9-4af3-bbe7-46d6c36e27f9",
    )
    assert dropped is False


def test_tmux_orchestrator_doorbell_retains_terminal_input(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.TmuxAdapter("tmux")

    adapter.orchestrator_doorbell(
        "session:3.7", "b071b964-8bc9-4af3-bbe7-46d6c36e27f9",
    )

    body = (
        "Check handoff orchestrator b071b964-8bc9-4af3-bbe7-46d6c36e27f9; "
        "pending worker outbox events are recorded."
    )
    assert calls == [
        ["tmux", "send-keys", "-t", "session:3.7", "-l", body],
        ["tmux", "send-keys", "-t", "session:3.7", "Enter"],
        ["tmux", "capture-pane", "-p", "-t", "session:3.7", "-S", "-2000"],
    ]


def test_tmux_doorbell_retries_submit_when_text_sits_in_composer(monkeypatch):
    calls = []
    body = "Check handoff run 7481a493-2f1d-498e-a728-a4144990259e; inbox now through seq 4."

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1] == "capture-pane":
            # First capture: text still pending in the composer; second: gone.
            pending = sum(1 for call in calls if call[1] == "capture-pane") == 1
            return Completed(stdout=f"transcript\n> {body}\n" if pending else "transcript\n> \n")
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.TmuxAdapter("tmux")

    adapter.doorbell("worker", "7481a493-2f1d-498e-a728-a4144990259e", 4)

    assert calls == [
        ["tmux", "send-keys", "-t", "worker", "-l", body],
        ["tmux", "send-keys", "-t", "worker", "Enter"],
        ["tmux", "capture-pane", "-p", "-t", "worker", "-S", "-2000"],
        ["tmux", "send-keys", "-t", "worker", "Enter"],
    ]


def test_wait_ready_needs_live_agent_and_semantic_revision(monkeypatch):
    class Adapter:
        def __init__(self): self.probes = iter([False, True, True])
        def probe(self, handle, expected): return next(self.probes)

    revisions = iter([1, 2])
    monkeypatch.setattr(handoff_launcher.handoff, "status", lambda run_dir: {"revision": next(revisions)})
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    assert handoff_launcher.wait_ready(Adapter(), "h", "codex", Path("/run"), timeout=1, poll_interval=0)


def test_agent_defaults_match_handoff_policy():
    assert handoff_launcher.AGENT_DEFAULTS == {
        "claude": ("opus", "medium"),
        "codex": ("gpt-5.6-terra", "xhigh"),
        "gemini": ("gemini-4-neon", "high"),
        "kimi": ("kimi-code/k3", "max"),
        "pi": ("deepseek/deepseek-v4-flash", "max"),
    }


def test_resolve_model_effort_handles_gemini_neon_and_suffixed_models():
    assert handoff_launcher._resolve_model_effort("gemini", None, None) == ("gemini-4-neon", "high")
    assert handoff_launcher._resolve_model_effort("gemini", None, "xhigh") == ("gemini-4-neon", "xhigh")
    assert handoff_launcher._resolve_model_effort("gemini", "gemini-4-neon-xhigh", None) == (
        "gemini-4-neon-xhigh", "xhigh",
    )
    assert handoff_launcher._resolve_model_effort("gemini", "gemini-4-neon-medium", "medium") == (
        "gemini-4-neon-medium", "medium",
    )
    with pytest.raises(handoff.HandoffError, match="conflicts with --effort"):
        handoff_launcher._resolve_model_effort("gemini", "gemini-4-neon-xhigh", "low")
    with pytest.raises(handoff.HandoffError, match="gemini-4-neon effort must be one of"):
        handoff_launcher._resolve_model_effort("gemini", "gemini-4-neon", "max")


def test_kimi_bootstrap_sends_resolved_kickoff_path_after_process_probe(tmp_path, monkeypatch):
    class Adapter:
        def __init__(self):
            self.sent = []

        def capture(self, handle):
            return "Welcome to Kimi Code!\n│ > │\n"

        def send_literal(self, handle, text):
            self.sent.append((handle, text))
            return True

    adapter = Adapter()
    monkeypatch.setattr(handoff_launcher, "wait_process", lambda *args, **kwargs: True)

    run_dir = tmp_path / "run with spaces"
    assert handoff_launcher.bootstrap_kimi(
        adapter, "surface", run_dir=run_dir, timeout=1,
    )
    assert adapter.sent == [(
        "surface",
        f'Read the handoff kickoff from "{run_dir}/kickoff.md" and follow it completely.',
    )]
    assert "HANDOFF_RUN_DIR" not in adapter.sent[0][1]
    assert "$" not in adapter.sent[0][1]


def test_kimi_bootstrap_waits_for_input_widget_instead_of_process_alone(tmp_path, monkeypatch):
    class Adapter:
        def __init__(self):
            self.captures = iter([
                "starting Kimi\n",
                "Welcome to Kimi Code!\n│ > │\n",
            ])
            self.sent = []

        def capture(self, handle):
            return next(self.captures)

        def send_literal(self, handle, text):
            self.sent.append((handle, text))
            return True

    adapter = Adapter()
    monkeypatch.setattr(handoff_launcher, "wait_process", lambda *args, **kwargs: True)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)

    run_dir = tmp_path / "run"
    assert handoff_launcher.bootstrap_kimi(
        adapter, "surface", run_dir=run_dir, timeout=1,
    )
    assert adapter.sent == [(
        "surface",
        f'Read the handoff kickoff from "{run_dir}/kickoff.md" and follow it completely.',
    )]


def test_tmux_kimi_literal_uses_line_feed_to_submit(monkeypatch):
    calls = []
    captures = iter([
        Completed(stdout="Welcome to Kimi Code!\n│ > │\n"),
        Completed(stdout="Welcome to Kimi Code!\n✨ fixed kickoff\n│ > │\n"),
    ])

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "capture-pane":
            return next(captures)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)

    handoff_launcher.TmuxAdapter("tmux").send_literal("worker", "fixed kickoff")

    assert calls == [
        ["tmux", "capture-pane", "-p", "-t", "worker", "-S", "-2000"],
        ["tmux", "send-keys", "-t", "worker", "-l", "fixed kickoff"],
        ["tmux", "send-keys", "-t", "worker", "C-j"],
        ["tmux", "capture-pane", "-p", "-t", "worker", "-S", "-2000"],
    ]


def test_cmux_kimi_literal_falls_back_to_enter_when_control_j_does_not_submit(monkeypatch):
    calls = []
    captures = iter([
        Completed(stdout="Welcome to Kimi Code!\n│ > │\n"),
        Completed(stdout="Welcome to Kimi Code!\n│ > fixed kickoff │\n"),
        Completed(stdout="Welcome to Kimi Code!\n✨ fixed kickoff\n│ > │\n"),
    ])

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if "read-screen" in argv:
            return next(captures)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:2"

    assert adapter.send_literal("surface-id", "fixed kickoff")

    assert calls == [
        [
            "cmux", "read-screen", "--workspace", "workspace:2",
            "--surface", "surface-id", "--scrollback",
        ],
        [
            "cmux", "send", "--workspace", "workspace:2",
            "--surface", "surface-id", "fixed kickoff",
        ],
        [
            "cmux", "send-key", "--workspace", "workspace:2",
            "--surface", "surface-id", "ctrl+j",
        ],
        [
            "cmux", "read-screen", "--workspace", "workspace:2",
            "--surface", "surface-id", "--scrollback",
        ],
        [
            "cmux", "send-key", "--workspace", "workspace:2",
            "--surface", "surface-id", "enter",
        ],
        [
            "cmux", "read-screen", "--workspace", "workspace:2",
            "--surface", "surface-id", "--scrollback",
        ],
    ]


def test_cmux_kimi_literal_reports_failure_when_both_submit_keys_leave_prompt_pending(monkeypatch):
    def fake_run(argv, **kwargs):
        if "read-screen" in argv:
            return Completed(stdout="│ > fixed kickoff │\n")
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:2"

    assert not adapter.send_literal("surface-id", "fixed kickoff")


def test_cmux_kimi_literal_rejects_stale_instruction_in_shell_scrollback(monkeypatch):
    instruction = 'Read the handoff kickoff from "/state/run/kickoff.md" and follow it completely.'
    stale_screen = """\
Read the handoff kickoff from HANDOFF_RUN_DIR/kickoff.md and follow it completely.
Welcome to Kimi Code!
│ > │
"""

    def fake_run(argv, **kwargs):
        if "read-screen" in argv:
            return Completed(stdout=stale_screen)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:2"

    assert not adapter.send_literal("surface-id", instruction)


def test_kimi_acceptance_rejects_new_instruction_echoed_before_tui_banner():
    instruction = 'Read the handoff kickoff from "/state/run/kickoff.md" and follow it completely.'
    screen = f"""\
{instruction}
Welcome to Kimi Code!
│ > │
"""

    assert not handoff_launcher._kimi_instruction_accepted(
        screen,
        instruction,
        previous_count=0,
    )


def test_kimi_acceptance_handles_instruction_wrapped_across_terminal_rows():
    instruction = 'Read the handoff kickoff from "/state/runs/123/kickoff.md" and follow it completely.'
    screen = """\
Welcome to Kimi Code!
✨ Read the handoff kickoff from
   "/state/ru
   ns/123/kickoff.md" and follow it completely.
│ > │
"""

    assert handoff_launcher._kimi_instruction_accepted(
        screen,
        instruction,
        previous_count=0,
    )


def test_kimi_acceptance_rejects_wrapped_instruction_still_in_input_widget():
    instruction = 'Read the handoff kickoff from "/state/runs/123/kickoff.md" and follow it completely.'
    screen = """\
Welcome to Kimi Code!
│ > Read the handoff kickoff from                                              │
│   "/state/runs/123/kickoff.md" and follow it completely.                   │
"""

    assert not handoff_launcher._kimi_instruction_accepted(
        screen,
        instruction,
        previous_count=0,
    )


def test_kimi_bootstrap_shares_timeout_between_process_and_input_ready(tmp_path, monkeypatch):
    observed = {}

    class Adapter:
        def send_literal(self, handle, text):
            return True

    def fake_wait_process(adapter, handle, expected_agent, *, timeout):
        observed["process_timeout"] = timeout
        return True

    def fake_wait_input(adapter, handle, *, timeout):
        observed["input_timeout"] = timeout
        return True

    times = iter([10.0, 25.0])
    monkeypatch.setattr(handoff_launcher.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(handoff_launcher, "wait_process", fake_wait_process)
    monkeypatch.setattr(handoff_launcher, "wait_kimi_input_ready", fake_wait_input)

    assert handoff_launcher.bootstrap_kimi(
        Adapter(), "surface", run_dir=tmp_path, timeout=120,
    )
    assert observed == {"process_timeout": 120, "input_timeout": 105.0}


def test_kimi_launch_passes_full_startup_timeout(tmp_path, monkeypatch):
    class Adapter:
        def launch(self, name, cwd, terminal_command, workspace):
            return "surface-handle"

        def rescue_command(self, handle):
            return "capture"

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("lookup")
    private = tmp_path / "private"
    observed = {}
    monkeypatch.setenv("HANDOFF_CREDENTIAL_DIR", str(private))
    monkeypatch.setattr(handoff_launcher, "CmuxAdapter", lambda binary: Adapter())
    # This test is about the bootstrap budget, not the trust gate that now runs
    # ahead of it; stub the gate the way the other launch tests do.
    monkeypatch.setattr(handoff_launcher, "_rescue_local_kimi_folder_trust", lambda *a, **k: None)

    def fake_bootstrap(adapter, handle, *, run_dir, timeout):
        observed["timeout"] = timeout
        observed["run_dir"] = run_dir
        return False

    monkeypatch.setattr(handoff_launcher, "bootstrap_kimi", fake_bootstrap)

    result = handoff_launcher.launch(
        name="weather", kickoff=kickoff, cwd=workspace, agent="kimi", backend="cmux",
        state_root=tmp_path / "state", readiness_timeout=120,
    )

    assert observed["timeout"] == 120
    assert observed["run_dir"] == Path(result["run_dir"])
    assert result["kickoff_sent"] is False
    assert result["rescue_command"] == "capture"


def test_launch_only_returns_without_readiness_wait_and_releases_orchestrator(tmp_path, monkeypatch):
    class Adapter:
        def launch(self, name, cwd, terminal_command, workspace):
            return "worker-handle"

        def rescue_command(self, handle):
            return "capture"

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("small task")
    private = tmp_path / "private"
    monkeypatch.setenv("HANDOFF_CREDENTIAL_DIR", str(private))
    monkeypatch.setattr(handoff_launcher, "TmuxAdapter", Adapter)
    monkeypatch.setattr(
        handoff_launcher,
        "wait_ready",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("launch-only must not wait")),
    )
    # Folder-trust rescue has its own tests; this one is about release semantics.
    monkeypatch.setattr(handoff_launcher, "_rescue_local_codex_folder_trust", lambda *a, **k: None)

    orchestrator_id = "b071b964-8bc9-4af3-bbe7-46d6c36e27f9"
    result = handoff_launcher.launch(
        name="fast", kickoff=kickoff, cwd=workspace, agent="codex", backend="tmux",
        state_root=tmp_path / "state", orchestrator_id=orchestrator_id,
    )

    assert result["worker_ready"] is None
    assert result["orchestrator_released"] is True
    assert result["kickoff_sent"] is True
    assert result["registry_recorded"] is True
    registered = handoff_registry.resolve(result["run_id"])
    assert registered["credential_dir"] == str(private)
    assert registered["handle"] == "worker-handle"
    assert registered["orchestrator_id"] == orchestrator_id
    assert (private / "orchestrator.token").is_file()
    control = handoff_launcher.handoff.control_show(Path(result["run_dir"]))
    assert handoff_launcher.handoff._parse_time(control["orchestrator_lease_expires_at"]) <= handoff_launcher.handoff._now()


def test_managed_launch_uses_exact_private_directory_and_retains_lease(tmp_path, monkeypatch):
    class Adapter:
        def launch(self, name, cwd, terminal_command, workspace):
            return "worker-handle"

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("managed task")
    private = tmp_path / "private"
    monkeypatch.setenv("HANDOFF_CREDENTIAL_DIR", str(private))
    monkeypatch.setattr(handoff_launcher, "TmuxAdapter", Adapter)
    # This test covers the credential directory and lease, not folder-trust; the
    # claude rescue (exercised by its own tests) would otherwise poll a minimal
    # Adapter lacking capture/probe. Stub it, as the codex wiring is here too.
    monkeypatch.setattr(handoff_launcher, "_rescue_local_claude_folder_trust", lambda *a, **k: None)

    result = handoff_launcher.launch(
        name="managed", kickoff=kickoff, cwd=workspace, agent="claude", backend="tmux",
        state_root=tmp_path / "state", retain_orchestrator=True,
    )

    assert result["orchestrator_released"] is False
    assert {path.name for path in private.iterdir()} >= {
        "orchestrator.token", "recovery.token", "worker.token", "launch_worker.py", "launch.json",
    }


def test_backend_autoselection_prefers_reachable_cmux_from_cmux_session(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:parent")
    monkeypatch.setattr(handoff_launcher, "_run", lambda argv, check=True: Completed())
    monkeypatch.setattr(
        handoff_launcher.shutil,
        "which",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("tmux fallback should not be probed")),
    )

    assert handoff_launcher._select_backend(None, str(cmux)) == "cmux"


def test_backend_autoselection_uses_tmux_outside_cmux_even_when_cmux_is_reachable(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("cmux must not be probed outside a cmux orchestrator session")
        ),
    )
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/opt/homebrew/bin/tmux")

    assert handoff_launcher._select_backend(None, str(cmux)) == "tmux"


def test_backend_autoselection_falls_back_to_tmux_when_cmux_is_unreachable(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:parent")
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda argv, check=True: Completed(returncode=1, stderr="socket unavailable"),
    )
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/opt/homebrew/bin/tmux")

    assert handoff_launcher._select_backend(None, str(cmux)) == "tmux"


def test_private_launch_boundary_has_restrictive_modes_and_only_fixed_paths(tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    wrapper, config = handoff_launcher._private_launch_files(private, {
        "path": "literal ; $(touch nope)",
    })
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o700
    assert stat.S_IMODE(config.stat().st_mode) == 0o600
    assert wrapper.read_text().splitlines()[0] == f"#!{handoff_launcher.sys.executable}"
    assert "from agents.orchestration import handoff_launcher" in wrapper.read_text()
    terminal = f"exec {handoff_launcher.shlex.quote(str(wrapper))} {handoff_launcher.shlex.quote(str(config))}"
    assert "literal" not in terminal and "touch" not in terminal


def test_receive_remote_request_materializes_private_kickoff_and_uses_ssh_tmux(tmp_path, monkeypatch):
    captured = {}

    def fake_launch(**kwargs):
        captured.update(kwargs)
        captured["kickoff_text"] = kwargs["kickoff"].read_text()
        captured["goal_text"] = Path(str(kwargs["kickoff"]) + ".goal").read_text()
        return {
            "run_dir": "/remote/state/run", "handle": "worker", "transport": "ssh_tmux",
        }

    monkeypatch.setattr(handoff_launcher, "launch", fake_launch)
    request = {
        "name": "remote-worker",
        "kickoff_b64": handoff_launcher.base64.b64encode(b"literal $(touch NOPE)").decode(),
        "goal_b64": handoff_launcher.base64.b64encode(b"/goal finish the task").decode(),
        "cwd": str(tmp_path),
        "agent": "claude",
        "model": None,
        "effort": None,
        "pmode": "bypassPermissions",
        "inputs": ["docs/spec.md"],
        "state_root": str(tmp_path / "state"),
        "run_dir": None,
        "readiness_timeout": 90,
        "confirm_ready": False,
        # Pre-rename spelling: a launcher from a not-yet-updated checkout must
        # still be accepted by an updated receiver.
        "retain_coordinator": True,
        "credential_dir": str(tmp_path / "credentials"),
    }

    result = handoff_launcher.receive_remote_request(request)

    assert result["handle"] == "worker"
    assert captured["backend"] == "tmux"
    assert captured["recorded_transport"] == "ssh_tmux"
    assert captured["credential_dir"] == tmp_path / "credentials"
    assert captured["kickoff_text"] == "literal $(touch NOPE)"
    assert captured["goal_text"] == "/goal finish the task"
    assert captured["retain_orchestrator"] is True


def test_receive_remote_request_accepts_the_current_wire_spelling(tmp_path, monkeypatch):
    captured = {}

    def fake_launch(**kwargs):
        captured.update(kwargs)
        return {"run_dir": "/remote/state/run", "handle": "worker", "transport": "ssh_tmux"}

    monkeypatch.setattr(handoff_launcher, "launch", fake_launch)
    orchestrator_id = "c7f1a3b7-4ddf-43e7-a0e3-bc1cf811bf4d"
    request = {
        "name": "remote-worker",
        "kickoff_b64": handoff_launcher.base64.b64encode(b"do the thing").decode(),
        "goal_b64": None,
        "cwd": str(tmp_path),
        "agent": "claude",
        "model": None,
        "effort": None,
        "pmode": "bypassPermissions",
        "inputs": [],
        "state_root": str(tmp_path / "state"),
        "run_dir": None,
        "readiness_timeout": 90,
        "confirm_ready": False,
        "retain_orchestrator": True,
        "credential_dir": str(tmp_path / "credentials"),
        "orchestrator_id": orchestrator_id,
    }

    result = handoff_launcher.receive_remote_request(request)

    assert result["handle"] == "worker"
    assert captured["retain_orchestrator"] is True
    assert captured["orchestrator_id"] == orchestrator_id


def test_launch_remote_sends_json_over_stdin_and_returns_remote_uri(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff ; weird.md"
    kickoff.write_text("literal $(touch NOPE)")
    captured = {}

    def fake_ssh(host, remote_argv, *, stdin, timeout):
        captured.update(host=host, remote_argv=remote_argv, payload=json.loads(stdin), timeout=timeout)
        return Completed(stdout=json.dumps({
            "run_dir": "/home/opc/.local/state/run-id",
            "transport": "ssh_tmux",
            "session_transport": "tmux",
            "handle": "remote-worker",
            "agent": "claude",
            "orchestrator_released": True,
            "rescue_command": None,
        }) + "\n")

    monkeypatch.setattr(handoff_launcher, "_run_ssh", fake_ssh)
    result = handoff_launcher.launch_remote(
        host="oci-box", remote_python="/home/opc/miniforge3/envs/ml/bin/python",
        name="remote-worker", kickoff=kickoff,
        remote_cwd=Path("/home/opc/projects/demo"), agent="claude",
    )

    assert captured["host"] == "oci-box"
    assert captured["remote_argv"][-1] == "--receive-remote-request"
    assert handoff_launcher.base64.b64decode(captured["payload"]["kickoff_b64"]) == b"literal $(touch NOPE)"
    assert captured["payload"]["cwd"] == "/home/opc/projects/demo"
    assert result["run_dir"] == "ssh://oci-box/home/opc/.local/state/run-id"
    assert result["remote_run_dir"] == "/home/opc/.local/state/run-id"
    assert result["handle"] == "ssh://oci-box/tmux/remote-worker"
    assert result["remote_handle"] == "remote-worker"
    assert result["registry_recorded"] is True
    registered = handoff_registry.resolve(result["run_id"])
    assert registered["host"] == "oci-box"
    assert registered["credential_dir"] is None


def test_remote_codex_automatically_rescues_exact_folder_trust_dialog(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    calls = []
    trust_screen = """\
> You are in /srv/repo

  Do you trust the contents of this directory? Working with untrusted contents comes with higher risk of prompt injection.

› 1. Yes, continue
  2. No, quit

  Press enter to continue
"""

    def fake_ssh(host, remote_argv, *, stdin, timeout):
        calls.append(remote_argv)
        if remote_argv[-1] == "--receive-remote-request":
            payload = json.loads(stdin)
            assert payload["confirm_ready"] is True
            assert payload["readiness_timeout"] == 30.0
            return Completed(stdout=json.dumps({
                "run_dir": "/remote/state/run-id",
                "handle": "remote-codex",
                "agent": "codex",
                "worker_ready": False,
                "rescue_command": "capture",
            }) + "\n")
        if remote_argv[:2] == ["sh", "-c"]:
            return Completed(stdout="node /usr/local/bin/codex -m gpt-5.6-terra\n")
        if remote_argv[:2] == ["tmux", "capture-pane"]:
            if "-S" in remote_argv:
                return Completed(stdout=trust_screen)
            return Completed(stdout="Codex is reading the handoff kickoff.\n")
        if remote_argv[:2] == ["tmux", "send-keys"]:
            assert remote_argv[-1] == "C-m"
            return Completed()
        raise AssertionError(remote_argv)

    monkeypatch.setattr(handoff_launcher, "_run_ssh", fake_ssh)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)

    result = handoff_launcher.launch_remote(
        host="oci-box", remote_python="python3", name="remote-codex",
        kickoff=kickoff, remote_cwd=Path("/srv/repo"), agent="codex",
    )

    assert result["folder_trust_rescued"] is True
    assert "startup_unconfirmed" not in result
    assert "rescue_command" not in result
    assert ["tmux", "send-keys", "-t", "remote-codex", "C-m"] in calls


def test_remote_codex_leaves_nonmatching_startup_unconfirmed(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")
    calls = []

    def fake_ssh(host, remote_argv, *, stdin, timeout):
        calls.append(remote_argv)
        if remote_argv[-1] == "--receive-remote-request":
            return Completed(stdout=json.dumps({
                "run_dir": "/remote/state/run-id",
                "handle": "remote-codex",
                "agent": "codex",
                "worker_ready": False,
                "rescue_command": "capture",
            }) + "\n")
        if remote_argv[:2] == ["sh", "-c"]:
            return Completed(stdout="node /usr/local/bin/codex -m gpt-5.6-terra\n")
        if remote_argv[:2] == ["tmux", "capture-pane"]:
            return Completed(stdout="""\
> You are in /srv/other-repo
Do you trust the contents of this directory?
1. Yes, continue
2. No, quit
Press enter to continue
""")
        raise AssertionError(remote_argv)

    monkeypatch.setattr(handoff_launcher, "_run_ssh", fake_ssh)

    result = handoff_launcher.launch_remote(
        host="oci-box", remote_python="python3", name="remote-codex",
        kickoff=kickoff, remote_cwd=Path("/srv/repo"), agent="codex",
    )

    assert result["folder_trust_rescued"] is False
    assert result["startup_unconfirmed"] is True
    assert result["rescue_command"] == (
        "ssh oci-box 'tmux capture-pane -p -t remote-codex -S -2000'"
    )
    assert not any(call[:2] == ["tmux", "send-keys"] for call in calls)


def test_remote_host_rejects_ssh_option_injection(tmp_path):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")

    try:
        handoff_launcher.launch_remote(
            host="-oProxyCommand=touch_NOPE", remote_python="python3",
            name="worker", kickoff=kickoff, remote_cwd=Path("/srv/repo"),
        )
    except handoff_launcher.handoff.HandoffError as exc:
        assert exc.exit_code == 2
    else:
        raise AssertionError("SSH option injection host must be rejected")


def test_managed_remote_launch_requires_known_remote_credential_directory(tmp_path):
    kickoff = tmp_path / "kickoff"
    kickoff.write_text("task")

    try:
        handoff_launcher.launch_remote(
            host="oci-box", remote_python="python3", name="worker",
            kickoff=kickoff, remote_cwd=Path("/srv/repo"), retain_orchestrator=True,
        )
    except handoff_launcher.handoff.HandoffError as exc:
        assert "HANDOFF_REMOTE_CREDENTIAL_DIR" in str(exc)
    else:
        raise AssertionError("managed remote launch without a known credential directory must fail")


def composer_screen(draft="", *, agent_busy=False):
    """Render a Claude-Code-shaped screen: transcript, composer box, status."""
    lines = ["> an earlier prompt echoed into the transcript", "  some tool output"]
    if agent_busy:
        lines.append("✻ Forging… (1m 20s · ↓ 4.0k tokens)")
    border = "─" * 40
    lines.extend([border, f"❯ {draft}".rstrip(), border])
    lines.append("  -- INSERT -- ⏵⏵ bypass permissions on (shift+tab to cycle)")
    return "\n".join(lines) + "\n"


def test_composer_draft_reads_the_input_box_not_the_transcript():
    assert handoff_launcher.composer_draft(composer_screen()) == ""
    assert handoff_launcher.composer_draft(composer_screen(agent_busy=True)) == ""
    assert handoff_launcher.composer_draft(
        composer_screen("please refactor the"),
    ) == "please refactor the"
    # An unrecognized surface reads as empty so doorbells keep flowing.
    assert handoff_launcher.composer_draft("desktop surface with no composer\n") == ""


def test_composer_draft_includes_wrapped_continuation_lines():
    border = "─" * 40
    screen = "\n".join([
        border,
        "❯ please refactor the launcher so that",
        "  every adapter shares one guard",
        border,
        "  -- INSERT --",
    ])
    draft = handoff_launcher.composer_draft(screen)
    assert draft == "please refactor the launcher so that every adapter shares one guard"


def test_composer_guard_sends_immediately_into_an_empty_composer(monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    verdict = handoff_launcher._composer_guard(
        lambda: composer_screen(), lambda: pytest.fail("focus must not be consulted"),
    )
    assert verdict == handoff_launcher.COMPOSER_CLEAR


def test_composer_guard_forces_a_parked_draft_on_an_unfocused_surface(monkeypatch):
    def never_sleep(value):
        pytest.fail("an unfocused surface must not wait out the stability timer")

    monkeypatch.setattr(handoff_launcher.time, "sleep", never_sleep)
    verdict = handoff_launcher._composer_guard(
        lambda: composer_screen("half a thought"), lambda: False,
    )
    assert verdict == handoff_launcher.COMPOSER_FORCED


def test_composer_guard_defers_while_the_focused_draft_keeps_changing(monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    drafts = iter([
        composer_screen("please"),
        composer_screen("please refactor"),
        composer_screen("please refactor the"),
    ])
    verdict = handoff_launcher._composer_guard(lambda: next(drafts), lambda: True)
    assert verdict == handoff_launcher.COMPOSER_BUSY


def test_composer_guard_forces_a_focused_draft_that_never_changes(monkeypatch):
    sleeps = []
    monkeypatch.setattr(handoff_launcher.time, "sleep", sleeps.append)
    verdict = handoff_launcher._composer_guard(
        lambda: composer_screen("parked mid-sentence"), lambda: True,
    )
    assert verdict == handoff_launcher.COMPOSER_FORCED
    assert sum(sleeps) == pytest.approx(handoff_launcher.COMPOSER_STABLE_SECONDS)


def test_composer_guard_clears_when_the_human_submits_mid_wait(monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    screens = iter([composer_screen("nearly done"), composer_screen()])
    verdict = handoff_launcher._composer_guard(lambda: next(screens), lambda: True)
    assert verdict == handoff_launcher.COMPOSER_CLEAR


def test_surface_focus_ignores_keyboard_activity_in_other_applications(monkeypatch):
    listing = (
        "  surface:6 807ABF25-584D-44EF-8910-7C48C57169B0  other tab\n"
        "* surface:7 5ABE8AEB-14EE-4907-A714-3C819BB81073  orchestrator  [selected]\n"
    )

    def fake_run(argv, check=True):
        if "list-pane-surfaces" in argv:
            return Completed(stdout=listing)
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:9"

    monkeypatch.setattr(handoff_launcher, "_macos_frontmost_app", lambda: "cmux")
    assert adapter._surface_has_user_focus("5ABE8AEB-14EE-4907-A714-3C819BB81073") is True
    assert adapter._surface_has_user_focus("807ABF25-584D-44EF-8910-7C48C57169B0") is False
    # A surface missing from the focused pane's listing cannot be typed into.
    assert adapter._surface_has_user_focus("11111111-2222-3333-4444-555555555555") is False

    # Busy in another app: the surface may stay selected, but keystrokes are
    # going elsewhere, so the draft is parked no matter how active the mouse is.
    monkeypatch.setattr(handoff_launcher, "_macos_frontmost_app", lambda: "Safari")
    assert adapter._surface_has_user_focus("5ABE8AEB-14EE-4907-A714-3C819BB81073") is False

    # An unreadable environment must not force a doorbell into a live draft.
    monkeypatch.setattr(handoff_launcher, "_macos_frontmost_app", lambda: None)

    def broken_run(argv, check=True):
        return Completed(returncode=1)

    monkeypatch.setattr(handoff_launcher, "_run", broken_run)
    assert adapter._surface_has_user_focus("5ABE8AEB-14EE-4907-A714-3C819BB81073") is True


def test_forced_doorbell_warns_about_the_draft_and_verifies_only_the_pointer(monkeypatch):
    orchestrator_id = "b071b964-8bc9-4af3-bbe7-46d6c36e27f9"
    pointer = handoff_launcher.orchestrator_doorbell_body(orchestrator_id)
    sent = []

    def fake_run(argv, check=True):
        if argv[1] == "read-screen":
            # The forced body wraps well past the submit-pending window; only
            # the pointer sentence is guaranteed near the composer.
            return Completed(stdout="filler\n" * 40 + pointer + "\n")
        if argv[1] == "send":
            sent.append(argv[-1])
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda value: None)
    adapter = handoff_launcher.CmuxAdapter("cmux")
    adapter.workspace = "workspace:9"

    assert adapter.orchestrator_doorbell_input(
        "surface-uuid", orchestrator_id, forced=True,
    ) is True
    assert sent == [handoff_launcher.FORCED_DOORBELL_PREAMBLE + pointer]
    assert sent[0].endswith(pointer)
    assert "quote it back verbatim" in sent[0]
    assert orchestrator_id in sent[0]


def test_forced_doorbell_separates_itself_from_the_draft_it_follows():
    orchestrator_id = "b071b964-8bc9-4af3-bbe7-46d6c36e27f9"
    forced = handoff_launcher.orchestrator_doorbell_body(orchestrator_id, forced=True)
    # cmux inserts at the cursor, so the body must not fuse with the draft's
    # last word the way "...is actually" + "Ignore..." once did.
    assert forced.startswith(" ")
    draft = "also please double check whether the worker is actually"
    assert "actuallyIgnore" not in draft + forced


class FakeTrustAdapter:
    """A local adapter whose screen/process evolve across capture() calls."""

    def __init__(self, screens, *, agent="codex", ready_after=0):
        self._screens = list(screens)
        self._i = 0
        self._agent = agent
        self._ready_after = ready_after
        self.enters = 0

    def capture(self, handle):
        s = self._screens[min(self._i, len(self._screens) - 1)]
        self._i += 1
        return s

    def probe(self, handle, expected_agent):
        return expected_agent == self._agent and self._i >= self._ready_after

    def press_enter(self, handle):
        self.enters += 1
        # After Enter, every later capture shows the trusted input loop.
        self._screens.append(f"{self._agent} is running\n› Ask anything\n")
        self._i = len(self._screens) - 1


def _trust_screen(cwd, *, truncate=0):
    path = str(cwd)
    if truncate:
        path = path[:-truncate]
    return (
        f"> You are in {path}\n\n"
        "  Do you trust the contents of this directory?\n"
        "› 1. Yes, continue\n  2. No, quit\n\n  Press enter to continue\n"
    )


def test_codex_trust_matcher_tolerates_width_truncation(tmp_path):
    cwd = tmp_path / "tmp.HGz7Inppmd"
    cwd.mkdir()
    full = _trust_screen(cwd)
    cut = _trust_screen(cwd, truncate=1)  # the observed "…Inppm" for "…Inppmd"
    assert handoff_launcher._codex_folder_trust_dialog_present(full)
    assert handoff_launcher._codex_trust_cwd_matches(full, cwd)
    assert handoff_launcher._codex_trust_cwd_matches(cut, cwd)
    # A dialog for a different directory must not match.
    other = _trust_screen(tmp_path / "somewhere-else-entirely")
    assert not handoff_launcher._codex_trust_cwd_matches(other, cwd)


def test_local_codex_trust_rescue_presses_enter_once_for_the_authorized_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    cwd = tmp_path / "repo"; cwd.mkdir()
    adapter = FakeTrustAdapter([_trust_screen(cwd, truncate=1)], ready_after=0)
    result = {}
    handoff_launcher._rescue_local_codex_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )
    assert adapter.enters == 1
    assert result["folder_trust_rescued"] is True
    assert "startup_unconfirmed" not in result


def test_local_codex_trust_rescue_leaves_a_foreign_dialog_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    cwd = tmp_path / "repo"; cwd.mkdir()
    foreign = _trust_screen(tmp_path / "not-our-repo")
    adapter = FakeTrustAdapter([foreign], ready_after=0)
    result = {}
    handoff_launcher._rescue_local_codex_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )
    assert adapter.enters == 0
    assert result["folder_trust_rescued"] is False
    assert result["startup_unconfirmed"] is True


def test_local_codex_trust_rescue_returns_promptly_when_already_trusted(tmp_path, monkeypatch):
    import itertools
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    ticks = itertools.count(0.0, 0.5)  # advances well before the 30s cap
    monkeypatch.setattr(handoff_launcher.time, "monotonic", lambda: next(ticks))
    cwd = tmp_path / "repo"; cwd.mkdir()
    # No dialog ever; codex is already at its input loop.
    adapter = FakeTrustAdapter(["codex running\n› Ask anything\n"], ready_after=0)
    result = {}
    handoff_launcher._rescue_local_codex_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd, render_grace=3.0,
    )
    assert adapter.enters == 0
    assert result["folder_trust_rescued"] is False
    assert "startup_unconfirmed" not in result


def _claude_trust_screen(cwd, *, shown=None):
    """Render Claude's folder-trust dialog; ``shown`` overrides the path line
    (e.g. a ``/private``-canonicalized or width-truncated variant)."""
    path = shown if shown is not None else str(cwd)
    return (
        " Accessing workspace:\n"
        f" {path}\n"
        " Quick safety check: Is this a project you created or one you trust?\n"
        " ❯ 1. Yes, I trust this folder\n"
        "   2. No, exit\n"
        " Enter to confirm · Esc to cancel\n"
    )


def test_claude_trust_matcher_tolerates_symlinked_cwd_and_truncation(tmp_path):
    # A symlinked launch dir models macOS canonicalization portably: str(cwd)
    # differs from str(cwd.resolve()), exactly like /var -> /private/var.
    real = tmp_path / "tmp.bbZMWiMKxr"
    real.mkdir()
    cwd = tmp_path / "launched-as"
    cwd.symlink_to(real)
    exact = _claude_trust_screen(cwd, shown=str(cwd))
    assert handoff_launcher._claude_folder_trust_dialog_present(exact)
    assert handoff_launcher._claude_trust_cwd_matches(exact, cwd)
    # Claude may render the resolved target instead of the path as launched.
    resolved = _claude_trust_screen(cwd, shown=str(cwd.resolve()))
    assert handoff_launcher._claude_trust_cwd_matches(resolved, cwd)
    # A narrow surface truncates the path to a prefix.
    truncated = _claude_trust_screen(cwd, shown=str(cwd)[:-1])
    assert handoff_launcher._claude_trust_cwd_matches(truncated, cwd)
    # A dialog for a different directory must not match.
    other = _claude_trust_screen(tmp_path / "somewhere-else-entirely")
    assert not handoff_launcher._claude_trust_cwd_matches(other, cwd)


def test_local_claude_trust_rescue_presses_enter_once_for_the_authorized_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    real = tmp_path / "repo"; real.mkdir()
    cwd = tmp_path / "launched-as"; cwd.symlink_to(real)
    # Claude renders the resolved target path; the rescue must still match.
    screen = _claude_trust_screen(cwd, shown=str(cwd.resolve()))
    adapter = FakeTrustAdapter([screen], agent="claude", ready_after=0)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )
    assert adapter.enters == 1
    assert result["folder_trust_rescued"] is True
    assert "startup_unconfirmed" not in result


def test_local_claude_trust_rescue_leaves_a_foreign_dialog_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    cwd = tmp_path / "repo"; cwd.mkdir()
    foreign = _claude_trust_screen(tmp_path / "not-our-repo")
    adapter = FakeTrustAdapter([foreign], agent="claude", ready_after=0)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )
    assert adapter.enters == 0
    assert result["folder_trust_rescued"] is False
    assert result["startup_unconfirmed"] is True


def test_local_claude_trust_rescue_returns_promptly_when_already_trusted(tmp_path, monkeypatch):
    import itertools
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    ticks = itertools.count(0.0, 0.5)
    monkeypatch.setattr(handoff_launcher.time, "monotonic", lambda: next(ticks))
    cwd = tmp_path / "repo"; cwd.mkdir()
    adapter = FakeTrustAdapter(["claude running\n› Ask anything\n"], agent="claude", ready_after=0)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd, render_grace=3.0,
    )
    assert adapter.enters == 0
    assert result["folder_trust_rescued"] is False
    assert "startup_unconfirmed" not in result


def _current_claude_trust_screen(cwd, *, selected="no", width=None):
    """Claude Code 2.1.358's dialog, as captured live; ``width`` wraps it like a narrow pane."""
    def wrap(text, indent):
        size = width or 1000
        return "".join(f"{indent}{text[i:i + size]}\n" for i in range(0, len(text), size))

    no, yes = ("❯", " ") if selected == "no" else (" ", "❯") if selected == "yes" else (" ", " ")
    return (
        "────────\n Trust this folder?\n"
        + wrap(str(cwd), " │ ")
        + (" Files here can run code\n without asking.\n Learn more\n" if width
           else " Files here can run code without asking. Learn more\n")
        + f" {no} No, exit\n"
        + (f" {yes} Yes, I trust this\n   folder\n enter to confirm · esc\n to cancel\n" if width
           else f" {yes} Yes, I trust this folder\n enter to confirm · esc to cancel\n")
    )


class FakeClaudeDialog:
    """A pane whose dialog moves its selection on Down and closes on Enter."""

    def __init__(self, cwd, *, selected="no", width=None, lost_downs=0, lost_enters=0):
        self.cwd, self.selected, self.width = cwd, selected, width
        self.lost_downs, self.lost_enters = lost_downs, lost_enters
        self.keys, self.open = [], True

    def capture(self, handle):
        if not self.open:
            return "❯ \n bypass permissions on\n"
        return _current_claude_trust_screen(self.cwd, selected=self.selected, width=self.width)

    def probe(self, handle, agent):
        return True

    def press_down(self, handle):
        self.keys.append("down")
        self.lost_downs -= 1
        if self.lost_downs < 0:
            self.selected = "yes" if self.selected == "no" else "no"

    def press_enter(self, handle):
        self.keys.append("enter")
        assert self.selected == "yes"
        self.lost_enters -= 1
        self.open = self.lost_enters >= 0


@pytest.mark.parametrize("width", [None, 22])
@pytest.mark.parametrize("selected, keys", [("no", ["down", "enter"]), ("yes", ["enter"])])
def test_current_claude_trust_dialog_is_confirmed_with_yes(tmp_path, monkeypatch, width, selected, keys):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    adapter = FakeClaudeDialog(tmp_path, selected=selected, width=width)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(result, adapter=adapter, handle="h", cwd=tmp_path)
    assert adapter.keys == keys
    assert result == {"folder_trust_rescued": True}


def test_keys_lost_before_the_dialog_takes_input_are_repeated(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    adapter = FakeClaudeDialog(tmp_path, lost_downs=2, lost_enters=1)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(result, adapter=adapter, handle="h", cwd=tmp_path)
    assert adapter.keys == ["down", "down", "down", "enter", "enter"]
    assert result == {"folder_trust_rescued": True}


@pytest.mark.parametrize("options, keys", [
    ({"lost_downs": 99}, ["down"] * 8),  # the selection does not move: Enter would end the worker
    ({"selected": "unknown"}, []),
])
def test_claude_trust_dialog_is_left_alone_unless_yes_is_selected(tmp_path, monkeypatch, options, keys):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    adapter = FakeClaudeDialog(tmp_path, **options)
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(result, adapter=adapter, handle="h", cwd=tmp_path)
    assert adapter.keys == keys
    assert result == {"folder_trust_rescued": False, "startup_unconfirmed": True}


@pytest.mark.parametrize("shown", ["parent", "child"])
def test_current_claude_trust_dialog_must_name_exactly_our_folder(tmp_path, monkeypatch, shown):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    adapter = FakeClaudeDialog(tmp_path.parent if shown == "parent" else tmp_path / "child")
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(result, adapter=adapter, handle="h", cwd=tmp_path)
    assert adapter.keys == []
    assert result["startup_unconfirmed"] is True


def fake_clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(handoff_launcher.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: now.__setitem__(0, now[0] + v))
    return now


@pytest.mark.parametrize("early_status", ["unknown", "blocked"])
def test_a_dialog_that_renders_after_the_grace_is_still_confirmed(tmp_path, monkeypatch, early_status):
    # Seen live with five agents starting at once: herdr saw the dialog just after the last look at the screen.
    now = fake_clock(monkeypatch)
    adapter = FakeClaudeDialog(tmp_path)
    adapter.agent_status = lambda handle: early_status
    draw = adapter.capture
    adapter.capture = lambda handle: draw(handle) if now[0] >= 6.0 else "starting"
    result = {}
    handoff_launcher._rescue_local_claude_folder_trust(result, adapter=adapter, handle="h", cwd=tmp_path)
    assert adapter.keys == ["down", "enter"]
    assert result == {"folder_trust_rescued": True}


@pytest.mark.parametrize("agent", ["codex", "claude", "gemini"])
@pytest.mark.parametrize("blocked", [True, False])
def test_an_unknown_dialog_is_reported(tmp_path, monkeypatch, agent, blocked):
    fake_clock(monkeypatch)
    adapter = FakeTrustAdapter(["A dialog in new words\n"], agent=agent)
    adapter.agent_status = lambda handle: "blocked" if blocked else "working"
    result = {}
    rescue = getattr(handoff_launcher, f"_rescue_local_{agent}_folder_trust")
    rescue(result, adapter=adapter, handle="h", cwd=tmp_path, render_grace=0.0)
    assert adapter.enters == 0
    assert result.get("startup_unconfirmed", False) is blocked


@pytest.mark.parametrize("backend, down, enter", [
    ("herdr", ["herdr", "pane", "send-keys", "h", "down"], ["herdr", "pane", "send-keys", "h", "enter"]),
    ("tmux", ["tmux", "send-keys", "-t", "h", "Down"], ["tmux", "send-keys", "-t", "h", "C-m"]),
])
def test_remote_claude_trust_dialog_is_confirmed_with_yes(tmp_path, monkeypatch, backend, down, enter):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    dialog, sent = FakeClaudeDialog(tmp_path), []

    def run_ssh(host, argv, **kwargs):
        sent.append(argv)
        (dialog.press_down if argv[-1].casefold() == "down" else dialog.press_enter)("h")

    monkeypatch.setattr(handoff_launcher, "_run_ssh", run_ssh)
    monkeypatch.setattr(handoff_launcher, "_remote_pane_command", lambda *a, **k: "claude")
    monkeypatch.setattr(handoff_launcher, "_remote_capture", lambda *a, **k: dialog.capture("h"))
    result = {"worker_ready": False}
    handoff_launcher._rescue_remote_claude_folder_trust(
        result, host="box", handle="h", remote_cwd=tmp_path, backend=backend,
    )
    assert sent == [down, enter]
    assert result["folder_trust_rescued"] is True


def _kimi_trust_screen(cwd, *, shown=None):
    """Render Kimi's folder-trust dialog verbatim as captured from a live pane;
    ``shown`` overrides the path line (canonicalized or width-truncated)."""
    path = shown if shown is not None else str(cwd)
    return (
        "  Trust this folder?\n"
        "  ↑↓ navigate · Enter select · Esc exit\n"
        "\n"
        f"  {path}\n"
        "\n"
        "  Kimi Code loads project-level MCP servers (.mcp.json, .kimi-code/mcp.json) only in\n"
        "  trusted folders. They run as local processes on your machine.\n"
        "\n"
        "   ❯ Trust this folder\n"
        "     Enable project MCP servers. Remembered for this folder.\n"
        "\n"
        "     Don't trust\n"
        "     Exit Kimi Code. Asked again next launch.\n"
    )


def test_kimi_trust_matcher_tolerates_symlinked_cwd_and_truncation(tmp_path):
    real = tmp_path / "repo"
    real.mkdir()
    cwd = tmp_path / "launched-as"
    cwd.symlink_to(real)
    exact = _kimi_trust_screen(cwd)
    assert handoff_launcher._kimi_folder_trust_dialog_present(exact)
    assert handoff_launcher._kimi_trust_cwd_matches(exact, cwd)
    resolved = _kimi_trust_screen(cwd, shown=str(cwd.resolve()))
    assert handoff_launcher._kimi_trust_cwd_matches(resolved, cwd)
    truncated = _kimi_trust_screen(cwd, shown=str(cwd)[:-1])
    assert handoff_launcher._kimi_trust_cwd_matches(truncated, cwd)
    other = _kimi_trust_screen(tmp_path / "somewhere-else-entirely")
    assert not handoff_launcher._kimi_trust_cwd_matches(other, cwd)


def test_kimi_trust_matcher_ignores_the_running_agent_screen(tmp_path):
    # Kimi's own composer, and Claude's dialog, must not read as Kimi's gate.
    cwd = tmp_path / "repo"
    cwd.mkdir()
    assert not handoff_launcher._kimi_folder_trust_dialog_present(
        "yolo  K3 thinking: max  ~/projects/agents  main\n> \n",
    )
    assert not handoff_launcher._kimi_folder_trust_dialog_present(_claude_trust_screen(cwd))


def test_local_kimi_trust_rescue_presses_enter_once_for_the_authorized_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    cwd = tmp_path / "repo"
    cwd.mkdir()
    adapter = FakeTrustAdapter([_kimi_trust_screen(cwd)], agent="kimi", ready_after=0)
    result = {}

    handoff_launcher._rescue_local_kimi_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )

    assert adapter.enters == 1
    assert result["folder_trust_rescued"] is True
    assert "startup_unconfirmed" not in result


def test_local_kimi_trust_rescue_leaves_a_foreign_dialog_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda v: None)
    cwd = tmp_path / "repo"
    cwd.mkdir()
    foreign = _kimi_trust_screen(tmp_path / "not-our-repo")
    adapter = FakeTrustAdapter([foreign], agent="kimi", ready_after=0)
    result = {}

    handoff_launcher._rescue_local_kimi_folder_trust(
        result, adapter=adapter, handle="h", cwd=cwd,
    )

    assert adapter.enters == 0
    assert result["folder_trust_rescued"] is False
    assert result["startup_unconfirmed"] is True


def _herdr_json(payload):
    return Completed(stdout=json.dumps(payload))


def test_herdr_launch_creates_a_tab_and_runs_the_wrapper_in_its_root_pane(monkeypatch, tmp_path):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["tab", "create"]:
            return _herdr_json({"result": {"root_pane": {"pane_id": "w1:pB"}}})
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.HerdrAdapter("herdr")
    command = "exec '/private/wrapper ; x' '/private/config $(x)'"

    handle = adapter.launch("name ; x", tmp_path, command, "w1")

    assert handle == "w1:pB"
    assert adapter.workspace == "w1"
    assert [
        "herdr", "tab", "create", "--workspace", "w1", "--cwd", str(tmp_path),
        "--label", "name ; x", "--no-focus",
    ] in calls
    # The wrapper path crosses as one literal argv element, never a shell burst.
    assert ["herdr", "pane", "run", "w1:pB", command] in calls


def test_herdr_launch_uses_the_inherited_workspace_and_rejects_a_bad_pane_id(monkeypatch, tmp_path):
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w7")
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        return _herdr_json({"result": {"root_pane": {"pane_id": "not-a-pane"}}})

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)

    with pytest.raises(handoff_launcher.AdapterError) as excinfo:
        handoff_launcher.HerdrAdapter().launch("worker", tmp_path, "exec /w /c")

    assert "could not parse herdr pane ID" in str(excinfo.value)
    assert calls[0][:5] == ["herdr", "tab", "create", "--workspace", "w7"]


def test_herdr_launch_without_any_workspace_refuses_to_guess(monkeypatch, tmp_path):
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("no herdr command may run without a resolved workspace")
        ),
    )

    with pytest.raises(handoff_launcher.AdapterError):
        handoff_launcher.HerdrAdapter().launch("worker", tmp_path, "exec /w /c")


def test_herdr_probe_reads_the_foreground_process_inventory(monkeypatch):
    inventory = {
        "result": {
            "process_info": {
                "foreground_processes": [
                    {"argv0": "zsh", "cmdline": "-zsh", "name": "zsh"},
                    {
                        "argv0": "node",
                        "cmdline": "node /private/codex/bin/codex.js",
                        "name": "node",
                    },
                ],
            },
        },
    }
    monkeypatch.setattr(
        handoff_launcher, "_run", lambda argv, check=True: _herdr_json(inventory),
    )
    adapter = handoff_launcher.HerdrAdapter()

    assert adapter.probe("w1:pB", "codex")
    # A shell-only pane is not a live worker, and "pi" must not match "private".
    assert not adapter.probe("w1:pB", "pi")


def test_herdr_probe_reports_absence_rather_than_raising_when_the_pane_is_gone(monkeypatch):
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda argv, check=True: Completed(
            returncode=1, stdout='{"error": {"code": "pane_not_found"}}',
        ),
    )

    assert not handoff_launcher.HerdrAdapter().probe("w1:pB", "claude")


def test_herdr_capture_falls_back_to_the_visible_screen_when_recent_is_empty(monkeypatch):
    def fake_run(argv, check=True):
        source = argv[argv.index("--source") + 1]
        return Completed(stdout="" if source == "recent-unwrapped" else "shell prompt\n")

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)

    assert handoff_launcher.HerdrAdapter().capture("w1:pB") == "shell prompt\n"


def test_herdr_doorbell_submits_atomically_through_the_agent_surface(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["agent", "get"]:
            return _herdr_json({"result": {"agent": {"agent_status": "idle"}}})
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(
        handoff_launcher.time,
        "sleep",
        lambda *_: (_ for _ in ()).throw(
            AssertionError("an atomic submit needs no settle delay")
        ),
    )

    handoff_launcher.HerdrAdapter().doorbell("w1:pB", "run-secret", 9)

    body = "Check handoff run run-secret; inbox now through seq 9."
    assert ["herdr", "agent", "prompt", "w1:pB", body] in calls
    assert not any(call[1:3] == ["pane", "send-text"] for call in calls)


def test_herdr_doorbell_falls_back_to_the_pane_before_the_agent_is_recognized(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["agent", "get"]:
            return Completed(returncode=1, stdout='{"error": {"code": "agent_not_found"}}')
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher.time, "sleep", lambda *_: None)

    handoff_launcher.HerdrAdapter().doorbell("w1:pB", "run-secret", 9)

    body = "Check handoff run run-secret; inbox now through seq 9."
    assert ["herdr", "pane", "send-text", "w1:pB", body] in calls
    assert ["herdr", "pane", "send-keys", "w1:pB", "enter"] in calls


def test_herdr_orchestrator_doorbell_types_and_notifies_and_survives_a_failed_alert(monkeypatch):
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["agent", "get"]:
            return _herdr_json({"result": {"agent": {"agent_status": "idle"}}})
        if argv[1:3] == ["notification", "show"]:
            raise handoff_launcher.AdapterError("notification daemon is down")
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    orchestrator_id = "123e4567-e89b-42d3-a456-426614174000"

    handoff_launcher.HerdrAdapter().orchestrator_doorbell("w1:p2", orchestrator_id)

    pointer = handoff_launcher.orchestrator_doorbell_body(orchestrator_id)
    assert ["herdr", "agent", "prompt", "w1:p2", pointer] in calls
    assert any(call[1:3] == ["notification", "show"] for call in calls)


def test_herdr_composer_guard_defers_only_while_an_approval_ui_is_up(monkeypatch):
    status = {"value": "blocked"}

    def fake_run(argv, check=True):
        if argv[1:3] == ["agent", "get"]:
            return _herdr_json({
                "result": {"agent": {"agent_status": status["value"], "focused": True}},
            })
        return Completed(stdout="agent transcript\n")

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    adapter = handoff_launcher.HerdrAdapter()

    assert adapter.composer_guard("w1:p2") == handoff_launcher.COMPOSER_BUSY
    # A working orchestrator is the normal case: input typed during a turn
    # queues, so treating it as busy would starve every doorbell.
    status["value"] = "working"
    assert adapter.composer_guard("w1:p2") == handoff_launcher.COMPOSER_CLEAR


def test_backend_autoselection_prefers_herdr_from_a_herdr_session(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:parent")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/usr/local/bin/herdr")

    def fake_run(argv, check=True):
        assert argv[:3] == ["herdr", "status", "server"], argv
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)

    assert handoff_launcher._select_backend(None, str(cmux)) == "herdr"


def test_backend_autoselection_skips_herdr_when_its_server_is_down(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_WORKSPACE_ID", "w1")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:parent")
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/usr/local/bin/herdr")

    def fake_run(argv, check=True):
        # herdr's probe fails; cmux's answers.
        return Completed(returncode=1) if argv[0] == "herdr" else Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)

    assert handoff_launcher._select_backend(None, str(cmux)) == "cmux"


def test_backend_autoselection_ignores_a_stale_herdr_env_without_a_workspace(tmp_path, monkeypatch):
    cmux = tmp_path / "cmux"
    cmux.write_text("")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.delenv("HERDR_WORKSPACE_ID", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(handoff_launcher.shutil, "which", lambda *args, **kwargs: "/opt/homebrew/bin/tmux")
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("no server probe without a workspace to launch into")
        ),
    )

    assert handoff_launcher._select_backend(None, str(cmux)) == "tmux"


def test_explicit_backend_rejects_an_unknown_name(tmp_path):
    with pytest.raises(handoff.HandoffError) as excinfo:
        handoff_launcher._select_backend("screen", str(tmp_path / "cmux"))

    assert excinfo.value.exit_code == 2
    assert "herdr, cmux, or tmux" in str(excinfo.value)


def _remote_herdr_request(tmp_path, **overrides):
    request = {
        "name": "remote-worker",
        "kickoff_b64": handoff_launcher.base64.b64encode(b"do the work").decode(),
        "goal_b64": None,
        "cwd": str(tmp_path),
        "agent": "pi",
        "model": None,
        "effort": None,
        "pmode": "bypassPermissions",
        "inputs": [],
        "state_root": None,
        "run_dir": None,
        "readiness_timeout": 90,
        "confirm_ready": False,
        "retain_orchestrator": False,
        "credential_dir": None,
        "orchestrator_id": None,
        "backend": "herdr",
        "workspace_label": "REMOTE_WORKERS",
    }
    request.update(overrides)
    return request


def test_receive_remote_request_reuses_the_labelled_herdr_workspace(tmp_path, monkeypatch):
    captured = {}
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["workspace", "list"]:
            return _herdr_json({
                "result": {
                    "workspaces": [
                        {"label": "~", "workspace_id": "w6"},
                        {"label": "REMOTE_WORKERS", "workspace_id": "w9"},
                    ],
                },
            })
        raise AssertionError(f"an existing workspace must not be recreated: {argv}")

    def fake_launch(**kwargs):
        captured.update(kwargs)
        return {"run_dir": "/remote/state/run", "handle": "w9:p3"}

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher, "launch", fake_launch)

    result = handoff_launcher.receive_remote_request(_remote_herdr_request(tmp_path))

    assert captured["backend"] == "herdr"
    assert captured["workspace"] == "w9"
    assert captured["recorded_transport"] == "ssh_herdr"
    # The receiver echoes what it actually did, which the sender records.
    assert result["backend"] == "herdr"


def test_receive_remote_request_creates_the_worker_workspace_on_first_use(tmp_path, monkeypatch):
    captured = {}
    calls = []

    def fake_run(argv, check=True):
        calls.append(argv)
        if argv[1:3] == ["workspace", "list"]:
            return _herdr_json({"result": {"workspaces": [{"label": "~", "workspace_id": "w6"}]}})
        if argv[1:3] == ["workspace", "create"]:
            return _herdr_json({"result": {"workspace": {"workspace_id": "w11"}}})
        return Completed()

    monkeypatch.setattr(handoff_launcher, "_run", fake_run)
    monkeypatch.setattr(handoff_launcher, "launch", lambda **kwargs: (
        captured.update(kwargs) or {"run_dir": "/remote/state/run", "handle": "w11:p1"}
    ))

    handoff_launcher.receive_remote_request(_remote_herdr_request(tmp_path))

    assert captured["workspace"] == "w11"
    assert [
        "herdr", "workspace", "create", "--label", "REMOTE_WORKERS",
        "--cwd", str(tmp_path), "--no-focus",
    ] in calls


def test_receive_remote_request_defaults_an_old_sender_to_tmux(tmp_path, monkeypatch):
    captured = {}
    request = _remote_herdr_request(tmp_path)
    del request["backend"]
    del request["workspace_label"]
    monkeypatch.setattr(handoff_launcher, "launch", lambda **kwargs: (
        captured.update(kwargs) or {"run_dir": "/remote/state/run", "handle": "worker"}
    ))
    monkeypatch.setattr(
        handoff_launcher,
        "_run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("a tmux launch must not touch herdr")
        ),
    )

    result = handoff_launcher.receive_remote_request(request)

    assert captured["backend"] == "tmux"
    assert captured["recorded_transport"] == "ssh_tmux"
    assert result["backend"] == "tmux"


def test_launch_remote_records_the_backend_the_host_actually_used(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("do the work")
    sent = {}

    def fake_run_ssh(host, remote_argv, *, stdin, timeout):
        sent["payload"] = json.loads(stdin)
        # A host whose package predates the herdr backend silently launches
        # tmux and echoes no backend at all.
        return Completed(stdout=json.dumps({
            "run_dir": "/remote/state/run", "handle": "remote-worker",
        }))

    monkeypatch.setattr(handoff_launcher, "_run_ssh", fake_run_ssh)

    result = handoff_launcher.launch_remote(
        host="oci-box", remote_python="python3", name="remote-worker",
        kickoff=kickoff, remote_cwd=Path("/home/opc/projects/demo"),
        agent="pi", backend="herdr",
    )

    assert sent["payload"]["backend"] == "herdr"
    assert sent["payload"]["workspace_label"] == "REMOTE_WORKERS"
    # Recording herdr here would address every later doorbell the wrong way.
    assert result["transport"] == "ssh_tmux"
    assert result["session_transport"] == "tmux"
    assert result["handle"] == "ssh://oci-box/tmux/remote-worker"
    record = handoff_registry.resolve("remote-worker", private=True)
    assert record["session_transport"] == "tmux"


def test_launch_remote_herdr_reports_a_pane_handle_and_herdr_rescue(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("do the work")

    monkeypatch.setattr(
        handoff_launcher, "_run_ssh",
        lambda host, remote_argv, *, stdin, timeout: Completed(stdout=json.dumps({
            "run_dir": "/remote/state/run", "handle": "w9:p3", "backend": "herdr",
            "rescue_command": "herdr pane read w9:p3 --source recent-unwrapped --lines 2000",
        })),
    )

    result = handoff_launcher.launch_remote(
        host="oci-box", remote_python="python3", name="remote-worker",
        kickoff=kickoff, remote_cwd=Path("/home/opc/projects/demo"),
        agent="pi", backend="herdr",
    )

    assert result["transport"] == "ssh_herdr"
    assert result["session_transport"] == "herdr"
    assert result["handle"] == "ssh://oci-box/herdr/w9:p3"
    assert result["remote_handle"] == "w9:p3"
    assert result["rescue_command"] == (
        "ssh oci-box 'herdr pane read w9:p3 --source recent-unwrapped --lines 2000'"
    )
    record = handoff_registry.resolve("remote-worker", private=True)
    assert record["session_transport"] == "herdr"
    assert record["handle"] == "w9:p3"


def test_launch_remote_tmux_stays_compatible_with_an_old_receiver(tmp_path, monkeypatch):
    kickoff = tmp_path / "kickoff.md"
    kickoff.write_text("do the work")
    sent = {}

    def fake_run_ssh(host, remote_argv, *, stdin, timeout):
        sent["payload"] = json.loads(stdin)
        return Completed(stdout=json.dumps({
            "run_dir": "/remote/state/run", "handle": "remote-worker", "backend": "tmux",
        }))

    monkeypatch.setattr(handoff_launcher, "_run_ssh", fake_run_ssh)

    handoff_launcher.launch_remote(
        host="oci-box", remote_python="python3", name="remote-worker",
        kickoff=kickoff, remote_cwd=Path("/home/opc/projects/demo"),
        agent="pi", backend="tmux",
    )

    # An older receiver rejects any request whose key set it does not know.
    assert "backend" not in sent["payload"]
    assert "workspace_label" not in sent["payload"]
