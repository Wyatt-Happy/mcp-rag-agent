"""Small, auditable subprocess boundary for local parser contract tests.

This module deliberately does not claim a kernel sandbox.  The trusted worker
can use it to run an already reviewed executable with a bounded wall clock and
bounded captured output.  Linux namespaces/cgroups, seccomp, network policy,
and low-privilege identities remain deployment controls outside this module.
"""
from __future__ import annotations

import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from operations.disk_space import VolumeWriteBudget, DiskSpaceError


class SandboxExecutionError(ValueError):
    """An invalid local parser execution request."""


# These variables carry the execution boundary itself.  Allowing a parser
# command to replace them would turn the local contract into an arbitrary
# environment launcher (and could point temporary writes back at a shared
# directory).  Callers may still supply parser-specific, non-secret values.
_BOUNDARY_ENV_KEYS = frozenset({
    'PATH', 'PYTHONIOENCODING', 'TMP', 'TEMP', 'TMPDIR', 'NLTK_DATA',
    'HOME', 'XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME',
    'MCP_RAG_SANDBOX_NETWORK', 'MCP_RAG_SANDBOX_INPUT',
    'MCP_RAG_SANDBOX_OUTPUT',
    'SYSTEMROOT', 'WINDIR',
})
_EXECUTION_OVERRIDE_ENV_KEYS = frozenset({
    'LD_PRELOAD', 'LD_LIBRARY_PATH', 'PYTHONHOME', 'PYTHONPATH',
    'PYTHONINSPECT', 'PYTHONSTARTUP', 'NODE_OPTIONS', 'RUBYOPT',
    'PERL5OPT', 'GCONV_PATH',
})


def _output_size(staging):
    size = 0
    entries = 0
    for directory, names, files in os.walk(staging, followlinks=False):
        entries += len(names) + len(files)
        if entries > 5000:
            raise OSError('sandbox_output_entries')
        for name in names + files:
            candidate = Path(directory) / name
            try:
                status = candidate.lstat()
            except FileNotFoundError:
                # Parser libraries may delete temporary files after walk lists
                # them. Their disappearance is not an output-budget failure.
                continue
            if (stat.S_ISLNK(status.st_mode) or getattr(status, 'st_file_attributes', 0)
                    & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
                raise OSError('sandbox_output_link')
            if name in files:
                if not stat.S_ISREG(status.st_mode):
                    raise OSError('sandbox_output_special_file')
                size += status.st_size
    return size


@dataclass(frozen=True)
class SandboxCommandResult:
    """Bounded result returned after the child is fully reaped."""

    returncode: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    output_limited: bool = False
    cancelled: bool = False


def _validate_path(path, *, directory=False):
    if not isinstance(path, (str, os.PathLike)):
        raise SandboxExecutionError('invalid_sandbox_path')
    raw = Path(path)
    try:
        status = raw.lstat()
    except FileNotFoundError:
        if not directory:
            raise SandboxExecutionError('sandbox_input_unavailable')
        try:
            raw.mkdir(parents=True, exist_ok=True)
            status = raw.lstat()
        except OSError as error:
            raise SandboxExecutionError('invalid_sandbox_path') from error
    link = (stat.S_ISLNK(status.st_mode) or getattr(status, 'st_file_attributes', 0)
            & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))
    if link:
        raise SandboxExecutionError('sandbox_output_link' if directory else 'sandbox_input_link')
    if directory:
        if not stat.S_ISDIR(status.st_mode):
            raise SandboxExecutionError('sandbox_output_directory')
    else:
        if not stat.S_ISREG(status.st_mode):
            raise SandboxExecutionError('sandbox_input_special_file')
        # A hard link gives another directory entry control over the bytes
        # after this check.  Parser inputs are private snapshots and must have
        # one link, just like the output tree rejects links and reparse points.
        if getattr(status, 'st_nlink', 1) != 1:
            raise SandboxExecutionError('sandbox_input_link')
    return raw.resolve()


def _terminate_process(proc):
    """Terminate the process group where the host permits it, then reap it."""
    if proc.poll() is not None:
        return
    try:
        if os.name == 'nt':
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError, AttributeError):
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        try:
            if os.name != 'nt':
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=2, check=False)
                if proc.poll() is None:
                    proc.kill()
        except (OSError, ProcessLookupError, subprocess.TimeoutExpired):
            proc.kill()
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            # The caller still receives a non-success result; the process
            # cannot be considered released until the host reaps it.
            pass


def _write_child_input(stream, data):
    try:
        stream.write(data)
        stream.close()
    except (OSError, ValueError):
        pass  # The supervised process may have exited or been cancelled.


def run_bounded_command(command, *, input_path, output_dir, limits=None,
                        timeout_seconds=None, env=None, allowed=None, space_budget=None,
                        trusted_mineru=False, stdin_data=None):
    """Run one reviewed command with bounded output and deterministic cleanup.

    ``input_path`` and ``output_dir`` are passed as explicit environment
    metadata only; the function cannot enforce read-only mounts.  A caller
    must validate the child-produced files before publishing them.
    """
    if (not isinstance(command, (list, tuple)) or not command
            or any(not isinstance(item, str) or not item or '\x00' in item
                   for item in command)):
        raise SandboxExecutionError('invalid_sandbox_command')
    if (type(trusted_mineru) is not bool
            or stdin_data is not None and (
                not trusted_mineru or type(stdin_data) is not bytes or not 0 < len(stdin_data) <= 8192)
            or trusted_mineru and (len(command) != 4 or list(command[:3]) != [
                sys.executable, '-I', str(Path(__file__).with_name('mineru_sdk_child.py'))])):
        raise SandboxExecutionError('invalid_sandbox_command')
    source = _validate_path(input_path)
    staging = _validate_path(output_dir, directory=True)
    if limits is not None and not isinstance(limits, dict):
        raise SandboxExecutionError('invalid_sandbox_limits')
    limits = dict(limits or {})
    # ``0`` is an explicit invalid timeout, not a request to silently fall
    # back to the default.  This distinction prevents an unbounded caller
    # configuration from accidentally receiving the larger default budget.
    timeout = (timeout_seconds if timeout_seconds is not None
               else limits.get('wall_seconds', 300))
    output_limit = limits.get('output_bytes', 2 * 1024 * 1024 * 1024)
    if type(timeout) is not int or timeout < 1 or type(output_limit) is not int or output_limit < 1:
        raise SandboxExecutionError('invalid_sandbox_limits')
    # Large binary products stay on disk. Bound captured JSON and diagnostics
    # separately so a larger work directory never enlarges the parent decoder.
    capture_limit = limits.get('capture_bytes', output_limit)
    if type(capture_limit) is not int or not 1 <= capture_limit <= output_limit:
        raise SandboxExecutionError('invalid_sandbox_limits')
    if env is not None and (not isinstance(env, dict)
                            or any(not isinstance(key, str) or not isinstance(value, str)
                                   for key, value in env.items())):
        raise SandboxExecutionError('invalid_sandbox_environment')
    if allowed is not None and not callable(allowed):
        raise SandboxExecutionError('invalid_sandbox_cancellation')
    blocked = ('PASSWORD', 'SECRET', 'TOKEN', 'PRIVATE_KEY', 'CREDENTIAL')
    if env and any(any(part in key.upper() for part in blocked) for key in env):
        raise SandboxExecutionError('sandbox_credentials_forbidden')
    if env and any(key.upper() in _BOUNDARY_ENV_KEYS for key in env):
        raise SandboxExecutionError('sandbox_boundary_override_forbidden')
    if env and any(key.upper() in _EXECUTION_OVERRIDE_ENV_KEYS for key in env):
        raise SandboxExecutionError('sandbox_execution_override_forbidden')

    child_env = {
        'PATH': os.environ.get('PATH', ''),
        'PYTHONIOENCODING': 'utf-8',
        'MCP_RAG_SANDBOX_NETWORK': ('official-mineru-trusted-worker' if trusted_mineru
                                  else 'disabled-contract'),
        'MCP_RAG_SANDBOX_INPUT': str(source),
        'MCP_RAG_SANDBOX_OUTPUT': str(staging),
        # Keep common temp writes inside the task-owned staging directory.
        'TMP': str(staging), 'TEMP': str(staging), 'TMPDIR': str(staging),
        'HOME': str(staging), 'XDG_CACHE_HOME': str(staging / 'cache'),
        'XDG_DATA_HOME': str(staging / 'data'), 'XDG_CONFIG_HOME': str(staging / 'config'),
        'NLTK_DATA': str(staging),
    }
    if os.name == 'nt':
        # Winsock imports require the Windows runtime location even when the
        # parser never opens a socket. This is platform metadata, not a secret.
        for key in ('SystemRoot', 'WINDIR'):
            if os.environ.get(key):
                child_env[key] = os.environ[key]
    child_env.update(env or {})
    stdout_path = None
    stderr_path = None
    started = time.monotonic()
    proc = None
    stdin_writer = None
    timed_out = False
    output_limited = False
    cancelled = False
    checked_at = 0
    owned_budget = None
    if allowed is not None:
        try:
            permitted = allowed() is True
        except DiskSpaceError:
            raise
        except Exception:
            permitted = False
        if not permitted:
            return SandboxCommandResult(-1, '', '', 0, cancelled=True)
    try:
        budget = space_budget
        if budget is None:
            owned_budget = VolumeWriteBudget(staging, output_limit)
            budget = owned_budget.__enter__()
        if staging.stat().st_dev != budget.volume:
            raise DiskSpaceError('disk_space_unavailable')
        with tempfile.NamedTemporaryFile(prefix='.sandbox-out-', dir=staging,
                                         delete=False) as stdout_file, \
                tempfile.NamedTemporaryFile(prefix='.sandbox-err-', dir=staging,
                                            delete=False) as stderr_file:
            stdout_path = Path(stdout_file.name)
            stderr_path = Path(stderr_file.name)
            def capture_exceeded():
                return (os.fstat(stdout_file.fileno()).st_size
                        + os.fstat(stderr_file.fileno()).st_size > capture_limit)
            baseline = budget.used
            budget.check(observed=baseline + _output_size(staging))
            creationflags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) \
                if os.name == 'nt' else 0
            proc = subprocess.Popen(
                list(command), stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                stdout=stdout_file, stderr=stderr_file, cwd=str(staging),
                env=child_env, close_fds=True,
                **({'pass_fds': budget.child_pass_fds()} if os.name != 'nt' else {}),
                creationflags=creationflags, start_new_session=(os.name != 'nt'))
            if stdin_data is not None:
                stdin_writer = threading.Thread(
                    target=_write_child_input, args=(proc.stdin, stdin_data), daemon=True)
                stdin_writer.start()
            while proc.poll() is None:
                observed_at = time.monotonic()
                if allowed is not None and observed_at - checked_at >= .1:
                    checked_at = observed_at
                    try:
                        permitted = allowed() is True
                    except DiskSpaceError:
                        raise
                    except Exception:
                        permitted = False
                    if not permitted:
                        cancelled = True
                        _terminate_process(proc)
                        break
                if time.monotonic() - started > timeout:
                    timed_out = True
                    _terminate_process(proc)
                    break
                try:
                    size = _output_size(staging)
                except OSError:
                    size = output_limit + 1
                if size > output_limit or capture_exceeded():
                    output_limited = True
                    _terminate_process(proc)
                    break
                budget.check(observed=baseline + size)
                time.sleep(0.01)
            if proc.poll() is None:
                _terminate_process(proc)
            returncode = proc.wait(timeout=2)
            try:
                size = _output_size(staging)
                if size > output_limit or capture_exceeded():
                    output_limited = True
                else:
                    budget.check(observed=baseline + size)
            except OSError:
                output_limited = True
            # Read the original capture handles. The child may replace a
            # pathname; reopening it could follow a link outside its output.
            stdout_file.seek(0)
            stdout = stdout_file.read(capture_limit)
            stderr_file.seek(0)
            stderr = stderr_file.read(max(0, capture_limit - len(stdout)))
        stdout = stdout.decode(encoding='utf-8', errors='replace')
        stderr = stderr.decode(encoding='utf-8', errors='replace')
    except FileNotFoundError as error:
        raise SandboxExecutionError('sandbox_executable_unavailable') from error
    finally:
        try:
            if proc is not None and proc.poll() is None:
                _terminate_process(proc)
            if stdin_writer is not None:
                stdin_writer.join(timeout=.2)
            for path in (stdout_path, stderr_path):
                if path is not None:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
        finally:
            if owned_budget is not None:
                owned_budget.close()
    return SandboxCommandResult(
        returncode=returncode, stdout=stdout, stderr=stderr,
        duration_seconds=round(time.monotonic() - started, 6),
        timed_out=timed_out, output_limited=output_limited, cancelled=cancelled)
