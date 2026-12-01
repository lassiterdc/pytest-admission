"""pytest entry point for project-configured admission."""

import pytest

from pytest_admission.config import AdmissionConfig, read_config
from pytest_admission.refusal import install_refusals


ADMISSION_CONFIG = pytest.StashKey[AdmissionConfig]()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    admission = read_config(config.rootpath)
    config.stash[ADMISSION_CONFIG] = admission
    install_refusals(config, admission)
