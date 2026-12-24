"""Explicit, source-only check of this project's local MCP stdio endpoint.

Run "python -I -B src/agent_stdio_selfcheck.py" with the already-selected venv
from a trusted Windows checkout and an ordinary local user process.
This checks a local pipe, not a third-party client's configuration or session.
"""

import asyncio
from importlib.metadata import version
import json
import ntpath
import os
from pathlib import Path
import re
import stat
import sys


PROTOCOL = "2025-11-25"
SDK = "2.4.0"
MAX_LINE = 32768
LAUNCH_SECONDS = 5
EXCHANGE_SECONDS = 8
EXIT_SECONDS = 2
_BOOTSTRAP = ("import runpy,sys; sys.path.insert(0,sys.argv[1]); "
              "runpy.run_path(sys.argv[1]+'/query_mcp.py',run_name='__main__')")


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("ambiguous response")
    return result


def _constant(_):
    raise ValueError("unsupported response number")


class ProbeError(ValueError):
    pass


class _Wire:
    def __init__(self, process):
        self.process = process
        self.index = 0

    async def _send(self, method, params, index=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if index is not None:
            message["id"] = index
        self.process.stdin.write(json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n")
        await self.process.stdin.drain()

    async def request(self, method, params):
        self.index += 1
        await self._send(method, params, self.index)
        line = await self.process.stdout.readline()
        if not 0 < len(line) <= MAX_LINE or not line.endswith(b"\n"):
            raise ProbeError("invalid response framing")
        reply = json.loads(line.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
        if (type(reply) is not dict or set(reply) != {"jsonrpc", "id", "result"}
                or reply["jsonrpc"] != "2.0" or type(reply["id"]) is not int
                or reply["id"] != self.index or type(reply["result"]) is not dict):
            raise ProbeError("unexpected response")
        return reply["result"]

    async def exchange(self, allowed):
        opened = await self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "PowerPlanManager Local Check", "version": "1"},
        })
        info, capabilities = opened.get("serverInfo"), opened.get("capabilities")
        if (opened.get("protocolVersion") != PROTOCOL or type(info) is not dict
                or info.get("name") != "PowerPlanManager Read-Only" or type(capabilities) is not dict
                or type(capabilities.get("tools")) is not dict):
            raise ProbeError("unexpected server identity")
        await self._send("notifications/initialized", {})
        result = await self.request("tools/list", {})
        tools = result.get("tools")
        if (type(tools) is not list or len(tools) != len(allowed)
                or result.get("nextCursor") is not None):
            raise ProbeError("unexpected tools")
        names = set()
        for tool in tools:
            if (type(tool) is not dict or type(tool.get("name")) is not str
                    or type(tool.get("annotations")) is not dict
                    or tool["annotations"].get("readOnlyHint") is not True):
                raise ProbeError("unexpected tool")
            names.add(tool["name"])
        if names != allowed:
            raise ProbeError("unexpected tool set")

        call = await self.request("tools/call", {"name": "get_capabilities", "arguments": {}})
        payload = call.get("structuredContent")
        if call.get("isError", False) is not False or type(payload) is not dict:
            raise ProbeError("unexpected capability result")
        if payload == {"status": "denied", "reason": "external_read_not_enabled"}:
            return "permission_disabled"
        checked = payload.get("result")
        if (payload.get("query") != "get_capabilities" or type(checked) is not dict
                or type(checked.get("schema_version")) is not int or checked["schema_version"] != 1
                or checked.get("external_access") != "read_only" or checked.get("permission") != "read_only"
                or type(checked.get("queries")) is not dict or set(checked["queries"]) != allowed):
            raise ProbeError("unexpected capability result")
        return "local_stdio_verified"


_IO_ERRORS = (OSError, ValueError, RuntimeError, AttributeError, TypeError)


def _exit_observed(process):
    # Asyncio sets returncode from the OS child-process notification.
    # Absence of an exception, or even a successful kill call, is not proof.
    try:
        return type(process.returncode) is int
    except _IO_ERRORS:
        return False


async def _finish_child(process, exit_seconds):
    """Report whether the same single child drained naturally or had to be stopped."""
    extra = False

    async def discard_output():
        nonlocal extra
        while await process.stdout.read(4096):
            extra = True

    drain = asyncio.create_task(discard_output())
    close_failed = False
    try:
        try:
            if process.stdin is not None:
                process.stdin.close()
        except _IO_ERRORS:
            close_failed = True
        try:
            code = await asyncio.wait_for(process.wait(), exit_seconds)
            if not _exit_observed(process) or type(code) is not int or code != process.returncode:
                raise ProbeError("exit not certified")
            await asyncio.wait_for(drain, exit_seconds)
            return "clean" if code == 0 and not extra and not close_failed else "failed"
        except _IO_ERRORS:
            if _exit_observed(process):
                return "failed"
        try:
            process.kill()
        except ProcessLookupError:
            pass
        except _IO_ERRORS:
            return "failed" if _exit_observed(process) else "exit_unconfirmed"
        try:
            await asyncio.wait_for(process.wait(), exit_seconds)
        except _IO_ERRORS:
            return "failed" if _exit_observed(process) else "exit_unconfirmed"
        return "forced" if _exit_observed(process) else "exit_unconfirmed"
    finally:
        drain.cancel()
        await asyncio.gather(drain, return_exceptions=True)


async def _probe(argv, env, source, allowed, *, exchange_seconds=EXCHANGE_SECONDS,
                 exit_seconds=EXIT_SECONDS):
    # The public entry never forwards arguments, a pasted command or config.
    try:
        process = await asyncio.wait_for(asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, cwd=source, env=env, limit=MAX_LINE,
        ), LAUNCH_SECONDS)
    except (FileNotFoundError, ValueError):
        return "launch_failed"
    except (*_IO_ERRORS, asyncio.CancelledError):
        return "launch_unconfirmed"
    try:
        try:
            result = await asyncio.wait_for(_Wire(process).exchange(allowed), exchange_seconds)
        except TimeoutError:
            result = "timeout"
        except asyncio.CancelledError:
            result = "interrupted"
        except _IO_ERRORS:
            result = "transport_failed"
    finally:
        try:
            cleanup = await _finish_child(process, exit_seconds)
        except (*_IO_ERRORS, asyncio.CancelledError):
            cleanup = "failed" if _exit_observed(process) else "exit_unconfirmed"
    if cleanup == "exit_unconfirmed":
        return cleanup
    if cleanup != "clean" and result in {"local_stdio_verified", "permission_disabled"}:
        return "exit_failed"
    return result


def _local_path(path, is_dir, drive_type, *, missing=False):
    """Check known local source paths, not paths supplied to an agent tool."""
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive) or ".." in path.parts
            or drive_type(path.anchor) != 3):  # DRIVE_FIXED
        return False
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return missing
        if (getattr(info, "st_file_attributes", 0) & 0x400 or
                not (stat.S_ISDIR if is_dir or part != path else stat.S_ISREG)(info.st_mode)):
            return False
    return True


def _windows_context():
    """Validate fixed source/interpreter paths before importing project modules."""
    if os.name != "nt" or getattr(sys, "frozen", False):
        return None
    import ctypes

    if not sys.flags.isolated or not sys.dont_write_bytecode:
        return None

    try:
        source = Path(__file__).absolute().parent
        python = Path(sys.executable)
        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800)
        drive = kernel.GetDriveTypeW
        drive.argtypes, drive.restype = [ctypes.c_wchar_p], ctypes.c_uint
        if (source.name != "src" or python.name.lower() != "python.exe"
                or not _local_path(source / "query_mcp.py", False, drive)
                or not _local_path(source / "query_cli.py", False, drive)
                or not _local_path(source / "core", True, drive)
                or not _local_path(source / "desktop", True, drive)
                or not _local_path(python, False, drive)):
            return None
        return source, python, kernel
    except (*_IO_ERRORS, ctypes.ArgumentError):
        return None


def _native_windows_spelling(path):
    return (type(path) is str and re.match(r"^[A-Za-z]:\\", path) is not None
            and 3 < len(path) < 32767 and ntpath.normpath(path) == path
            and all(char.isprintable() for char in path))


def _native_system_windows(kernel):
    import ctypes

    read = kernel.GetSystemWindowsDirectoryW
    read.argtypes, read.restype = [ctypes.c_wchar_p, ctypes.c_uint], ctypes.c_uint
    # Sentinel beyond a short/invalid returned name must not be mistaken for
    # a NUL written by the function.
    buffer = ctypes.create_unicode_buffer("x" * 32766, 32767)
    count = read(buffer, len(buffer))
    if type(count) is not int or not 3 < count < len(buffer) or len(buffer.value) != count:
        return None
    path = buffer.value
    return path if _native_windows_spelling(path) else None


def _verified_environment(kernel, *, inherited=None):
    """Only native named roots are returned; env spellings never select paths."""
    import ctypes
    from desktop.rules.rule_profile_win_localappdata import LocalAppDataStatus, locate_local_app_data

    values = os.environ if inherited is None else inherited
    try:
        finding = locate_local_app_data()
        if finding.status is not LocalAppDataStatus.CANDIDATE:
            return None
        profile, system = finding._candidate, _native_system_windows(kernel)
        guesses = (values.get("LOCALAPPDATA"), values.get("SystemRoot"))
        verified = (profile, system)
        if not all(_native_windows_spelling(value) for value in (*guesses, *verified)):
            return None
        if any(ntpath.normcase(guess) != ntpath.normcase(native)
               for guess, native in zip(guesses, verified)):
            return None
        drive = kernel.GetDriveTypeW
        if (not _local_path(Path(profile), True, drive)
                or not _local_path(Path(system), True, drive)
                or not _local_path(Path(profile) / "PowerPlanManager" / "settings.json", False,
                                   drive, missing=True)):
            return None
        return {"LOCALAPPDATA": profile, "SystemRoot": system}
    except (*_IO_ERRORS, ctypes.ArgumentError):
        return None


def _ordinary_source_token():
    import ctypes
    from desktop.scheduling.local_initial_affinity_token import _observe_ordinary
    from desktop.rules.rule_profile_win_token import _Rejected, _windows_apis

    try:
        return _observe_ordinary(_windows_apis()) is not None
    except (_Rejected, *_IO_ERRORS, ctypes.ArgumentError):
        return False


def _run():
    context = _windows_context()
    if context is None:
        return "source_environment_unavailable"
    try:
        if version("mcp") != SDK:
            return "sdk_unavailable"
    except (*_IO_ERRORS, ImportError):
        return "sdk_unavailable"
    source, python, kernel = context
    source_string = str(source)
    # This is a user-invoked, trusted source task, not an app launch surface.
    # -I suppresses ambient Python path variables and user site in both processes.
    if source_string not in sys.path:
        sys.path.insert(0, source_string)
    if not _ordinary_source_token():
        return "ordinary_user_required"
    environment = _verified_environment(kernel)
    if environment is None:
        return "source_environment_unavailable"
    from core.assistant.read_queries import QUERY_NAMES

    if not _ordinary_source_token():
        return "ordinary_user_required"
    args = [str(python), "-I", "-B", "-X", "utf8", "-c", _BOOTSTRAP, source_string]
    return asyncio.run(_probe(args, environment, source, set(QUERY_NAMES)))


def main(argv=None, output=None):
    args = list(sys.argv[1:] if argv is None else argv)
    output = sys.stdout if output is None else output
    if args == ["--help"]:
        print(json.dumps({"command": "python -I -B src/agent_stdio_selfcheck.py",
                          "scope": "trusted_ordinary_windows_source_only",
                          "external_client": "not_checked"}), file=output)
        return 0
    try:
        status = "unexpected_arguments" if args else _run()
    except KeyboardInterrupt:
        status = "interrupted_exit_unconfirmed"
    except (*_IO_ERRORS, ImportError):
        status = "local_check_unavailable"
    print(json.dumps({"status": status, "external_client": "not_checked"}), file=output)
    return 0 if status == "local_stdio_verified" else 1 if status == "permission_disabled" else 2


if __name__ == "__main__":
    raise SystemExit(main())
