"""Late hardware requests must not reopen resources after pause or shutdown."""

import copy
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
from desktop.app.tray import Tray

import support
from core.common import app_settings
from core.monitoring import hardware
from core.power import power_plans
from core.assistant.read_queries import ReadOnlyQueries
from desktop.app.api import PlanApi


class MonitorLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.monitor = Mock()
        self.reading = {"gpu": [], "sampledAt": 10000, "thermal": 55, "cpu": 0}
        self.monitor.sample.return_value = self.reading
        self.enterContext(patch("desktop.app.api.time.time_ns", return_value=10_100_000_000))
        self.open_monitor = self.enterContext(patch.object(hardware, "Monitor", return_value=self.monitor))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.api = PlanApi()
        self.session = self.api.begin_hardware()

    def assert_monitor_payload(self, payload):
        expected = ReadOnlyQueries(read_sample=lambda: self.reading, clock=lambda: 10100,
                                   supported=True).get_sensor_snapshot()
        self.assertEqual(payload["sensorSnapshot"], expected)
        self.assertEqual(payload["expiresAt"], 15000)
        temps = {row["target"]: row for row in expected["metrics"] if row["metric"] == "temperature"}
        self.assertEqual(temps["system.thermal_zone"]["value"], 55)
        self.assertIsNone(temps["cpu.package"]["value"])

    def test_desktop_samples_in_tray_and_restores_history_before_live_read(self):
        sampled = threading.Event()
        readings = iter([6000, 8000, 10000])

        def sample():
            at = next(readings)
            sampled.set()
            return {**self.reading, "sampledAt": at, "cpuHistoryBasis": "single_group_system_times"}

        self.monitor.sample.side_effect = sample
        self.monitor.sample_cpu_history_only.side_effect = sample
        self.api.pause_hardware(1, self.session)
        self.api._display_changed(False)
        self.api._start_realtime_monitor()
        try:
            self.api._start_realtime_monitor()
            self.assertTrue(sampled.wait(3))
            sampled.clear()
            self.assertTrue(sampled.wait(4))
            self.assertIsNone(self.api.hardware_status(2, self.session))
            self.api._display_changed(True)
            session = self.api.begin_hardware()
            payload = self.api.hardware_status(1, session)
            self.assertEqual([p["at"] for p in payload["cpuHistory"]], [6000, 8000])
            self.assertEqual(payload["cpuHistory"][0]["metrics"][0]["target"], "cpu.total")
            self.api.pause_hardware(2, session)
            self.monitor.close.assert_not_called()
            self.open_monitor.assert_called_once()
            self.assertEqual(self.monitor.sample_cpu_history_only.call_count, 2)
            self.monitor.sample.assert_called_once()
        finally:
            self.api._shutdown()
        self.assertFalse(self.api._monitor_worker.is_alive())
        self.monitor.close.assert_called_once()

    def test_tray_reads_shared_projection_not_another_hardware_sampler(self):
        self.api._monitor_worker = Mock()
        first = self.api.hardware_status(1, self.session)["sensorSnapshot"]
        with patch.object(power_plans, "list_plans", return_value=[]):
            tray = self.api.tray_card_snapshot()
            self.assertEqual(tray["sensorSnapshot"], first)
            self.assertNotIn("thermal", tray)
            with patch("desktop.app.api.time.time_ns", return_value=15_001_000_000):
                tray = self.api.tray_card_snapshot()
        self.assertEqual(tray["sensorSnapshot"]["status"], "stale")
        self.assertIsNone(tray["cpu"])
        self.open_monitor.assert_called_once()
        self.monitor.sample.assert_called_once()

    def test_inventory_readings_share_existing_sampler_and_expire_without_resampling(self):
        self.api._monitor_worker = Mock()
        first = self.api.hardware_status(1, self.session)["sensorSnapshot"]
        memory = {"status":"available","observed_at_ms":10123,"source":"windows.global_memory_status_ex","utilization":43}
        with patch("core.monitoring.physical_memory.read_memory", return_value=memory):
            packet = self.api.hardware_inventory_readings()
        self.assertEqual(packet["memoryReading"], memory)
        self.assertEqual(packet["sensorSnapshot"], first)
        self.assertEqual(packet["cpuHistory"][0]["at"], 10000)
        with patch("desktop.app.api.time.time_ns", return_value=15_001_000_000), \
                patch("core.monitoring.physical_memory.read_memory", return_value=memory):
            stale = self.api.hardware_inventory_readings()
        self.assertEqual(stale["sensorSnapshot"]["status"], "stale")
        self.assertEqual(stale["cpuHistory"], [])
        self.monitor.sample.assert_called_once()
        self.open_monitor.assert_called_once()

    def test_full_monitor_lease_is_independent_of_cpu_history_and_native_hide(self):
        self.api._monitor = self.monitor
        self.assertFalse(self.api._full_monitor_requested())
        lease = self.api.begin_inventory_readings()
        self.assertTrue(self.api._full_monitor_requested())
        replacement = self.api.begin_inventory_readings()
        self.api.end_inventory_readings(lease)
        self.assertTrue(self.api._inventory_view_current(replacement))
        self.api._display_changed(False)
        self.assertFalse(self.api._full_monitor_requested())
        self.api._display_changed(True)
        self.assertIsNone(self.api.hardware_inventory_readings(replacement))
        newer = self.api.begin_inventory_readings()
        self.assertTrue(self.api._full_monitor_requested())
        self.api.end_inventory_readings(newer)
        self.assertFalse(self.api._full_monitor_requested())
        self.api._tray = Mock(_card_visible=True, locked=False, suspended=False, exiting=False)
        self.assertTrue(self.api._full_monitor_requested())
        self.api._tray.suspended = True
        self.assertFalse(self.api._full_monitor_requested())
        self.api._tray.suspended = False
        self.api._tray._card_visible = False
        self.assertFalse(self.api._full_monitor_requested())
        self.assertIsNotNone(self.api.hardware_status(1, self.api.begin_hardware()))
        self.assertTrue(self.api._full_monitor_requested())


    def test_native_lock_vetoes_active_main_and_hardware_before_visibility_callback(self):
        tray=Tray(None,self.api)
        self.api._tray=tray
        tray._dispatch=Mock() # queued visibility delivery intentionally withheld
        self.assertIsNotNone(self.api.hardware_status(1,self.session))
        lease=self.api.begin_inventory_readings()
        self.assertTrue(self.api._full_monitor_requested())
        tray._session(None,SimpleNamespace(Reason="SessionLock"))
        self.assertTrue(self.api._desktop_visible)
        self.assertFalse(self.api._full_monitor_requested())
        self.assertIsNone(self.api.begin_hardware())
        self.assertIsNone(self.api.begin_inventory_readings())
        self.assertIsNone(self.api.hardware_status(2,self.session))
        tray._session(None,SimpleNamespace(Reason="SessionUnlock"))
        self.assertFalse(self.api._full_monitor_requested())
        self.assertIsNone(self.api.hardware_inventory_readings(lease))
        new=self.api.begin_hardware()
        self.assertIsNotNone(self.api.hardware_status(1,new))
        tray._power(None,SimpleNamespace(Mode="Suspend"))
        self.assertFalse(self.api._full_monitor_requested())
        self.assertIsNone(self.api.hardware_status(2,new))

    def test_worker_discards_optional_sample_completed_after_tray_dismissal_and_reopen(self):
        tray=Tray(None,self.api)
        self.api._tray=tray
        tray._card_visible=True
        self.api._display_changed(False)
        # Simulate the exact in-flight full sample crossing two native card
        # transitions while the monitor worker owns its lock.
        tray._publish_card_state=Mock()
        def sample():
            tray._hide_card()
            tray._card_visible=True
            return dict(self.reading,cpu=28,cpuHistoryBasis="single_group_system_times")
        self.monitor.sample.side_effect=sample
        self.api._monitor_stop=Mock()
        self.api._monitor_stop.wait.side_effect=[False,True]
        self.api._monitor_loop()
        self.assertEqual(self.api._monitor_reading["cpu"],28)
        self.assertNotIn("thermal",self.api._monitor_reading)
        self.assertEqual(len(self.api._cpu_history),1)
        self.assertEqual(self.api._cpu_history[0]["metrics"][0]["value"],28)
        self.assertNotIn("thermal",self.api._current_monitor_reading())

    def test_direct_sample_crossing_hide_show_retains_cpu_history_only(self):
        self.api._monitor_worker=Mock()
        def sample():
            self.api._display_changed(False)
            self.api._display_changed(True)
            return dict(self.reading,cpu=28,cpuHistoryBasis="single_group_system_times")
        self.monitor.sample.side_effect=sample
        self.assertIsNone(self.api.hardware_status(1,self.session))
        self.assertEqual(self.api._monitor_reading["cpu"],28)
        self.assertNotIn("thermal",self.api._monitor_reading)
        self.assertEqual(len(self.api._cpu_history),1)
        self.assertIsNone(self.api.hardware_status(2,self.session))
        self.assertGreater(self.api.begin_hardware(), self.session)

    def test_stale_sampler_exposes_no_verified_desktop_values(self):
        with patch("desktop.app.api.time.time_ns", return_value=15_001_000_000):
            sample = self.api.hardware_status(1, self.session)
        self.assertEqual(sample["sensorSnapshot"]["status"], "stale")
        self.assertEqual(sample["sensorSnapshot"]["metrics"], [])
        self.assertEqual(sample["expiresAt"], 15000)
        self.assertNotIn("thermal", sample)

    def test_queued_sample_is_rejected_when_shutdown_starts_first(self):
        requested, stopping = threading.Event(), threading.Event()
        result = []

        def sample():
            requested.set()
            result.append(self.api.hardware_status(1, self.session))

        self.api._switcher.stop = stopping.set
        # Both requests wait at the monitor boundary; shutdown has already
        # reserved closing before either can touch native resources.
        self.api._monitor_lock.acquire()
        worker = threading.Thread(target=sample)
        shutdown = threading.Thread(target=self.api._shutdown)
        try:
            worker.start()
            self.assertTrue(requested.wait(3))
            shutdown.start()
            self.assertTrue(stopping.wait(3))
        finally:
            self.api._monitor_lock.release()
            worker.join(3)
            shutdown.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(shutdown.is_alive())
        self.assertEqual([None], result)
        self.open_monitor.assert_not_called()
        self.monitor.sample.assert_not_called()
        self.monitor.close.assert_not_called()
        self.assertIsNone(self.api.hardware_status(100, self.session))
        self.assertIsNone(self.api.begin_hardware())

    def test_shutdown_closes_after_an_existing_sample_finishes(self):
        sampling, proceed, stopping = threading.Event(), threading.Event(), threading.Event()
        calls = []

        def sample():
            sampling.set()
            if not proceed.wait(3):
                raise AssertionError("sample barrier timeout")
            calls.append("sample-finished")
            return {"gpu": []}

        self.monitor.sample.side_effect = sample
        self.monitor.close.side_effect = lambda: calls.append("closed")
        self.api._switcher.stop = stopping.set
        worker = threading.Thread(target=self.api.hardware_status, args=(1, self.session))
        shutdown = threading.Thread(target=self.api._shutdown)
        worker.start()
        try:
            self.assertTrue(sampling.wait(3))
            shutdown.start()
            self.assertTrue(stopping.wait(3))
            self.monitor.close.assert_not_called()
        finally:
            proceed.set()
            worker.join(3)
            shutdown.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(shutdown.is_alive())
        self.assertEqual(["sample-finished", "closed"], calls)
        self.assertIsNone(self.api.hardware_status(2, self.session))
        self.monitor.sample.assert_called_once()

    def test_pause_rejects_late_samples_but_new_visibility_can_resume(self):
        self.api.pause_hardware(2, self.session)
        self.assertIsNone(self.api.hardware_status(1, self.session))
        self.assertIsNone(self.api.hardware_status(2, self.session))
        self.monitor.sample.assert_not_called()
        self.assert_monitor_payload(self.api.hardware_status(3, self.session))
        self.monitor.sample.assert_called_once()

    def test_late_pause_cannot_close_a_newer_visible_session(self):
        self.api.hardware_status(3, self.session)
        self.api.pause_hardware(2, self.session)
        self.monitor.close.assert_not_called()
        self.assert_monitor_payload(self.api.hardware_status(3, self.session))

    def test_renderer_reload_resets_generation_and_rejects_old_renderer(self):
        self.api.hardware_status(20, self.session)
        new_session = self.api.begin_hardware()
        self.assert_monitor_payload(self.api.hardware_status(1, new_session))
        self.api.pause_hardware(21, self.session)
        self.assertIsNone(self.api.hardware_status(22, self.session))
        self.monitor.close.assert_not_called()
        self.assertEqual(2, self.monitor.sample.call_count)
        # A handshake dispatched by a disappearing renderer can arrive late.
        # Allocating a token alone must not revoke the active renderer.
        self.api.begin_hardware()
        self.assert_monitor_payload(self.api.hardware_status(1, new_session))

    def test_monitor_does_not_wait_for_the_power_operation_lock(self):
        with self.api._exclusive():
            self.assert_monitor_payload(self.api.hardware_status(1, self.session))
            self.api.pause_hardware(2, self.session)
        self.monitor.sample.assert_called_once()
        self.monitor.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
