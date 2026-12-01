"""pytest entry point for project-configured admission."""

from fnmatch import fnmatchcase
import json
from uuid import uuid4

import pytest

from pytest_admission.config import AdmissionConfig, read_config
from pytest_admission.refusal import install_refusals
from pytest_admission.walk import ReachWalk


ADMISSION_CONFIG = pytest.StashKey[AdmissionConfig]()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    admission = read_config(config.rootpath)
    config.stash[ADMISSION_CONFIG] = admission
    install_refusals(config, admission)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    admission = config.stash[ADMISSION_CONFIG]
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
    if refused:
        raise pytest.UsageError(
            "pytest-admission: simulation_list missing simulation-bearing tests:\n"
            + "\n".join(refused)
            + f"\nreach artifact: {artifact}"
        )
