"""Hosted-only native multi-rule transaction on registered disposable plans.

Uses real application processes, controller, legacy handoff, native rule
ports, journal, powercfg and independent PowrProf reads. CI owns the fixture
workspace and supplies explicit scripted confirmation inputs. This neither
installs a production runtime factory nor establishes a human GUI or an
ordinary user's permission to write.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp, mkstemp
from threading import Event, Lock, get_ident
import time
from unittest.mock import patch
from uuid import uuid4

_FLAG = "PPM_CI_OWNED_RULE_TRANSACTION"
_ENTRY = "--allow-disposable-ci-rule-transaction"
_MARKER = "PPM_NATIVE_OWNED_RULE_TRANSACTION_EVIDENCE"


class Blocked(RuntimeError):
    pass


def permitted(env, os_name, argv):
    return os_name == "nt" and argv == [_ENTRY] and all(env.get(k) == v for k, v in {
        _FLAG: "1", "GITHUB_ACTIONS": "true", "CI": "true", "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
    }.items())


# Refuse before importing any project/Windows modules in the CLI worker.
if __name__ == "__main__" and not permitted(os.environ, os.name, sys.argv[1:]):
    raise SystemExit(3)


# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from power_cases.power_acceptance import NativeValues, require, snapshot_values, trusted_native_powercfg

from core.monitoring import monitor_active_plan
from core.power import power_plans
from core.scheduling import process_job, processes
from core.power import settings
from core.platform import system
from core.rules.rule_book import parse_book
from core.rules.rule_candidate_store import FILENAME as CANDIDATE, RuleCandidateStore
from core.rules.rule_write_journal import FILENAME as JOURNAL, LocalJournalChoice, _publish
from core.common.validation import resolve_guid
from desktop.rules.autoswitch import AutoSwitcher
from desktop.rules.rule_local_session import LocalRuleSession
from desktop.rules.rule_runtime_ports import DesktopWriterLease, JournaledRuleRuntime



def inventory():
    rows = power_plans.list_plans()
    plans = {row["id"]: row["name"] for row in rows}
    current = monitor_active_plan.read()
    require(len(rows) == len(plans) and [row["id"] for row in rows if row["active"]] == [current],
            "Independent and product plan inventories do not agree.")
    return plans, current


def verified_values(guid, oracle):
    """Verify a nonempty snapshot, its real powercfg header and all native pairs."""
    sample = settings.snapshot(guid, True)
    heading = next((line for line in sample["RawOutput"].splitlines() if line.strip()), "")
    match = power_plans.PLAN_ID.match(heading)
    require(sample["PlanId"] == guid and match is not None and resolve_guid(match[1]) == guid,
            "The powercfg snapshot did not verify the requested native plan GUID.")
    pairs = snapshot_values(sample)
    for key, values in pairs.items():
        group, setting = key.split("/")
        require(resolve_guid(group) == group and resolve_guid(setting) == setting and len(values) == 2
                and all(type(value) is int and 0 <= value <= 0xFFFFFFFF for value in values)
                and oracle.read(guid, group, setting) == values, "Native AC/DC settings could not be confirmed.")
    return pairs


class OwnedPlans:
    def __init__(self, report, executable, directory):
        self.report, self.exe, self.root = report, executable, directory
        self.original, self.original_active = inventory()
        self.oracle = NativeValues()
        self.original_values = {guid: verified_values(guid, self.oracle) for guid in self.original}
        self.report["original_native_ac_dc_pairs"] = sum(len(pairs) for pairs in self.original_values.values())
        self.copies = {name: str(uuid4()) for name in "ABC"}
        self.owned, self.pending = {}, None
        self.setup_verified = False
        self.ledger = directory / "ci-private-plan-recovery.json"
        require(len(set(self.copies.values())) == 3 and not self.original.keys() & set(self.copies.values()),
                "The three fixture GUIDs must be absent at baseline.")
        self._checkpoint()

    def _checkpoint(self, withheld=None):
        # Independent fixture recovery; never edits the product's rule journal.
        data = {"original_active": self.original_active, "original_guids": sorted(self.original),
                "registered": self.copies, "confirmed_owned_guids": sorted(self.owned),
                "pending_fixture_write": self.pending, "cleanup_withheld": withheld}
        fd, staging = mkstemp(prefix=".ci-plan-recovery-", dir=self.root)
        staging = Path(staging)
        try:
            with os.fdopen(fd, "wb") as stream:
                raw = json.dumps(data, ensure_ascii=True, sort_keys=True).encode("ascii")
                require(stream.write(raw) == len(raw), "Recovery ledger write was incomplete.")
                stream.flush()
                os.fsync(stream.fileno())
            _publish(staging, self.ledger, create=not self.ledger.exists())
        finally:
            staging.unlink(missing_ok=True)

    def begin(self, action, target):
        require(self.pending is None, "Another fixture write is unknown.")
        self.pending = {"action": action, "target": target}
        self._checkpoint()

    def confirm(self):
        prior, self.pending = self.pending, None
        try:
            self._checkpoint()
        except BaseException:
            self.pending = prior
            raise

    def retain(self, reason):
        self.report["restoration"].update(status="BLOCKED_UNCERTAIN", reason=reason,
                                          private_recovery_retained=True)
        if self.pending is not None:
            self.report["restoration"]["pending_fixture_action"] = self.pending["action"]
        try:
            self._checkpoint(withheld=reason)
        except Exception:
            self.report["restoration"]["recovery_update_unconfirmed"] = True

    def create(self):
        for label, guid in self.copies.items():
            self.expect(self.original_active)
            self.begin("duplicate", guid)
            try:
                # Each destination is durably registered and independently absent before use.
                system.powercfg("/duplicatescheme", self.original_active, guid)
            except system.PowerCfgError as error:
                if (error.access_denied or error.policy_denied) and not error.unconfirmed:
                    self.expect(self.original_active)  # includes absence of this candidate
                    self.confirm()
                    self.setup_verified = True  # complete read-back proved this denial had no effect
                    raise Blocked("fixture_write_permission") from None
                raise
            after, active = inventory()
            require(guid in after and guid not in self.owned and guid not in self.original and
                    after == self.original | self.owned | {guid: after[guid]} and active == self.original_active,
                    "The disposable duplicate did not have the expected read-back.")
            self.owned[guid] = after[guid]
            self.confirm()
            self.report["created"].append(label)
        self.setup_verified = True

    def expect(self, target):
        plans, active = inventory()
        require(plans == self.original | self.owned and active == target,
                "The expected active fixture or full inventory could not be verified.")

    def outside(self, expected, target, *, restoring=False):
        self.expect(expected)
        allowed = target == self.original_active if restoring else target in self.owned
        require(allowed and expected != target, "Independent switch refused an out-of-scope target.")
        self.begin("restore_original" if restoring else "control_switch", target)
        result = subprocess.run([str(self.exe), "/setactive", target], timeout=15,
                                capture_output=True, encoding="mbcs", errors="replace", check=False,
                                creationflags=system.CREATE_NO_WINDOW)
        if result.returncode and not restoring:
            access, policy = system.classify_failure(result.returncode, (result.stdout or "") + "\n" + (result.stderr or ""))
            if access or policy:
                self.expect(expected)
                self.confirm()
                raise Blocked("fixture_switch_permission")
        require(result.returncode == 0, "Independent active-plan command was not confirmed.")
        self.expect(target)
        self.confirm()

    def verify_original_values(self):
        require({guid: verified_values(guid, self.oracle) for guid in self.original} == self.original_values,
                "Original plan values differ from the verified baseline.")

    def restore_and_delete(self, *, expected_active=None):
        result = self.report["restoration"]
        require(self.pending is None, "Cleanup was called despite an unknown fixture command.")
        result.update(status="FAILED", stage="verify_baseline_before_cleanup")
        current, active = inventory()
        # An unregistered/unknown appearance is never proof of ownership.
        require(current == self.original | self.owned, "Cleanup found an unverified inventory; no cleanup writes.")
        if expected_active is not None:
            require(active == expected_active, "The verified final fixture plan changed before cleanup.")
        self.verify_original_values()
        result["stage"] = "restore_original"
        if active != self.original_active:
            require(active in self.owned, "Cleanup will not take over an unrelated active plan.")
            self.outside(active, self.original_active, restoring=True)
        result["original_active_read_back"] = True
        result["stage"] = "delete_owned"
        for label, guid in self.copies.items():
            if guid in self.owned:
                self.expect(self.original_active)
                self.begin("delete_owned", guid)
                system.powercfg("/delete", guid)
                remaining, active = inventory()
                require(active == self.original_active and remaining == self.original | {
                    key: name for key, name in self.owned.items() if key != guid
                }, "Owned deletion was not independently observed.")
                del self.owned[guid]
                self.confirm()
                result["deleted_copies"].append(label)
        result["stage"] = "verify_original"
        self.expect(self.original_active)
        self.verify_original_values()
        result.update(status="PASS", stage="complete", original_plan_values_unchanged=True)


class Trial:
    def __init__(self, directory, plans, report):
        self.root, self.plans, self.report = directory, plans, report
        self.lock, self.owner = Lock(), None
        self.closed = self.unknown = False
        self.children = []
        self.session = self.legacy = self.runtime = None
        self.drain_attempted = False
        self.scan_version, self.last_trigger_scan = 0, frozenset()
        self.completed_scan = (0, frozenset())
        self.marker = directory / "ci-owned-ever-armed"
        self.marker_value = (uuid4().hex + "\n").encode("ascii")

    @contextmanager
    def guard(self):
        acquired = self.lock.acquire(blocking=False)
        try:
            if not acquired or self.closed or self.unknown:
                yield False
                return
            self.owner = get_ident()
            try:
                yield True
            finally:
                self.owner = None
        finally:
            if acquired:
                self.lock.release()

    def history(self):
        try:
            with self.marker.open("rb") as stream:
                record = stream.read(len(self.marker_value) + 1)
        except FileNotFoundError:
            return False
        require(record == self.marker_value, "Test workspace provenance marker no longer matches.")
        return True

    def persist_history(self):
        require(self.owner == get_ident(), "Startup marker requires the owned fixture gate.")
        with self.marker.open("xb") as stream:
            require(stream.write(self.marker_value) == len(self.marker_value), "Short startup marker write.")
            stream.flush()
            os.fsync(stream.fileno())

    def trigger_paths(self):
        source = self.plans.exe.with_name("PING.EXE")
        require(source.is_file(), "The existing Windows loopback-only fixture is unavailable.")
        result = []
        for label in ("high", "low"):
            target = self.root / ("ppm-" + label + "-" + uuid4().hex + ".exe")
            with source.open("rb") as original, target.open("xb") as copy:
                shutil.copyfileobj(original, copy)
            require(target.name.lower() not in processes.process_names(), "The fixture image name is already active.")
            result.append(target)
        return result

    def start(self, path):
        process = subprocess.Popen([str(path), "-n", "90", "-w", "1000", "127.0.0.1"],
                                   close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, creationflags=system.CREATE_NO_WINDOW)
        self.children.append(process)
        return process

    def stop(self, child):
        if child.poll() is None:
            child.terminate()  # only this Popen's creation handle; never a discovered PID
        child.wait(timeout=8)

    def drain(self):
        self.drain_attempted = True
        self.closed = True
        success = True
        if self.session is not None:
            try:
                success &= self.session.shutdown(timeout=20) is True
            except Exception:
                success = False
        if self.legacy is not None:
            try:
                success &= self.legacy.stop(timeout=20) is True
            except Exception:
                success = False
        for child in self.children:
            try:
                self.stop(child)
            except Exception:
                success = False
        return success

    def review(self, action):
        # A live scheduler may hold its lock. This retries only read-only
        # review contention and never repeats a submitted confirmation.
        until = time.monotonic() + 3
        while True:
            shown = self.session.review(action)
            if shown["status"] != "busy" or time.monotonic() >= until:
                return shown
            time.sleep(0.05)

    def confirm(self, action, status):
        shown = self.review(action)
        require(shown["status"] == "review_ready", "Local review was unavailable.")
        receipt = self.session.confirm(shown["review_id"])
        require(receipt["status"] == status, "The local transaction did not confirm the requested stage.")
        return receipt

    def wait(self, status, active, *, reason=None, writes=None, after_scan=None, triggers=None):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            scan = self.completed_scan
            observed = self.session.status()
            if observed["status"] in ("frozen", "paused"):
                raise RuntimeError("The runtime stopped rather than continue after an uncertain result.")
            if (observed["status"] == status and (reason is None or observed["reason"] == reason)
                    and (writes is None or len(self.report["writes"]) == writes)
                    and (after_scan is None or (scan == self.completed_scan and scan[0] > after_scan))
                    and (triggers is None or scan[1] == triggers)):
                self.plans.expect(active)
                if status == "applied" and writes:
                    record = self.runtime.startup_status().record
                    require(record is not None and (record.state, record.observed) == ("confirmed", active),
                            "The durable journal did not acknowledge the observed transition.")
                    self.report["writes"][writes - 1]["journal_confirmed"] = True
                return
            time.sleep(0.1)
        raise TimeoutError("The required rule transaction result was not observed.")

    def exercise(self, lease):
        a, b, c = (self.plans.copies[label] for label in "ABC")
        high, low = self.trigger_paths()
        store = RuleCandidateStore(self.root / CANDIDATE)
        book = parse_book({"version": 1, "interval_seconds": 3, "rules": [
            {"id": str(uuid4()), "name": "high", "order": 1, "enabled": False,
             "matches": [{"kind": "name", "value": high.name}], "target": c,
             "restore": "plan", "restore_plan": b, "cooldown": 3},
            {"id": str(uuid4()), "name": "low", "order": 2, "enabled": False,
             "matches": [{"kind": "name", "value": low.name}], "target": b,
             "restore": "previous", "restore_plan": None, "cooldown": 3},
        ]})
        candidate = store.create(book)
        self.plans.outside(self.plans.original_active, a)
        self.legacy = AutoSwitcher(guard=self.guard)
        self.runtime = runtime = JournaledRuleRuntime(
            journal_path=self.root / JOURNAL, lease=lease, app_guard=self.guard, legacy=self.legacy,
            read_candidate=store.read, read_interlock=lambda: (self.closed, self.unknown),
            read_ever_armed=self.history, persist_ever_armed=self.persist_history,
            mark_unknown=lambda _: setattr(self, "unknown", True))
        require(runtime.startup_status().status == "uninitialized", "Fixture must start with independent virgin history.")
        runtime.prepare(choice=LocalJournalChoice.INITIALIZE_NEW)
        self.report["fixture_provenance_durable"] = self.history()
        prompt_labels = iter(("select", "enable", "stop_keep"))
        def scripted_choice(_title, _text):
            self.report["scripted_confirmations"].append(next(prompt_labels))
            return True
        self.session = LocalRuleSession(runtime, admitted=lambda: self.history() and not self.unknown and not self.closed,
                                        visible=lambda: True, native_confirm=scripted_choice)
        real = system.powercfg
        expected = [(a, b, "A", "B"), (b, c, "B", "C"), (c, b, "C", "B"),
                    (b, a, "B", "A"), (a, b, "A", "B"), (b, c, "B", "C")]
        def scoped_powercfg(*args, **kwargs):
            command = args[0] if args else None
            if command in ("/list", "/getactivescheme", "/query", "/qh"):
                return real(*args, **kwargs)
            require(command == "/setactive" and len(args) == 2 and self.owner == get_ident()
                    and not self.closed and not self.unknown and self.legacy.handoff_quiescent(),
                    "The fixture blocked an unrelated native command.")
            index = len(self.report["writes"])
            require(index < len(expected), "The fixture blocked an extra native write.")
            source, target, old_label, label = expected[index]
            pending = runtime.startup_status().record
            require(args[1] == target and {source, target} <= self.plans.owned.keys() and pending is not None
                    and (pending.state, pending.expected, pending.target) == ("pending", source, target),
                    "The fixture refused a write outside verified intent.")
            self.plans.expect(source)
            receipt = {"from": old_label, "to": label, "durable_pending": True,
                       "native_readback": False, "journal_confirmed": False}
            self.report["writes"].append(receipt)
            emitted = real(*args, **kwargs)
            self.plans.expect(target)
            receipt["native_readback"] = True
            return emitted

        # Never remove the write fence while a runtime thread might still use it.
        hook = patch.object(system, "powercfg", new=scoped_powercfg)
        real_scan = processes.process_names
        fixture_names = frozenset((high.name, low.name))
        def observed_real_scan():
            names = real_scan()
            if self.owner == get_ident() and type(names) is set:
                self.last_trigger_scan = fixture_names.intersection(names)
                self.scan_version += 1
            return names
        scan_hook = patch.object(processes, "process_names", new=observed_real_scan)
        real_tick = runtime.controller.tick
        def observed_real_tick():
            before = self.scan_version
            result = real_tick()
            if self.scan_version > before:
                self.completed_scan = (self.scan_version, self.last_trigger_scan)
            return result
        tick_hook = patch.object(runtime.controller, "tick", new=observed_real_tick)
        hook.start()
        scan_hook.start()
        tick_hook.start()
        try:
            self.report["stage"] = "legacy_handoff"
            legacy_tick_done = Event()
            real_idle_tick = self.legacy.tick
            def observed_idle_tick():
                real_idle_tick()
                legacy_tick_done.set()
            # Wait for the already-starting idle check to leave its guard
            # before reviewing handoff; do not retry a local confirmation.
            self.legacy.tick = observed_idle_tick
            self.legacy.start()  # idle default rule, does not write
            require(legacy_tick_done.wait(3) and self.legacy._thread is not None and self.legacy._thread.is_alive(),
                    "Legacy idle worker startup did not complete.")
            self.confirm("select", "selected_disabled")
            require(self.legacy.handoff_quiescent() and not self.report["writes"], "Selection wrote a plan or did not stop legacy.")
            self.plans.expect(a)
            self.confirm("enable", "enabled_session")
            self.wait("idle", a, writes=0)

            self.report["stage"] = "ordered_handoff_and_exit"
            low_one = self.start(low)
            self.wait("applied", b, reason="first_winner", writes=1)
            high_one = self.start(high)
            self.wait("applied", c, reason="handoff", writes=2)
            self.stop(high_one)
            self.wait("applied", b, reason="handoff", writes=3)
            require(low_one.poll() is None, "The remaining lower-priority trigger did not survive.")
            self.stop(low_one)
            self.wait("cooldown", b, reason="all_apps_exited", writes=3)
            self.wait("applied", a, reason="restore", writes=4)
            self.report["restored_after_all_exit"] = True

            self.report["stage"] = "external_takeover_with_two_live_triggers"
            low_two = self.start(low)
            self.wait("applied", b, reason="first_winner", writes=5)
            high_two = self.start(high)
            self.wait("applied", c, reason="handoff", writes=6)
            two_names = {low.name, high.name}
            require(low_two.pid != high_two.pid and low_two.poll() is None and high_two.poll() is None and
                    self.completed_scan[1] == two_names and two_names <= processes.process_names(),
                    "Both independently owned trigger images must be observed active.")
            self.plans.outside(c, a)
            self.wait("held", a, writes=6)
            self.report["external_override_with_two_live_triggers"] = True
            denied = self.review("stop_restore")
            require(denied["status"] == "held" and "review_id" not in denied, "Restore approval was offered after an external takeover.")

            before_exit = self.completed_scan[0]
            self.stop(high_two)
            self.wait("held", a, reason="manual_override", writes=6, after_scan=before_exit, triggers={low.name})
            current = processes.process_names()
            require(high_two.poll() is not None and low_two.poll() is None and
                    high.name not in current and low.name in current, "One remaining owned trigger was not confirmed.")
            self.report["one_trigger_exit_override_retained"] = True

            before_exit = self.completed_scan[0]
            self.stop(low_two)
            self.wait("released", a, reason="manual_override", writes=6, after_scan=before_exit, triggers=set())
            require(low_two.poll() is not None and not (two_names & processes.process_names()),
                    "The external override check must observe both owned triggers absent.")
            self.report["both_trigger_exits_override_retained"] = True
            self.confirm("stop_keep", "stopped")
            self.plans.expect(a)
            marker = runtime.startup_status().record
            require(marker is not None and (marker.state, marker.observed) == ("confirmed", c)
                    and all(row["native_readback"] and row["journal_confirmed"] for row in self.report["writes"])
                    and store.read() == candidate, "A journal acknowledgement or disabled draft did not survive verification.")
            self.report["external_takeover_preserved"] = True
        finally:
            drained = self.drain()
            self.report["workers_and_children_drained"] = drained
            self.report["runtime_write_unknown"] = self.unknown
            # If an operation cannot be drained keep the allowlist installed
            # until this dedicated process exits; never race the cleanup.
            if drained:
                tick_hook.stop()
                scan_hook.stop()
                hook.stop()
            require(drained, "The runtime worker or trigger cleanup was not verified.")


def finish_fixture(plans, trial, lease, report, *, transaction_completed):
    drained = trial is None or report["workers_and_children_drained"] is True
    if trial is not None and not trial.drain_attempted:
        # Setup can fail before startup/registration of the normal finally.
        drained = trial.drain()
        report["workers_and_children_drained"] = drained
    unknown = ((trial is not None and trial.unknown) or report.get("runtime_write_unknown", False)
               or any(row.get("native_readback") is not True or row.get("journal_confirmed") is not True
                      for row in report["writes"]))
    reason = ("worker_or_child_exit_unconfirmed" if not drained else
              "runtime_write_or_readback_unconfirmed" if unknown else
              "fixture_write_or_readback_unconfirmed" if plans is not None and plans.pending is not None else
              "fixture_setup_end_unconfirmed" if plans is not None and not plans.setup_verified else
              "transaction_end_unconfirmed" if trial is not None and not transaction_completed else None)
    try:
        if reason is not None:
            if plans is not None:
                plans.retain(reason)
            # Preserve a redacted observation in the CI artifact as well as
            # the actual private ledger/journal on the runner. Do not read
            # an app journal that may still be written by an undrained worker.
            runtime = getattr(trial, "runtime", None)
            if drained and runtime is not None:
                try:
                    recovery = runtime.startup_status()
                    evidence = {"status": recovery.status, "revision": recovery.revision}
                    if recovery.record is not None and plans is not None:
                        names = {guid: alias for alias, guid in plans.copies.items()}
                        names[plans.original_active] = "original"
                        for key in ("expected", "target", "observed"):
                            value = getattr(recovery.record, key)
                            evidence[key] = names.get(value, "unregistered") if value is not None else None
                    report["restoration"]["journal_evidence"] = evidence
                except Exception:
                    report["restoration"]["journal_evidence"] = {"status": "unverified"}
            return
        if plans is not None:
            try:
                expected_active = plans.copies["A"] if transaction_completed else plans.original_active
                plans.restore_and_delete(expected_active=expected_active)
            except Exception:
                plans.retain("cleanup_state_or_readback_unconfirmed")
                raise
    finally:
        if drained:
            lease.close_after_shutdown()


def run(report):
    try:
        native = trusted_native_powercfg()
        if native.resolve(strict=True) != system.powercfg_path().resolve(strict=True):
            raise Blocked("native_executable_unverified")
    except (OSError, AssertionError, RuntimeError) as error:
        if isinstance(error, Blocked):
            raise
        raise Blocked("native_executable_unverified") from None
    try:
        # Before any child/plan write, a private kill-on-close job contains
        # this worker and every descendant, including timeout paths.
        process_job.contain_current_process()
        lease = DesktopWriterLease.acquire()
    except (RuntimeError, OSError):
        raise Blocked("isolated_owner_unavailable") from None
    if lease is None:
        raise Blocked("isolated_owner_unavailable")
    plans = trial = private = None
    transaction_completed = False
    try:
        private = Path(mkdtemp(prefix="ppm-native-rule-transaction-"))
        report["stage"] = "verify_baseline"
        try:
            plans = OwnedPlans(report, native, private)
        except (OSError, ValueError, RuntimeError, AssertionError):
            raise Blocked("original_baseline_unverified") from None
        report["stage"] = "register_owned_plans"
        plans.create()
        trial = Trial(private, plans, report)
        trial.exercise(lease)
        transaction_completed = True
    finally:
        finish_fixture(plans, trial, lease, report, transaction_completed=transaction_completed)
    if private is not None and transaction_completed and report["restoration"]["status"] == "PASS":
        shutil.rmtree(private)  # never discard quarantined recovery evidence


def main():
    if not permitted(os.environ, os.name, sys.argv[1:]):
        return 3
    report = {"marker": _MARKER, "status": "FAILED", "stage": "isolate_owner",
              "scope": "hosted_owned_native_transaction", "production_factory": "BLOCKED",
              "ordinary_gui": "NOT_TESTED", "restoration": {"status": "NOT_STARTED", "deleted_copies": []},
              "writes": [], "created": [], "scripted_confirmations": [], "workers_and_children_drained": False}
    try:
        run(report)
        require(report["restoration"]["status"] == "PASS", "Restoration not verified.")
        report["stage"], report["status"] = "complete", "PASS"
    except Blocked as error:
        report["status"], report["reason"] = "BLOCKED", str(error)
    except Exception:
        # Fixed stage information only. Do not disclose native output or paths.
        if report["restoration"]["status"] in ("NOT_STARTED", "BLOCKED_UNCERTAIN"):
            report["cleanup_unconfirmed"] = (report["restoration"]["status"] == "BLOCKED_UNCERTAIN"
                                               or bool(report["created"]))
    print(json.dumps(report, separators=(",", ":"), ensure_ascii=True), flush=True)
    return {"PASS": 0, "BLOCKED": 2, "FAILED": 1}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
