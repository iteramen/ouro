"""Bounded harness subprocesses; close owned process trees on completion or cancellation."""
import errno
import os
import signal
import subprocess
import sys
import tempfile
import time
import threading
from contextlib import contextmanager

from pathlib import Path
import re

class DriverError(Exception):
    """Exit 1: a script failed, a node answered nothing parseable, the platform refused."""


class TimedOut(DriverError):
    """run()'s timeout passed; `out` and `err` hold what the command had written when its process tree ended."""
    out = err = ""


COMMAND_LIMIT = 600  # seconds one command of a BUILD session may take
LIMIT_NOTE = ("The limit is ouro's own: a longer tool timeout does not raise it, and ouro does not start this command "
              "again in this run.")
LIMIT_REFUSAL = "not started: this command already hit ouro's time limit in this run. " + LIMIT_NOTE


_cancellation_state = threading.local()


class _Terminated(KeyboardInterrupt):
    """Internal cancellation; translated only by its owning boundary."""


class R:
    def __init__(self, code, out, err, argv):
        self.code, self.out, self.err, self.argv = code, out, err, argv

    @property
    def text(self):
        return (self.out + self.err).strip()


def child_env(overrides=None):
    """A None override removes an inherited variable, including Windows case aliases."""
    # No multicore-JIT profile: parallel pwsh starts corrupt the shared one (an upstream race).
    values = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "DOTNET_MultiCoreJitMinNumCpus": "65535"}
    overrides = overrides or {}
    values.update({key: value for key, value in overrides.items() if value is not None})
    # Apply removals last so a later Windows case alias cannot restore the key.
    for key, value in overrides.items():
        if value is None:
            for inherited in list(values):
                if inherited == key or (os.name == "nt" and inherited.casefold() == key.casefold()):
                    del values[inherited]
    return values


def worker_env(settings):
    """None removes the inherited credential at the subprocess boundary."""
    config = settings.coordination
    return {config.credential_env: None} if config else {}


PUBLISHING_CREDENTIALS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
                          "SSH_AUTH_SOCK", "GIT_ASKPASS", "SSH_ASKPASS")
NO_IDENTITY_SSH = "ssh -F /dev/null -o IdentityAgent=none -o IdentitiesOnly=yes -o IdentityFile=none"


def probe_env(probe, gh_config, inherited=None):
    """A PROBE node's launch overrides, {} for any other node: they point git and gh away from the stored
    credentials a push or a gh call would use, and do not remove them; a command that drops an override undoes it.
    `gh_config` is an empty directory private to the node. An empty credential.helper, read after every config file,
    resets git's helper list, and an empty core.askPass stops git asking a configured askpass or SSH_ASKPASS; both
    are appended after the `inherited` (default: this process's) GIT_CONFIG_COUNT entries, never over them."""
    if not probe:
        return {}
    count = (os.environ if inherited is None else inherited).get("GIT_CONFIG_COUNT") or "0"
    if not count.isdigit():
        raise DriverError(f"GIT_CONFIG_COUNT is {count!r}, not a count; git refuses it too")
    index = int(count)
    return {**{key: None for key in PUBLISHING_CREDENTIALS},
            f"GIT_CONFIG_KEY_{index}": "credential.helper", f"GIT_CONFIG_VALUE_{index}": "",
            f"GIT_CONFIG_KEY_{index + 1}": "core.askPass", f"GIT_CONFIG_VALUE_{index + 1}": "",
            "GIT_CONFIG_COUNT": str(index + 2), "GIT_TERMINAL_PROMPT": "0",
            "GIT_SSH_COMMAND": NO_IDENTITY_SSH, "GH_CONFIG_DIR": str(gh_config)}


def private_home(scratch):
    """A Claude or Codex PROBE launch's home: an empty directory under `scratch`, so curl inside git finds no
    `~/.netrc` and `~/.git-credentials`, `~/.config/gh` and `~/.gitconfig` resolve to nothing. A raw `ssh` ignores
    HOME and still reads the account's `~/.ssh` from the password database. This puts nothing in it: the caller
    finds the harness's own state past it, through the harness's own variable or what it places in the home."""
    home = Path(scratch) / "home"
    home.mkdir()
    return {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config")}


def check_platform():
    """Caller validation needs a lifecycle boundary, independent of command environment."""
    if os.name == "nt":
        raise DriverError("validation process lifecycle accounting unavailable on Windows")
    if os.name != "posix":
        raise DriverError("validation process lifecycle accounting requires native Linux")
    try:
        kernel = os.uname()
        if kernel.sysname != "Linux":
            raise DriverError("validation process lifecycle accounting requires native Linux")
        identity = kernel.release + " " + kernel.version
        # Kernel-owned facts, not WSL_* environment variables or the first executable:
        # a native launcher can activate the Windows broker at any depth.
        for name in ("osrelease", "version"):
            identity += " " + (Path("/proc/sys/kernel") / name).read_text(encoding="utf-8")
        wsl = bool(re.search(r"microsoft|wsl", identity, re.IGNORECASE))
        for marker in ("/proc/sys/fs/binfmt_misc/WSLInterop", "/run/WSL"):
            try:
                Path(marker).stat()
                wsl = True
            except FileNotFoundError:
                pass
    except (OSError, UnicodeError) as ex:
        raise DriverError(
            "validation platform visibility unavailable; restore kernel/proc visibility before retrying") from ex
    if wsl:
        raise DriverError(
            "validation lifecycle accounting unavailable on WSL: Windows interoperability can escape "
            "the POSIX process table, including through native launchers; run caller validation on "
            "a native Linux host. No proven child-only interop boundary is supported; unshare availability "
            "or WSL environment settings are not containment proof")


def process_table(env=None):
    """Read ownership edges and birth identities; never select by name/group."""
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,lstart="], capture_output=True,
            encoding="utf-8", errors="replace", timeout=5, check=True, env=env)
        table = {}
        for line in result.stdout.splitlines():
            pid, parent, born = line.strip().split(None, 2)
            table[int(pid)] = (int(parent), born)
        if os.getpid() not in table:
            raise ValueError("process visibility unavailable")
        return table
    except (OSError, subprocess.SubprocessError, ValueError) as ex:
        raise DriverError("validation process visibility unavailable") from ex


def descendants(table, owned):
    # Remember escaped sessions while their parent edge is still visible. A PID
    # alone is never authority to signal a process after PID reuse.
    changed = True
    while changed:
        changed = False
        for pid, (parent, born) in table.items():
            if (pid not in owned and parent in owned and parent in table
                    and table[parent][1] == owned[parent]):
                owned[pid] = born
                changed = True


def terminate_owned(p, owned, env=None):
    # Freeze owned parents before collecting another generation. Children may
    # create sessions, so process-group signals cannot implement tree cleanup.
    stopped = set()
    while True:
        table = process_table(env)
        descendants(table, owned)
        live = {pid for pid, born in owned.items()
                if pid in table and table[pid][1] == born}
        fresh = live - stopped
        if not fresh:
            break
        for pid in fresh:
            try:
                os.kill(pid, signal.SIGSTOP)
            except ProcessLookupError:
                pass
        stopped.update(fresh)
    for pid in reversed(list(owned)):
        if pid in live:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    p.wait()



LIMIT = 8 * 1024 * 1024
WINDOWS_EXIT_WAIT_MS = 5000


def _wait_windows_exit(p):
    """A cached Popen exit code is not proof its native process has finished."""
    import _winapi

    try:
        status = _winapi.WaitForSingleObject(int(p._handle), WINDOWS_EXIT_WAIT_MS)
    except OSError as ex:
        raise DriverError(f"cannot verify runtime process exit: {ex}") from ex
    if status != _winapi.WAIT_OBJECT_0:
        raise DriverError(f"runtime process exit not established within {WINDOWS_EXIT_WAIT_MS}ms (wait result {status})")
    p.wait(timeout=0)


def feed(stdin, pending):
    """Write what a nonblocking pipe takes now; close it once drained or when its reader has gone."""
    try:
        if pending:
            pending = pending[os.write(stdin.fileno(), pending[:65536]):]
        if not pending:
            stdin.close()
    except BlockingIOError:
        pass
    except OSError as ex:
        # Windows reports a reader's early close as EINVAL too, as subprocess.communicate() does.
        if not isinstance(ex, BrokenPipeError) and ex.errno != errno.EINVAL:
            raise
        stdin.close()
    return pending


@contextmanager
def cancellation():
    """Unwind default POSIX SIGTERM through cleanup; leave caller handlers alone."""
    if os.name != "posix" or threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.getsignal(signal.SIGTERM)
    if previous != signal.SIG_DFL:
        yield
        return

    def terminate(signum, frame):
        # Repeated requests cannot interrupt cleanup, including its transition.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        terminate.pending = True
        if not terminate.deferred:
            raise _Terminated()

    terminate.deferred = terminate.pending = False
    _cancellation_state.handler = terminate
    signal.signal(signal.SIGTERM, terminate)
    try:
        yield
        if terminate.pending:
            raise _Terminated()
    except _Terminated:
        # Binding readers catch SystemExit as a refusal. Translate only after
        # the owning boundary has unwound, keeping cancellation out of that path.
        raise SystemExit(128 + signal.SIGTERM) from None
    finally:
        signal.signal(signal.SIGTERM, previous)
        del _cancellation_state.handler


def defer_cancellation():
    """Only our active handler defers; an outer finally protects this transition."""
    handler = getattr(_cancellation_state, "handler", None)
    if handler is not None:
        handler.deferred = True


def finish_cleanup(action):
    """Finish owned cleanup, then propagate pending cancellation without success."""
    handler = getattr(_cancellation_state, "handler", None)
    try:
        try:
            result = action()
        except _Terminated:
            # A request before deferral disabled repeats. Preserve it after retry.
            action()
            raise
    finally:
        if handler is not None:
            handler.deferred = False
    if handler is not None and handler.pending:
        raise _Terminated()
    return result


def _cleanup_posix(p, owned, environment):
    if owned:
        terminate_owned(p, owned, environment)
    try:
        if type(p.pid) is int and p.pid > 1:  # killpg(1) is kill(-1): every process the user owns
            os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        if group_running(p.pid, environment):  # Darwin refuses a group whose members all exited, unreaped
            raise
    p.wait()


def group_running(pgid, env=None):
    """Whether a process of the group is still running, an exited one unreaped not counting."""
    result = subprocess.run(["ps", "-axo", "pgid=,stat="], capture_output=True, encoding="utf-8",
                            errors="replace", timeout=5, check=True, env=env)
    return any(int(group) == pgid and not state.startswith("Z")
               for group, state in (line.split(None, 1) for line in result.stdout.splitlines() if line.strip()))


@cancellation()
def run(argv, cwd=None, prompt=None, timeout=600, env=None, observe=None, output_limit=None, stderr_limit=None,
        exchange=None):
    if exchange is not None:
        if os.name == "nt":
            raise DriverError("read-only RPC transport requires a native POSIX boundary")
        if prompt is not None or observe is not None:
            raise DriverError("RPC exchange cannot share prompt or diagnostic observers")
    output_limit = LIMIT if output_limit is None else output_limit
    stderr_limit = LIMIT if stderr_limit is None else stderr_limit
    environment = child_env(env)
    job = None
    owned = {}
    if os.name != "nt":
        process_table(environment)  # refuse before starting when ownership cannot be observed
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        source.write((prompt or "").encode("utf-8"))
        source.seek(0)

        def bound():
            if (os.fstat(out.fileno()).st_size + os.fstat(err.fileno()).st_size > output_limit
                    or os.fstat(err.fileno()).st_size > stderr_limit):
                raise DriverError("runtime output limit exceeded")

        def captured():
            out.seek(0)
            err.seek(0)
            return (out.read(output_limit).decode("utf-8", "replace"),
                    err.read(stderr_limit).decode("utf-8", "replace"))
        try:
            # Implicit Windows batch launchers lose file-backed stdin. A pipe
            # preserves it; nonblocking writes below keep backpressure bounded.
            p = subprocess.Popen(argv, cwd=cwd, env=environment,
                                 stdin=subprocess.PIPE if os.name == "nt" or exchange is not None else source,
                                 stdout=out, stderr=err, bufsize=0,
                                 start_new_session=os.name != "nt",
                                 creationflags=0x00000004 if os.name == "nt" else 0)  # CREATE_SUSPENDED
        except OSError as ex:
            raise DriverError(f"cannot start runtime: {ex}") from ex
        try:
            try:
                if os.name == "nt":
                    os.set_blocking(p.stdin.fileno(), False)
                    pending = memoryview((prompt or "").encode("utf-8"))
                    import ctypes
                    from ctypes import wintypes
                    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                    kernel.CreateJobObjectW.restype = wintypes.HANDLE
                    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
                    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
                    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
                    job = kernel.CreateJobObjectW(None, None)
                    class BasicLimits(ctypes.Structure):
                        _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                                    ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
                                    ("max_working_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]
                    class ExtendedLimits(ctypes.Structure):
                        _fields_ = [("basic", BasicLimits), ("io", ctypes.c_ulonglong * 6),
                                    ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                                    ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]
                    limits = ExtendedLimits()
                    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                    if (not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
                            or not kernel.AssignProcessToJobObject(job, int(p._handle))):
                        raise DriverError("runtime process-tree containment unavailable")
                    ntdll = ctypes.WinDLL("ntdll")
                    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
                    if ntdll.NtResumeProcess(int(p._handle)) != 0:
                        raise DriverError("runtime process could not resume")
                if exchange is not None:
                    os.set_blocking(p.stdin.fileno(), False)
                    pending = memoryview(b"")
                    offset = 0
                start = time.monotonic()
                while p.poll() is None:
                    if os.name != "nt":
                        table = process_table(environment)
                        if p.pid in table:
                            owned.setdefault(p.pid, table[p.pid][1])
                        descendants(table, owned)
                    if time.monotonic() - start >= timeout:
                        raise TimedOut(f"runtime timed out after {timeout}s")
                    bound()
                    if exchange is not None:
                        received = os.pread(out.fileno(), output_limit, offset)
                        offset += len(received)
                        outgoing = exchange(received)
                        if outgoing is None:
                            break  # The owned server is closed by the same bounded cleanup below.
                        pending = memoryview(bytes(pending) + outgoing)
                        if len(pending) > output_limit:
                            raise DriverError("runtime RPC input limit exceeded")
                        if pending:
                            try:
                                pending = pending[os.write(p.stdin.fileno(), pending[:65536]):]
                            except BlockingIOError:
                                pass
                    elif os.name == "nt" and not p.stdin.closed:
                        pending = feed(p.stdin, pending)
                    time.sleep(0.03)
                bound()
                if exchange is not None:
                    # Configuration payloads and stderr never become outward diagnostics.
                    return R(p.returncode, "", "", argv)
                return R(p.returncode, *captured(), argv)
            finally:
                defer_cancellation()
        finally:
            def cleanup():
                if p.stdin is not None:
                    p.stdin.close()
                if os.name == "nt":
                    primary = str(sys.exception()) if sys.exception() is not None else None
                    kind = TimedOut if isinstance(sys.exception(), TimedOut) else DriverError
                    if job:
                        kernel.TerminateJobObject(job, 1)
                        kernel.CloseHandle(job)
                    if p.poll() is None:
                        p.kill()
                    try:
                        # terminate() can cache an exit code on ACCESS_DENIED while
                        # TerminateJobObject is still completing. wait() then skips
                        # its kernel wait, leaving the child's cwd temporarily held.
                        _wait_windows_exit(p)
                    except DriverError as ex:
                        if primary is not None:
                            raise kind(f"{primary}; {ex}") from ex
                        raise
                else:
                    _cleanup_posix(p, owned, environment)
            try:
                finish_cleanup(cleanup)
            finally:
                # Read only now: a seek while the child lives would move its own write offset.
                if isinstance(stopped := sys.exception(), TimedOut) and exchange is None:
                    stopped.out, stopped.err = captured()
                if observe is not None:
                    failed = sys.exception() is not None
                    try:
                        out.seek(0)
                        observe(out.read(output_limit).decode("utf-8", "replace"), p.returncode)
                    except BaseException:
                        if not failed:
                            raise
