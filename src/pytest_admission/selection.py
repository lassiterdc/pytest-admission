"""Selection coverage over logical jobs, with committed stage-one gaps."""

from importlib.metadata import entry_points
import json
from pathlib import Path
import subprocess
import sys

import pytest

from pytest_admission.contract import git
from pytest_admission.hand_kept import missing_entries, read_list
from pytest_admission.record import parse_record
from pytest_admission.workflow_args import source_invocations


SOURCE_PREFIX = "PYTEST_ADMISSION_SOURCE="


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
    return set(parse_record(git(top, "show", f"HEAD:{relative}"), relative).get("gaps", []))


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
                elif not conditions or any(condition is True for condition in conditions):
                    errors.append(f"unconditional skip: {item.nodeid}")
    for declaration in admission.hand_kept_lists:
        errors.extend(f"hand-kept list {declaration.path} entry names no item: {entry}"
                      for entry in missing_entries(read_list(root, declaration), nodeids))
    if admission.jobs:
        selected = set()
        for job in admission.jobs:
            job_nodes = set()
            for source in job.sources:
                for invocation in source_invocations(root, source, admission.launchers):
                    job_nodes.update(collect_source(root, invocation))
            selected.update(job_nodes)
        gaps = nodeids - selected
        stage = 2 if len(admission.jobs) == 6 else 1
        refused = gaps if stage == 2 else gaps - committed_gaps(root, admission.record)
        errors.extend(f"selection stage {stage}: no configured source selects {node}" for node in sorted(refused))
    if errors:
        raise pytest.UsageError("pytest-admission: selection admission:\n" + "\n".join(errors))
