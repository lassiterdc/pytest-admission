"""Contract membership and the committed, downward-only unmarked ratchet."""

import ast
import inspect
from pathlib import Path
import re
import subprocess
import tomllib

import pytest

from pytest_admission.record import read_record


RECORD_MODE = pytest.StashKey[bool]()


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode:
        raise pytest.UsageError(f"pytest-admission: git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def registry_names(path: Path) -> set[str]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise pytest.UsageError(f"pytest-admission: registry {path}: {exc}") from exc
    contracts = data.get("contracts", {})
    if set(data) - {"contracts"} or not isinstance(contracts, (dict, list)):
        raise pytest.UsageError("pytest-admission: registry expects a contracts table or string array")
    names = list(contracts)
    if not all(isinstance(name, str) and name.strip() for name in names) or len(set(names)) != len(names):
        raise pytest.UsageError("pytest-admission: registry contract names must be unique non-empty strings")
    return set(names)


def changed_lines(root: Path, base: str) -> dict[Path, set[int]]:
    # Git lists toplevel-relative names; pathspecs must use that same root.
    # Disabling rename detection makes a moved test a new definition.
    top = Path(git(root, "rev-parse", "--show-toplevel").strip())
    paths = git(top, "diff", "--no-renames", "--name-only", "-z",
                "--diff-filter=AM", f"{base}...HEAD").split("\0")
    result = {}
    ancestor = git(top, "merge-base", base, "HEAD").strip()
    for name in filter(None, paths):
        if not name.endswith(".py"):
            continue
        diff = git(top, "diff", "--no-renames", "--no-ext-diff", "--no-color",
                   "--unified=0", f"{base}...HEAD", "--", name)
        lines = set()
        for start, count in re.findall(
            r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE
        ):
            first = int(start)
            length = int(count) if count else 1
            lines.update(range(first, first + length))
        deletions = re.findall(
            r"^@@ -(\d+)(?:,(\d+))? \+\d+,0 @@", diff, re.MULTILINE
        )
        if deletions:
            previous = _definitions(git(top, "show", f"{ancestor}:{name}"))
            current = _definitions((top / name).read_text(encoding="utf-8"))
            for old_start, old_count in deletions:
                deleted = range(int(old_start), int(old_start) + int(old_count or 1))
                for identity, span in previous.items():
                    if identity in current and set(deleted).intersection(span):
                        lines.add(current[identity].start)
        result[(top / name).resolve()] = lines
    return result


def _definitions(source: str) -> dict[tuple[str, ...], range]:
    definitions = {}

    def visit(nodes, parents=()):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                identity = parents + (node.name,)
                if not isinstance(node, ast.ClassDef):
                    start = min([node.lineno, *(mark.lineno for mark in node.decorator_list)])
                    definitions[identity] = range(start, node.end_lineno + 1)
                visit(node.body, identity)

    visit(ast.parse(source).body)
    return definitions


def definition_span(item: pytest.Function) -> tuple[Path, range]:
    try:
        func = inspect.unwrap(item.obj)
        source, first = inspect.getsourcelines(func)
        path = Path(inspect.getsourcefile(func)).resolve()
    except (OSError, TypeError) as exc:
        raise pytest.UsageError(f"pytest-admission: cannot locate definition of {item.nodeid}: {exc}") from exc
    return path, range(first, first + len(source))


def check_contracts(config: pytest.Config, items: list[pytest.Item], admission) -> int:
    names = registry_names(config.rootpath / admission.registry)
    used = set()
    unmarked = []
    errors = []
    for item in items:
        marks = list(item.iter_markers("contract"))
        if not marks:
            unmarked.append(item)
            continue
        if len(marks) != 1:
            errors.append(f"multiple contracts: {item.nodeid}")
        for mark in marks:
            if len(mark.args) != 1 or mark.kwargs or not isinstance(mark.args[0], str):
                errors.append(f"invalid contract marker: {item.nodeid}")
            elif mark.args[0] not in names:
                errors.append(f"unregistered contract {mark.args[0]!r}: {item.nodeid}")
            else:
                used.add(mark.args[0])
    errors.extend(f"contract has no item: {name}" for name in sorted(names - used))
    count = len(unmarked)
    if not config.stash.get(RECORD_MODE, False):
        record_path = config.rootpath / admission.record
        record = read_record(record_path)
        recorded = record["unmarked_tests"]
        if count != recorded:
            errors.append(f"unmarked count {count} differs from admission record {recorded}; lower it with pytest-admission record" )
        base = config.getoption("admission_base")
        changes = changed_lines(config.rootpath, base)
        for item in unmarked:
            if isinstance(item, pytest.Function):
                path, span = definition_span(item)
                if changes.get(path, set()).intersection(span):
                    errors.append(f"changed test has no contract: {item.nodeid}")
        top = Path(git(config.rootpath, "rev-parse", "--show-toplevel").strip())
        relative = record_path.resolve().relative_to(top).as_posix()
        ancestor = git(config.rootpath, "merge-base", base, "HEAD").strip()
        exists = subprocess.run(["git", "-C", str(top), "cat-file", "-e", f"{ancestor}:{relative}"], capture_output=True)
        if exists.returncode == 0:
            from pytest_admission.record import parse_record
            previous = parse_record(git(top, "show", f"{ancestor}:{relative}"), relative)
            if recorded > previous["unmarked_tests"]:
                errors.append(f"admission record may only fall: {previous['unmarked_tests']} -> {recorded}")
    if errors:
        raise pytest.UsageError("pytest-admission: contract admission:\n" + "\n".join(errors))
    return count
