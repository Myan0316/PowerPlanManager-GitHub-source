"""Real Windows power writes on disposable CI plans, with restoration evidence.

This is a production-source API acceptance runner, not packaged GUI or UAC
acceptance. The final ZIP must match the checked-out source hashes. It refuses
to write without an explicit disposable-CI or local-disposable-write flag. All new
GUIDs are registered before any write, either from production session bindings
or for the separate native import control. A plan-list difference is never
treated as proof of ownership.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from native_ci import Blocked, Win32, extract_archive, public_token, save

IMPORT_STAGING_NODE = "StagingImport"
CLI_PLAN_NAME = re.compile(r"\s*\((.*)\)\s*\*?\s*")


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")


def snapshot_values(snapshot):
    require(not snapshot.get("SettingsError"), snapshot.get("SettingsError"))
    result = {}
    for item in snapshot["Settings"]:
        key = item["GroupId"] + "/" + item["SettingId"]
        require(key not in result, "A setting key appeared twice in the native snapshot.")
        result[key] = [item["AcValue"], item["DcValue"]]
    require(bool(result), "Native powercfg returned no settings.")
    return result


def hidden_attributes():
    """Read every Attributes value and key's existence; never write the registry.

    Keys without Attributes are deliberately retained. A changed dictionary can
    therefore mean a structural change, not necessarily a changed hidden bit.
    attribute_difference() makes that distinction without weakening equality.
    """
    import winreg
    root = r"SYSTEM\CurrentControlSet\Control\Power\PowerSettings"
    result = {}

    def visit(relative):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root + ("\\" + relative if relative else ""),
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            try:
                value, kind = winreg.QueryValueEx(key, "Attributes")
                if isinstance(value, bytes):
                    value = value.hex()
                result[relative] = {"present": True, "kind": kind, "value": value}
            except FileNotFoundError:
                result[relative] = {"present": False}
            index = 0
            while True:
                try:
                    child = winreg.EnumKey(key, index)
                except OSError as error:
                    if error.winerror == 259:
                        break
                    raise
                visit(relative + "\\" + child if relative else child)
                index += 1

    visit("")
    return result


def attribute_difference(before, after, owned=()):
    """Describe exact snapshot differences without leaking arbitrary registry text."""
    def public_path(path):
        parts = []
        for part in path.split("\\") if path else []:
            try:
                uuid.UUID(part)
                safe = part
            except ValueError:
                safe = part if (part.isdecimal() or part.lower() in {
                    "defaultpowerschemevalues", "possiblesettingindex"}) else (
                        "key-sha256-" + digest(part.encode("utf-8"))[:16])
            parts.append(safe)
        return "\\".join(parts)

    def public_state(state):
        if state is None:
            return {"node_exists": False}
        result = {"node_exists": True, "present": state["present"]}
        if state["present"]:
            result["kind"] = state["kind"]
            if type(state["value"]) is int:
                result["value"] = state["value"]
            else:
                result["value_sha256"] = digest(canonical(state["value"]))
                result["value_type"] = type(state["value"]).__name__
        return result

    added, removed = set(after) - set(before), set(before) - set(after)
    changed = {path for path in set(before) & set(after) if before[path] != after[path]}
    before_lower = {path.lower(): path for path in before}
    after_lower = {path.lower(): path for path in after}
    differences = []
    for path in sorted(added | removed | changed):
        old, new = before.get(path), after.get(path)
        category = "node_added" if path in added else "node_removed" if path in removed else "attributes_changed"
        counterpart = (after_lower.get(path.lower()) if path in removed else
                       before_lower.get(path.lower()) if path in added else None)
        if counterpart is not None and counterpart != path:
            other = after[counterpart] if path in removed else before[counterpart]
            if other == (old if old is not None else new):
                category = "path_case_changed"
        if category in ("node_added", "node_removed") and not (old or new)["present"]:
            category += "_without_attributes"
        differences.append({"path": public_path(path), "path_sha256": digest(path.encode("utf-8")),
                            "category": category, "before": public_state(old), "after": public_state(new),
                            "registered_plan_guids_in_path": sorted(
                                {part.lower() for part in path.split("\\")} & set(owned))})
    original_attributes = {path.lower(): state for path, state in before.items() if state["present"]}
    final_attributes = {path.lower(): state for path, state in after.items() if state["present"]}
    return {"exactly_unchanged": before == after,
            "attribute_values_unchanged_case_insensitive": original_attributes == final_attributes,
            "before_sha256": digest(canonical(before)), "after_sha256": digest(canonical(after)),
            "before_nodes": len(before), "after_nodes": len(after),
            "before_attribute_values": len(original_attributes), "after_attribute_values": len(final_attributes),
            "added_nodes": len(added), "removed_nodes": len(removed), "changed_existing_nodes": len(changed),
            "differences": differences,
            "ownership_note": "A registered GUID in a path is correlation, not proof of ownership of that registry key."}


def imported_root_diagnostic(before, after, *, include_existing=False):
    """Read the bounded import container without following a registry link.

    The name/hash selects a read, never sufficient evidence for an exception.
    Literal names are disclosed only on disposable hosted runners. Value data
    and unknown value names are never put in the report. Existing containers
    are also checked before any import and at every later checkpoint.
    """
    added = set(after) - set(before)
    existing = [path for path in after if path.lower() == IMPORT_STAGING_NODE.lower()]
    if include_existing and len(existing) == 1:
        path = existing[0]
    elif added == {IMPORT_STAGING_NODE}:
        path = IMPORT_STAGING_NODE
    else:
        return None
    report = {"status": "UNCONFIRMED", "path_sha256": digest(path.encode("utf-8")),
              "root_node_added_since_comparison": path in added, "literal_name_disclosed": False,
              "registry_writes": False, "new_node_link_target_followed": False}
    if (os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and re.fullmatch(r"[A-Za-z0-9_. -]{1,64}", path)):
        report.update(node_name=path, literal_name_disclosed=True)
    handle = ctypes.c_void_p()
    library = None
    try:
        import winreg
        library = ctypes.WinDLL(str(Path(os.environ["SystemRoot"]) / "System32" / "advapi32.dll"),
                                use_last_error=True)
        library.RegOpenKeyExW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32,
                                          ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        library.RegOpenKeyExW.restype = ctypes.c_int32
        library.RegCloseKey.argtypes = [ctypes.c_void_p]
        library.RegCloseKey.restype = ctypes.c_int32
        # REG_OPTION_OPEN_LINK reads the link object instead of resolving it.
        code = library.RegOpenKeyExW(int(winreg.HKEY_LOCAL_MACHINE),
            r"SYSTEM\CurrentControlSet\Control\Power\PowerSettings" + "\\" + path,
            0x00000008, winreg.KEY_READ | winreg.KEY_WOW64_64KEY, ctypes.byref(handle))
        if code:
            raise OSError(code, "RegOpenKeyExW diagnostic")
        initial_info = winreg.QueryInfoKey(handle.value)
        subkeys, value_count, _ = initial_info
        values = []
        link_marker = False
        for index in range(min(value_count, 128)):
            name, data, kind = winreg.EnumValue(handle.value, index)
            encoded = canonical(data.hex() if isinstance(data, bytes) else data)
            marker = name.lower() == "symboliclinkvalue" and kind == winreg.REG_LINK
            link_marker |= marker
            values.append({"name_sha256": digest(name.encode("utf-8")), "kind": kind,
                           "canonical_bytes": len(encoded), "data_sha256": digest(encoded),
                           "is_symbolic_link_value": marker})
        final_info = winreg.QueryInfoKey(handle.value)
        stable = initial_info == final_info
        report.update(status="OBSERVED" if stable else "UNSTABLE", subkey_count=subkeys,
                      value_count=value_count, empty_key=not subkeys and not value_count,
                      values=values, value_details_truncated=value_count > 128,
                      symbolic_link_marker_observed=link_marker,
                      link_observation="REG_OPTION_OPEN_LINK; checked REG_LINK SymbolicLinkValue, without reading its target key",
                      key_metadata_stable_during_read=stable)
    except Exception as error:
        report.update(status="READ_ERROR", exception_type=type(error).__name__,
                      winerror=getattr(error, "winerror", None) or getattr(error, "errno", None))
    finally:
        if handle.value and library is not None:
            try:
                code = library.RegCloseKey(handle)
                if code:
                    report.update(status="READ_ERROR", close_error=code)
            except Exception as error:
                report.update(status="READ_ERROR", close_exception_type=type(error).__name__)
    return report


def empty_import_container(diagnostic, path=IMPORT_STAGING_NODE):
    """An observed empty, stable, unlinked container; a name alone proves nothing."""
    return bool(diagnostic and diagnostic.get("status") == "OBSERVED"
                and diagnostic.get("path_sha256") == digest(path.encode("utf-8"))
                and diagnostic.get("subkey_count") == 0 and diagnostic.get("value_count") == 0
                and diagnostic.get("empty_key") is True and diagnostic.get("values") == []
                and diagnostic.get("value_details_truncated") is False
                and diagnostic.get("symbolic_link_marker_observed") is False
                and diagnostic.get("key_metadata_stable_during_read") is True
                and diagnostic.get("new_node_link_target_followed") is False
                and diagnostic.get("registry_writes") is False)


def attribute_gate(baseline, current, native_import=None, diagnostic=None):
    """Keep the original baseline immutable; explain only this run's native residue.

    Microsoft documents /import and its exported-file input, but does not
    document StagingImport's lifetime. This exception therefore requires the
    independently verified native command in this run, plus a fresh empty-key
    read on every checkpoint. It does not declare arbitrary empty keys harmless.
    """
    baseline_staging = [path for path in baseline if path.lower() == IMPORT_STAGING_NODE.lower()]
    current_staging = [path for path in current if path.lower() == IMPORT_STAGING_NODE.lower()]
    expected_native_state = {**baseline, IMPORT_STAGING_NODE: {"present": False}}
    proof = native_import or {}
    native_observed = (not baseline_staging and proof.get("status") == "CONFIRMED"
        and proof.get("kind") == "direct_trusted_powercfg_import"
        and proof.get("command_returncode") == 0
        and all(proof.get(field) is True for field in (
            "input_backup_sha256_verified", "new_guid_registered_before_write",
            "imported_plan_values_verified", "original_plan_state_verified",
            "original_active_preserved", "empty_staging_container_observed"))
        and proof.get("baseline_registry_sha256") == digest(canonical(baseline))
        and proof.get("post_import_registry_sha256") == digest(canonical(expected_native_state)))
    added = set(current) - set(baseline)
    originals_unchanged = all(path in current and current[path] == state
                              for path, state in baseline.items())
    attributes_unchanged = ({path: state for path, state in baseline.items() if state["present"]}
                            == {path: state for path, state in current.items() if state["present"]})
    structure_accepted = originals_unchanged and (not added or
        (native_observed and added == {IMPORT_STAGING_NODE}))
    staging_accepted = (not current_staging or (len(current_staging) == 1
        and current[current_staging[0]] == {"present": False}
        and empty_import_container(diagnostic, current_staging[0])))
    accepted = structure_accepted and attributes_unchanged and staging_accepted
    explained = bool(accepted and native_observed and added)
    return {"status": "PASS" if accepted else "FAILED",
            "original_nodes_and_attributes_exactly_unchanged": originals_unchanged,
            "attribute_values_exactly_unchanged": attributes_unchanged,
            "registry_structure_exactly_unchanged": baseline == current,
            "native_import_metadata_difference_explained": explained,
            "no_unknown_structure_changes": structure_accepted,
            "import_container_read_verified": staging_accepted,
            "classification": ("observed_native_import_empty_container_retained" if explained else
                               "exactly_unchanged" if accepted else "unexplained_or_unsafe_difference"),
            "basis": ("This run's direct native import, original-node equality, and a fresh empty-container read; "
                      "the original baseline and raw structural difference are retained." if explained else
                      "Original-node equality and any existing import container's empty-state read.")}


def trusted_native_powercfg():
    """Resolve the control executable using Windows, not PATH or product code.

    https://learn.microsoft.com/windows/win32/api/sysinfoapi/nf-sysinfoapi-getsystemdirectoryw
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    kernel.GetSystemDirectoryW.restype = ctypes.c_uint32
    buffer = ctypes.create_unicode_buffer(32768)
    size = kernel.GetSystemDirectoryW(buffer, len(buffer))
    require(0 < size < len(buffer), "Windows system directory could not be resolved.")
    executable = Path(buffer.value) / "powercfg.exe"
    require(executable.is_absolute() and executable.is_file(), "Native system powercfg.exe is unavailable.")
    return executable


def uac_policy():
    import winreg
    result = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System") as key:
        for name in ("EnableLUA", "ConsentPromptBehaviorAdmin", "ConsentPromptBehaviorUser",
                     "PromptOnSecureDesktop"):
            try:
                result[name] = winreg.QueryValueEx(key, name)[0]
            except FileNotFoundError:
                result[name] = None
    return result


class GUID(ctypes.Structure):
    _fields_ = [("bytes", ctypes.c_ubyte * 16)]


class NativeValues:
    """Independent AC/DC oracle: PowrProf value APIs, not the product parser."""

    def __init__(self):
        dll = Path(os.environ["SystemRoot"]) / "System32" / "powrprof.dll"
        self.library = ctypes.WinDLL(str(dll), use_last_error=True)
        for side in ("AC", "DC"):
            function = getattr(self.library, "PowerRead" + side + "ValueIndex")
            function.argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(GUID),
                                 ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_uint32)]
            function.restype = ctypes.c_uint32

    def read(self, plan, group, setting):
        guids = [GUID.from_buffer_copy(uuid.UUID(text).bytes_le)
                 for text in (plan, group, setting)]
        values = []
        for side in ("AC", "DC"):
            value = ctypes.c_uint32()
            code = getattr(self.library, "PowerRead" + side + "ValueIndex")(
                None, *(ctypes.byref(item) for item in guids), ctypes.byref(value))
            if code:
                raise OSError(code, "PowerRead" + side + "ValueIndex failed")
            values.append(int(value.value))
        return values


class Acceptance:
    def __init__(self, report, directory):
        from core.common import app_settings
        from core.platform import elevation
        from core.power import plans, power_plans, presets
        from core.platform import privileged
        from core.power import settings
        from core.platform import system
        from desktop.app.api import PlanApi
        from desktop.rules.autoswitch import AutoSwitcher
        self.app_settings = app_settings
        self.elevation, self.plans, self.power = elevation, plans, power_plans
        self.presets, self.privileged = presets, privileged
        self.settings, self.system = settings, system
        self.PlanApi, self.AutoSwitcher = PlanApi, AutoSwitcher
        self.report, self.directory = report, directory
        self.original = {}
        self.owned = {}
        self.original_active = None
        self.initial_attributes = None
        self.last_attributes = None
        self.native_import_evidence = None
        self.preparation_complete = False
        self.original_open = privileged.open_session
        self.api = None
        self.switchers = []
        self.children = []
        self.oracle = NativeValues()
        self.started = time.monotonic()
        self.timeline_lock = threading.Lock()
        self.report["timeline"] = []
        self.report["hidden_attribute_observations"] = []

    def event(self, action, **data):
        with self.timeline_lock:
            self.report["timeline"].append({"seconds": round(time.monotonic() - self.started, 3),
                                            "action": action, **data})

    def list_ids(self):
        return {item["id"] for item in self.power.list_plans()}

    def attribute_checkpoint(self, stage, current=None, *, enforce=True):
        current = hidden_attributes() if current is None else current
        number = len(self.report["hidden_attribute_observations"])
        # Full paths/values stay private; public reports contain only GUID paths,
        # numeric attributes, and hashes for any unexpected string data.
        (self.directory / f"hidden-attributes-{number:03d}.private.json").write_bytes(canonical(current))
        comparison = attribute_difference(self.last_attributes if self.last_attributes is not None else current,
                                          current, self.owned)
        baseline = self.initial_attributes if self.initial_attributes is not None else current
        diagnostic = imported_root_diagnostic(baseline, current, include_existing=True)
        gate = attribute_gate(baseline, current, self.native_import_evidence, diagnostic)
        entry = {"stage": stage, "seconds": round(time.monotonic() - self.started, 3), **comparison,
                 "baseline_comparison": attribute_difference(baseline, current, self.owned),
                 "validation": gate}
        if diagnostic is not None:
            entry["import_container_diagnostic"] = diagnostic
            if diagnostic["root_node_added_since_comparison"]:
                entry["added_root_diagnostic"] = diagnostic
        self.report["hidden_attribute_observations"].append(entry)
        if not comparison["exactly_unchanged"]:
            self.report.setdefault("first_hidden_attribute_change", entry)
        if gate["status"] != "PASS":
            self.report.setdefault("first_unexplained_hidden_attribute_change", entry)
        self.last_attributes = current
        require(not enforce or gate["status"] == "PASS",
                "Unexplained Attributes/registry snapshot change at " + stage +
                "; further test writes are stopped, see first_unexplained_hidden_attribute_change.")
        return current

    def prepare(self):
        plans = self.power.list_plans()
        self.original_active = self.power.get_active_plan_id()
        require(self.original_active in {item["id"] for item in plans}, "Active plan is not in baseline.")
        self.initial_attributes = hidden_attributes()
        self.attribute_checkpoint("initial_baseline", self.initial_attributes, enforce=False)
        initial = self.report["hidden_attribute_observations"][-1]
        self.report["import_container_preflight"] = {
            "status": "PASS" if initial["validation"]["status"] == "PASS" else "BLOCKED",
            "diagnostic": initial.get("import_container_diagnostic"), "system_writes_started": False}
        if initial["validation"]["status"] != "PASS":
            raise Blocked("An existing import container is not confirmed empty, stable and unlinked; no test writes started.")
        original_dir = self.directory / "original-backups"
        original_dir.mkdir()
        for item in plans:
            plan_id = item["id"]
            raw = self.system.powercfg("/qh", plan_id)
            values = snapshot_values(self.settings.snapshot(plan_id, True))
            backup = Path(self.plans.export_plan(plan_id, str(original_dir / (plan_id + ".pow"))))
            self.original[plan_id] = {"name": item["name"], "qh_sha256": digest(raw.encode("utf-8")),
                                      "values": values, "backup": backup,
                                      "backup_sha256": digest(backup.read_bytes())}
        self.report["baseline"] = {"active": self.original_active,
            "plans": [{"id": identifier, "qh_sha256": item["qh_sha256"],
                       "setting_count": len(item["values"]), "backup_sha256": item["backup_sha256"]}
                      for identifier, item in self.original.items()],
            "hidden_attributes_sha256": digest(canonical(self.initial_attributes)),
            "hidden_attribute_nodes": len(self.initial_attributes)}
        self.api = self.PlanApi()
        self.privileged.open_session = self.observe_session
        self.attribute_checkpoint("baseline_and_backups_complete")
        self.event("baseline_and_backups_complete", original_plan_count=len(self.original))
        self.preparation_complete = True

    def native_import_control_case(self):
        """A declared native command control, after baseline and before product writes.

        No baseline is replaced. /import's input is the private original backup,
        hash checked against prepare(); the target GUID is registered first.
        https://learn.microsoft.com/windows-hardware/design/device-experiences/powercfg-command-line-options#import
        """
        entry = self.report["checks"]["native_import_control"]
        entry["evidence"] = "real direct Windows powercfg.exe import control; not a product API case"
        original = self.original[self.original_active]
        backup = original["backup"]
        require(backup.is_file() and digest(backup.read_bytes()) == original["backup_sha256"],
                "Native import input does not match the private baseline backup.")
        executable = trusted_native_powercfg()
        entry.update(source_plan=self.original_active, input_backup_sha256=original["backup_sha256"],
                     executable_source="GetSystemDirectoryW/powercfg.exe",
                     executable_sha256=digest(executable.read_bytes()), commands=[])
        self.attribute_checkpoint("native_import_before_command")
        identifier = str(uuid.uuid4())
        require(identifier not in self.original and identifier not in self.owned
                and identifier not in self.list_ids(), "Native control GUID already exists.")
        self.owned[identifier] = {"operation": "native_import_control", "registered_before_write": True,
                                  "name": None, "deleted": False}
        entry["imported_plan"] = identifier
        self.event("register_new_guid", plan=identifier, operation="native_import_control")
        self.checkpoint()

        def command(operation, *arguments):
            record = {"operation": operation, "target_guid": identifier, "status": "RUNNING"}
            entry["commands"].append(record)
            self.event("native_control_command_start", operation=operation, plan=identifier)
            try:
                result = subprocess.run([str(executable), operation, *arguments],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                    creationflags=0x08000000, check=False)
                record.update(status="PASS" if result.returncode == 0 else "FAILED",
                              returncode=result.returncode, stdout_sha256=digest(result.stdout),
                              stderr_sha256=digest(result.stderr))
                return result.returncode
            except Exception as error:
                record.update(status="FAILED", exception_type=type(error).__name__)
                raise
            finally:
                self.event("native_control_command_end", operation=operation, plan=identifier,
                           status=record["status"], returncode=record.get("returncode"))

        returncode = command("/import", str(backup), identifier)
        current = hidden_attributes()
        diagnostic = imported_root_diagnostic(self.initial_attributes, current, include_existing=True)
        entry["post_import_structure"] = attribute_difference(self.initial_attributes, current, self.owned)
        entry["post_import_container"] = diagnostic
        require(returncode == 0, "Native powercfg import returned a nonzero exit code.")
        require(self.list_ids() == set(self.original) | {identifier},
                "Native import changed the plan list beyond its pre-registered GUID.")
        # Read every imported AC/DC pair with PowrProf independently of powercfg's parser.
        entry["imported_values_sha256"] = self.verify_values(identifier, original["values"], original["values"])
        entry["native_readback_setting_count"] = len(original["values"])
        require(self.power.get_active_plan_id() == self.original_active, "Native import changed the active plan.")
        original_checks = entry["original_plan_readback"] = {}
        current_names = {item["id"]: item["name"] for item in self.power.list_plans()}
        for plan_id, baseline in self.original.items():
            require(current_names.get(plan_id) == baseline["name"], "Native import changed an original plan name.")
            require(snapshot_values(self.settings.snapshot(plan_id, True)) == baseline["values"],
                    "Native import changed original AC/DC values.")
            require(digest(self.system.powercfg("/qh", plan_id).encode("utf-8")) == baseline["qh_sha256"],
                    "Native import changed an original raw /qh snapshot.")
            require(baseline["backup"].is_file() and digest(baseline["backup"].read_bytes()) == baseline["backup_sha256"],
                    "A private baseline backup changed during the native import control.")
            original_checks[plan_id] = "PASS"
        evidence = {"status": "CONFIRMED", "kind": "direct_trusted_powercfg_import",
                    "command_returncode": returncode, "input_backup_sha256_verified": True,
                    "new_guid_registered_before_write": True, "imported_plan_values_verified": True,
                    "original_plan_state_verified": True, "original_active_preserved": True,
                    "empty_staging_container_observed": empty_import_container(diagnostic),
                    "baseline_registry_sha256": digest(canonical(self.initial_attributes)),
                    "post_import_registry_sha256": digest(canonical(current))}
        gate = attribute_gate(self.initial_attributes, current, evidence, diagnostic)
        entry["metadata_observation"] = {**evidence, "validation": gate}
        if gate["status"] == "PASS":
            self.native_import_evidence = evidence
        # The command's full structural difference is reported even when qualification fails.
        self.attribute_checkpoint("native_import_after_command", current)
        self.attribute_checkpoint("native_import_before_cleanup")
        self.restore_active()
        require(identifier in self.owned and identifier not in self.original, "Unsafe native cleanup target.")
        require(command("/delete", identifier) == 0, "Native control plan deletion failed.")
        require(identifier not in self.list_ids(), "Native control plan deletion was not confirmed.")
        self.owned[identifier]["deleted"] = True
        self.checkpoint()
        entry["cleanup"] = {"status": "PASS", "owned_guid_deleted": identifier,
                            "registry_keys_deleted": False}
        self.attribute_checkpoint("native_import_after_cleanup")
        return {"original_baseline_replaced": False, "metadata_exception_source": "this_run_only"}

    def observe_session(self, operation, **binding):
        """Observe real production binding; never replace a primitive or result."""
        if operation in ("copy", "preset", "import", "draftCopy"):
            identifier = binding["new_id"]
            require(identifier not in self.original and identifier not in self.owned,
                    "A production operation attempted to reuse an existing GUID.")
            require(identifier not in self.list_ids(), "New GUID already exists before registration.")
            self.owned[identifier] = {"operation": operation, "registered_before_write": True,
                                       "name": binding.get("name"), "deleted": False}
            self.event("register_new_guid", plan=identifier, operation=operation)
            self.checkpoint()
        elif operation in ("save", "rename", "delete"):
            require(binding["plan_id"] in self.owned,
                    "Acceptance runner refused to modify a plan it does not own.")
        elif operation == "activate":
            require(binding["plan_id"] in self.owned or binding["plan_id"] == self.original_active,
                    "Activation target is outside the acceptance scope.")
        elif operation not in ("export", "diagnostics"):
            raise AssertionError("Unexpected production write session: " + operation)
        return self.original_open(operation, **binding)

    def checkpoint(self):
        # A private recovery ledger survives a harness exception. It is never
        # included in the public source archive or uploaded as arbitrary data.
        (self.directory / "recovery-ledger.json").write_text(json.dumps({
            "original_active": self.original_active, "owned": self.owned,
            "original_ids": list(self.original)}, indent=2), encoding="utf-8")

    def check(self, name, action, *, injected=False):
        entry = {"status": "FAILED", "action_status": "NOT_RUN", "evidence": "real Windows production-source API",
                 "fault_injected": injected}
        self.report["checks"][name] = entry
        self.event("case_start", case=name)
        try:
            self.attribute_checkpoint("before_" + name)
            entry["action_status"] = "RUNNING"
            details = action()
            entry.update(details or {})
            entry["action_status"] = "PASS"
            entry["status"] = "PASS"
        except Blocked as error:
            if entry["action_status"] == "RUNNING":
                entry["action_status"] = "BLOCKED"
            entry.update(status="BLOCKED", error=str(error))
        except Exception as error:
            if entry["action_status"] == "RUNNING":
                entry["action_status"] = "FAILED"
            entry.update(error=str(error), traceback=traceback.format_exc())
        finally:
            try:
                self.attribute_checkpoint("after_" + name)
            except Exception as error:
                entry.update(status="FAILED", hidden_attribute_observation_error=str(error))
            self.event("case_end", case=name, status=entry["status"])
        return entry["status"] == "PASS"

    def restore_active(self):
        if self.power.get_active_plan_id() != self.original_active:
            self.system.powercfg("/setactive", self.original_active)
        require(self.power.get_active_plan_id() == self.original_active,
                "Original active plan could not be restored.")

    def own_plan(self, suffix):
        result = self.plans.copy_plan(self.original_active, "PPM acceptance " + suffix + " " + uuid.uuid4().hex[:8])
        require(result["id"] in self.owned, "Created plan was not registered before its write.")
        return result

    def delete_owned(self, identifier):
        require(identifier in self.owned and identifier not in self.original, "Unsafe deletion target.")
        self.restore_active()
        plan = self.plans.get_managed_plan(identifier)
        backup = self.plans.delete_plan(identifier, plan["name"], self.directory / "operation-backups")
        require(Path(backup).is_file() and identifier not in self.list_ids(), "Deletion was not verified.")
        self.owned[identifier]["deleted"] = True
        self.checkpoint()

    def verify_values(self, identifier, expected, native_keys=()):
        actual = snapshot_values(self.settings.snapshot(identifier, True))
        require(actual == expected, "Full powercfg setting values differ from the expected copy.")
        for key in native_keys:
            group, setting = key.split("/")
            require(self.oracle.read(identifier, group, setting) == expected[key],
                    "Independent PowrProf AC/DC read-back mismatch: " + key)
        return digest(canonical(actual))

    @staticmethod
    def alternative(setting, current, excluded=()):
        choices = [item["Value"] for item in setting.get("Choices") or []]
        if not choices:
            minimum, maximum, step = setting.get("Min"), setting.get("Max"), setting.get("Increment")
            if minimum is None or maximum is None or not step:
                raise Blocked("This native setting does not expose writable metadata.")
            candidates = [current + step, current - step, minimum, minimum + step,
                          minimum + 2 * step, maximum]
            choices = [value for value in candidates if minimum <= value <= maximum
                       and (value - minimum) % step == 0]
        for value in choices:
            if value != current and value not in excluded:
                return value
        raise Blocked("The native setting has no alternate valid value for this scenario.")

    def preset_case(self, preset_id, index):
        bases = list(self.original)
        base = bases[index % len(bases)]
        expected = copy.deepcopy(self.original[base]["values"])
        preview = self.presets.preview(preset_id, base)
        candidates = [item for item in preview["Items"] if item.get("Selected")]
        if not candidates:
            raise Blocked("Preset has no locally writable changed setting on this machine.")
        omitted = candidates[-1] if len(candidates) > 1 else None
        selected = candidates[:-1] if omitted else candidates
        items, native_keys = [], []
        tweak = None
        for item in selected:
            request = {"GroupId": item["GroupId"], "SettingId": item["SettingId"], "Name": item["Name"]}
            for side_index, side in enumerate(("Ac", "Dc")):
                value = item[side]["Target"]
                if tweak is None and item[side]["Changed"]:
                    metadata = next(s for s in self.settings.snapshot(base, True)["Settings"]
                                    if s["GroupId"] == item["GroupId"] and s["SettingId"] == item["SettingId"])
                    try:
                        value = self.alternative(metadata, value, [item[side]["Current"]])
                        tweak = {"key": item["Key"], "side": side, "value": value}
                    except Blocked:
                        pass
                request[side] = value
                expected[item["Key"]][side_index] = value
            items.append(request)
            native_keys.append(item["Key"])
        previous = self.power.get_active_plan_id()
        expected_name = "PPM 验收 " + preset_id + " " + uuid.uuid4().hex[:8]
        result = self.presets.create(base, expected_name, items, activate=bool(index % 2))
        identifier = result["PlanId"]
        require(identifier in self.owned and identifier not in self.original, "Preset did not create an independent registered GUID.")
        require(result["Complete"] and not result["Unconfirmed"] and not result["Failed"],
                "Preset did not complete: " + json.dumps(result, ensure_ascii=False))
        native_name = self.power._read_plan_name(identifier)
        # PLAN_ID consumes the GUID prefix. PLAN only checks the remaining
        # suffix in production, where the exact name comes from PowrProf.
        cli_rows = [CLI_PLAN_NAME.fullmatch(line[prefix.end():])
                    for line in self.system.powercfg("/list").splitlines()
                    if (prefix := self.power.PLAN_ID.match(line)) and prefix[1].lower() == identifier]
        require(native_name == expected_name, "The created preset's exact Unicode name did not read back.")
        require(len(cli_rows) == 1 and cli_rows[0] is not None,
                "The created preset could not be located in CLI name evidence.")
        cli_name = cli_rows[0][1]
        name_evidence = {"expected_sha256": digest(expected_name.encode("utf-8")),
                         "native_sha256": digest(native_name.encode("utf-8")),
                         "cli_sha256": digest(cli_name.encode("utf-8")),
                         "native_matches_expected": native_name == expected_name,
                         "cli_matches_native": cli_name == native_name,
                         "scope": "only this run's newly created preset; original names omitted"}
        value_hash = self.verify_values(identifier, expected, native_keys)
        require(snapshot_values(self.settings.snapshot(base, True)) == self.original[base]["values"],
                "Preset changed its base plan.")
        require(self.power.get_active_plan_id() == (identifier if index % 2 else previous),
                "Preset activation choice was not respected.")
        exported = Path(self.plans.export_plan(identifier, str(self.directory / (preset_id + ".pow"))))
        require(exported.is_file() and exported.stat().st_size > 0, "Preset export did not create a backup.")
        self.power.activate(identifier)
        require(self.power.get_active_plan_id() == identifier, "Later preset activation did not take effect.")
        self.restore_active()
        self.delete_owned(identifier)
        return {"base": base, "new_plan": identifier, "activate_immediately": bool(index % 2),
                "selected_keys": native_keys, "omitted_key": omitted["Key"] if omitted else None,
                "local_skips": [{"key": item["Key"], "status": item["Status"], "note": item.get("Note")}
                                for item in preview["Items"] if not item.get("Selected")],
                "custom_value": tweak, "values_sha256": value_hash, "unicode_name_readback": name_evidence,
                "export_sha256": digest(exported.read_bytes()), "deleted_after_readback": True}

    def validation_case(self):
        data = self.settings.snapshot(self.original_active, True)
        candidates = data["Settings"]
        scenarios = []
        numeric = next((s for s in candidates if not s.get("Choices") and s.get("Max") is not None
                        and s["Max"] < 4294967295 and not self.settings.read_only_reason(s, s.get("AcValue"))), None)
        if numeric:
            scenarios.append(("range", numeric, numeric["Max"] + 1))
        stepped = next((s for s in candidates if not s.get("Choices") and (s.get("Increment") or 0) > 1
                        and s.get("Min") is not None and s.get("Max", 0) > s["Min"] + 1), None)
        if stepped:
            scenarios.append(("step", stepped, stepped["Min"] + 1))
        enum = next((s for s in candidates if s.get("Choices") and
                     not self.settings.read_only_reason(s, s.get("AcValue"))), None)
        if enum:
            values = {item["Value"] for item in enum["Choices"]}
            invalid = next(value for value in range(1000) if value not in values)
            scenarios.append(("enum", enum, invalid))
        require(bool(scenarios), "No metadata validation scenario was available.")
        outcomes = []
        for kind, setting, invalid in scenarios:
            before_ids, registrations = self.list_ids(), set(self.owned)
            try:
                self.presets.create(self.original_active, "PPM invalid must not create", [{
                    "GroupId": setting["GroupId"], "SettingId": setting["SettingId"], "Ac": invalid}], False)
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid preset value was accepted: " + kind)
            require(self.list_ids() == before_ids and set(self.owned) == registrations,
                    "Invalid preset reached duplication/session creation.")
            outcomes.append({"kind": kind, "setting": setting["SettingId"], "value": invalid})
        return {"invalid_values_rejected_before_copy": outcomes,
                "unavailable_native_metadata_scenarios": [name for name in ("range", "step", "enum")
                                                          if name not in {item[0] for item in scenarios}]}

    def save_and_import_case(self):
        plan = self.own_plan("save")
        identifier = plan["id"]
        values = snapshot_values(self.settings.snapshot(identifier, True))
        group, setting_id = self.presets.SETTINGS["display_off"][:2]
        setting = self.settings.get_managed_setting(identifier, group, setting_id)
        ac = self.alternative(setting, setting["AcValue"])
        dc = self.alternative(setting, setting["DcValue"])
        require(self.power.get_active_plan_id() == self.original_active, "Copy changed the active plan.")
        result = self.settings.save_setting(identifier, setting, ac, dc, self.directory / "operation-backups")
        require(result["Changed"] and Path(result["BackupPath"]).is_file(), "Native save did not back up its target.")
        values[group + "/" + setting_id] = [ac, dc]
        self.verify_values(identifier, values, [group + "/" + setting_id])
        require(self.power.get_active_plan_id() == self.original_active, "Saving viewed plan activated it.")
        new_name = "PPM 改名 中文 空格 " + uuid.uuid4().hex[:8]
        renamed, backup = self.plans.rename_plan(identifier, new_name, plan["name"], self.directory / "operation-backups")
        require(renamed["id"] == identifier and renamed["name"] == new_name and Path(backup).is_file(),
                "Rename or its backup was not confirmed.")
        exported = Path(self.plans.export_plan(identifier, str(self.directory / "saved-export.pow")))
        self.attribute_checkpoint("save_rename_export_before_import")
        restored = self.plans.import_plan(str(exported))
        self.attribute_checkpoint("save_rename_export_after_import")
        require(restored["id"] in self.owned and restored["id"] != identifier, "Import did not use an independent new GUID.")
        self.verify_values(restored["id"], values, [group + "/" + setting_id])
        require(self.power.get_active_plan_id() == self.original_active, "Import changed the active plan.")
        self.delete_owned(restored["id"])
        self.delete_owned(identifier)
        return {"saved_plan": identifier, "imported_plan": restored["id"],
                "native_ac_dc": [ac, dc], "export_sha256": digest(exported.read_bytes()),
                "original_active_preserved": True}

    @contextlib.contextmanager
    def injected_set_value(self, callback):
        original = self.privileged.WriteSession.set_value
        def wrapped(session, side, value, expected_ac, expected_dc):
            return callback(original, session, side, value, expected_ac, expected_dc)
        self.privileged.WriteSession.set_value = wrapped
        try:
            yield
        finally:
            self.privileged.WriteSession.set_value = original

    def failure_case(self, external=False, unknown=False):
        plan = self.own_plan("fault")
        identifier = plan["id"]
        group, setting_id = self.presets.SETTINGS["display_off"][:2]
        setting = self.settings.get_managed_setting(identifier, group, setting_id)
        old = [setting["AcValue"], setting["DcValue"]]
        target = [self.alternative(setting, old[0]), self.alternative(setting, old[1])]
        external_ac = self.alternative(setting, old[0], target) if external else None
        injected = []

        def failure(original, session, side, value, ac, dc):
            require(session.config.plan_id == identifier, "Injected fault escaped its registered copy.")
            if not injected and unknown and side == "Ac":
                result = original(session, side, value, ac, dc)
                require(self.oracle.read(identifier, group, setting_id)[0] == value,
                        "AC write was not actually completed before injected transport loss.")
                injected.append("result_lost_after_real_ac_write")
                raise self.elevation.ElevationUnconfirmed("AC write completed; acceptance injected lost confirmation.")
            if not injected and not unknown and side == "Dc":
                require(self.oracle.read(identifier, group, setting_id)[0] == target[0],
                        "AC write did not precede the injected DC failure.")
                if external:
                    self.system.powercfg("/setacvalueindex", identifier, group, setting_id, str(external_ac))
                injected.append("external_ac_then_dc_denied" if external else "dc_denied_after_real_ac_write")
                raise self.elevation.ElevationDenied("Acceptance injected a pre-write DC denial.")
            return original(session, side, value, ac, dc)

        with self.injected_set_value(failure):
            try:
                self.api.operation("save", {"id": identifier, "setting": setting,
                                            "ac": target[0], "dc": target[1]})
            except (RuntimeError, self.elevation.ElevationError) as error:
                if not injected:
                    cause = error
                    while cause.__cause__ is not None:
                        cause = cause.__cause__
                    raise AssertionError(
                        f"Save stopped before injection: {type(error).__name__}, "
                        f"cause={type(cause).__name__}, winerror={getattr(cause, 'winerror', None)}"
                    ) from error
                message = str(error)
            else:
                raise AssertionError("Injected failure was reported as success.")
        require(len(injected) == 1, "Fault injection did not execute exactly once.")
        expected = [external_ac if external else old[0], old[1]]
        require(self.oracle.read(identifier, group, setting_id) == expected,
                "Rollback overwrote external AC state or failed to restore the owned write.")
        if unknown:
            require(self.api._unknown_state, "Unknown write did not engage the global API guard.")
            registrations = set(self.owned)
            try:
                self.api.operation("copy", {"id": identifier, "name": "PPM guarded copy must not exist"})
            except RuntimeError:
                pass
            else:
                raise AssertionError("An unconfirmed write allowed a new operation.")
            require(set(self.owned) == registrations, "Unknown guard was checked after starting a new session.")
            self.api.list_plans()
            require(not self.api._unknown_state, "Successful real target read-back did not clear the guard.")
        self.delete_owned(identifier)
        return {"plan": identifier, "injection": injected[0], "ac_dc_before": old,
                "ac_dc_after": expected, "error_message": message,
                "unknown_guard_and_recovery_verified": unknown}

    def draft_copy_case(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from desktop.app import api as desktop_api

        base = self.original_active
        original = self.original[base]["values"]
        group, setting_id = self.presets.SETTINGS["display_off"][:2]
        selected = self.settings.get_managed_setting(base, group, setting_id)
        target = self.alternative(selected, selected["AcValue"])
        key = group + "/" + setting_id
        raw = json.dumps({"schema_version": 1, "plan_id": base, "supply": "ac", "changes": [{
            "group_id": group, "setting_id": setting_id, "value": target, "unit": "s",
        }]})
        name = "PPM 辅助副本 " + uuid.uuid4().hex[:8]

        # Model only the existing visible-window/dialog seam. The actual
        # production review, one-use confirmation and plan I/O remain intact.
        # This does not validate real GUI visibility or native dialog/UAC.
        decisions = iter((("仅创建副本，不启用", True),
                          ("启用已核对的副本", False),
                          ("启用已核对的副本", True)))
        consent = []

        def confirm(title, _text):
            expected_title, answer = next(decisions, (None, False))
            require(title == expected_title, "Unexpected native confirmation in the draft fixture.")
            consent.append(title)
            return answer

        window = SimpleNamespace(create_confirmation_dialog=confirm)
        with patch.object(desktop_api.webview, "windows", [window]):
            checked = self.api.review_draft_copy_locally(raw, name)
            require(checked["status"] == "review_only", "The local draft did not return a read-only review.")
            ticket = checked["review_id"]
            initial_ids = self.list_ids()
            result = self.api.create_local_draft_copy(ticket)
            require(result["status"] == "verified" and result.get("plan_id"),
                    "Reviewed copy creation was not verified: " + str(result))
            identifier = result["plan_id"]
            require(self.api.create_local_draft_copy(ticket) == result and len(consent) == 1,
                    "Repeated review ID executed twice, asked again or lost its receipt.")
            require(identifier in self.owned and self.list_ids() - initial_ids == {identifier},
                    "The local draft did not create exactly one registered copy.")
            require(self.power.get_active_plan_id() == base and self.power._read_plan_name(identifier) == name,
                    "Reviewed copy changed the active plan or lost its exact name.")
            require(snapshot_values(self.settings.snapshot(base, True)) == original,
                    "The assistant draft modified the original base.")
            expected = copy.deepcopy(original)
            expected[key][0] = target
            values_hash = self.verify_values(identifier, expected, [key])
            backup = Path(result["backup_path"])
            require(backup.is_file() and backup.stat().st_size, "No baseline backup was saved before the reviewed copy.")
            self.plans.assert_plan_file(backup)
            backup_hash = digest(backup.read_bytes())

            cancelled = self.api.activate_local_draft_copy(ticket)
            require(cancelled["status"] == "cancelled" and self.power.get_active_plan_id() == base,
                    "Declining the separate activation changed the active plan.")
            applied = self.api.activate_local_draft_copy(ticket)
            require(applied["status"] == "verified" and applied["previous_id"] == base
                    and self.power.get_active_plan_id() == identifier,
                    "Separately confirmed activation did not read back the expected copy.")
            require(self.api.local_draft_copy_result(ticket).get("activation") == "verified",
                    "The activation was not recorded on the original receipt.")
            require(len(consent) == 3, "Creation and separate activation confirmations were not distinguished.")
            self.api.restore_previous(identifier, base)
            require(self.power.get_active_plan_id() == base and self.verify_values(identifier, expected, [key]) == values_hash,
                    "Restoration did not preserve the independent copy.")

        # B6: real external switch to C invalidates the application's
        # previous B->A record for writes, even before the UI refreshes.
        external = self.own_plan("draft-switch-external")["id"]
        self.api.activate(identifier, expected_active=base)
        self.power.activate(external, expected_active=identifier)
        try:
            self.api.restore_previous(identifier, base)
        except ValueError:
            pass
        else:
            raise AssertionError("Stale restoration did not reject external plan C.")
        require(self.power.get_active_plan_id() == external, "Stale restoration covered external plan C.")
        self.restore_active()
        self.delete_owned(external)
        self.delete_owned(identifier)
        return {"copy_count": 1, "activated": False, "base_unchanged": True, "side": "ac",
                "values_sha256": values_hash, "backup_sha256": backup_hash,
                "separate_activation_and_restore": True, "external_plan_preserved": True,
                "confirmation_coverage": "simulated dialog decisions; actual Windows plan operations; not native dialog/UAC"}

    def partial_preset_case(self):
        base = self.original_active
        group, setting_id = self.presets.SETTINGS["display_off"][:2]
        setting = self.settings.get_managed_setting(base, group, setting_id)
        ac, dc = setting["AcValue"], setting["DcValue"]
        target = self.alternative(setting, ac)
        require(self.oracle.read(base, group, setting_id) == [ac, dc],
                "The original values were not natively verified before the partial-copy scenario.")
        items = [{"GroupId": group, "SettingId": setting_id,
                  "Name": "关闭显示器", "Ac": target}]
        denied_targets = []
        original = self.privileged.WriteSession.rename

        def denied(session, plan_id, name, expected_name):
            require(plan_id in self.owned and session.config.operation == "preset",
                    "Unexpected injected rename target.")
            require(plan_id in self.list_ids(), "Expected the real duplicate before the injected failure.")
            denied_targets.append(plan_id)
            raise self.elevation.ElevationDenied("Acceptance injected rename failure after real duplication.")

        before = self.list_ids()
        self.privileged.WriteSession.rename = denied
        try:
            result = self.presets.create(base, "PPM partial preset", items, activate=True, expected_active=base)
        finally:
            self.privileged.WriteSession.rename = original
        require(not result["Complete"] and result["Stage"] == "rename" and result["Error"],
                "Partial preset did not identify the failing stage.")
        require(denied_targets == [result["PlanId"]], "The rename fault did not hit this duplicate exactly once.")
        require(result["PlanId"] in self.owned and self.list_ids() - before == {result["PlanId"]},
                "Partial preset lost its GUID or duplicated more than once.")
        require(not result["Activated"] and self.power.get_active_plan_id() == base,
                "Partial preset was automatically activated.")
        require(self.oracle.read(base, group, setting_id) == [ac, dc] and
                self.oracle.read(result["PlanId"], group, setting_id) == [ac, dc],
                "Rename failure did not preserve the selected setting on both base and copy.")
        self.delete_owned(result["PlanId"])
        return {"new_plan": result["PlanId"], "stage": result["Stage"], "error_message": result["Error"],
                "injection": "rename denied after native duplicate", "copy_count": 1,
                "requested_changed_ac": target, "native_ac_dc_unmodified": [ac, dc]}

    def stale_save_case(self):
        plan = self.own_plan("external")
        identifier = plan["id"]
        group, setting_id = self.presets.SETTINGS["display_off"][:2]
        setting = self.settings.get_managed_setting(identifier, group, setting_id)
        external = self.alternative(setting, setting["AcValue"])
        requested = self.alternative(setting, setting["AcValue"], [external])
        self.system.powercfg("/setacvalueindex", identifier, group, setting_id, str(external))
        try:
            self.settings.save_setting(identifier, setting, requested, setting["DcValue"],
                                       self.directory / "operation-backups")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Stale expected values overwrote a real external change.")
        actual = self.oracle.read(identifier, group, setting_id)
        require(actual == [external, setting["DcValue"]], "Stale save altered the external state.")
        self.delete_owned(identifier)
        return {"plan": identifier, "retained_native_ac_dc": actual}

    def wait_for(self, condition, timeout, description):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.15)
        raise AssertionError("Timed out waiting for " + description)

    def hold_active(self, identifier, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            require(self.power.get_active_plan_id() == identifier, "Active plan changed during required hold period.")
            time.sleep(.3)

    def trigger(self, executable):
        child = subprocess.Popen([str(executable), "-n", "180", "-w", "1000", "127.0.0.1"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 creationflags=0x08000000)
        self.children.append(child)
        self.event("trigger_started", pid=child.pid, image=executable.name)
        time.sleep(.2)
        require(child.poll() is None, "Owned trigger executable did not remain running.")
        return child

    def stop_trigger(self, child):
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)
        self.event("trigger_stopped", pid=child.pid)

    def autoswitch_case(self):
        previous = self.own_plan("auto-previous")["id"]
        target = self.own_plan("auto-target")["id"]
        fallback = self.own_plan("auto-fallback")["id"]
        executable = self.directory / ("ppm-trigger-" + uuid.uuid4().hex[:8] + ".exe")
        shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", executable)
        from core.scheduling import processes
        require(executable.name.lower() not in processes.process_names(), "Trigger image unexpectedly exists already.")
        events = []
        def notify(event):
            entry = {"seconds": round(time.monotonic() - self.started, 3), **event}
            events.append(entry)
            self.event("autoswitch_event", event=entry)
        switcher = self.AutoSwitcher(notify=notify)
        self.switchers.append(switcher)
        config = {**self.app_settings.DEFAULT_AUTOSWITCH, "Enabled": True,
                  "Processes": [executable.name], "TargetPlan": target,
                  "Restore": "previous", "RestorePlan": None}
        switcher.configure(config)
        self.power.activate(previous)
        switcher.start()
        first = self.trigger(executable)
        self.wait_for(lambda: self.power.get_active_plan_id() == target and switcher.status()["engaged"],
                      12, "real process-triggered activation")
        second = self.trigger(executable)
        self.stop_trigger(first)
        self.hold_active(target, 5)
        require(switcher.status()["cooldownRemaining"] == 0, "One remaining process incorrectly started cooldown.")
        self.stop_trigger(second)
        self.wait_for(lambda: switcher.status()["cooldownRemaining"] > 0, 7, "default 8-second cooldown")
        restarted = self.trigger(executable)
        self.hold_active(target, 6)
        require(switcher.status()["cooldownRemaining"] == 0, "Restart during cooldown did not cancel restoration.")
        self.stop_trigger(restarted)
        stopped_at = time.monotonic()
        self.hold_active(target, 7.5)
        self.wait_for(lambda: self.power.get_active_plan_id() == previous and not switcher.status()["engaged"],
                      12, "restoration of previous plan after cooldown")
        restored_after = time.monotonic() - stopped_at

        config.update(Restore="plan", RestorePlan=fallback)
        switcher.configure(config)
        child = self.trigger(executable)
        self.wait_for(lambda: self.power.get_active_plan_id() == target and switcher.status()["engaged"],
                      12, "activation before configured fallback")
        self.stop_trigger(child)
        self.wait_for(lambda: self.power.get_active_plan_id() == fallback and not switcher.status()["engaged"],
                      20, "configured fallback restoration")

        self.power.activate(previous)
        manual = self.trigger(executable)
        self.wait_for(lambda: self.power.get_active_plan_id() == target and switcher.status()["engaged"],
                      12, "activation before external manual intervention")
        self.power.activate(fallback)  # Actual external switch; let the next scan detect it.
        self.wait_for(lambda: switcher.status()["overridden"], 8, "external manual override detection")
        self.stop_trigger(manual)
        self.hold_active(fallback, 14)
        require(not switcher.status()["engaged"], "Manual-override round did not finish.")
        switcher.stop()
        require(switcher._thread is None, "AutoSwitcher thread survived its normal stop.")
        self.restore_active()
        for identifier in (previous, target, fallback):
            self.delete_owned(identifier)
        return {"default_interval_seconds": config["IntervalSeconds"],
                "default_cooldown_seconds": config["CooldownSeconds"],
                "restore_after_last_process_exit_seconds": round(restored_after, 3),
                "overlapping_real_processes": True, "cooldown_restart": True,
                "previous_and_explicit_restore": True, "external_override_retained": True,
                "events": events, "trigger_kind": "owned copy of Windows ping.exe on loopback; no GUI/game"}

    def cleanup(self):
        result = {"status": "FAILED", "deleted_owned": [], "errors": []}
        self.report["restoration"] = result
        for switcher in self.switchers:
            try:
                switcher.stop()
                require(switcher._thread is None, "An autoswitch worker did not stop.")
            except Exception as error:
                result["errors"].append(str(error))
        for child in self.children:
            try:
                if child.poll() is None:
                    self.stop_trigger(child)
            except Exception as error:
                result["errors"].append(str(error))
        if self.api:
            try:
                self.api._shutdown()
            except Exception as error:
                result["errors"].append(str(error))
        self.privileged.open_session = self.original_open
        if not self.preparation_complete and not self.owned:
            result.update(status="PASS" if not result["errors"] else "FAILED",
                          no_test_writes_started=True, restoration_not_required=True,
                          scope="Read-only preparation stopped before any test writes.")
            return
        if not self.original_active:
            return
        try:
            self.restore_active()
            result["original_active_restored"] = True
        except Exception as error:
            result["errors"].append(str(error))
            result["deletion_skipped"] = "Original active state could not be restored. Registered copies retained."
            return
        for identifier in self.owned:
            try:
                if identifier in self.list_ids():
                    require(identifier not in self.original, "Cleanup tried to delete an original plan.")
                    self.system.powercfg("/delete", identifier)
                    require(identifier not in self.list_ids(), "Cleanup deletion did not take effect.")
                    result["deleted_owned"].append(identifier)
                self.owned[identifier]["deleted"] = True
            except Exception as error:
                result["errors"].append(str(error))
        def verify(record, name, predicate, message):
            try:
                require(predicate(), message)
                record[name] = "PASS"
            except Exception as error:
                record[name] = "FAILED"
                result["errors"].append(message + " " + str(error))

        plan_checks = result["original_plan_checks"] = {}
        try:
            current = {item["id"]: item for item in self.power.list_plans()}
            verify(result, "original_plan_ids", lambda: set(current) == set(self.original),
                   "Final plan IDs differ; unknown IDs are preserved, never deleted.")
            result["no_owned_plans_remaining"] = not (set(current) & set(self.owned))
            for identifier, original in self.original.items():
                record = plan_checks[identifier] = {}
                verify(record, "name", lambda: current.get(identifier, {}).get("name") == original["name"],
                       "Original plan name changed: " + identifier)
                verify(record, "raw_qh", lambda: digest(self.system.powercfg("/qh", identifier).encode("utf-8")) == original["qh_sha256"],
                       "Original plan raw /qh snapshot changed: " + identifier)
                verify(record, "ac_dc", lambda: snapshot_values(self.settings.snapshot(identifier, True)) == original["values"],
                       "Original plan AC/DC values changed: " + identifier)
                verify(record, "backup", lambda: original["backup"].is_file() and digest(original["backup"].read_bytes()) == original["backup_sha256"],
                       "Original backup became unavailable or changed: " + identifier)
            result["original_plans_unchanged"] = (result["original_plan_ids"] == "PASS" and all(
                record.get(key) == "PASS" for record in plan_checks.values() for key in ("name", "raw_qh", "ac_dc")))
            result["original_backups_available"] = bool(self.original) and all(
                record.get("backup") == "PASS" for record in plan_checks.values())
        except Exception as error:
            result["errors"].append("Original plan verification could not complete: " + str(error))
        try:
            current_attributes = self.attribute_checkpoint("final_restoration", enforce=False)
            require(self.initial_attributes is not None, "The original Attributes baseline was not captured.")
            comparison = attribute_difference(self.initial_attributes, current_attributes, self.owned)
            gate = self.report["hidden_attribute_observations"][-1]["validation"]
            result["hidden_attribute_comparison"] = comparison
            result["hidden_attribute_validation"] = gate
            result["hidden_attributes_unchanged"] = (gate["original_nodes_and_attributes_exactly_unchanged"]
                                                     and gate["attribute_values_exactly_unchanged"])
            result["hidden_registry_structure_exactly_unchanged"] = comparison["exactly_unchanged"]
            result["hidden_attribute_values_unchanged_case_insensitive"] = comparison["attribute_values_unchanged_case_insensitive"]
            require(gate["status"] == "PASS",
                    "Unexplained machine-wide Attributes or registry-node change; see hidden_attribute_validation.")
        except Exception as error:
            result["errors"].append(str(error))
        verify(result, "final_active_plan", lambda: self.power.get_active_plan_id() == self.original_active,
               "Original active plan changed after cleanup.")
        result["status"] = "PASS" if not result["errors"] else "FAILED"
        self.checkpoint()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    permission = parser.add_mutually_exclusive_group()
    permission.add_argument("--allow-disposable-ci-writes", action="store_true")
    permission.add_argument("--allow-local-disposable-writes", action="store_true",
                            help="Explicitly authorize real writes on this local test PC, confined to registered copies.")
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if output.is_relative_to(ROOT) or ROOT.is_relative_to(output):
        parser.error("Acceptance evidence must be outside the source repository.")
    output.mkdir(parents=True, exist_ok=True)
    report = {"status": "BLOCKED", "scope": "real Windows production-source API, final ZIP source-hash matched",
              "full_rc2_acceptance": "BLOCKED", "commit": os.environ.get("GITHUB_SHA"),
              "platform": platform.platform(), "checks": {}, "not_verified": [
                  "packaged GUI preset/save actions", "real same-account UAC consent/cancel",
                  "standard-account login", "hidden attribute writes/recovery",
                  "real desktop application/fullscreen game/launcher triggers", "ordinary-user permission denial",
                  "full P0-01/P0-02/P1-01 acceptance"],
              "system_results_mocked": False,
              "ownership": "new GUID registered before write from production binding or the explicit native control; differences are diagnostic only"}
    acceptance = None
    base = None
    previous_environment = {}
    try:
        ci_authorized = args.allow_disposable_ci_writes and os.environ.get("GITHUB_ACTIONS") == "true"
        local_authorized = args.allow_local_disposable_writes
        if os.name != "nt" or not (ci_authorized or local_authorized):
            raise Blocked("Real writes require Windows and an explicit disposable-CI or local-disposable-write authorization.")
        report["write_authorization"] = "local_registered_copies" if local_authorized else "disposable_ci_registered_copies"
        win = Win32()
        caller = win.process_token()
        report["token"] = public_token(caller, caller["_user_sid"])
        if not caller["elevated"]:
            raise Blocked("The restoration controller requires an already elevated token; it never elevates itself.")
        report["uac_policy_read_only"] = uac_policy()
        report["uac_validation"] = {"status": "BLOCKED", "reason": "No real consent/cancel interaction in this source API runner."}
        base = Path(tempfile.mkdtemp(prefix="ppm-power-", dir=output))
        archive = args.zip.resolve(strict=True)
        _, metadata, zip_hash = extract_archive(archive, base / "中文 空格 校验包")
        from release_tools.release_metadata import source_snapshot
        require(metadata["inputs"] == source_snapshot(), "Final ZIP does not match the production sources under acceptance.")
        report.update(zip_sha256=zip_hash, version=metadata["version"],
                      public_source_count=len(metadata["inputs"]), final_zip_source_hashes_match=True)
        # Leave room for the production GUID/timestamp backup filename on
        # systems where a 260-character rename fails before fault injection.
        for key, subdir in (("LOCALAPPDATA", "l"), ("APPDATA", "a"), ("TEMP", "t"), ("TMP", "m")):
            previous_environment[key] = os.environ.get(key)
            folder = base / subdir
            folder.mkdir(parents=True, exist_ok=True)
            os.environ[key] = str(folder)
        acceptance = Acceptance(report, base)
        acceptance.prepare()
        healthy = acceptance.check("native_import_control", acceptance.native_import_control_case)
        for index, preset in enumerate(("performance", "quiet", "overnight", "battery")):
            if not healthy:
                break
            healthy &= acceptance.check("preset_" + preset, lambda p=preset, i=index: acceptance.preset_case(p, i))
            acceptance.restore_active()
            if not healthy:
                break
        if healthy:
            checks = [
                ("invalid_values_before_copy", acceptance.validation_case, False),
                ("save_rename_export_import", acceptance.save_and_import_case, False),
                ("external_expected_value_conflict", acceptance.stale_save_case, False),
                ("dc_failure_real_ac_rollback", acceptance.failure_case, True),
                ("rollback_preserves_real_external_change", lambda: acceptance.failure_case(external=True), True),
                ("unknown_result_guard_and_real_recovery", lambda: acceptance.failure_case(unknown=True), True),
                ("partial_preset_after_real_duplicate", acceptance.partial_preset_case, True),
                ("real_process_autoswitch", acceptance.autoswitch_case, False),
                ("reviewed_draft_copy", acceptance.draft_copy_case, False),
            ]
            for name, action, injected in checks:
                if not acceptance.check(name, action, injected=injected):
                    healthy = False
                    break
        report["status"] = "PASS" if healthy else "FAILED" if any(
            entry["status"] == "FAILED" for entry in report["checks"].values()) else "BLOCKED"
    except Blocked as error:
        report.update(status="BLOCKED", error=str(error))
    except Exception as error:
        report.update(status="FAILED", error=str(error), traceback=traceback.format_exc())
    finally:
        if acceptance:
            try:
                acceptance.cleanup()
            except Exception as error:
                report.setdefault("restoration", {}).update(status="FAILED", cleanup_exception=str(error))
            report["owned_plans"] = acceptance.owned
            if report.get("restoration", {}).get("status") != "PASS":
                report["status"] = "FAILED"
        for key, value in previous_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        save(output / "power-acceptance.json", report, base)
        print(json.dumps({"status": report["status"], "scope": report["scope"],
                          "full_rc2_acceptance": report["full_rc2_acceptance"],
                          "checks": {key: value["status"] for key, value in report["checks"].items()},
                          "restoration": report.get("restoration", {}).get("status")}, ensure_ascii=False), flush=True)
    return 0 if report["status"] == "PASS" else 2 if report["status"] == "BLOCKED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
