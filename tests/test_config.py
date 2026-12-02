"""Strict configuration errors name the field the project must repair."""

import pytest

from pytest_admission.config import AdmissionConfig, HandKeptList, Relax, read_config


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


def test_launch_keys_are_read(tmp_path):
    (tmp_path / "pyproject.toml").write_text('''
[tool.pytest-admission]
launch_executables = ["cmake", "mpirun"]
launch_modules = ["snakemake", "package.runner"]
''')
    config = read_config(tmp_path)
    assert config.launch_executables == ("cmake", "mpirun")
    assert config.launch_modules == ("snakemake", "package.runner")
    assert read_config(tmp_path).sinks == ()


def test_launch_keys_default_to_no_launches(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.pytest-admission]\nsinks = ["a:b"]')
    config = read_config(tmp_path)
    assert config.launch_executables == () and config.launch_modules == ()


def test_malformed_launch_key_refuses_session(admission_project):
    project = admission_project
    project.makepyprojecttoml('[tool.pytest-admission]\nlaunch_modules = "snakemake"')
    project.makepyfile('def test_never_runs():\n    assert False')
    result = project.runpytest_subprocess("-p", "pytest_admission.plugin")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*launch_modules*expected an array of non-empty strings*"])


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
        pytest.param('relax = {env = "VENUE", values = ["yes"], scoped = true}', 'relax.scoped', id="relax-scoped-is-unknown"),
        pytest.param('launch_executables = "cmake"', 'launch_executables', id="executables-not-array"),
        pytest.param('launch_executables = [1]', 'launch_executables', id="executable-not-string"),
        pytest.param('launch_executables = [""]', 'launch_executables', id="empty-executable"),
        pytest.param('launch_executables = ["cmake", "cmake"]', 'launch_executables', id="duplicate-executable"),
        pytest.param('launch_executables = ["/usr/bin/cmake"]', 'launch_executables', id="executable-path"),
        pytest.param('launch_executables = ["cmake build"]', 'launch_executables', id="executable-with-space"),
        pytest.param('launch_modules = true', 'launch_modules', id="modules-not-array"),
        pytest.param('launch_modules = [1]', 'launch_modules', id="module-not-string"),
        pytest.param('launch_modules = ["snakemake", "snakemake"]', 'launch_modules', id="duplicate-module"),
        pytest.param('launch_modules = ["snake-make"]', 'launch_modules', id="module-not-identifier"),
        pytest.param('launch_modules = ["snakemake."]', 'launch_modules', id="module-trailing-dot"),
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


def test_simulation_lists_reuse_declared_list_formats(tmp_path):
    (tmp_path / "pyproject.toml").write_text('''
[tool.pytest-admission]
simulation_lists = [
  {path="nodes.txt", format="lines"},
  {path="nodes.toml", format="toml", field="node.id"},
  {path="nodes.py", format="python", field="NODES"},
]
''')
    assert read_config(tmp_path).simulation_lists == (
        HandKeptList("nodes.txt", "lines"),
        HandKeptList("nodes.toml", "toml", "node.id"),
        HandKeptList("nodes.py", "python", "NODES"),
    )


@pytest.mark.parametrize("value,key", [
    pytest.param("true", "simulation_lists", id="not-tables"),
    pytest.param('[{path="../nodes", format="lines"}]', "simulation_lists.path", id="escape"),
    pytest.param('[{path="/nodes", format="lines"}]', "simulation_lists.path", id="absolute"),
    pytest.param('[{path="nodes", format="glob"}]', "simulation_lists.format", id="format"),
    pytest.param('[{path="nodes", format="toml"}]', "simulation_lists.field", id="missing-field"),
    pytest.param('[{path="nodes", format="lines", field="nodes"}]', "simulation_lists.field", id="extra-field"),
    pytest.param('[{path="nodes", format="lines", typo=1}]', "simulation_lists.typo", id="unknown-key"),
])
def test_invalid_simulation_list_declarations(tmp_path, value, key):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest-admission]\nsimulation_lists = " + value)
    with pytest.raises(pytest.UsageError, match=key):
        read_config(tmp_path)
