"""Read declared node lists without importing or executing Python files."""

import ast
from pathlib import Path
import tomllib

import pytest

from pytest_admission.config import HandKeptList


def read_list(root: Path, declaration: HandKeptList) -> tuple[str, ...]:
    path = root / declaration.path
    try:
        text = path.read_text(encoding="utf-8")
        if declaration.format == "lines":
            value = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        elif declaration.format == "toml":
            value = _toml_field(tomllib.loads(text), declaration.field.split("."))
        else:
            tree = ast.parse(text, filename=str(path))
            assignments = []
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    if any(isinstance(target, ast.Name) and target.id == declaration.field for target in node.targets):
                        assignments.append(node.value)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == declaration.field:
                    assignments.append(node.value)
            if len(assignments) != 1 or not isinstance(assignments[0], (ast.List, ast.Tuple)):
                raise ValueError("field must be one module-level literal tuple or list")
            value = ast.literal_eval(assignments[0])
        if not isinstance(value, (list, tuple)) or not all(isinstance(entry, str) and entry.strip() for entry in value):
            raise ValueError("expected an array of non-empty node IDs")
        return tuple(value)
    except (OSError, UnicodeError, ValueError, SyntaxError, KeyError, TypeError) as exc:
        raise pytest.UsageError(f"pytest-admission: hand-kept list {path}: {exc}") from exc


def _toml_field(value, keys: list[str]):
    """Project a dotted field through tables and arrays of tables."""
    if not keys:
        return value
    if isinstance(value, list):
        if not all(isinstance(entry, dict) for entry in value):
            raise ValueError("field must traverse an array of tables")
        return [_toml_field(entry, keys) for entry in value]
    if not isinstance(value, dict):
        raise ValueError("field must traverse a table")
    return _toml_field(value[keys[0]], keys[1:])


def missing_entries(entries, nodeids: set[str]) -> list[str]:
    """An exact node or a pytest parent selector must resolve to an item."""
    return [entry for entry in entries if not any(
        node == entry or node.startswith(entry + "::") or node.startswith(entry + "[")
        for node in nodeids
    )]


def resolve_entries(entries, nodeids) -> set[str]:
    """The nodes an exact node ID or pytest parent selector entry selects."""
    wanted = set(entries)
    selected = set()
    for node in nodeids:
        cuts = [index for index in range(len(node)) if node.startswith("::", index) or node[index] == "["]
        if node in wanted or any(node[:index] in wanted for index in cuts):
            selected.add(node)
    return selected
