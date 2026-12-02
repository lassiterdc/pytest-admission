"""Refuse the launches a declared sink starts, for the lifetime of a pytest config."""

from functools import wraps
import inspect
from importlib import import_module
import ipaddress
import os
from pathlib import PurePath
import re
import shlex
import socket
import subprocess
import sys
from typing import NoReturn

import pytest

from pytest_admission.config import AdmissionConfig

_PYTHON = re.compile(r"python(\d+(\.\d+)*)?(\.exe)?")
_VERSION_QUERIES = (["--version"], ["-version"])
# Names of the sinks currently running, innermost last. A launch is refused only
# while this is non-empty; nothing outside a declared sink's call is refused.
_ACTIVE: list[str] = []


def _base(program: object) -> str:
    return PurePath(os.fsdecode(program)).name


def _resolve(words: list[str]) -> list[str]:
    """Skip a leading `env` and its NAME=value words, as the operating system would."""
    if words and _base(words[0]) == "env":
        index = 1
        while index < len(words) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[index], re.DOTALL):
            index += 1
        return words[index:]
    return words


def _module_of(arguments: list[str]) -> str | None:
    """The module a `python` command line runs with -m, if any."""
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "-m":
            return arguments[index + 1] if index + 1 < len(arguments) else None
        if word.startswith("-m") and len(word) > 2:
            return word[2:]
        if word in ("-W", "-X", "-Q"):
            index += 1
        elif word == "-c" or not word.startswith("-"):
            return None
        index += 1
    return None


def _launch(words: list[str], admission: AdmissionConfig) -> str | None:
    """Name the launch `words` start, or None when they start nothing the project names."""
    words = _resolve(words)
    if not words:
        return None
    base = _base(words[0])
    arguments = words[1:]
    if base in admission.launch_executables and arguments not in _VERSION_QUERIES:
        return base
    if _PYTHON.fullmatch(base) or words[0] == sys.executable:
        module = _module_of(arguments)
        if module is not None:
            for named in admission.launch_modules:
                if module == named or module.startswith(named + "."):
                    return f"{base} -m {named}"
    return None


def _words(command: object, shell: bool) -> list[str] | None:
    """Split a command into words, or None when the program cannot be read."""
    try:
        if isinstance(command, (str, bytes, os.PathLike)):
            text = os.fsdecode(command)
            return shlex.split(text) if shell else [text]
        return [os.fsdecode(word) for word in command]
    except (TypeError, ValueError):
        return None


def _refuse(launch: str) -> NoReturn:
    # The outermost sink is the one the test called; inner sinks are its own helpers.
    pytest.fail(f"pytest-admission: refused launch {launch} in sink {_ACTIVE[0]}", pytrace=False)


def _off_machine(address: object) -> str | None:
    """Name the address when a connect leaves the machine; Unix sockets and loopback stay."""
    if not isinstance(address, tuple) or not address:
        return None
    host = address[0]
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if not isinstance(host, str):
        return None
    if host == "localhost":
        return None
    try:
        if ipaddress.ip_address(host.split("%")[0]).is_loopback:
            return None
    except ValueError:
        pass
    port = address[1] if len(address) > 1 else ""
    return f"connection to {host}:{port}"


def _step(sink: str, call, *args: object, **kwargs: object):
    """Run one resumption of a sink's body with the sink active, and no longer."""
    _ACTIVE.append(sink)
    try:
        return call(*args, **kwargs)
    finally:
        _ACTIVE.pop()


def _generator_guard(sink: str, original):
    @wraps(original)
    def guarded(*args: object, **kwargs: object):
        # The sink is active only while its body executes, never between yields,
        # when the consumer's own code runs.
        body = original(*args, **kwargs)
        try:
            value = _step(sink, body.send, None)
            while True:
                try:
                    sent = yield value
                except GeneratorExit:
                    _step(sink, body.close)
                    raise
                except BaseException as exc:
                    value = _step(sink, body.throw, exc)
                else:
                    value = _step(sink, body.send, sent)
        except StopIteration as stop:
            return stop.value

    return guarded


class _Active:
    """Await `awaitable`, with the sink active only while its body executes.

    Every suspension to the event loop pops the sink, so another task is never
    refused for a sink it did not call.
    """

    def __init__(self, sink: str, awaitable) -> None:
        self.sink = sink
        self.awaitable = awaitable

    def __await__(self):
        iterator = self.awaitable.__await__()
        sent, error = None, None
        while True:
            try:
                if error is not None:
                    yielded = _step(self.sink, iterator.throw, error)
                else:
                    yielded = _step(self.sink, iterator.send, sent)
            except StopIteration as stop:
                return stop.value
            try:
                sent, error = (yield yielded), None
            except GeneratorExit:
                if hasattr(iterator, "close"):
                    _step(self.sink, iterator.close)
                raise
            except BaseException as exc:
                sent, error = None, exc


def _coroutine_guard(sink: str, original):
    @wraps(original)
    async def guarded(*args: object, **kwargs: object):
        return await _Active(sink, original(*args, **kwargs))

    return guarded


def _async_generator_guard(sink: str, original):
    @wraps(original)
    async def guarded(*args: object, **kwargs: object):
        body = original(*args, **kwargs)
        try:
            value = await _Active(sink, body.asend(None))
            while True:
                try:
                    sent = yield value
                except GeneratorExit:
                    await _Active(sink, body.aclose())
                    raise
                except BaseException as exc:
                    value = await _Active(sink, body.athrow(exc))
                else:
                    value = await _Active(sink, body.asend(sent))
        except StopAsyncIteration:
            return

    return guarded


def _guarded(sink: str, original):
    # Keep global aliases recognisable to the walk while the refusal is armed.
    if inspect.isasyncgenfunction(original):
        return _async_generator_guard(sink, original)
    if inspect.iscoroutinefunction(original):
        return _coroutine_guard(sink, original)
    if inspect.isgeneratorfunction(original):
        return _generator_guard(sink, original)

    @wraps(original)
    def guarded(*args: object, **kwargs: object):
        return _step(sink, original, *args, **kwargs)

    return guarded


def _replacement(sink: str, owner: object, name: str, original):
    """Wrap the sink, keeping the descriptor kind it was declared with."""
    raw = inspect.getattr_static(owner, name)
    if isinstance(raw, (staticmethod, classmethod)):
        return type(raw)(_guarded(sink, raw.__func__))
    return _guarded(sink, original)


def _process_start(admission: AdmissionConfig, original, command_of):
    @wraps(original)
    def checked(*args: object, **kwargs: object):
        if _ACTIVE:
            words = command_of(args, kwargs)
            launch = _launch(words, admission) if words else None
            if launch is not None:
                _refuse(launch)
        return original(*args, **kwargs)

    return checked


def _popen_words(args, kwargs):
    # `self` is args[0]; the command is the next positional or `args=`.
    command = args[1] if len(args) > 1 else kwargs.get("args")
    words = _words(command, bool(kwargs.get("shell")))
    executable = kwargs.get("executable")
    if executable is not None and not kwargs.get("shell") and words:
        words = [os.fsdecode(executable), *words[1:]]
    return words


def _exec_words(name: str):
    def words(args, kwargs):
        if not args:
            return None
        path = os.fsdecode(args[0])
        if name.startswith("exec") and name[4] == "l":
            rest = args[1:]
        else:
            rest = args[1] if len(args) > 1 else ()
        return _words([path, *list(rest)[1:]], False)

    return words


def _spawn_words(args, kwargs):
    if len(args) < 2:
        return None
    return _words([os.fsdecode(args[0]), *list(args[1])[1:]], False)


def _system_words(args, kwargs):
    return _words(args[0], True) if args else None


def _connect(original):
    @wraps(original)
    def connect(self, address, *args: object, **kwargs: object):
        if _ACTIVE and (target := _off_machine(address)) is not None:
            _refuse(target)
        return original(self, address, *args, **kwargs)

    return connect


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
            patches.setattr(owner, name, _replacement(sink, owner, name, original))
        except (AttributeError, TypeError) as exc:
            raise pytest.UsageError(
                f"[tool.pytest-admission] sinks: cannot replace {sink!r}: {exc}"
            ) from exc
    if not targets:
        return
    # Launch primitives are patched once, for every sink; each acts only while a
    # declared sink runs. subprocess.run, call, check_call and check_output start
    # their process through Popen.
    patches.setattr(
        subprocess.Popen, "__init__",
        _process_start(admission, subprocess.Popen.__init__, _popen_words),
    )
    for name in ("execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe"):
        if hasattr(os, name):
            patches.setattr(os, name, _process_start(admission, getattr(os, name), _exec_words(name)))
    for name in ("posix_spawn", "posix_spawnp"):
        if hasattr(os, name):
            patches.setattr(os, name, _process_start(admission, getattr(os, name), _spawn_words))
    patches.setattr(os, "system", _process_start(admission, os.system, _system_words))
    patches.setattr(socket.socket, "connect", _connect(socket.socket.connect))
