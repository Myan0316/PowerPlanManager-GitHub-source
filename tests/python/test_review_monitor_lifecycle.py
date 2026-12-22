"""Late hardware requests must not reopen resources after pause or shutdown."""

import copy
import threading
import unittest
from unittest.mock import Mock, patch

import support
from core import app_settings, hardware
from desktop.api import PlanApi


class MonitorLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.monitor = Mock()
        self.monitor.sample.return_value = {"gpu": []}
        self.open_monitor = self.enterContext(patch.object(hardware, "Monitor", return_value=self.monitor))
        self.enterContext(patch.object(app_settings, "read_settings",
                                      return_value=copy.deepcopy(app_settings.DEFAULT)))
        self.api = PlanApi()
        self.session = self.api.begin_hardware()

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
        self.assertEqual({"gpu": []}, self.api.hardware_status(3, self.session))
        self.monitor.sample.assert_called_once()

    def test_late_pause_cannot_close_a_newer_visible_session(self):
        self.api.hardware_status(3, self.session)
        self.api.pause_hardware(2, self.session)
        self.monitor.close.assert_not_called()
        self.assertEqual({"gpu": []}, self.api.hardware_status(3, self.session))

    def test_renderer_reload_resets_generation_and_rejects_old_renderer(self):
        self.api.hardware_status(20, self.session)
        new_session = self.api.begin_hardware()
        self.assertEqual({"gpu": []}, self.api.hardware_status(1, new_session))
        self.api.pause_hardware(21, self.session)
        self.assertIsNone(self.api.hardware_status(22, self.session))
        self.monitor.close.assert_not_called()
        self.assertEqual(2, self.monitor.sample.call_count)
        # A handshake dispatched by a disappearing renderer can arrive late.
        # Allocating a token alone must not revoke the active renderer.
        self.api.begin_hardware()
        self.assertEqual({"gpu": []}, self.api.hardware_status(1, new_session))

    def test_monitor_does_not_wait_for_the_power_operation_lock(self):
        with self.api._exclusive():
            self.assertEqual({"gpu": []}, self.api.hardware_status(1, self.session))
            self.api.pause_hardware(2, self.session)
        self.monitor.sample.assert_called_once()
        self.monitor.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
