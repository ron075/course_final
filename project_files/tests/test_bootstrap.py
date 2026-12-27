import subprocess

import pytest

from lab_manager import bootstrap


def test_dependency_bootstrap_skips_install_when_pyside_is_available(monkeypatch):
    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", lambda _name: object())

    def unexpected_install(*_args, **_kwargs):
        raise AssertionError("pip should not run when PySide6 is already installed")

    monkeypatch.setattr(bootstrap.subprocess, "run", unexpected_install)
    bootstrap.ensure_dependencies()


def test_dependency_bootstrap_installs_requirements_when_pyside_is_missing(monkeypatch):
    specs = iter([None, None, object(), object()])
    calls = []
    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", lambda _name: next(specs))
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda command, check: (
            calls.append((command, check))
            or subprocess.CompletedProcess(command, 0)
        ),
    )

    bootstrap.ensure_dependencies()

    command, check = calls[0]
    assert command[1:4] == ["-m", "pip", "install"]
    assert command[4] == "-r"
    assert command[-1].endswith("requirements.txt")
    assert check is False


def test_server_dependency_bootstrap_uses_the_combined_requirements_file(monkeypatch):
    specs = iter([None] * 4 + [object()] * 4)
    calls = []
    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", lambda _name: next(specs))
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda command, check: (
            calls.append((command, check))
            or subprocess.CompletedProcess(command, 0)
        ),
    )

    bootstrap.ensure_server_dependencies()

    command, check = calls[0]
    assert command[1:4] == ["-m", "pip", "install"]
    assert command[4] == "-r"
    assert command[-1].endswith("requirements.txt")
    assert check is False


def test_dependency_bootstrap_reports_pip_failure(monkeypatch):
    monkeypatch.setattr(bootstrap.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(
        bootstrap.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1),
    )

    with pytest.raises(RuntimeError, match="Automatic dependency installation failed"):
        bootstrap.ensure_dependencies()
