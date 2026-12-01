"""Replace declared launch entry points for the lifetime of a pytest config."""

from functools import wraps
from importlib import import_module
import os
from typing import NoReturn

import pytest

from pytest_admission.config import AdmissionConfig


def _refusing(sink: str, original):
    # Keep global aliases recognisable to the walk while the refusal is armed.
    @wraps(original)
    def refused(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail(f"pytest-admission: refused sink {sink}", pytrace=False)

    return refused


def install_refusals(config: pytest.Config, admission: AdmissionConfig) -> None:
    """Arm before collection, unless the exact configured token permits launches."""
    relax = admission.relax
    if relax is not None and os.environ.get(relax.env) in relax.values:
        return

    # Resolve all targets before modifying any, so a bad declaration cannot leave
    # a partially armed session. Imports are required to locate the actual owner.
    targets = []
    for sink in admission.sinks:
        module, _, qualified = sink.partition(":")
        try:
            owner = import_module(module)
            parts = qualified.split(".")
            for part in parts[:-1]:
                owner = getattr(owner, part)
            original = getattr(owner, parts[-1])
            if not callable(original):
                raise TypeError("target is not callable")
        except (ImportError, AttributeError, TypeError) as exc:
            raise pytest.UsageError(
                f"[tool.pytest-admission] sinks: cannot resolve {sink!r}: {exc}"
            ) from exc
        targets.append((owner, parts[-1], sink, original))

    patches = pytest.MonkeyPatch()
    config.add_cleanup(patches.undo)
    for owner, name, sink, original in targets:
        try:
            patches.setattr(owner, name, _refusing(sink, original))
        except (AttributeError, TypeError) as exc:
            raise pytest.UsageError(
                f"[tool.pytest-admission] sinks: cannot replace {sink!r}: {exc}"
            ) from exc
