from pathlib import Path

import pytest

from agents import claude_pty_wrapper_streaming
from agents import coding_agents_cli
from agents import coding_agents_streaming as streaming


def _config(agent, **kwargs):
    return coding_agents_cli.AgentConfig(agent=agent, **kwargs)


def test_build_codex_command_uses_config(monkeypatch):
    monkeypatch.setattr(
        streaming.coding_agents_cli,
        "find_codex_binaries",
        lambda: streaming.coding_agents_cli.CodexBinaries(
            node="/opt/homebrew/bin/node",
            codex="/opt/homebrew/bin/codex",
        ),
    )
    config = _config(
        "codex",
        model="gpt-5.5",
        codex_reasoning_effort="medium",
        codex_working_dir=Path("/tmp/project"),
    )

    command = streaming.build_codex_command(config)

    assert command == [
        "/opt/homebrew/bin/node",
        "/opt/homebrew/bin/codex",
        "exec",
        "--model",
        "gpt-5.5",
        "-c",
        'model_reasoning_effort="medium"',
        "--dangerously-bypass-approvals-and-sandbox",
        "--skip-git-repo-check",
        "--cd",
        "/tmp/project",
        "-",
    ]


def test_stream_codex_accumulates_successful_output(monkeypatch):
    monkeypatch.setattr(streaming, "build_codex_command", lambda config: ["codex", "exec", "-"])

    def fake_pty(command, prompt, **kwargs):
        assert command == ["codex", "exec", "-"]
        assert prompt == "hello"
        assert kwargs["cwd"] == "/tmp/project"
        yield streaming.AgentStreamEvent(
            kind="log",
            payload={"stream": "pty", "text": "final answer"},
        )

    monkeypatch.setattr(streaming, "_stream_subprocess_with_pty", fake_pty)
    config = _config("codex", codex_working_dir=Path("/tmp/project"))

    events = list(streaming.stream_with_config("hello", config))

    assert [event.kind for event in events] == ["status", "log", "done"]
    result = events[-1].payload["result"]
    assert result == streaming.AgentStreamResult(
        output="final answer",
        returncode=0,
        stderr="",
        agent=coding_agents_cli.AgentType.CODEX,
    )


def test_stream_codex_pty_failure_falls_back_to_pipes(monkeypatch):
    monkeypatch.setattr(streaming, "build_codex_command", lambda config: ["codex", "exec", "-"])

    def broken_pty(command, prompt, **kwargs):
        raise OSError("no pty")
        yield

    def fake_pipes(command, prompt, **kwargs):
        yield streaming.AgentStreamEvent(
            kind="log",
            payload={"stream": "stdout", "text": "pipe answer"},
        )

    monkeypatch.setattr(streaming, "_stream_subprocess_with_pty", broken_pty)
    monkeypatch.setattr(streaming, "_stream_subprocess_with_pipes", fake_pipes)

    events = list(streaming.stream_with_config("hello", _config("codex")))

    assert [event.kind for event in events] == ["status", "status", "log", "done"]
    assert events[1].payload["message"] == "PTY unavailable; streaming Codex output via pipes."
    assert events[-1].payload["result"].output == "pipe answer"


def test_stream_claude_defaults_to_claude_print_not_pty_wrapper(monkeypatch):
    calls = []

    def fake_print(prompt, *, model, auto_approve, auto_mode, timeout, cwd, effort, disable_mcp):
        calls.append(
            {
                "prompt": prompt,
                "model": model,
                "auto_approve": auto_approve,
                "auto_mode": auto_mode,
                "timeout": timeout,
                "cwd": cwd,
                "effort": effort,
                "disable_mcp": disable_mcp,
            }
        )
        yield claude_pty_wrapper_streaming.ClaudePtyStreamEvent(
            kind="done",
            payload={
                "result": claude_pty_wrapper_streaming.ClaudePtyStreamResult(
                    output="print answer",
                    returncode=0,
                    stderr="",
                )
            },
        )

    def unexpected_wrapper(*args, **kwargs):
        raise AssertionError("pty-wrapper must be opt-in")

    monkeypatch.setattr(streaming.claude_print_streaming, "stream_claude_print", fake_print)
    monkeypatch.setattr(streaming.claude_pty_wrapper_streaming, "stream_claude_pty", unexpected_wrapper)
    config = _config(
        "claude",
        model="opus",
        codex_working_dir=Path("/tmp/project"),
        claude_effort="high",
        claude_disable_mcp=True,
    )

    events = list(streaming.stream_with_config("long\nprompt", config, timeout=42))

    assert events[0].payload["message"] == "Streaming Claude output via claude -p."
    assert calls == [
        {
            "prompt": "long\nprompt",
            "model": "opus",
            "auto_approve": True,
            "auto_mode": False,
            "timeout": 42,
            "cwd": Path("/tmp/project"),
            "effort": "high",
            "disable_mcp": True,
        }
    ]
    assert events[-1].payload["result"].output == "print answer"


def test_stream_claude_uses_pty_wrapper_when_opted_in_without_prompt_argv(monkeypatch):
    calls = []

    def fake_stream(prompt, *, model, auto_approve, auto_mode, timeout, cwd, effort):
        calls.append(
            {
                "prompt": prompt,
                "model": model,
                "auto_approve": auto_approve,
                "auto_mode": auto_mode,
                "timeout": timeout,
                "cwd": cwd,
                "effort": effort,
            }
        )
        yield claude_pty_wrapper_streaming.ClaudePtyStreamEvent(
            kind="done",
            payload={
                "result": claude_pty_wrapper_streaming.ClaudePtyStreamResult(
                    output="claude answer",
                    returncode=0,
                    stderr="",
                )
            },
        )

    monkeypatch.setattr(streaming.claude_pty_wrapper_streaming, "stream_claude_pty", fake_stream)
    config = _config(
        "claude",
        model="claude-opus-4-6[1m]",
        codex_working_dir=Path("/tmp/project"),
        claude_effort="high",
        claude_use_pty_wrapper=True,
    )

    events = list(streaming.stream_with_config("long\nprompt", config, timeout=42))

    assert calls == [
        {
            "prompt": "long\nprompt",
            "model": "claude-opus-4-6[1m]",
            "auto_approve": True,
            "auto_mode": False,
            "timeout": 42,
            "cwd": Path("/tmp/project"),
            "effort": "high",
        }
    ]
    assert events[0].payload["message"] == "Streaming Claude output via claude-pty-wrapper."
    assert events[-1].payload["result"].output == "claude answer"


def test_stream_claude_prefixes_native_review_command(monkeypatch):
    captured = {}

    def fake_stream(prompt, *, model, auto_approve, auto_mode, timeout, cwd, effort, disable_mcp):
        captured["prompt"] = prompt
        yield claude_pty_wrapper_streaming.ClaudePtyStreamEvent(
            kind="done",
            payload={
                "result": claude_pty_wrapper_streaming.ClaudePtyStreamResult(
                    output="review",
                    returncode=0,
                    stderr="",
                )
            },
        )

    monkeypatch.setattr(
        streaming.claude_print_streaming,
        "stream_claude_print",
        fake_stream,
    )
    config = _config(
        "claude",
        claude_review_command="review",
        claude_review_target="123",
    )

    list(streaming.stream_with_config("context", config))

    assert captured["prompt"] == "/review 123\n\ncontext"


def test_build_gemini_command_and_env(monkeypatch):
    monkeypatch.setattr(streaming.coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")
    monkeypatch.setattr(streaming.coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})
    config = _config("gemini", model="gemini-4-hydrogen-high")

    assert streaming.build_gemini_command(config) == [
        "/tmp/agy",
        "--model",
        "gemini-4-hydrogen-high",
        "--dangerously-skip-permissions",
        "--print",
        "-",
    ]
    assert streaming.build_gemini_env(config) == {
        "PATH": "/usr/bin",
        "ANTIGRAVITY_MODEL": "gemini-4-hydrogen-high",
    }


def test_stream_gemini_forwards_heartbeat_status(monkeypatch):
    """Streaming Gemini uses temp file for prompt and write_stdin=False."""
    monkeypatch.setattr(streaming.coding_agents_cli, "find_gemini_bin", lambda: "/tmp/agy")
    monkeypatch.setattr(streaming.coding_agents_cli.env, "build_env", lambda: {"PATH": "/usr/bin"})
    monkeypatch.setattr(streaming, "build_gemini_env", lambda config: {"ANTIGRAVITY_MODEL": "gemini-4-hydrogen-high"})

    captured = {}

    def fake_pty(command, prompt, **kwargs):
        captured["command"] = command
        captured["prompt"] = prompt
        captured["kwargs"] = kwargs
        assert kwargs.get("write_stdin", True) is False, "streaming gemini must not write stdin"
        assert kwargs["heartbeat_interval"] == streaming.DEFAULT_GEMINI_HEARTBEAT_INTERVAL_SECONDS
        assert kwargs["env"] == {"ANTIGRAVITY_MODEL": "gemini-4-hydrogen-high"}
        yield streaming.AgentStreamEvent(
            kind="status",
            payload={"message": "gemini working... 5s elapsed, idle 5s"},
        )
        yield streaming.AgentStreamEvent(
            kind="log",
            payload={"stream": "pty", "text": "gemini answer"},
        )

    monkeypatch.setattr(streaming, "_stream_subprocess_with_pty", fake_pty)

    events = list(streaming.stream_with_config("hello", _config("gemini", model="gemini-4-hydrogen-high", auto_approve=True)))

    assert [event.kind for event in events] == ["status", "status", "log", "done"]
    assert "gemini working" in str(events[1].payload["message"])
    assert events[-1].payload["result"].output == "gemini answer"
    # Command is sh -c with --model and temp file substitution
    assert captured["command"][0] == "sh"
    assert captured["command"][1] == "-c"
    assert "--model gemini-4-hydrogen-high" in captured["command"][2]
    assert "--print" in captured["command"][2]
    assert "$(cat" in captured["command"][2]
    assert "--dangerously-skip-permissions" in captured["command"][2]
    assert captured["prompt"] == ""

    import os
    # Temp file should be cleaned up
    assert "$(cat" in captured["command"][2]
    # Extract temp file path and verify it's gone
    import re
    m = re.search(r'cat (\S+)\)', captured["command"][2])
    if m:
        assert not os.path.exists(m.group(1)), "temp file was not cleaned up"


def test_stream_with_config_and_fallback_clears_failed_output(monkeypatch):
    configs = [_config("codex"), _config("claude")]

    def fake_stream(prompt, config, *, timeout=None):
        if config.agent == coding_agents_cli.AgentType.CODEX:
            yield streaming.AgentStreamEvent(
                kind="log",
                payload={"stream": "pty", "text": "stale codex output"},
            )
            yield streaming.AgentStreamEvent(
                kind="error",
                payload={"message": "codex failed"},
            )
            return
        yield streaming.AgentStreamEvent(
            kind="log",
            payload={"stream": "claude", "text": "claude progress"},
        )
        yield streaming.AgentStreamEvent(
            kind="done",
            payload={
                "result": streaming.AgentStreamResult(
                    output="claude answer",
                    returncode=0,
                    stderr="",
                    agent=coding_agents_cli.AgentType.CLAUDE,
                )
            },
        )

    monkeypatch.setattr(streaming, "stream_with_config", fake_stream)

    events = list(streaming.stream_with_config_and_fallback("hello", configs))

    assert [event.kind for event in events] == ["log", "fallback", "log", "done"]
    assert events[1].payload["from_agent"] == "codex"
    assert events[1].payload["to_agent"] == "claude"
    assert events[-1].payload["result"].output == "claude answer"


def test_stream_with_config_and_fallback_errors_after_all_fail(monkeypatch):
    configs = [_config("codex"), _config("gemini")]

    def fake_stream(prompt, config, *, timeout=None):
        yield streaming.AgentStreamEvent(
            kind="error",
            payload={"message": f"{config.agent.value} failed"},
        )

    monkeypatch.setattr(streaming, "stream_with_config", fake_stream)

    events = list(streaming.stream_with_config_and_fallback("hello", configs))

    assert [event.kind for event in events] == ["fallback", "error"]
    assert "codex failed" in str(events[-1].payload["message"])
    assert "gemini failed" in str(events[-1].payload["message"])


def test_stream_close_cancels_underlying_generator(monkeypatch):
    closed = {"value": False}

    def fake_pty(command, prompt, **kwargs):
        try:
            yield streaming.AgentStreamEvent(kind="log", payload={"stream": "pty", "text": "working"})
            while True:
                yield streaming.AgentStreamEvent(kind="log", payload={"stream": "pty", "text": "still working"})
        finally:
            closed["value"] = True

    monkeypatch.setattr(streaming, "build_codex_command", lambda config: ["codex", "exec", "-"])
    monkeypatch.setattr(streaming, "_stream_subprocess_with_pty", fake_pty)

    stream = streaming.stream_with_config("hello", _config("codex"))
    next(stream)
    next(stream)
    stream.close()

    assert closed["value"] is True


def test_build_codex_command_auto_mode_uses_approve_for_me(monkeypatch):
    monkeypatch.setattr(
        streaming.coding_agents_cli,
        "find_codex_binaries",
        lambda: streaming.coding_agents_cli.CodexBinaries(
            node="/opt/homebrew/bin/node",
            codex="/opt/homebrew/bin/codex",
        ),
    )

    command = streaming.build_codex_command(_config("codex", model="gpt-5.5", auto_mode=True))

    assert "--approve-for-me" in command
    assert "--dangerously-bypass-approvals-and-sandbox" not in command


def test_stream_claude_forwards_auto_mode(monkeypatch):
    seen = {}

    def fake_print(prompt, **kwargs):
        seen.update(kwargs)
        yield claude_pty_wrapper_streaming.ClaudePtyStreamEvent(kind="error", payload={"message": "stop"})

    monkeypatch.setattr(streaming.claude_print_streaming, "stream_claude_print", fake_print)

    list(streaming.stream_with_config("hello", _config("claude", auto_mode=True)))

    assert seen["auto_mode"] is True


@pytest.mark.parametrize("options", [{"agent": "claude", "web_only": True}, {"agent": "codex", "web_only": True},
                                     {"agent": "claude", "claude_output_schema": {"type": "object"}}])
def test_streaming_refuses_options_that_only_the_blocking_runner_applies(monkeypatch, options):
    monkeypatch.setattr(streaming, "_stream_claude", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(streaming, "_stream_codex", lambda *a, **k: pytest.fail("started"))
    event, = streaming.stream_with_config("look it up", coding_agents_cli.AgentConfig(**options))
    assert event.kind == "error" and "run_with_config" in event.payload["message"]


def test_a_fallback_chain_with_such_an_option_does_not_start(monkeypatch):
    """The next agent of the chain could have no limits."""
    monkeypatch.setattr(streaming, "_stream_codex", lambda *a, **k: pytest.fail("started"))
    chain = [_config("codex"), _config("claude", web_only=True)]
    for configs in (chain, chain[::-1]):
        event, = streaming.stream_with_config_and_fallback("look it up", configs)
        assert event.kind == "error" and "run_with_config" in event.payload["message"]
