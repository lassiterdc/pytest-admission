"""Strict configuration errors name the field the project must repair."""

import pytest

from pytest_admission.config import AdmissionConfig, Relax, read_config


def test_missing_configuration_is_inert(tmp_path):
    assert read_config(tmp_path) == AdmissionConfig()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "example"\n')
    assert read_config(tmp_path) == AdmissionConfig()


def test_valid_configuration(tmp_path):
    (tmp_path / "pyproject.toml").write_text('''
[tool.pytest-admission]
sinks = ["package.launch:run", "package.launch:Runner.run"]
[tool.pytest-admission.relax]
env = "BUILD_VENUE"
values = ["toolchain", "cluster"]
''')
    assert read_config(tmp_path) == AdmissionConfig(
        sinks=("package.launch:run", "package.launch:Runner.run"),
        relax=Relax("BUILD_VENUE", ("toolchain", "cluster")),
    )


@pytest.mark.parametrize(
    ("body", "key"),
    [
        pytest.param('typo = true', 'typo', id="unknown-key"),
        pytest.param('sinks = "launch:run"', 'sinks', id="sinks-not-array"),
        pytest.param('sinks = [1]', 'sinks', id="sink-not-string"),
        pytest.param('sinks = [""]', 'sinks', id="empty-sink"),
        pytest.param('sinks = ["launch:run", "launch:run"]', 'sinks', id="duplicate-sink"),
        pytest.param('sinks = ["launch.run"]', 'sinks', id="missing-separator"),
        pytest.param('sinks = ["launch:bad-name"]', 'sinks', id="bad-target"),
        pytest.param('relax = false', 'relax', id="relax-not-table"),
        pytest.param('relax = {}', 'relax.env', id="missing-env"),
        pytest.param('relax = {env = 1, values = ["yes"]}', 'relax.env', id="env-not-string"),
        pytest.param('relax = {env = "BAD=ENV", values = ["yes"]}', 'relax.env', id="bad-env"),
        pytest.param('relax = {env = "VENUE"}', 'relax.values', id="missing-values"),
        pytest.param('relax = {env = "VENUE", values = []}', 'relax.values', id="empty-values"),
        pytest.param('relax = {env = "VENUE", values = [true]}', 'relax.values', id="value-not-string"),
        pytest.param('relax = {env = "VENUE", values = ["yes"], typo = 1}', 'relax.typo', id="unknown-relax-key"),
    ],
)
def test_invalid_configuration_names_key(tmp_path, body, key):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest-admission]\n" + body)
    with pytest.raises(pytest.UsageError) as error:
        read_config(tmp_path)
    assert key in str(error.value)


@pytest.mark.parametrize("value", ['false', '[]', '"invalid"'], ids=["bool", "array", "string"])
def test_admission_must_be_table(tmp_path, value):
    (tmp_path / "pyproject.toml").write_text(f"[tool]\npytest-admission = {value}")
    with pytest.raises(pytest.UsageError, match="pytest-admission"):
        read_config(tmp_path)


def test_malformed_toml_names_file(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest-admission")
    with pytest.raises(pytest.UsageError, match="pyproject.toml"):
        read_config(tmp_path)


def test_unknown_key_refuses_session(admission_project):
    project = admission_project
    project.makepyprojecttoml('[tool.pytest-admission]\nmisspelt = true')
    project.makepyfile('def test_never_runs():\n    assert False')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*misspelt*unknown key*"])
