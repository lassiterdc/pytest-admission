"""Selection coverage over logical jobs, with committed stage-one gaps."""

from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import entry_points
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from pytest_admission.contract import RECORD_MODE, git
from pytest_admission.hand_kept import missing_entries, read_list
from pytest_admission.record import parse_record
from pytest_admission.workflow_args import source_invocations


SOURCE_PREFIX = "PYTEST_ADMISSION_SOURCE="
SOURCE_COLLECTIONS = pytest.StashKey["SourceCollections"]()
SELECTION_GAPS = pytest.StashKey[set[str]]()


class SourceCollections:
    """One future per resolved invocation, bounded for the session lifetime."""

    def __init__(self, root, admission):
        invocations = {}
        for job in admission.jobs:
            for source in job.sources:
                for invocation in source_invocations(root, source, admission.launchers):
                    key = ((root / invocation.directory).resolve(), invocation.args)
                    invocations.setdefault(key, invocation)
        self.executor = ThreadPoolExecutor(max_workers=os.cpu_count() or 1)
        self.futures = [
            self.executor.submit(collect_source, root, invocation)
            for invocation in invocations.values()
        ]

    def selected(self):
        selected = set()
        for future in self.futures:
            selected.update(future.result())
        return selected

    def close(self):
        # Also join when collection/configuration fails before the item hook.
        self.executor.shutdown(wait=True, cancel_futures=True)


def start_sources(config, admission):
    if admission.jobs:
        collections = SourceCollections(config.rootpath, admission)
        config.stash[SOURCE_COLLECTIONS] = collections
        config.add_cleanup(collections.close)


def collect_source(root: Path, invocation) -> set[str]:
    plugin_name = next((entry.name for entry in entry_points(group="pytest11")
                        if entry.value == "pytest_admission.plugin"), "pytest_admission.plugin")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *invocation.args, "--collect-only",
         "--admission-source", "-p", plugin_name, "--rootdir", str(root)],
        cwd=root / invocation.directory, capture_output=True, text=True,
    )
    if result.returncode not in (0, 5):
        raise pytest.UsageError(
            "pytest-admission: source collection failed: " + " ".join(invocation.args)
            + "\n" + result.stdout + result.stderr
        )
    messages = [line[len(SOURCE_PREFIX):] for line in result.stdout.splitlines() if line.startswith(SOURCE_PREFIX)]
    if len(messages) != 1:
        raise pytest.UsageError("pytest-admission: source collection returned no unique item inventory")
    return set(json.loads(messages[0]))


def committed_gaps(root: Path, record: str | None) -> set[str]:
    if record is None:
        raise pytest.UsageError("pytest-admission: jobs require an admission record")
    top = Path(git(root, "rev-parse", "--show-toplevel").strip())
    relative = (root / record).resolve().relative_to(top).as_posix()
    try:
        text = git(top, "show", f"HEAD:{relative}")
    except pytest.UsageError as exc:
        raise pytest.UsageError(
            "pytest-admission: no committed admission record; run pytest-admission record and commit it"
        ) from exc
    return set(parse_record(text, relative).get("gaps", []))


def check_selection(config: pytest.Config, items: list[pytest.Item], admission) -> None:
    root = config.rootpath
    nodeids = {item.nodeid for item in items}
    errors = []
    capabilities = {cap for job in admission.jobs for cap in job.capabilities}
    for item in items:
        for mark in item.iter_markers():
            if mark.name == "skip":
                errors.append(f"unconditional skip: {item.nodeid}")
            elif mark.name == "skipif":
                conditions = (mark.kwargs["condition"],) if "condition" in mark.kwargs else mark.args
                capability = mark.kwargs.get("capability")
                if capability is not None:
                    if not isinstance(capability, str) or capability not in capabilities:
                        errors.append(f"capability skip has no configured provider ({capability!r}): {item.nodeid}")
                if not conditions:
                    errors.append(f"unconditional skip: {item.nodeid}")
    for declaration in admission.hand_kept_lists:
        errors.extend(f"hand-kept list {declaration.path} entry names no item: {entry}"
                      for entry in missing_entries(read_list(root, declaration), nodeids))
    if admission.jobs:
        collections = config.stash.get(SOURCE_COLLECTIONS, None)
        # A configure-time argument error was already reported by the command.
        if collections is None:
            if errors:
                raise pytest.UsageError("pytest-admission: selection admission:\n" + "\n".join(errors))
            return
        selected = collections.selected()
        gaps = nodeids - selected
        config.stash[SELECTION_GAPS] = gaps
        if not config.stash.get(RECORD_MODE, False):
            stage = 2 if len(admission.jobs) == 6 else 1
            previous = committed_gaps(root, admission.record)
            refused = gaps if stage == 2 else gaps - previous
            errors.extend(f"selection stage {stage}: no configured source selects {node}" for node in sorted(refused))
    if errors:
        raise pytest.UsageError("pytest-admission: selection admission:\n" + "\n".join(errors))
