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
class AdmissionConfig:
    sinks: tuple[str, ...] = ()
    relax: Relax | None = None
    project_roots: tuple[str, ...] = (".",)
    simulation_list: tuple[str, ...] = ()
    registry: str | None = None
    record: str | None = None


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
    _unknown_keys(table, {"sinks", "relax", "project_roots", "simulation_list", "registry", "record"})
    sinks = _strings(table.get("sinks", []), "sinks")
    for sink in sinks:
        module, separator, attribute = sink.partition(":")
        if not separator or not all(
            part.isidentifier() for part in module.split(".") + attribute.split(".")
        ):
            raise _invalid("sinks", f"{sink!r}: expected 'module:qualified.callable'")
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
    paths = {}
    for key in ("registry", "record"):
        value = table.get(key)
        if value is not None:
            if not isinstance(value, str) or not value.strip() or Path(value).is_absolute():
                raise _invalid(key, "expected a non-empty project-relative path")
            if not (root / value).resolve().is_relative_to(root.resolve()):
                raise _invalid(key, "path must remain inside the project")
        paths[key] = value
    if (paths["registry"] is None) != (paths["record"] is None):
        raise _invalid("registry/record", "must be configured together")
    return AdmissionConfig(
        sinks=sinks, relax=relax, project_roots=roots, simulation_list=simulation_list,
        registry=paths["registry"], record=paths["record"],
    )
