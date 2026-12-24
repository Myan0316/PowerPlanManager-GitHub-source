"""Native final-ZIP distribution evidence; a provisioned runner is not a clean VM.

The real-browser case consumes browser_download.cjs output without fabricating
download streams. A separate, explicitly synthetic-MOTW case exercises the
packaged allowlist. All processes use the previously verified restricted-token
harness. This script never changes machine security policy or installed runtimes.
"""
import argparse
import ctypes as C
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = (
    "_internal/pythonnet/runtime/Python.Runtime.dll",
    "_internal/webview/lib/Microsoft.Web.WebView2.Core.dll",
    "_internal/webview/lib/Microsoft.Web.WebView2.WinForms.dll",
)
ZONE_DATA = b"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://example.invalid/synthetic-test.zip\r\n"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def evidence_host(path):
    if path is None:
        return Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not path.is_absolute():
        raise ValueError("The controller must provide an absolute PowerShell path.")
    resolved = path.resolve(strict=True)
    if resolved.name.lower() != "pwsh.exe" or not resolved.is_file():
        raise ValueError("Expected the PowerShell 7 controller executable.")
    return resolved


def powershell(script, arguments=(), *, directory, host, timeout=90):
    path = directory / ("fixed-" + sha(script.encode())[:12] + ".ps1")
    path.write_text(script, encoding="utf-8-sig")
    result = subprocess.run([str(host), "-NoProfile", "-NonInteractive", "-STA",
                             "-File", str(path), *map(str, arguments)],
                            capture_output=True, timeout=timeout, creationflags=0x08000000)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace")[-2500:]
        raise native.Blocked("Fixed PowerShell evidence operation failed: " + detail)
    return result.stdout.decode("utf-8-sig", errors="replace").strip()


def environment_inventory(directory, host):
    import winreg
    policy = {}
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0,
                        winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
        for name in ("EnableLUA", "ConsentPromptBehaviorAdmin", "ConsentPromptBehaviorUser",
                     "PromptOnSecureDesktop", "FilterAdministratorToken"):
            try:
                policy[name] = winreg.QueryValueEx(handle, name)[0]
            except FileNotFoundError:
                policy[name] = None
    script = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
$result = [ordered]@{}
$result.os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,OSArchitecture,MUILanguages
$result.computer = Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer,Model,HypervisorPresent
$result.processors = @(Get-CimInstance Win32_Processor | Select-Object Name,Manufacturer,VirtualizationFirmwareEnabled,SecondLevelAddressTranslationExtensions,VMMonitorModeExtensions)
$result.graphics = @(Get-CimInstance Win32_VideoController | Select-Object Name,AdapterCompatibility,DriverVersion,VideoProcessor)
$result.batteries = @(Get-CimInstance Win32_Battery | Select-Object Name,BatteryStatus,EstimatedChargeRemaining)
try { $result.sandbox = Get-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -ErrorAction Stop | Select-Object FeatureName,State }
catch { $result.sandbox = @{available=$false; reason='Feature query unavailable or feature absent'} }
try { $result.hyperv = Get-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V-All -ErrorAction Stop | Select-Object FeatureName,State }
catch { $result.hyperv = @{available=$false; reason='Feature query unavailable or feature absent'} }
$result | ConvertTo-Json -Depth 6 -Compress
"""
    result = json.loads(powershell(script, directory=directory, host=host))
    result.update(uac_policy=policy, python_present=True, python_version=platform.python_version(),
                  inventory_executed_by="external Python test controller",
                  runner_environment=os.environ.get("RUNNER_ENVIRONMENT"),
                  runner_image=os.environ.get("ImageOS"),
                  clean_machine_without_python=False)
    return result


def zone(path):
    try:
        data = Path(str(path) + ":Zone.Identifier").read_bytes()
    except FileNotFoundError:
        return {"present": False, "zone_id": None}
    match = re.search(rb"(?m)^ZoneId=(\d+)\s*$", data)
    return {"present": True, "zone_id": int(match[1]) if match else None,
            "stream_sha256": sha(data)}


def file_security(win, path, user):
    """Read fixture ACLs without changing any file, account or system policy."""
    method = win.advapi.GetNamedSecurityInfoW
    method.argtypes = [C.c_wchar_p, C.c_int, native.DWORD,
                       C.POINTER(native.PTR), C.POINTER(native.PTR),
                       C.POINTER(native.PTR), C.POINTER(native.PTR), C.POINTER(native.PTR)]
    method.restype = native.DWORD
    owner, dacl, descriptor = native.PTR(), native.PTR(), native.PTR()
    code = method(str(path), 1, 0x1 | 0x4, C.byref(owner), None,
                  C.byref(dacl), None, C.byref(descriptor))
    if code:
        raise OSError(code, "GetNamedSecurityInfoW: " + C.FormatError(code))
    try:
        return {"owner_is_same_user": bool(owner and win.sid_text(owner) == user),
                "dacl": win.acl_summary(dacl, user)}
    finally:
        win.kernel.LocalFree(descriptor)


def fixture_access(report, work, win, token, user):
    """Prove ordinary-user delete access before testing automatic ADS removal.

    A runner's administrative build folder is not a normal user's download
    folder. Use a fresh directory under that user's LOCALAPPDATA and retain
    its inherited permissions; do not loosen the build folder's ACLs.
    """
    probe = work / "stream-access-probe.txt"
    probe.write_bytes(b"Owned acceptance fixture; no product code.\n")
    Path(str(probe) + ":Zone.Identifier").write_bytes(ZONE_DATA)
    result = work / "stream-access-result.json"
    report["fixture_security"] = {
        "location": "fresh same-account LOCALAPPDATA directory",
        "acl_changes": False, "directory": file_security(win, work, user),
        "probe": file_security(win, probe, user),
    }
    script = """import json, pathlib, sys
source, output = map(pathlib.Path, sys.argv[1:])
record = {}
try:
    pathlib.Path(str(source) + ':Zone.Identifier').unlink()
    record['stream_deleted'] = True
except OSError as error:
    record.update(stream_deleted=False, winerror=error.winerror, errno=error.errno)
output.write_text(json.dumps(record), encoding='utf-8')
sys.exit(0 if record.get('stream_deleted') else 2)
"""

    def action(child, entry):
        code = child.wait(15)
        assert_cleanup(child)
        data = json.loads(result.read_text(encoding="utf-8"))
        entry["stream_access"] = data
        if code or not data.get("stream_deleted") or zone(probe)["present"]:
            raise native.Blocked("The test fixture is not writable by the verified ordinary-user process.")

    return native.record_case(
        report, "ordinary_user_fixture_access", win, token, user,
        [sys.executable, "-X", "utf8", "-c", script, str(probe), str(result)],
        native.isolated_environment(work / "fixture-profile"), work, action)


def validate_zip_members(archive):
    """Reject unsafe names before asking Windows Shell to extract a trusted ZIP."""
    with zipfile.ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise AssertionError("ZIP CRC check failed.")
        files = []
        seen = set()
        total = 0
        for entry in bundle.infolist():
            name = entry.filename
            parts = name.rstrip("/").split("/")
            if (not parts or name.startswith(("/", "\\")) or "\\" in name or ":" in name
                    or any(not part or part in (".", "..") or part.rstrip(" .") != part
                           or re.match(r"(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", part)
                           for part in parts)
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise AssertionError("ZIP contains an unsafe extraction path.")
            lowered = name.rstrip("/").lower()
            if lowered in seen:
                raise AssertionError("ZIP contains a duplicate Windows path.")
            seen.add(lowered)
            total += entry.file_size
            if total > 512 * 1024 * 1024 or len(seen) > 10000:
                raise AssertionError("ZIP exceeds the bounded acceptance package size.")
            if not entry.is_dir():
                files.append({"path": name, "bytes": entry.file_size, "sha256": sha(bundle.read(name))})
        return files


def shell_extract(archive, destination, work, host):
    files = validate_zip_members(archive)
    destination.mkdir(parents=True, exist_ok=False)
    expected = work / ("expected-" + sha(str(destination).encode())[:12] + ".json")
    expected.write_text(json.dumps(files, ensure_ascii=True), encoding="ascii")
    script = r"""
param([string]$Archive,[string]$Destination,[string]$Expected)
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject Shell.Application
$source = $shell.NameSpace($Archive)
$target = $shell.NameSpace($Destination)
if ($null -eq $source -or $null -eq $target) { throw 'Windows Shell ZIP namespace unavailable.' }
# No unblock or zone policy changes. Empty destination; suppress copy progress.
$target.CopyHere($source.Items(), 4 + 16)
$items = Get-Content -LiteralPath $Expected -Raw | ConvertFrom-Json
$end = [DateTime]::UtcNow.AddSeconds(90)
do {
    $complete = $true
    foreach ($item in $items) {
        $file = Join-Path $Destination $item.path
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { $complete = $false; break }
        if ((Get-Item -LiteralPath $file).Length -ne $item.bytes) { $complete = $false; break }
    }
    if ($complete) { break }
    Start-Sleep -Milliseconds 100
} while ([DateTime]::UtcNow -lt $end)
if (-not $complete) { throw 'Windows Shell extraction did not complete before deadline.' }
"""
    powershell(script, (archive, destination, expected), directory=work, host=host, timeout=100)
    for item in files:
        actual = destination / item["path"]
        if sha(actual.read_bytes()) != item["sha256"]:
            raise AssertionError("Windows Shell extracted content differs from the ZIP.")
    return files


def package_files(package):
    manifest = json.loads((package / "SHA256.json").read_text(encoding="utf-8"))
    actual = {p.relative_to(package).as_posix() for p in package.rglob("*")
              if p.is_file() and p.name != "SHA256.json"}
    if actual != set(manifest):
        raise AssertionError("Package file set differs from its manifest.")
    for name, digest in manifest.items():
        if sha((package / name).read_bytes()) != digest:
            raise AssertionError("Package bytes differ from its manifest.")
    return manifest


def case(report, name, action):
    entry = {"status": "BLOCKED"}
    report["checks"][name] = entry
    try:
        action(entry)
        entry["status"] = "PASS"
    except native.Blocked as error:
        entry.update(error=str(error))
    except Exception as error:
        entry.update(status="FAILED", error=str(error))
    return entry


def assert_cleanup(child):
    child.clean_naturally()
    if not child.record["natural_cleanup"]:
        raise AssertionError("The tested instance did not clean up naturally within 10 seconds.")


def run_packaged(report, name, win, token, user, exe, arguments, environment, action):
    return native.record_case(report, name, win, token, user,
                              [str(exe), *map(str, arguments)], environment, exe.parent,
                              action)


def synthetic_motw(report, archive, work, win, token, user):
    exe, build, _ = native.extract_archive(archive, work / "合成标记 测试")
    package = exe.parent
    originals = package_files(package)
    sentinel = package / "non-allowlisted-sentinel.dll"
    sentinel.write_bytes(b"This is a text sentinel, never loaded as an assembly.\n")
    outside = work / "outside-package-sentinel.txt"
    outside.write_bytes(b"Outside the package allowlist.\n")
    untouched = [exe, package / "_internal/web/index.html", sentinel, outside]
    # This case deliberately creates synthetic streams and is labeled as such.
    for name in ALLOWLIST:
        if not (package / name).is_file():
            raise AssertionError("Expected bundled assembly is absent: " + name)
    targets = [package / name for name in ALLOWLIST] + untouched
    for target in targets:
        if not target.is_file():
            raise AssertionError("A synthetic-MOTW target is missing.")
        try:
            Path(str(target) + ":Zone.Identifier").write_bytes(ZONE_DATA)
        except OSError as error:
            raise native.Blocked("The owned test directory does not support writable NTFS zone streams.") from error
    output = work / "unblock-result.json"

    def action(child, entry):
        code = child.wait(30)
        assert_cleanup(child)
        data = json.loads(output.read_text(encoding="utf-8"))
        entry.update(source="synthetic NTFS Zone.Identifier streams; not a browser download",
                     version=build["version"], result={k: data.get(k) for k in
                         ("attempted", "checked", "removed", "failed")})
        if code or not data.get("attempted") or data.get("failed") or data.get("removed") != 3:
            raise AssertionError("Packaged allowlist cleanup did not remove exactly its three assembly marks.")
        for name in ALLOWLIST:
            if zone(package / name)["present"]:
                raise AssertionError("An allowlisted assembly still has a download mark.")
        for target in untouched:
            if Path(str(target) + ":Zone.Identifier").read_bytes() != ZONE_DATA:
                raise AssertionError("Cleanup changed a non-allowlisted or external download mark.")
        for name, digest in originals.items():
            if sha((package / name).read_bytes()) != digest:
                raise AssertionError("Download mark cleanup changed package bytes.")
        entry.update(allowlisted_marks_removed=3, other_marks_unchanged=len(untouched),
                     all_original_file_bytes_unchanged=True)

    run_packaged(report, "synthetic_motw_allowlist", win, token, user, exe,
                 ["--unblock-self-test", output], native.isolated_environment(work / "synthetic-profile"), action)


def browser_chain(report, archive, download_report, browser_zip, work, win, token, user, host):
    state = {}
    local_source = browser_zip is not None
    extraction_case = ("operator_supplied_marked_zip_extraction" if local_source else
                       "real_browser_download_and_shell_extraction")
    startup_case = ("operator_supplied_marked_package_startup" if local_source else
                    "real_browser_package_startup")

    def extract(entry):
        if local_source:
            portable = browser_zip.resolve(strict=True)
            if sha(portable.read_bytes()) != sha(archive.read_bytes()):
                raise AssertionError("Operator-supplied ZIP differs from the final build.")
            entry.update(source="operator-supplied Internet-marked final ZIP",
                         browser_transfer_observed=False,
                         browser_provenance_requires_operator_evidence=True)
            if zone(portable)["zone_id"] != 3:
                raise native.Blocked("Operator-supplied ZIP has no existing Internet ZoneId=3 mark.")
        else:
            if download_report is None or not download_report.is_file():
                raise native.Blocked("No real Chrome download evidence was supplied.")
            data = json.loads(download_report.read_text(encoding="utf-8"))
            entry["browser"] = {k: data.get(k) for k in (
                "status", "browser_download", "real_internet_source", "browser_version",
                "artifact_id", "run_id", "zone_id", "zone_stream_present", "artifact_sha256")}
            if os.environ.get("GITHUB_ACTIONS") == "true":
                current_run = os.environ.get("GITHUB_RUN_ID", "")
                source_run = data.get("run_id")
                if (not re.fullmatch(r"[1-9][0-9]*", current_run)
                        or type(source_run) is not int or str(source_run) != current_run):
                    raise native.Blocked("Real Chrome evidence does not belong to this GitHub Actions run.")
            if data.get("status") == "FAILED":
                raise AssertionError("The browser downloader reported a failed evidence-integrity check.")
            if not (data.get("status") == "PASS" and data.get("browser_download")
                    and data.get("real_internet_source") and data.get("zone_id") == 3):
                raise native.Blocked("Real Chrome download with Internet ZoneId=3 is not established.")
            transport = (download_report.parent / data["downloaded_file"]).resolve(strict=True)
            if not transport.is_relative_to(download_report.parent.resolve()):
                raise AssertionError("Downloaded artifact escaped its owned evidence directory.")
            if sha(transport.read_bytes()) != data["artifact_sha256"] or zone(transport)["zone_id"] != 3:
                raise AssertionError("Downloaded artifact bytes or recorded Internet mark changed.")
            outer = work / "浏览器下载 解压"
            shell_extract(transport, outer, work, host)
            candidates = list(outer.rglob(archive.name))
            if len(candidates) != 1 or sha(candidates[0].read_bytes()) != sha(archive.read_bytes()):
                raise AssertionError("Browser artifact does not contain the exact final portable ZIP.")
            portable = candidates[0]
        entry["portable_zip_zone"] = zone(portable)
        if zone(portable)["zone_id"] != 3:
            raise native.Blocked("Windows Shell did not propagate the real Internet mark to the portable ZIP.")
        extracted = work / "中文 空格 浏览器便携包"
        shell_extract(portable, extracted, work, host)
        package = extracted / "PowerPlanManager"
        package_files(package)
        entry["assembly_zones_before_startup"] = {name: zone(package / name) for name in ALLOWLIST}
        if not all(item["zone_id"] == 3 for item in entry["assembly_zones_before_startup"].values()):
            raise native.Blocked("Windows Shell did not propagate the real Internet mark to all bundled assemblies.")
        state["exe"] = package / "PowerPlanManager.exe"
        state["build"] = json.loads((package / "BUILD-INFO.json").read_text(encoding="utf-8"))
        entry.update(final_zip_sha256=sha(portable.read_bytes()), extraction="Windows Shell ZIP namespace",
                     chinese_and_space_path=True, synthetic_marks_written=False)

    extracted = case(report, extraction_case, extract)
    if extracted["status"] != "PASS":
        report["checks"][startup_case] = {
            "status": "BLOCKED", "error": "The real Internet-marked extraction chain did not complete."}
        return
    output = work / "real-browser-smoke.json"

    def smoke(child, entry):
        code = child.wait(65)
        assert_cleanup(child)
        data = json.loads(output.read_text(encoding="utf-8"))
        entry["smoke"] = {k: data.get(k) for k in
            ("passed", "version", "frozen", "integrity", "elevated", "webview2", "plan_count", "active_count", "error")}
        entry["native"] = {k: data.get("native", {}).get(k) for k in ("renderer", "dpi", "window_title")}
        if not (code == 0 and data.get("passed") and data.get("frozen")
                and data.get("version") == state["build"]["version"]
                and data.get("integrity") == "Medium" and data.get("elevated") is False
                and data.get("native", {}).get("renderer") == "edgechromium"):
            raise AssertionError("Real browser-downloaded package did not start successfully.")
        entry["assembly_zones_after_startup"] = {name: zone(state["exe"].parent / name) for name in ALLOWLIST}
        if any(item["present"] for item in entry["assembly_zones_after_startup"].values()):
            raise AssertionError("Startup left Internet marks on required assemblies.")

    run_packaged(report, startup_case, win, token, user, state["exe"],
                 ["--smoke-test", output], native.isolated_environment(work / "browser-profile"), smoke)


def runtime_error_acknowledgement(controls):
    """Select the observed sole OK button, never infer its action from an ID.

    show_startup_error uses MessageBoxW(MB_OK | MB_ICONERROR). Windows can
    expose its sole OK-labelled control as IDCANCEL (2); IDOK (1) is also a
    MessageBox return value, not a portable child-control identity contract.
    """
    buttons = [item for item in controls if item["class"].casefold() == "button"]
    if len(buttons) != 1:
        return None
    button = buttons[0]
    label = button["text"].replace("&", "").strip()
    if (button["visible"] and button["enabled"] and button["same_process"] and button["direct_parent"]
            and button["control_id"] in (1, 2)
            and re.fullmatch(r"(?:OK|确定|確定)(?:\s*\([A-Za-z]\))?", label, re.IGNORECASE)):
        return button
    return None


def runtime_unavailable(report, archive, work, win, token, user, evidence, host):
    exe, _, _ = native.extract_archive(archive, work / "运行时缺失 提示")
    environment = native.isolated_environment(work / "missing-runtime-profile")
    empty = work / "empty-fixed-webview-runtime"
    empty.mkdir()
    environment["WEBVIEW2_BROWSER_EXECUTABLE_FOLDER"] = str(empty)
    # Microsoft documents this per-process override for both discovery and
    # environment creation. No installed runtime or machine registry is changed.
    win.user.EnumChildWindows.argtypes = [native.HANDLE, win.enum_callback, C.c_ssize_t]
    win.user.EnumChildWindows.restype = native.BOOL
    win.user.GetDlgCtrlID.argtypes = [native.HANDLE]
    win.user.GetDlgCtrlID.restype = C.c_int
    win.user.GetClassNameW.argtypes = [native.HANDLE, C.c_wchar_p, C.c_int]
    win.user.GetClassNameW.restype = C.c_int
    win.user.GetParent.argtypes = [native.HANDLE]
    win.user.GetParent.restype = native.HANDLE
    win.user.IsWindowEnabled.argtypes = [native.HANDLE]
    win.user.IsWindowEnabled.restype = native.BOOL

    def action(child, entry):
        deadline = time.monotonic() + 25
        found, controls, button, message, valid_message = [], [], None, "", False
        window = None

        def class_name(handle):
            buffer = C.create_unicode_buffer(256)
            win.user.GetClassNameW(handle, buffer, len(buffer))
            return buffer.value

        def assert_owned_dialog():
            owner = native.DWORD()
            title = C.create_unicode_buffer(256)
            win.user.GetWindowTextW(window, title, len(title))
            if (child.exited() or win.creation_time(child.process) != child.record["created"]
                    or not win.user.GetWindowThreadProcessId(window, C.byref(owner))
                    or owner.value != child.pid or class_name(window) != "#32770"
                    or title.value != "电源计划管理器 · 启动失败"
                    or not win.user.IsWindowVisible(window)):
                raise AssertionError("The exact tested startup-error dialog/process identity is unavailable.")

        @win.enum_callback
        def visit(handle, _):
            owner = native.DWORD()
            win.user.GetWindowThreadProcessId(handle, C.byref(owner))
            same_process = owner.value == child.pid
            direct_parent = win.user.GetParent(handle) == window
            buffer = C.create_unicode_buffer(8192)
            if same_process and direct_parent:
                win.user.GetWindowTextW(handle, buffer, len(buffer))
            controls.append({"handle": handle, "control_id": win.user.GetDlgCtrlID(handle),
                             "class": class_name(handle), "text": buffer.value,
                             "visible": bool(win.user.IsWindowVisible(handle)),
                             "enabled": bool(win.user.IsWindowEnabled(handle)),
                             "same_process": same_process, "direct_parent": direct_parent})
            return True

        def observe_controls():
            assert_owned_dialog()
            controls.clear()
            win.user.EnumChildWindows(window, visit, 0)
            assert_owned_dialog()
            text = "\n".join(item["text"] for item in controls
                             if item["same_process"] and item["direct_parent"] and item["visible"])
            valid = all(part in text for part in (
                "未检测到 Microsoft Edge WebView2 Runtime。", "Evergreen Runtime",
                "https://developer.microsoft.com/microsoft-edge/webview2/")) and (
                    "下载标记清理未完成" not in text)
            return runtime_error_acknowledgement(controls), text, valid

        while time.monotonic() < deadline:
            child.sample()
            found = win.windows([child.pid], "电源计划管理器 · 启动失败")
            if len(found) > 1:
                raise AssertionError("More than one startup-error dialog belongs to the tested process.")
            if found:
                window, _ = found[0]
                button, message, valid_message = observe_controls()
                # A top-level dialog becomes visible before all of its native
                # child controls are necessarily created. Wait for the actual
                # message and OK button, rather than accepting its title alone.
                if button and valid_message:
                    break
            if child.exited():
                child.wait(1)
                raise AssertionError("Runtime-unavailable launch exited without the required visible error.")
            time.sleep(.1)
        if not found:
            raise AssertionError("Runtime-unavailable launch did not show its visible startup error.")
        entry["observed_control_ids"] = [item["control_id"] for item in controls]
        entry["observed_controls"] = [
            {key: value for key, value in item.items() if key != "text"}
            | {"label": item["text"] if item["class"].casefold() == "button" else "<message-or-icon>"}
            for item in controls]
        entry["message"] = message
        if not button:
            raise AssertionError("Startup error dialog has no unique visible enabled owned OK button.")
        if not valid_message:
            raise AssertionError("Startup error dialog does not contain the required missing-Runtime message.")
        entry.update(runtime_absence_mode="documented per-process empty runtime folder override",
                     installed_runtime_removed=False, visible_error=True, message=message,
                     dialog={"handle": window, "class": "#32770", "pid": child.pid,
                             "created": child.record["created"]},
                     acknowledgement_button=dict(button))
        capture_error = None
        try:
            screenshot_script = r'''
param([long]$Window,[uint32]$ExpectedProcessId,[long]$ExpectedCreation,[string]$Output)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public static class PpmCapture { [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left,Top,Right,Bottom; } [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r); [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint p); [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags); [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c); }'
$oldDpi = [PpmCapture]::SetThreadDpiAwarenessContext([IntPtr](-4))
if ($oldDpi -eq [IntPtr]::Zero) { throw 'Physical-pixel screenshot context is unavailable.' }
$bitmap = $null
$graphics = $null
$ownedProcess = $null
$dc = [IntPtr]::Zero
function Assert-OwnedWindow {
    [uint32]$ownerId = 0
    if ([PpmCapture]::GetWindowThreadProcessId([IntPtr]$Window,[ref]$ownerId) -eq 0 -or
        $ownerId -ne $ExpectedProcessId -or $ownedProcess.HasExited -or
        $ownedProcess.StartTime.ToUniversalTime().ToFileTimeUtc() -ne $ExpectedCreation) {
        throw 'The exact tested window/process identity is no longer available.'
    }
}
try {
    $ownedProcess = [Diagnostics.Process]::GetProcessById($ExpectedProcessId)
    $null = $ownedProcess.Handle
    Assert-OwnedWindow
    $rect = New-Object PpmCapture+RECT
    if (-not [PpmCapture]::GetWindowRect([IntPtr]$Window,[ref]$rect)) { throw 'Owned error window is unavailable.' }
    $bitmap = New-Object Drawing.Bitmap(($rect.Right-$rect.Left),($rect.Bottom-$rect.Top))
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    $dc = $graphics.GetHdc()
    if (-not [PpmCapture]::PrintWindow([IntPtr]$Window,$dc,0)) { throw 'Owned-window rendering failed; no screen-copy fallback is permitted.' }
    $graphics.ReleaseHdc($dc)
    $dc = [IntPtr]::Zero
    Assert-OwnedWindow
    $bitmap.Save($Output,[Drawing.Imaging.ImageFormat]::Png)
} finally {
    if ($dc -ne [IntPtr]::Zero -and $graphics) { $graphics.ReleaseHdc($dc) }
    if ($graphics) { $graphics.Dispose() }
    if ($bitmap) { $bitmap.Dispose() }
    if ($ownedProcess) { $ownedProcess.Dispose() }
    $null = [PpmCapture]::SetThreadDpiAwarenessContext($oldDpi)
}
'''
            # The fixed missing-runtime message contains no arbitrary user data.
            if valid_message:
                screenshot = evidence / "runtime-unavailable.png"
                powershell(screenshot_script, (window, child.pid, child.record["created"], screenshot),
                           directory=work, host=host, timeout=15)
                entry["screenshot"] = screenshot.name
        except Exception as error:
            capture_error = str(error)
        finally:
            # Screenshot collection takes time. Re-read ownership, message and
            # the same actual child HWND immediately before its ordinary click.
            current, current_message, current_valid = observe_controls()
            if not current or current != button or not current_valid or current_message != message:
                raise AssertionError("The observed startup-error acknowledgement changed before clicking.")
            win.check(win.user.PostMessageW(button["handle"], 0x00F5, 0, 0), "PostMessageW(BM_CLICK)")
            entry["acknowledgement_clicked"] = True
        code = child.wait(10)
        assert_cleanup(child)
        if code != 1 or not valid_message:
            raise AssertionError("Runtime-unavailable message or application exit status was incorrect.")
        if capture_error:
            raise AssertionError("Required owned-window screenshot could not be captured: " + capture_error)

    run_packaged(report, "runtime_unavailable_visible_message", win, token, user, exe, [], environment, action)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--powershell-exe", type=Path, help="Absolute pwsh.exe from the invoking controller.")
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--download-report", type=Path)
    parser.add_argument("--browser-zip", type=Path,
                        help="Local final ZIP with an existing Internet mark; browser provenance remains operator evidence.")
    args = parser.parse_args()
    host = evidence_host(args.powershell_exe)
    if args.download_report and args.browser_zip:
        parser.error("Use either captured browser evidence or an operator-supplied ZIP, not both.")
    archive, output = args.zip.resolve(strict=True), args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output):
        parser.error("Evidence and extracted binaries must be outside the source repository.")
    output.mkdir(parents=True, exist_ok=True)
    report = {"status": "BLOCKED", "zip": archive.name, "zip_sha256": sha(archive.read_bytes()),
              "commit": os.environ.get("GITHUB_SHA"), "checks": {}, "system_write_commands": [],
              "coverage": "native distribution subcases; provisioned runner is not a clean Windows VM"}
    win, token, before, work = None, None, None, None
    try:
        win = native.Win32()
        profile = Path(os.environ["LOCALAPPDATA"]).resolve(strict=True)
        work = Path(tempfile.mkdtemp(prefix="ppm-distribution-", dir=profile))
        try:
            report["environment"] = environment_inventory(work, host)
        except Exception as error:
            report["environment"] = {"status": "BLOCKED", "error": str(error),
                                     "python_present": True, "clean_machine_without_python": False}
        caller = win.process_token()
        user = caller["_user_sid"]
        report["runner_token"] = native.public_token(caller, user)
        token = win.restricted_token()
        win.configure_default_dacl(token, user)
        restricted = win.describe_token(token)
        report["test_token"] = native.public_token(restricted, user)
        if not native.medium_gate(restricted, user):
            raise native.Blocked("Restricted Medium token gate was not met.")
        before = native.power_state()
        report["power_state_before"] = before
        if not fixture_access(report, work, win, token, user):
            raise native.Blocked("Ordinary-user fixture access must be established before distribution tests.")
        for label, operation in (
            ("synthetic_motw_setup", lambda: synthetic_motw(report, archive, work, win, token, user)),
            ("browser_chain_setup", lambda: browser_chain(
                report, archive, args.download_report.resolve() if args.download_report else None,
                args.browser_zip, work, win, token, user, host)),
            ("runtime_unavailable_setup", lambda: runtime_unavailable(report, archive, work, win, token, user, output, host)),
        ):
            try:
                operation()
            except native.Blocked as error:
                report["checks"][label] = {"status": "BLOCKED", "error": str(error)}
            except Exception as error:
                report["checks"][label] = {"status": "FAILED", "error": str(error)}
        report["required_environment_gaps"] = {
            "clean_windows_without_python": "BLOCKED: Python and development tools are present on this runner.",
            "standard_account_logon": "BLOCKED: this is a same-account restricted token, not a standard-account logon.",
            "runtime_uninstalled_clean_vm": "BLOCKED: runtime absence is tested by a process-local override only.",
            "full_P0_03": "BLOCKED: clean VM and complete normal-UI acceptance evidence are still required.",
        }
        policy = report["environment"].get("uac_policy", {})
        report["real_uac_capability"] = {
            "status": "BLOCKED" if policy.get("EnableLUA") == 0 else "NOT_TESTED",
            "reason": "EnableLUA=0 was read from this machine" if policy.get("EnableLUA") == 0
                      else "A real consent/credential interaction has not been recorded",
        }
    except native.Blocked as error:
        report["error"] = str(error)
    except Exception as error:
        report.update(status="FAILED", error=str(error))
    finally:
        if before is not None:
            try:
                after = native.power_state()
                report["power_state_after"] = after
                report["power_state_unchanged"] = before == after
                if before != after:
                    report.update(status="FAILED", power_state_error="Read-only baseline hashes changed.")
            except Exception as error:
                report.update(status="FAILED", power_state_error=str(error))
        if any(item["status"] == "FAILED" for item in report["checks"].values()):
            report["status"] = "FAILED"
        report["implemented_checks_status"] = (
            "FAILED" if report["status"] == "FAILED" or any(item["status"] == "FAILED" for item in report["checks"].values()) else
            "PASS" if report["checks"] and all(item["status"] == "PASS" for item in report["checks"].values()) else "BLOCKED")
        if win:
            win.close(token)
        native.save(output / "distribution-acceptance.json", report, work)
        print(json.dumps({"status": report["status"], "implemented_checks_status": report["implemented_checks_status"],
                          "checks": {key: value["status"] for key, value in report["checks"].items()},
                          "report": "distribution-acceptance.json"}, ensure_ascii=False))
    return 1 if report["status"] == "FAILED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
