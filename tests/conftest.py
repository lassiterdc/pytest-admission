"""Explicit subprocess harness using this checkout's source."""

from pathlib import Path

import pytest


pytest_plugins = ["pytester"]


@pytest.fixture
def admission_project(pytester, monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.delenv("ADMISSION_TEST_VENUE", raising=False)
    # Explicit command-session mode for legacy arm tests that also exercise
    # runtime refusal. Ordinary-session probes deliberately omit this plugin.
    pytester.makepyfile(admission_checks='''
import pytest
from pytest_admission.plugin import CHECK_MODE

@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    config.stash[CHECK_MODE] = True
''')
    pytester.makepyfile(
        launch_site='''
from pathlib import Path

def launch():
    Path("launched.txt").write_text("launched", encoding="utf-8")
    return 42

class Runner:
    @staticmethod
    def launch():
        return launch()
'''
    )
    pytester.makeconftest('''
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
''')
    pytester.makepyprojecttoml('''
[tool.pytest-admission]
sinks = ["launch_site:launch"]
simulation_list = ["*.py::*"]
[tool.pytest-admission.relax]
env = "ADMISSION_TEST_VENUE"
values = ["toolchain"]
''')
    return pytester


@pytest.fixture
def contract_project(admission_project):
    """A real Git history is part of the changed-definition contract."""
    project = admission_project
    project.makepyprojecttoml('''
[tool.pytest-admission]
registry = "contracts.toml"
record = "admission_record.json"
''')
    (project.path / "contracts.toml").write_text('contracts = []\n')
    (project.path / "admission_record.json").write_text('{"unmarked_tests": 0, "gaps": []}\n')
    project.run("git", "init", "-q")
    project.run("git", "config", "user.email", "tests@example.invalid")
    project.run("git", "config", "user.name", "Admission Tests")
    (project.path / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")

    def commit():
        assert project.run("git", "add", ".").ret == 0
        assert project.run("git", "commit", "-qm", "test snapshot").ret == 0
        return project.run("git", "rev-parse", "HEAD").stdout.str().strip()

    return project, commit
