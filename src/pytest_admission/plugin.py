"""pytest entry point for project-configured admission."""

from argparse import SUPPRESS
from fnmatch import fnmatchcase
import json
from uuid import uuid4

import pytest

from pytest_admission.config import AdmissionConfig, read_config
from pytest_admission.refusal import install_refusals
from pytest_admission.walk import ReachWalk
from pytest_admission.contract import RECORD_MODE, check_contracts
from pytest_admission.selection import SOURCE_PREFIX, check_selection, start_sources


ADMISSION_CONFIG = pytest.StashKey[AdmissionConfig]()
CHECK_FAILURES = pytest.StashKey[list[tuple[str, str]]]()
CHECK_MODE = pytest.StashKey[bool]()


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
    if not config.getoption("admission_source") and (
        config.stash.get(CHECK_MODE, False) or config.stash.get(RECORD_MODE, False)
    ):
        _check(config, "selection", start_sources, config, admission)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("admission_source") or not (
        config.stash.get(CHECK_MODE, False) or config.stash.get(RECORD_MODE, False)
    ):
        return
    admission = config.stash[ADMISSION_CONFIG]
    _check(config, "selection", check_selection, config, items, admission)
    walk = ReachWalk(
        tuple((config.rootpath / path).resolve() for path in admission.project_roots),
        admission.sinks,
    )
    records = {}
    refused = []
    for item in items:
        if not isinstance(item, pytest.Function):
            continue
        reach = walk.item(item)
        records[item.nodeid] = reach.as_dict()
        item.user_properties.append(("admission_tier", reach.tier))
        if reach.tier == "simulation-bearing" and not any(
            fnmatchcase(item.nodeid, pattern) for pattern in admission.simulation_list
        ):
            refused.append(item.nodeid)
    directory = config.rootpath / ".pytest_cache" / "admission"
    directory.mkdir(parents=True, exist_ok=True)
    artifact = directory / f"{uuid4().hex}.json"
    artifact.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    if admission.registry is not None:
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


def pytest_sessionfinish(session: pytest.Session) -> None:
    if session.config.getoption("admission_source"):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(SOURCE_PREFIX + json.dumps([item.nodeid for item in session.items]))
