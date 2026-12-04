import os
import subprocess
import sys

from builder2ibek import __version__


def test_cli_version():
    cmd = [sys.executable, "-m", "builder2ibek", "--version"]
    assert subprocess.check_output(cmd).decode().strip() == __version__


def test_gitlab_hosts_default(monkeypatch):
    from builder2ibek.__main__ import main

    monkeypatch.setenv("IBEK_GITLAB_HOSTS", "")
    main(version=None)
    assert os.environ["IBEK_GITLAB_HOSTS"] == "gitlab.diamond.ac.uk"

    monkeypatch.setenv("IBEK_GITLAB_HOSTS", "gitlab.example.org")
    main(version=None)
    assert os.environ["IBEK_GITLAB_HOSTS"] == "gitlab.example.org"
