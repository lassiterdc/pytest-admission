"""Declared lists resolve against collection without executing Python data."""

import sys

import pytest

from pytest_admission.config import HandKeptList
from pytest_admission.hand_kept import read_list


@pytest.mark.parametrize("format,field,text", [
    pytest.param("lines", None, "# comment\ntest_items.py::test_known\n\n", id="lines"),
    pytest.param("toml", "suite.nodes", '[suite]\nnodes = ["test_items.py::test_known"]\n', id="toml-array"),
    pytest.param("toml", "node.id", '[[node]]\nid = "test_items.py::test_known"\ngroup = "gating"\nreason = "memory"\n', id="toml-table-array"),
    pytest.param("python", "NODES", 'raise RuntimeError("must not import")\nNODES = ("test_items.py::test_known",)\n', id="python-tuple"),
    pytest.param("python", "NODES", 'NODES: list[str] = ["test_items.py::test_known"]\n', id="python-list"),
])
@pytest.mark.parametrize("missing", [False, True], ids=["known", "unknown"])
def test_list_entries_resolve_under_pytester(admission_project, format, field, text, missing):
    project = admission_project
    project.makepyfile(test_items="def test_known(): pass")
    text = text.replace("test_known", "test_missing") if missing else text
    filename = {"lines": "nodes.txt", "toml": "nodes.toml", "python": "nodes.py"}[format]
    (project.path / filename).write_text(text)
    field_line = f'field = "{field}"' if field else ""
    project.makepyprojecttoml(f'''
[[tool.pytest-admission.hand_kept_lists]]
path = "{filename}"
format = "{format}"
{field_line}
''')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "--collect-only", "-q")
    assert result.ret == (pytest.ExitCode.USAGE_ERROR if missing else 0)
    if missing:
        result.stderr.fnmatch_lines(["*entry names no item: test_items.py::test_missing*"])
        command = project.run(sys.executable, "-m", "pytest_admission.cli", "check")
        assert command.ret == 1
        assert (
            f"[selection] hand-kept list {filename} entry names no item: test_items.py::test_missing"
            in command.stdout.str().splitlines()
        )


@pytest.mark.parametrize("text", [
    'NODES = build_nodes()',
    'NODES = [1]',
    'if True:\n    NODES = ["test_x.py::test_x"]',
    'NODES = ["one"]\nNODES = ["two"]',
])
def test_python_lists_fail_closed(tmp_path, text):
    (tmp_path / "nodes.py").write_text(text)
    with pytest.raises(pytest.UsageError, match="hand-kept list"):
        read_list(tmp_path, HandKeptList("nodes.py", "python", "NODES"))


def test_missing_toml_field_fails(tmp_path):
    (tmp_path / "nodes.toml").write_text("other = []")
    with pytest.raises(pytest.UsageError, match="hand-kept list"):
        read_list(tmp_path, HandKeptList("nodes.toml", "toml", "nodes"))


def test_parent_node_selector_accepts_parametrized_items(admission_project):
    project = admission_project
    project.makepyfile(test_items='''
import pytest
@pytest.mark.parametrize("value", [1, 2])
def test_known(value): pass
''')
    (project.path / "nodes.txt").write_text("test_items.py::test_known\n")
    project.makepyprojecttoml('''
[[tool.pytest-admission.hand_kept_lists]]
path = "nodes.txt"
format = "lines"
''')
    assert project.runpytest_subprocess("-p", "pytest_admission.plugin", "-p", "admission_checks", "--collect-only", "-q").ret == 0


@pytest.mark.parametrize("config,key", [
    ('jobs = [{name="x", sources=[]}]', "jobs.sources"),
    ('jobs = [{name="x", sources=[{workflow="../ci.yml",job="unit"}]}]', "jobs.sources.workflow"),
    ('launchers = ["../launch.py"]', "launchers"),
    ('hand_kept_lists = [{path="nodes.txt",format="unknown"}]', "hand_kept_lists.format"),
    ('hand_kept_lists = [{path="nodes.toml",format="toml"}]', "hand_kept_lists.field"),
])
def test_selection_configuration_errors_name_field(admission_project, config, key):
    project = admission_project
    project.makepyprojecttoml("[tool.pytest-admission]\n" + config)
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin", "--collect-only", "-q")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*{key}:*"])


def test_toml_table_array_reads_every_id(tmp_path):
    (tmp_path / "nodes.toml").write_text('''
[[node]]
id = "test_items.py::test_memory"
group = "gating"
reason = "memory"
[[node]]
id = "test_items.py::test_time"
group = "nonrequired"
reason = "time"
''')
    assert read_list(tmp_path, HandKeptList("nodes.toml", "toml", "node.id")) == (
        "test_items.py::test_memory", "test_items.py::test_time",
    )


@pytest.mark.parametrize("text", [
    pytest.param('[[node]]\nid = "known"\n[[node]]\ngroup = "gating"', id="missing-id"),
    pytest.param('[[node]]\nid = "known"\n[[node]]\nid = 42', id="non-string-id"),
    pytest.param('[[node]]\nid = ""', id="empty-id"),
    pytest.param('node = ["known"]', id="not-table-array"),
    pytest.param('[[node]]\nid = ["known"]', id="nested-array"),
    pytest.param('[[node]\nid = "known"', id="invalid-toml"),
])
def test_toml_table_array_fails_closed(tmp_path, text):
    (tmp_path / "nodes.toml").write_text(text)
    with pytest.raises(pytest.UsageError, match="hand-kept list"):
        read_list(tmp_path, HandKeptList("nodes.toml", "toml", "node.id"))
