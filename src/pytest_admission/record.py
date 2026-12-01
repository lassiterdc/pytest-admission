"""The sole admission-record writer; collection never runs test bodies."""

import argparse
import json
from pathlib import Path

import pytest

from pytest_admission.config import read_config


def parse_record(text: str, label: str) -> dict:
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise pytest.UsageError(f"pytest-admission: record {label}: {exc}") from exc
    if not isinstance(data, dict) or type(data.get("unmarked_tests")) is not int or data["unmarked_tests"] < 0:
        raise pytest.UsageError(f"pytest-admission: record {label}: unmarked_tests must be a non-negative integer")
    gaps = data.get("gaps", [])
    if not isinstance(gaps, list) or not all(isinstance(node, str) for node in gaps):
        raise pytest.UsageError(f"pytest-admission: record {label}: gaps must be a string array")
    return data


def read_record(path: Path) -> dict:
    try:
        return parse_record(path.read_text(encoding="utf-8"), str(path))
    except (OSError, UnicodeError) as exc:
        raise pytest.UsageError(f"pytest-admission: record {path}: {exc}") from exc


class RecordCollection:
    def __init__(self):
        self.items = None
        self.config = None

    def pytest_configure(self, config):
        from pytest_admission.contract import RECORD_MODE
        config.stash[RECORD_MODE] = True
        self.config = config

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, items):
        self.items = list(items)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pytest-admission")
    parser.add_argument("command", choices=["record"])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        admission = read_config(root)
        if admission.registry is None or admission.record is None:
            raise pytest.UsageError("pytest-admission: record requires registry and record configuration")
        collector = RecordCollection()
        # Explicit loading also works from a source checkout with autoload disabled.
        from pytest_admission import plugin
        status = pytest.main(["--collect-only", "-q", "-o", "addopts=", "--rootdir", str(root), str(root)], plugins=[collector, plugin] if not _autoloads_plugin() else [collector])
        if status not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
            return int(status)
        if collector.items is None:
            raise pytest.UsageError("pytest-admission: collection did not complete")
        path = root / admission.record
        previous = read_record(path) if path.exists() else {"gaps": []}
        count = sum(not list(item.iter_markers("contract")) for item in collector.items)
        if "unmarked_tests" in previous and count > previous["unmarked_tests"]:
            raise pytest.UsageError(f"pytest-admission: admission record may only fall: {previous['unmarked_tests']} -> {count}")
        previous["unmarked_tests"] = count
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(previous, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return 0
    except pytest.UsageError as exc:
        print(str(exc))
        return 1


def _autoloads_plugin() -> bool:
    import os
    from importlib.metadata import entry_points
    return not os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD") and any(
        entry.value == "pytest_admission.plugin" for entry in entry_points(group="pytest11")
    )


if __name__ == "__main__":
    raise SystemExit(main())
