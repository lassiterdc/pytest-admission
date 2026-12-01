"""Extract literal pytest command arguments; never execute workflow shell."""

from dataclasses import dataclass
from pathlib import Path
import re
import shlex

import pytest
import yaml

from pytest_admission.config import Source

# Match quoted/escaped text intact; only the named arm is an unquoted fd prefix.
_FD_PREFIX = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|(?P<fd>(?<![^\s;&|])[0-9]+)(?=[<>])""")



@dataclass(frozen=True)
class Invocation:
    args: tuple[str, ...]
    directory: str = "."


def source_invocations(root: Path, source: Source, launchers: tuple[str, ...]) -> tuple[Invocation, ...]:
    label = f"{source.workflow}:{source.job}"
    try:
        workflow = yaml.safe_load((root / source.workflow).read_text(encoding="utf-8"))
        job = workflow["jobs"][source.job]
        defaults = workflow.get("defaults", {}).get("run", {})
        defaults = defaults | job.get("defaults", {}).get("run", {})
        invocations = []
        for step in job.get("steps", []):
            if "run" not in step:
                continue
            directory = step.get("working-directory", defaults.get("working-directory", "."))
            for line in step["run"].replace("\\\n", " ").splitlines():
                # Remove fd prefixes before shlex loses operator adjacency.
                line = _FD_PREFIX.sub(lambda match: "" if match.group("fd") else match.group(), line)
                # Shell control operators delimit commands, including uv's prefix.
                lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|<>")
                lexer.whitespace_split = True
                command = []
                for token in [*lexer, ";"]:
                    if token and all(char in ";&|<>" for char in token):
                        if command:
                            if command[0] == "cd" and len(command) == 2:
                                directory = str(Path(directory) / command[1])
                            else:
                                args = _pytest_args(command, launchers)
                                if args is not None:
                                    if any("$" in arg or "`" in arg for arg in args):
                                        raise ValueError("pytest arguments must be literal (unresolved shell/workflow expression)")
                                    location = (root / directory).resolve()
                                    if not location.is_relative_to(root.resolve()):
                                        raise ValueError("working-directory must remain inside the project")
                                    invocations.append(Invocation(tuple(args), directory))
                        command = []
                    else:
                        command.append(token)
        if not invocations:
            raise ValueError("source has no pytest command or configured launcher")
        return tuple(invocations)
    except (OSError, UnicodeError, yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError) as exc:
        raise pytest.UsageError(f"pytest-admission: workflow source {label}: {exc}") from exc


def _pytest_args(command: list[str], launchers: tuple[str, ...]) -> list[str] | None:
    for index, token in enumerate(command):
        if token.removeprefix("./") in launchers:
            suffix = command[index + 1:]
            if "--" not in suffix:
                raise ValueError("configured launcher requires a -- separator")
            return suffix[suffix.index("--") + 1:]
        if token == "pytest" or Path(token).name in ("pytest", "pytest.exe"):
            return command[index + 1:]
    return None
