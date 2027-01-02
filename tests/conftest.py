import os

import pytest

from agents.orchestration import handoff_launcher


@pytest.fixture(autouse=True)
def no_calling_session(monkeypatch):
    """The tests may run inside a Claude Code session: its own context size must not show up in their results."""
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture
def box(monkeypatch, tmp_path):
    """A remote host named oci-box: a stand-in for ssh, first in PATH, that runs the command in another home folder.

    The fixture is that home folder.  While it has a file ``down``, the host does not answer.
    """
    home, bin_folder = tmp_path / "box", tmp_path / "bin"
    home.mkdir()
    bin_folder.mkdir()
    ssh = bin_folder / "ssh"
    ssh.write_text(
        "#!/bin/sh\n"
        'while [ "$1" = -o ]; do shift 2; done\n'
        f'if [ "$1" != oci-box ] || [ -e \'{home}/down\' ]; then echo "ssh: no route to host" >&2; exit 255; fi\n'
        "unset AGENTS_STATE_DIR\n"  # this machine's own: ssh does not hand it on
        f"shift; cd '{home}' && HOME='{home}' exec sh -c \"$*\"\n"
    )
    ssh.chmod(0o755)
    environment = {
        **os.environ, "PATH": f"{bin_folder}:{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "user@example.com",
        "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "user@example.com",
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(handoff_launcher, "_process_env", lambda: dict(environment))
    return home
