"""UI-05: compare idle WebView2 source builds with a read-only, isolated profile.

Run on Windows under an ordinary account. --source is a trusted checkout or
extracted source archive. This measures rendering and rule scanning, never
switches a plan, and is independent of the packaged eight-hour soak.
"""

import argparse
import json
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time

# Direct acceptance invocations use the same shared Windows test imports.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import native_ci as native
from desktop_cases.desktop_acceptance import prepare_token
from desktop_cases.resource_soak import Journal, ResourceAPI, ResourceSampler

ROOT = Path(__file__).resolve().parents[3]


def wait_for_measurement_state(predicate, message):
    deadline = time.monotonic() + 20
    while not predicate():
        if time.monotonic() >= deadline:
            raise RuntimeError(message)
        time.sleep(.1)


def open_monitor(window):
    # Mode switching can await the desktop bridge. Use actual workspace
    # controls, and wait for the monitor route to be available before opening.
    window.evaluate_js("""(() => {
        const deadline = performance.now() + 20000;
        const visible = item => !!item?.getClientRects().length;
        function enter() {
            if (visible(document.querySelector('#monitor-view'))) return;
            const root = document.documentElement;
            if (root.dataset.mode !== 'pro') {
                document.querySelector('#mode-pro').click();
            } else {
                const monitor = document.querySelector('#show-monitor');
                if (visible(monitor) && !monitor.disabled) {
                    monitor.click();
                    return;
                }
                const browse = document.querySelector('#browse-plans');
                if (!visible(monitor) && visible(browse) && !browse.disabled) browse.click();
                else if (!visible(monitor)) {
                    const plans = document.querySelector('#workspace-nav [data-workspace=plans]');
                    if (visible(plans) && !plans.disabled) plans.click();
                }
            }
            if (performance.now() < deadline) setTimeout(enter, 100);
        }
        enter();
    })()""")


def show_normal(window):
    window.evaluate_js("document.querySelector('#mode-normal').click()")
    wait_for_measurement_state(
        lambda: window.evaluate_js("document.documentElement.dataset.mode === 'normal'"),
        "The ordinary workspace was not visible")


def prepare_measurement_mode(window, mode, dual, transitions, counts):
    def state():
        return transitions[-1][1]

    if state() == "tray":
        window.show()
    if state() != "visible":
        window.restore()
    wait_for_measurement_state(lambda: state() == "visible",
                               "The window was not visible before " + mode)

    # Each hidden mode must follow independently observed, visible sampling.
    # In the combined run the tray case follows the minimized case.
    if dual and mode in ("normal", "cycles"):
        show_normal(window)
    if mode in ("monitor", "minimized", "tray"):
        initial_samples = counts["samples"]
        if dual:
            open_monitor(window)
        wait_for_measurement_state(lambda: counts["samples"] > initial_samples,
                                   "The professional monitor was not sampling before " + mode)

    if mode == "minimized":
        window.minimize()
    elif mode == "tray":
        window.hide()
    if mode in ("minimized", "tray"):
        wait_for_measurement_state(lambda: state() == mode,
                                   "The window did not reach the requested " + mode + " state")


def run_window(args):
    sys.path.insert(0, str(args.source / "src"))
    import webview
    from core.monitoring import hardware
    from core.power import power_plans
    from core.scheduling import processes
    from desktop.app.api import PlanApi
    from desktop.app.window import create_main_window

    directory = args.output_dir
    if not Path(os.environ["LOCALAPPDATA"]).resolve().is_relative_to(directory):
        raise RuntimeError("The child profile must be isolated.")
    counts = {"samples": 0, "scans": 0}

    def scan():
        counts["scans"] += 1
        return processes.process_names()

    def prevent_write(*args, **kwargs):
        raise RuntimeError("The UI measurement is read-only.")

    class ProbeApi(PlanApi):
        activate = plan_file = save_behavior = apply_scenario = restore_previous = switch_control = prevent_write

        def operation(self, action, values):
            if action not in ("appearance", "presets", "snapshot", "previewPreset"):
                prevent_write()
            return super().operation(action, values)

    api = ProbeApi()
    sample = hardware.Monitor.sample

    def counted_sample(monitor):
        counts["samples"] += 1
        return sample(monitor)

    api._switcher._list_processes = scan
    api._switcher._set_active = prevent_write
    api._settings["AutoSwitch"].update(
        Enabled=args.auto, TargetPlan=power_plans.get_active_plan_id(),
        Processes=["ppm-ui-benchmark-absent.exe"])
    window = create_main_window(api=api)
    results = []
    transitions = []

    def observe():
        try:
            if not window.events.loaded.wait(30):
                (directory / "webview-unavailable").touch()
                raise native.Blocked("WebView2 did not load")
            deadline = time.monotonic() + 20
            while not window.evaluate_js("document.querySelector('#plans').dataset.status === 'ready'"):
                if time.monotonic() >= deadline:
                    raise RuntimeError("Failed to read the verified plan list")
                time.sleep(.2)
            from System import Action
            from System.Windows.Forms import FormWindowState

            def record_visibility(*_):
                form = window.native
                state = ("tray" if not form.Visible else "minimized"
                         if form.WindowState == FormWindowState.Minimized else "visible")
                if not transitions or transitions[-1][1] != state:
                    transitions.append((time.monotonic(), state))

            def track():
                form = window.native
                form.VisibleChanged += record_visibility
                form.Resize += record_visibility
                record_visibility()

            window.native.Invoke(Action(track))
            dual = window.evaluate_js("!!document.querySelector('#mode-pro')")
            modes = ["normal", "monitor"] if dual else ["monitor"]
            if dual and args.modes and "cycles" in args.modes:
                modes.append("cycles")
            for mode in modes + ["minimized", "tray"]:
                if args.modes and mode not in args.modes:
                    continue
                prepare_measurement_mode(window, mode, dual, transitions, counts)
                time.sleep(args.warmup)
                before = native.power_state()
                start = time.monotonic()
                initial = counts.copy()
                initial_transition = len(transitions) - 1
                (directory / (mode + ".start")).touch()
                cycles = 0
                if mode == "cycles":
                    while time.monotonic() - start + 2 < args.duration:
                        count = counts["samples"]
                        open_monitor(window)
                        wait_for_measurement_state(lambda: counts["samples"] > count,
                                                   "The visible cycle did not sample the monitor")
                        show_normal(window)
                        time.sleep(1)
                        cycles += 1
                time.sleep(max(0, args.duration - (time.monotonic() - start)))
                changes = {key: counts[key] - initial[key] for key in counts}
                states = [{"seconds": round(max(0, timestamp - start), 3), "state": state}
                          for timestamp, state in transitions[initial_transition:]]
                expected = mode if mode in ("minimized", "tray") else "visible"
                result = dict(mode=mode, auto=args.auto, seconds=time.monotonic() - start,
                              visibility=states, visibility_stable=all(s["state"] == expected for s in states),
                              **changes)
                if cycles:
                    result["cycles"] = cycles
                result["before"] = before
                result["after"] = native.power_state()
                result["stable"] = before == result["after"]
                results.append(result)
                (directory / (mode + ".end")).write_text(json.dumps(result), encoding="utf-8")
            (directory / "completed.json").write_text(json.dumps(results), encoding="utf-8")
        finally:
            window.destroy()

    hardware.Monitor.sample = counted_sample
    try:
        webview.start(observe, gui="edgechromium")
    finally:
        try:
            api._shutdown()
        finally:
            hardware.Monitor.sample = sample


def gpu_peak(counters, pids):
    if not counters.collect():
        return None
    engines = {}
    for name, value in counters.read("gpu").items():
        match = re.fullmatch(r"pid_(\d+)_(.+)", name)
        if match and int(match[1]) in pids:
            engines[match[2]] = engines.get(match[2], 0) + value
    return max(engines.values(), default=None)


def summarize_samples(all_rows):
    # The first observation primes CPU deltas, but its process list is still
    # evidence. Dropping it from liveness can hide a missing WebView2 at start.
    rows = all_rows[1:]
    if not rows:
        raise RuntimeError("Insufficient samples.")
    summary = {}
    for key in ("cpu_machine_percent", "private_bytes", "handle_count", "thread_count", "gpu"):
        values = [row[key] for row in rows if row[key] is not None]
        summary[key] = ({"mean": statistics.mean(values), "min": min(values), "max": max(values),
                         "first": values[0], "last": values[-1]} if values else None)
    summary["observations"] = len(rows)
    summary["minimum_webview_processes"] = min(row["webviews"] for row in all_rows)
    return summary


def measure(args, auto, proof):
    from core.monitoring.hardware import Counters

    directory = Path(tempfile.mkdtemp(prefix="on-" if auto else "off-", dir=args.output_dir))
    win = native.Win32()
    desktop = win.desktop_state()
    proof["interactive_desktop"] = (desktop["interactive_window_station"]
                                    and desktop["desktop_name"].casefold() == "default")
    if not proof["interactive_desktop"]:
        raise native.Blocked("An existing ordinary interactive desktop is required.")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--child",
               "--source", str(args.source), "--output-dir", str(directory),
               "--warmup", str(args.warmup), "--duration", str(args.duration)]
    if auto:
        command.append("--auto")
    if args.modes:
        command.extend(["--modes", *args.modes])
    before = native.power_state()
    token = child = counters = sampler = journal = None
    try:
        token, user, _, inherit = prepare_token(win)
        child = native.Child(win, token, user, command,
                             native.isolated_environment(directory / "profile"), directory,
                             inherit_token=inherit)
        proof["medium_same_account"] = True  # Child verifies before resuming.
        journal = Journal(directory / "measurements.jsonl")
        counters = Counters()
        sampler = ResourceSampler(ResourceAPI(), child, journal)
        deadline = time.monotonic() + 5 * (args.warmup + args.duration) + 120
        readings = {}
        interval = min(10, args.duration / 5)
        while not child.exited():
            if time.monotonic() >= deadline:
                raise TimeoutError("The measurement child timed out.")
            for marker in directory.glob("*.start"):
                mode = marker.stem
                if marker.with_suffix(".end").exists():
                    continue
                rows = readings.setdefault(mode, [])
                now = time.monotonic()
                if rows and now - rows[-1]["time"] < interval:
                    continue
                record = sampler.sample(sampler.api.clock(), now - child.started, mode, auto, len(rows))
                if not record["complete"]:
                    raise RuntimeError("Incomplete process counters. See measurements.jsonl")
                pids = {item["pid"] for item in record["processes"]}
                webviews = sum(item["image"].lower() == "msedgewebview2.exe" for item in record["processes"])
                rows.append(dict(record["job"], time=now, gpu=gpu_peak(counters, pids), webviews=webviews))
            time.sleep(.25)
        code = child.wait(2)
        if not child.clean_naturally():
            raise RuntimeError("The application did not exit cleanly.")
        if (directory / "webview-unavailable").exists():
            raise native.Blocked("Required WebView2 did not load.")
        if code != 0:
            raise RuntimeError("The application returned an unsuccessful exit code.")
        results = json.loads((directory / "completed.json").read_text(encoding="utf-8"))
        for result in results:
            result.update(summarize_samples(readings.get(result["mode"], [])))
            print(result["mode"], "auto", auto, "stable", result["stable"],
                  "samples", result["samples"], "scans", result["scans"], flush=True)
        return results
    finally:
        try:
            try:
                if counters:
                    counters.close()
                if sampler:
                    sampler.close()
                if journal:
                    journal.close()
            finally:
                if child:
                    child.close()
        finally:
            win.close(token)
            after = native.power_state()
            proof["startup_to_exit_power_unchanged"] = before == after
            (directory / "power-state.json").write_text(
                json.dumps({"before": before, "after": after}, indent=2), encoding="utf-8")
            if not proof["startup_to_exit_power_unchanged"]:
                raise RuntimeError("Power state changed across startup and exit.")



METRICS = ("cpu_machine_percent", "private_bytes", "handle_count", "thread_count", "gpu")


def public_projection(status, commit, rule, modes, warmup, duration, proof, results):
    return {
        "status": status, "commit": commit, "scope": "source_hidden_window_ui05_only",
        "acceptance_pass": False, "rule": rule, "modes": modes,
        "requested_warmup_seconds": warmup, "requested_duration_seconds": duration,
        "runs": [{key: row[key] for key in ("auto", "medium_same_account",
                  "interactive_desktop", "startup_to_exit_power_unchanged")} for row in proof],
        "measurements": [{**{key: row[key] for key in (
            "mode", "auto", "seconds", "stable", "visibility_stable",
            "minimum_webview_processes", "samples", "scans", "observations")},
            **{key: (None if row[key] is None else {stat: row[key][stat]
               for stat in ("mean", "min", "max", "first", "last")}) for key in METRICS}}
            for row in results],
    }


def controller(args):
    results, proof = [], []
    status = "FAILED"
    commit = os.environ.get("GITHUB_SHA", "")
    commit = commit if re.fullmatch(r"[0-9a-f]{40}", commit) else None
    try:
        for auto in {"both": (False, True), "on": (True,), "off": (False,)}[args.rule]:
            run = {"auto": auto, "medium_same_account": False,
                   "interactive_desktop": False, "startup_to_exit_power_unchanged": None}
            proof.append(run)
            measured = measure(args, auto, run)
            results.extend(measured)
            actual_modes = [result["mode"] for result in measured]
            if not measured or (args.modes and sorted(actual_modes) != sorted(set(args.modes))):
                raise native.Blocked("The requested window states were not all measured.")
            (args.output_dir / "ui-resources.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
        for result in results:
            if not result["stable"] or result["before"] != results[0]["before"]:
                raise RuntimeError("Power state changed. Remeasure affected modes; do not compare unlike states.")
            if not result["visibility_stable"] or not result["minimum_webview_processes"]:
                raise RuntimeError("Window visibility or WebView2 changed. Remeasure the affected state.")
            if bool(result["samples"]) != (result["mode"] in ("monitor", "cycles")):
                raise RuntimeError("Unexpected hardware sampling state.")
            if bool(result["scans"]) != result["auto"]:
                raise RuntimeError("Unexpected auto-switch scan state.")
        status = "OBSERVED"
    except native.Blocked:
        status = "BLOCKED"
        raise
    finally:
        if args.public_summary:
            summary = public_projection(status, commit, args.rule, args.modes, args.warmup,
                                        args.duration, proof, results)
            args.public_summary.write_text(json.dumps(summary, indent=2), encoding="utf-8")


def main():

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--warmup", type=int, default=60)
    parser.add_argument("--duration", type=int, default=300)
    parser.add_argument("--public-summary", type=Path)
    parser.add_argument("--rule", choices=("both", "on", "off"), default="both")
    parser.add_argument("--modes", nargs="+", choices=("normal", "monitor", "minimized", "tray", "cycles"))
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.source = args.source.resolve(strict=True)
    args.output_dir = args.output_dir.resolve()
    if args.warmup < 2 or args.duration < 6 or args.output_dir.is_relative_to(ROOT):
        parser.error("Use an external directory, warmup >= 2 s and duration >= 6 s.")
    if args.public_summary:
        args.public_summary = args.public_summary.resolve()
        if (args.child or args.public_summary.name != "ui05-summary.json" or
                args.public_summary.exists() or args.public_summary.is_relative_to(ROOT)):
            parser.error("Public summary requires one fresh external ui05-summary.json file.")
    if args.child:
        run_window(args)
        return 0
    sys.path.insert(0, str(ROOT / "src"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        controller(args)
    except native.Blocked as error:
        print(f"UI-05 blocked: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
