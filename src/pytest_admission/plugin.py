"""pytest entry point for project-configured admission."""

from argparse import SUPPRESS
from fnmatch import fnmatchcase
import json
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

from pytest_admission.config import AdmissionConfig, read_config
from pytest_admission.refusal import install_refusals
from pytest_admission.walk import ReachWalk
from pytest_admission.contract import RECORD_MODE, check_contracts, git
from pytest_admission.hand_kept import read_list
from pytest_admission.record import RISE_RULING, parse_record, read_record
from pytest_admission.selection import SOURCE_PREFIX, check_selection, record_job_map, start_sources
from pytest_admission.timing import check_outcomes, start_outcome_sources, start_recorder


ADMISSION_CONFIG = pytest.StashKey[AdmissionConfig]()
CHECK_FAILURES = pytest.StashKey[list[tuple[str, str]]]()
CHECK_MODE = pytest.StashKey[bool]()
SEED_MODE = pytest.StashKey[bool]()
JOBS_MODE = pytest.StashKey[bool]()
REACH_RECORDS = pytest.StashKey[dict]()
SIMULATION_ENTRIES = pytest.StashKey[list[str]]()
RISE_NOTICE = pytest.StashKey[str]()


def _check(config, arm, callback, *args):
    """Aggregate only for the command; normal pytest retains fail-fast errors."""
    try:
        callback(*args)
    except pytest.UsageError as exc:
        failures = config.stash.get(CHECK_FAILURES, None)
        if failures is None:
            raise
        failures.append((arm, str(exc)))


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("admission").addoption(
        "--base", dest="admission_base", default="HEAD",
        help="Git revision whose merge-base with HEAD defines changed tests.",
    )
    parser.getgroup("admission").addoption(
        "--admission-source", action="store_true", help=SUPPRESS,
    )


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    admission = read_config(config.rootpath)
    config.stash[ADMISSION_CONFIG] = admission
    install_refusals(config, admission)
    config.addinivalue_line("markers", "contract(name): registered test contract")
    start_recorder(config, admission)
    if config.stash.get(JOBS_MODE, False) and not config.getoption("admission_source"):
        _check(config, "selection", start_sources, config, admission)
    elif not config.getoption("admission_source") and (
        config.stash.get(CHECK_MODE, False) or config.stash.get(RECORD_MODE, False)
    ):
        start = (start_outcome_sources if admission.tier_records is not None and admission.jobs
                 and config.stash.get(CHECK_MODE, False) else start_sources)
        _check(config, "selection", start, config, admission)


def simulation_entries(config, items, admission):
    entries = []
    nodeids = {item.nodeid for item in items}
    errors = []
    for declaration in admission.simulation_lists:
        listed = read_list(config.rootpath, declaration)
        entries.extend(listed)
        errors.extend(
            f"simulation list {declaration.path} entry names no item: {entry}"
            for entry in listed if entry not in nodeids
        )
    config.stash[SIMULATION_ENTRIES] = entries
    if admission.record is not None and not config.stash.get(RECORD_MODE, False):
        path = config.rootpath / admission.record
        recorded = read_record(path).get("simulation_listed", 0)
        if len(entries) != recorded:
            errors.append(
                f"simulation_listed count {len(entries)} differs from admission record {recorded}; "
                "lower it with pytest-admission record"
            )
        top = Path(git(config.rootpath, "rev-parse", "--show-toplevel").strip())
        relative = path.resolve().relative_to(top).as_posix()
        base = config.getoption("admission_base")
        ancestor = git(config.rootpath, "merge-base", base, "HEAD").strip()
        exists = subprocess.run(
            ["git", "-C", str(top), "cat-file", "-e", f"{ancestor}:{relative}"], capture_output=True
        )
        if exists.returncode == 0:
            previous = parse_record(git(top, "show", f"{ancestor}:{relative}"), relative)
            if "simulation_listed" in previous and recorded > previous["simulation_listed"]:
                ruling = read_record(path).get(RISE_RULING)
                if isinstance(ruling, str) and ruling.strip() and ruling != previous.get(RISE_RULING):
                    config.stash[RISE_NOTICE] = (
                        f"simulation_listed rises {previous['simulation_listed']} -> {recorded} "
                        f"under ruling: {ruling}"
                    )
                else:
                    errors.append(
                        f"simulation_listed admission record may only fall: "
                        f"{previous['simulation_listed']} -> {recorded}"
                    )
    if errors:
        raise pytest.UsageError("pytest-admission: simulation admission:\n" + "\n".join(errors))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.stash.get(JOBS_MODE, False) and not config.getoption("admission_source"):
        _check(config, "selection", record_job_map, config, items, config.stash[ADMISSION_CONFIG])
        return
    seed = config.stash.get(SEED_MODE, False)
    if config.getoption("admission_source") or not (
        config.stash.get(CHECK_MODE, False) or config.stash.get(RECORD_MODE, False) or seed
    ):
        return
    admission = config.stash[ADMISSION_CONFIG]
    if not seed:
        _check(config, "selection", check_selection, config, items, admission)
        if admission.jobs and admission.tier_records is not None and config.stash.get(CHECK_MODE, False):
            _check(config, "outcomes", check_outcomes, config, items, admission)
        _check(config, "simulation", simulation_entries, config, items, admission)
    admitted = set(config.stash.get(SIMULATION_ENTRIES, []))
    walk = ReachWalk(
        tuple((config.rootpath / path).resolve() for path in admission.project_roots),
        admission.sinks,
        admission.attribute_sinks,
    )
    records = {}
    refused = []
    for item in items:
        if not isinstance(item, pytest.Function):
            continue
        reach = walk.item(item)
        records[item.nodeid] = reach.as_dict()
        item.user_properties.append(("admission_tier", reach.tier))
        if not seed and reach.tier == "simulation-bearing" and item.nodeid not in admitted and not any(
            fnmatchcase(item.nodeid, pattern) for pattern in admission.simulation_list
        ):
            refused.append(item.nodeid)
    directory = config.rootpath / ".pytest_cache" / "admission"
    directory.mkdir(parents=True, exist_ok=True)
    artifact = directory / f"{uuid4().hex}.json"
    artifact.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    config.stash[REACH_RECORDS] = records
    if not seed and admission.registry is not None:
        _check(config, "contract", check_contracts, config, items, admission)
    if refused:
        error = (
            "pytest-admission: simulation_list missing simulation-bearing tests:\n"
            + "\n".join(refused)
            + f"\nreach artifact: {artifact}"
        )
        failures = config.stash.get(CHECK_FAILURES, None)
        if failures is None:
            raise pytest.UsageError(error)
        failures.append(("simulation", error))


def pytest_report_collectionfinish(config: pytest.Config) -> list[str]:
    notice = config.stash.get(RISE_NOTICE, None)
    return [f"pytest-admission: {notice}"] if notice else []


def pytest_sessionfinish(session: pytest.Session) -> None:
    if session.config.getoption("admission_source"):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(SOURCE_PREFIX + json.dumps([item.nodeid for item in session.items]))
