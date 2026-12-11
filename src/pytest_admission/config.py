"""Read the project's deliberately small, strict admission configuration."""

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

import pytest


@dataclass(frozen=True)
class Relax:
    env: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class Source:
    workflow: str
    job: str


@dataclass(frozen=True)
class ListSource:
    """A job source that selects the node IDs a declared list holds."""

    list: str
    field: str | None = None

    def declaration(self) -> "HandKeptList":
        suffix = Path(self.list).suffix
        return HandKeptList(self.list, {".toml": "toml", ".py": "python"}.get(suffix, "lines"), self.field)


@dataclass(frozen=True)
class Job:
    name: str
    sources: tuple[Source | ListSource, ...]
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class HandKeptList:
    path: str
    format: str
    field: str | None = None


@dataclass(frozen=True)
class AdmissionConfig:
    sinks: tuple[str, ...] = ()
    attribute_sinks: tuple[str, ...] = ()
    relax: Relax | None = None
    project_roots: tuple[str, ...] = (".",)
    simulation_list: tuple[str, ...] = ()
    registry: str | None = None
    record: str | None = None
    jobs: tuple[Job, ...] = ()
    launchers: tuple[str, ...] = ()
    hand_kept_lists: tuple[HandKeptList, ...] = ()
    simulation_lists: tuple[HandKeptList, ...] = ()
    launch_executables: tuple[str, ...] = ()
    launch_modules: tuple[str, ...] = ()
    ceilings: str | None = None
    tier_records: Path | None = None


def _invalid(key: str, reason: str) -> pytest.UsageError:
    return pytest.UsageError(f"[tool.pytest-admission] {key}: {reason}")


def _unknown_keys(table: dict, permitted: set[str], prefix: str = "") -> None:
    for key in table:
        if key not in permitted:
            raise _invalid(f"{prefix}{key}", "unknown key")


def _strings(value: object, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(entry, str) and entry.strip() for entry in value
    ):
        raise _invalid(key, "expected an array of non-empty strings")
    if len(set(value)) != len(value):
        raise _invalid(key, "duplicate entries are not allowed")
    return tuple(value)


def read_config(root: Path) -> AdmissionConfig:
    """Read root/pyproject.toml; no table means no sinks are declared."""
    path = root / "pyproject.toml"
    if not path.is_file():
        return AdmissionConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise _invalid(str(path), str(exc)) from exc
    tool = data.get("tool", {})
    if not isinstance(tool, dict):
        raise _invalid("tool", "expected a table")
    table = tool.get("pytest-admission", {})
    if not isinstance(table, dict):
        raise _invalid("pytest-admission", "expected a table")
    _unknown_keys(table, {"sinks", "attribute_sinks", "relax", "project_roots", "simulation_list", "registry", "record",
                          "jobs", "launchers", "hand_kept_lists", "simulation_lists",
                          "launch_executables", "launch_modules", "ceilings", "tier_records"})
    sinks = _strings(table.get("sinks", []), "sinks")
    for sink in sinks:
        module, separator, attribute = sink.partition(":")
        if not separator or not all(
            part.isidentifier() for part in module.split(".") + attribute.split(".")
        ):
            raise _invalid("sinks", f"{sink!r}: expected 'module:qualified.callable'")
    attribute_sinks = _strings(table.get("attribute_sinks", []), "attribute_sinks")
    for sink in attribute_sinks:
        if sink not in sinks:
            raise _invalid("attribute_sinks", f"{sink!r}: not listed in sinks")
        if "." not in sink.partition(":")[2]:
            raise _invalid("attribute_sinks", f"{sink!r}: expected 'module:Class.method'")
    launch_executables = _strings(table.get("launch_executables", []), "launch_executables")
    for executable in launch_executables:
        if "/" in executable or "\\" in executable or any(ch.isspace() for ch in executable):
            raise _invalid("launch_executables", f"{executable!r}: expected an executable base name")
    launch_modules = _strings(table.get("launch_modules", []), "launch_modules")
    for module in launch_modules:
        if not all(part.isidentifier() for part in module.split(".")):
            raise _invalid("launch_modules", f"{module!r}: expected a dotted module name")
    relax = None
    if "relax" in table:
        value = table["relax"]
        if not isinstance(value, dict):
            raise _invalid("relax", "expected a table with env and values")
        _unknown_keys(value, {"env", "values"}, "relax.")
        env = value.get("env")
        if not isinstance(env, str) or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env) is None:
            raise _invalid("relax.env", "expected an environment variable name")
        values = _strings(value.get("values"), "relax.values")
        if not values:
            raise _invalid("relax.values", "expected at least one permitted value")
        relax = Relax(env=env, values=values)
    roots = _strings(table.get("project_roots", ["."]), "project_roots")
    if not roots:
        raise _invalid("project_roots", "expected at least one project root")
    for entry in roots:
        if not (root / entry).is_dir():
            raise _invalid("project_roots", f"{entry!r}: directory does not exist")
    simulation_list = _strings(table.get("simulation_list", []), "simulation_list")
    paths = {key: _project_path(root, table[key], key) if key in table else None
             for key in ("registry", "record")}
    if (paths["registry"] is None) != (paths["record"] is None):
        raise _invalid("registry/record", "must be configured together")
    ceilings = _path_table(table, "ceilings", "path")
    if ceilings is not None:
        ceilings = _project_path(root, ceilings, "ceilings.path")
    directory = _path_table(table, "tier_records", "directory")
    tier_records = (root / Path(directory).expanduser()).resolve() if directory is not None else None
    jobs, launchers, lists, simulation_lists = _selection_config(table, root)
    return AdmissionConfig(
        sinks=sinks, attribute_sinks=attribute_sinks, relax=relax, project_roots=roots, simulation_list=simulation_list,
        registry=paths["registry"], record=paths["record"],
        jobs=jobs, launchers=launchers, hand_kept_lists=lists, simulation_lists=simulation_lists,
        launch_executables=launch_executables, launch_modules=launch_modules,
        ceilings=ceilings, tier_records=tier_records,
    )


def _project_path(root, value, key):
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
        raise _invalid(key, "expected a non-empty project-relative path")
    if not (root / value).resolve().is_relative_to(root.resolve()):
        raise _invalid(key, "path must remain inside the project")
    return value


def _path_table(table, key, field):
    if key not in table:
        return None
    row = table[key]
    if not isinstance(row, dict):
        raise _invalid(key, "expected a table")
    _unknown_keys(row, {field}, f"{key}.")
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise _invalid(f"{key}.{field}", "expected a non-empty path")
    return value


def _selection_config(table: dict, root: Path):
    def tables(key):
        value = table.get(key, [])
        if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
            raise _invalid(key, "expected an array of tables")
        return value

    jobs = []
    for row in tables("jobs"):
        _unknown_keys(row, {"name", "sources", "capabilities"}, "jobs.")
        name = row.get("name")
        if not isinstance(name, str) or not name.strip() or name in {job.name for job in jobs}:
            raise _invalid("jobs.name", "expected a unique non-empty string")
        sources = row.get("sources")
        if not isinstance(sources, list) or not sources:
            raise _invalid("jobs.sources", "expected a non-empty array of tables")
        parsed = []
        for source in sources:
            if not isinstance(source, dict):
                raise _invalid("jobs.sources", "expected a table")
            if "list" in source:
                _unknown_keys(source, {"list", "field"}, "jobs.sources.")
                parsed.append(_list_source(root, source))
                continue
            _unknown_keys(source, {"workflow", "job"}, "jobs.sources.")
            workflow = _project_path(root, source.get("workflow"), "jobs.sources.workflow")
            job = source.get("job")
            if not isinstance(job, str) or not job.strip():
                raise _invalid("jobs.sources.job", "expected a non-empty string")
            parsed.append(Source(workflow, job))
        jobs.append(Job(name, tuple(parsed), _strings(row.get("capabilities", []), "jobs.capabilities")))
    if len(jobs) > 6:
        raise _invalid("jobs", "expected at most six logical jobs")
    launchers = _strings(table.get("launchers", []), "launchers")
    for launcher in launchers:
        _project_path(root, launcher, "launchers")
    def read_declarations(key):
        lists = []
        for row in tables(key):
            _unknown_keys(row, {"path", "format", "field"}, f"{key}.")
            file = _project_path(root, row.get("path"), f"{key}.path")
            format = row.get("format")
            if format not in ("lines", "toml", "python"):
                raise _invalid(f"{key}.format", "expected lines, toml or python")
            field = row.get("field")
            if format != "lines" and (not isinstance(field, str) or not field.strip()):
                raise _invalid(f"{key}.field", "expected a non-empty field name")
            if format == "lines" and field is not None:
                raise _invalid(f"{key}.field", "lines format has no field")
            lists.append(HandKeptList(file, format, field))
        return tuple(lists)

    return tuple(jobs), launchers, read_declarations("hand_kept_lists"), read_declarations("simulation_lists")


def _list_source(root: Path, source: dict) -> ListSource:
    path = _project_path(root, source["list"], "jobs.sources.list")
    field = source.get("field")
    result = ListSource(path, field)
    if result.declaration().format == "lines":
        if field is not None:
            raise _invalid("jobs.sources.field", "a lines list has no field")
    elif not isinstance(field, str) or not field.strip():
        raise _invalid("jobs.sources.field", "expected a non-empty field name")
    return result
