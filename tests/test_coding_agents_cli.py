import json
from pathlib import Path

import pytest

from agents import coding_agents_cli


def test_agent_config_validates_claude_review_target():
    with pytest.raises(ValueError, match="claude_review_target"):
        coding_agents_cli.AgentConfig(
            agent="claude",
            claude_review_command="code-review",
            claude_review_target="123",
        )


def test_build_codex_command_uses_native_custom_review(monkeypatch):
    monkeypatch.setattr(
        coding_agents_cli,
        "find_codex_binaries",
        lambda: coding_agents_cli.CodexBinaries(
            node="/tmp/node",
            codex="/tmp/codex",
        ),
    )
    config = coding_agents_cli.AgentConfig(
        agent="codex",
        model="gpt-review",
        auto_approve=False,
        codex_reasoning_effort="high",
        codex_working_dir=Path("/tmp/repo"),
        codex_skip_git_check=False,
        codex_review=True,
    )

    assert coding_agents_cli.build_codex_command(config) == [
        "/tmp/node",
        "/tmp/codex",
        "exec",
        "--cd",
        "/tmp/repo",
        "review",
        "--model",
        "gpt-review",
        "-c",
        'model_reasoning_effort="high"',
        "-",
    ]


def test_build_codex_command_skips_node_for_shell_launcher(tmp_path, monkeypatch):
    # A codex-herdr-style bash launcher must be invoked directly, not via node.
    launcher = tmp_path / "codex"
    launcher.write_text("#!/bin/bash\nexec \"$HOME/.hermes/node/bin/codex\" \"$@\"\n")
    monkeypatch.setattr(
        coding_agents_cli,
        "find_codex_binaries",
        lambda: coding_agents_cli.CodexBinaries(
            node="/tmp/node",
            codex=str(launcher),
        ),
    )
    config = coding_agents_cli.AgentConfig(
        agent="codex",
        model="gpt-5.5",
        codex_reasoning_effort="medium",
    )

    command = coding_agents_cli.build_codex_command(config)

    assert command[0] == str(launcher)
    assert "/tmp/node" not in command
    assert command[1] == "exec"


def test_build_codex_command_prefixes_node_for_js_entry(tmp_path, monkeypatch):
    js_entry = tmp_path / "codex.js"
    js_entry.write_text("#!/usr/bin/env node\nconsole.log('codex');\n")
    monkeypatch.setattr(
        coding_agents_cli,
        "find_codex_binaries",
        lambda: coding_agents_cli.CodexBinaries(
            node="/tmp/node",
            codex=str(js_entry),
        ),
    )
    config = coding_agents_cli.AgentConfig(
        agent="codex",
        model="gpt-5.5",
        codex_reasoning_effort="medium",
    )

    command = coding_agents_cli.build_codex_command(config)

    assert command[:3] == ["/tmp/node", str(js_entry), "exec"]


def test_build_claude_prompt_uses_unnamespaced_native_commands():
    assert coding_agents_cli.build_claude_prompt(
        "review context",
        review_command="code-review",
    ) == "/code-review\n\nreview context"
    assert coding_agents_cli.build_claude_prompt(
        "review context",
        review_command="review",
        review_target="123",
    ) == "/review 123\n\nreview context"


def test_build_gemini_command_passes_prompt_as_print_arg(monkeypatch):
    monkeypatch.setattr(coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")

    assert coding_agents_cli.build_gemini_command(
        auto_approve=True, prompt="route these notes", model="gemini-4-hydrogen-high"
    ) == [
        "/tmp/agy",
        "--model",
        "gemini-4-hydrogen-high",
        "--dangerously-skip-permissions",
        "--print",
        "route these notes",
    ]


def test_build_gemini_command_without_prompt_keeps_legacy_stdin_form(monkeypatch):
    monkeypatch.setattr(coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")

    assert coding_agents_cli.build_gemini_command(auto_approve=False) == [
        "/tmp/agy",
        "--print",
        "-",
    ]


def test_default_gemini_model_is_hydrogen_high():
    config = coding_agents_cli.AgentConfig(agent=coding_agents_cli.AgentType.GEMINI)
    assert config.model == "gemini-4-hydrogen-high"


def test_run_codex_internal_uses_built_environment(monkeypatch):
    expected_env = {"PATH": "/agent-bin", "AGENT_TOKEN": "present"}
    monkeypatch.setattr(
        coding_agents_cli,
        "find_codex_binaries",
        lambda: coding_agents_cli.CodexBinaries(node="/agent-bin/node", codex="/agent-bin/codex"),
    )
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: expected_env)

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    result = coding_agents_cli._run_codex_internal(
        "prompt",
        model="gpt-5.4-mini",
        reasoning_effort="high",
        auto_approve=True,
        skip_git_check=True,
        working_dir=None,
        add_dirs=None,
        output_schema=None,
        timeout=30,
    )

    assert captured["kwargs"]["env"] is expected_env
    assert result.output == "ok"


def test_run_gemini_internal_uses_temp_file_for_prompt(monkeypatch, tmp_path):
    """Prompt is written to a temp file and passed via shell substitution."""
    monkeypatch.setattr(coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = '{"routings": []}'
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    result = coding_agents_cli._run_gemini_internal(
        "the prompt", model="gemini-4-hydrogen-high", auto_approve=True
    )

    # Command runs via sh -c with --model and shell substitution.
    assert captured["command"][0] == "sh"
    assert captured["command"][1] == "-c"
    shell_cmd = captured["command"][2]
    assert "--model gemini-4-hydrogen-high" in shell_cmd
    assert "--print" in shell_cmd
    assert "$(cat" in shell_cmd
    assert "--dangerously-skip-permissions" in shell_cmd
    # Nothing piped via stdin.
    assert "input" not in captured["kwargs"]
    assert result.output == '{"routings": []}'
    assert result.returncode == 0


def test_run_gemini_internal_cleans_up_temp_file(monkeypatch):
    """Temp file is deleted after the run, even on success."""
    monkeypatch.setattr(coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    created_paths = []

    import agents.coding_agents_cli as mod
    orig_named_temp = mod.tempfile.NamedTemporaryFile

    def tracking_named_temp(*args, **kwargs):
        f = orig_named_temp(*args, **kwargs)
        created_paths.append(f.name)
        return f

    monkeypatch.setattr(mod.tempfile, "NamedTemporaryFile", tracking_named_temp)

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", lambda *a, **kw: _Completed())

    coding_agents_cli._run_gemini_internal(
        "prompt", model="gemini-3.5-flash", auto_approve=False
    )

    import os
    for p in created_paths:
        assert not os.path.exists(p), f"temp file {p} was not cleaned up"


def test_run_gemini_internal_works_without_auto_approve(monkeypatch):
    """Command without --dangerously-skip-permissions when auto_approve=False."""
    monkeypatch.setattr(coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", lambda cmd, **kw: (captured.__setitem__("command", cmd), captured.__setitem__("kwargs", kw), _Completed())[-1])

    coding_agents_cli._run_gemini_internal(
        "prompt", model="gemini-3.5-flash", auto_approve=False
    )

    shell_cmd = captured["command"][2]
    assert "--dangerously-skip-permissions" not in shell_cmd
    assert "--print" in shell_cmd


def test_run_claude_internal_forwards_effort_flag(monkeypatch):
    """When claude_effort is set, --effort <level> is appended to the command."""
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    coding_agents_cli._run_claude_internal(
        "prompt",
        model="sonnet",
        auto_approve=True,
        use_pty_wrapper=False,
        timeout=30,
        effort="xhigh",
    )
    cmd = captured["command"]
    assert "--effort" in cmd
    assert cmd.index("--effort") < len(cmd) - 1 and cmd[cmd.index("--effort") + 1] == "xhigh"


def test_run_claude_internal_invokes_native_code_review(monkeypatch):
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["input"] = kwargs["input"]
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    coding_agents_cli._run_claude_internal(
        "context packet",
        model="sonnet",
        auto_approve=True,
        use_pty_wrapper=False,
        timeout=30,
        review_command="code-review",
    )

    assert captured["input"] == "/code-review\n\ncontext packet"
    assert "/code-review:code-review" not in captured["input"]


def test_run_claude_internal_omits_effort_flag_when_none(monkeypatch):
    """When effort is None, no --effort flag is emitted (env var stays in effect)."""
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    coding_agents_cli._run_claude_internal(
        "prompt",
        model="sonnet",
        auto_approve=True,
        use_pty_wrapper=False,
        timeout=30,
        effort=None,
    )
    assert "--effort" not in captured["command"]


def test_run_claude_internal_forwards_effort_via_pty_wrapper(monkeypatch):
    """--effort is also forwarded when driving Claude through claude-pty-wrapper."""
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(
        coding_agents_cli, "find_claude_pty_wrapper_bin", lambda: "/tmp/claude-pty-wrapper"
    )
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})

    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)

    coding_agents_cli._run_claude_internal(
        "prompt",
        model="sonnet",
        auto_approve=True,
        use_pty_wrapper=True,
        timeout=30,
        effort="max",
    )
    cmd = captured["command"]
    assert "--effort" in cmd
    assert cmd[cmd.index("--effort") + 1] == "max"


def _make_run_with_config_stub(results_by_agent):
    """Return a fake run_with_config that yields a canned AgentResult per agent."""

    def _fake(prompt, config, **kwargs):
        agent = config.agent
        output, returncode = results_by_agent[agent]
        return coding_agents_cli.AgentResult(
            output=output, returncode=returncode, stderr="", agent=agent
        )

    return _fake


def test_fallback_skips_returncode0_output_that_fails_validation(monkeypatch):
    AgentType = coding_agents_cli.AgentType
    gemini = coding_agents_cli.AgentConfig(agent=AgentType.GEMINI)
    codex = coding_agents_cli.AgentConfig(agent=AgentType.CODEX)
    # Gemini exits 0 but returns empty output; Codex exits 0 with valid JSON.
    monkeypatch.setattr(
        coding_agents_cli,
        "run_with_config",
        _make_run_with_config_stub(
            {AgentType.GEMINI: ("", 0), AgentType.CODEX: ('{"routings": []}', 0)}
        ),
    )
    result = coding_agents_cli.run_with_config_and_fallback(
        "prompt",
        configs=[gemini, codex],
        validate=lambda r: r.output.strip().startswith("{"),
    )
    assert result.agent == AgentType.CODEX
    assert result.output == '{"routings": []}'


def test_fallback_raises_when_all_outputs_fail_validation(monkeypatch):
    AgentType = coding_agents_cli.AgentType
    gemini = coding_agents_cli.AgentConfig(agent=AgentType.GEMINI)
    codex = coding_agents_cli.AgentConfig(agent=AgentType.CODEX)
    monkeypatch.setattr(
        coding_agents_cli,
        "run_with_config",
        _make_run_with_config_stub({AgentType.GEMINI: ("", 0), AgentType.CODEX: ("nope", 0)}),
    )
    with pytest.raises(RuntimeError, match="failed validation"):
        coding_agents_cli.run_with_config_and_fallback(
            "prompt",
            configs=[gemini, codex],
            validate=lambda r: r.output.strip().startswith("{"),
        )


def test_fallback_without_validate_accepts_first_returncode0(monkeypatch):
    AgentType = coding_agents_cli.AgentType
    gemini = coding_agents_cli.AgentConfig(agent=AgentType.GEMINI)
    monkeypatch.setattr(
        coding_agents_cli,
        "run_with_config",
        _make_run_with_config_stub({AgentType.GEMINI: ("", 0)}),
    )
    result = coding_agents_cli.run_with_config_and_fallback("prompt", configs=[gemini])
    assert result.agent == AgentType.GEMINI


def test_fallback_treats_raising_validator_as_failure(monkeypatch):
    AgentType = coding_agents_cli.AgentType
    gemini = coding_agents_cli.AgentConfig(agent=AgentType.GEMINI)
    codex = coding_agents_cli.AgentConfig(agent=AgentType.CODEX)
    monkeypatch.setattr(
        coding_agents_cli,
        "run_with_config",
        _make_run_with_config_stub(
            {AgentType.GEMINI: ("boom", 0), AgentType.CODEX: ("ok", 0)}
        ),
    )

    def _raising(r):
        if r.agent == AgentType.GEMINI:
            raise ValueError("bad")
        return True

    result = coding_agents_cli.run_with_config_and_fallback(
        "prompt", configs=[gemini, codex], validate=_raising
    )
    assert result.agent == AgentType.CODEX


def test_run_with_config_passes_claude_working_dir_as_cwd(monkeypatch, tmp_path):
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})
    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured.update(kwargs)
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)
    config = coding_agents_cli.AgentConfig(agent="claude", claude_working_dir=tmp_path)
    coding_agents_cli.run_with_config("prompt", config, heartbeat_interval=None)
    assert captured["cwd"] == tmp_path


def test_run_with_config_forwards_claude_session_id(monkeypatch):
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})
    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)
    session_id = "4f1c2a8e-0000-4000-8000-000000000000"
    config = coding_agents_cli.AgentConfig(agent="claude", claude_session_id=session_id)
    coding_agents_cli.run_with_config("prompt", config, heartbeat_interval=None)
    cmd = captured["command"]
    assert cmd[cmd.index("--session-id") + 1] == session_id


def test_claude_session_id_rejects_pty_wrapper():
    with pytest.raises(ValueError, match="claude_session_id"):
        coding_agents_cli.AgentConfig(
            agent="claude", claude_session_id="4f1c2a8e-0000-4000-8000-000000000000",
            claude_use_pty_wrapper=True,
        )


def test_run_with_config_forwards_claude_add_dirs(monkeypatch, tmp_path):
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/tmp/claude")
    monkeypatch.setattr(coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})
    captured = {}

    class _Completed:
        stdout = "ok"
        returncode = 0
        stderr = ""

    def fake_run(command, **kwargs):
        captured["command"] = command
        return _Completed()

    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)
    first, second = tmp_path / "a", tmp_path / "b"
    config = coding_agents_cli.AgentConfig(agent="claude", claude_add_dirs=[first, second])
    coding_agents_cli.run_with_config("prompt", config, heartbeat_interval=None)
    cmd = captured["command"]
    assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--add-dir"] == [str(first), str(second)]


def test_claude_add_dirs_rejects_pty_wrapper(tmp_path):
    with pytest.raises(ValueError, match="claude_add_dirs"):
        coding_agents_cli.AgentConfig(agent="claude", claude_add_dirs=[tmp_path], claude_use_pty_wrapper=True)


class _Finished:
    returncode, stderr = 0, ""

    def __init__(self, stdout):
        self.stdout = stdout


def test_web_only_claude_has_the_web_tools_alone_and_returns_the_structured_answer(monkeypatch):
    log = "\n".join(['{"type":"system","subtype":"init","tools":["WebFetch"]}', "not json",
                     '{"type":"result","result":"text","structured_output":{"choice":"keep"}}'])
    seen = {}
    monkeypatch.setattr(coding_agents_cli, "find_claude_bin", lambda: "/bin/claude")
    monkeypatch.setattr(coding_agents_cli.subprocess, "run", lambda command, **options: seen.update(command=command) or _Finished(log))
    result = coding_agents_cli.run_with_config("judge", coding_agents_cli.AgentConfig(
        agent="claude", web_only=True, claude_output_schema={"type": "object"}), heartbeat_interval=None)
    command = seen["command"]
    assert command[command.index("--tools") + 1] == "WebFetch,WebSearch" and "--safe-mode" in command
    assert "--strict-mcp-config" in command and "--permission-mode" not in command  # although auto_approve is the default
    assert json.loads(result.output) == {"choice": "keep"} and result.events == log


def test_web_only_codex_runs_without_shell_and_account_tools(monkeypatch):
    def fake_run(command, **options):
        seen.update(command=command)
        Path(command[command.index("--output-last-message") + 1]).write_text("answer")
        return _Finished('{"type":"turn.completed"}')
    seen = {}
    monkeypatch.setattr(coding_agents_cli, "find_codex_binaries", lambda: coding_agents_cli.CodexBinaries(node="/bin/node", codex="/bin/codex"))
    monkeypatch.setattr(coding_agents_cli, "_codex_needs_node", lambda path: False)
    monkeypatch.setattr(coding_agents_cli.subprocess, "run", fake_run)
    result = coding_agents_cli.run_with_config("judge", coding_agents_cli.AgentConfig(agent="codex", web_only=True), heartbeat_interval=None)
    command = seen["command"]
    assert command[command.index("--sandbox") + 1] == "read-only" and "--dangerously-bypass-approvals-and-sandbox" not in command
    off = {value for flag, value in zip(command, command[1:]) if flag == "--disable"}
    assert {"apps", "plugins", "remote_plugin", "shell_tool", "unified_exec", "view_image", "computer_use", "in_app_browser"} <= off
    assert {"--no-subagents", "--no-read-memories", "--ignore-rules", "--ignore-user-config"} <= set(command)
    assert (result.output, result.events) == ("answer", '{"type":"turn.completed"}')


@pytest.mark.parametrize("options", [{"agent": "gemini"}, {"agent": "codex", "codex_add_dirs": [Path("/tmp")]}, {"agent": "claude", "auto_mode": True}])
def test_web_only_refuses_other_access(options):
    with pytest.raises(ValueError, match="web_only"):
        coding_agents_cli.AgentConfig(web_only=True, **options)


def test_without_web_only_nothing_changes():
    assert coding_agents_cli.AgentResult("a", 0, "", coding_agents_cli.AgentType.CODEX).events == ""
