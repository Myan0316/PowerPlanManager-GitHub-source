"""Desktop selection, native-confirmation contract and redacted reply on injected ports."""
import unittest
from unittest.mock import Mock, call, patch

import support  # noqa: F401
from core.process_priority import Priority, ProcessIdentity
from desktop.app_priority_inspector import PriorityInspector
from desktop import local_manual_priority as manual

ROWS = [(80, 403, 501, "app.exe", "First"), (81, 404, 502, "app.exe", "Second")]
NORMAL, BELOW = Priority.NORMAL, Priority.BELOW_NORMAL


class _Port:
    def __init__(self):
        self.priority = NORMAL
        self.confirm = Mock(return_value=True)
        self.set_value = Mock(side_effect=self._set)
        self.close = Mock(return_value=True)

    def observe(self):
        return self.priority

    def _set(self, value):
        self.priority = value
        return True


class ManualPriorityLocalFlowTests(unittest.TestCase):
    def setUp(self):
        self.now, self.visible, self.scope = 10.0, True, object()
        self.allowed = lambda: self.visible
        self.query = Mock()
        self.query.open.side_effect = lambda flags, inherit, pid: pid + 100
        self.query.identity.side_effect = lambda handle, row: (row[2], 1234) if handle == row[2] + 100 else None
        self.query.priority.return_value = 0x20
        self.query.close.return_value = 1
        self.inspect = PriorityInspector(native=lambda: self.query, enumerate_windows=lambda **kwargs: ROWS,
                                         clock=lambda: self.now, make_timer=Mock())
        self.port, self.open = _Port(), Mock(side_effect=self._round)
        self.patch = patch.multiple(manual, _ENABLE_MANUAL_PRIORITY=True,
                                    _prepare_native_round=self.open, _NATIVE_CLEANUP_UNCONFIRMED=Mock())
        self.patch.start()
        manual._NATIVE_CLEANUP_UNCONFIRMED.is_set.return_value = False
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.inspect.close)

    def _round(self, handle, row, identity, allowed):
        self.assertEqual((handle, row, identity), (601, ROWS[0], ProcessIdentity(501, 1234)))
        return manual._ManualRound(self.port, allowed, clock=lambda: self.now, timer=Mock())

    def scan(self):
        ticket = self.inspect.prepare(allowed=self.allowed)["ticket"]
        return self.inspect.refresh(ticket, scope=self.scope, allowed=self.allowed)

    def act(self, view, index=0, restore=False):
        return self.inspect.change_manual(view, index, restore=restore, scope=self.scope, allowed=self.allowed)

    def test_default_only_read_and_never_calls_manual_factory(self):
        with patch.object(manual, "_ENABLE_MANUAL_PRIORITY", False):
            result = self.scan()
            self.assertEqual(result["manual_priority"], "read_only")
            self.assertEqual(self.act(result["view"]), {"status":"read_only"})
            self.assertEqual(self.inspect.observe(result["view"], 0, scope=self.scope),
                             {"status":"available", "priority":"normal"})
        self.open.assert_not_called()
        self.port.confirm.assert_not_called()

    def test_one_same_window_round_two_confirmations_and_readback(self):
        result = self.scan()
        self.assertEqual(result["manual_priority"], "local_confirmation")
        view = result["view"]
        self.assertEqual(self.act(view, restore=True), {"status":"unavailable"})
        self.assertEqual(self.act(view), {"status":"applied"})
        self.assertIs(self.port.priority, BELOW)
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.assertEqual(self.act(view, 1, restore=True), {"status":"unavailable"})
        self.assertEqual(self.act(view, restore=True), {"status":"restored"})
        self.assertIs(self.port.priority, NORMAL)
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.assertEqual(self.port.set_value.call_args_list, [call(BELOW), call(NORMAL)])
        self.assertEqual(self.port.confirm.call_args_list, [call("apply"), call("restore")])
        self.open.assert_called_once()
        self.port.close.assert_called_once()

    def test_stale_view_scope_and_nonindex_input_do_not_admit(self):
        view = self.scan()["view"]
        for bad in ({"pid":501}, True, -1, 501, "0"):
            self.assertEqual(self.act(view, bad), {"status":"unavailable"})
        self.assertEqual(self.inspect.change_manual(view, 0, restore=False, scope=object()), {"status":"unavailable"})
        self.assertEqual(self.act("old"), {"status":"unavailable"})
        self.visible = False
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.open.assert_not_called()

    def test_known_cancel_can_choose_again_but_no_auto_write(self):
        view = self.scan()["view"]
        self.port.confirm.side_effect = [False, True, False]
        self.assertEqual(self.act(view), {"status":"cancelled"})
        self.port.set_value.assert_not_called()
        self.assertEqual(self.act(view), {"status":"applied"})
        self.assertEqual(self.act(view, restore=True), {"status":"cancelled"})
        self.assertEqual(self.inspect.abandon_manual(view, 0, scope=self.scope), {"status":"closed"})
        self.assertEqual(self.act(view, restore=True), {"status":"unavailable"})
        self.port.set_value.assert_called_once_with(BELOW)
        self.port.close.assert_called_once()

    def test_change_selection_requires_release_but_a_different_process_stays_eligible(self):
        view = self.scan()["view"]
        first = self.port
        second = _Port()
        self.assertEqual(self.act(view, 0), {"status":"applied"})
        self.assertEqual(self.act(view, 1), {"status":"unavailable"})
        self.assertEqual(self.inspect.abandon_manual(view, 0, scope=self.scope), {"status":"closed"})
        def second_round(handle, row, identity, allowed):
            self.assertEqual((handle, row, identity), (602, ROWS[1], ProcessIdentity(502, 1234)))
            return manual._ManualRound(second, allowed, clock=lambda: self.now, timer=Mock())
        self.open.side_effect = second_round
        self.assertEqual(self.act(view, 1), {"status":"applied"})
        self.assertEqual(self.act(view, 1, restore=True), {"status":"restored"})
        first.set_value.assert_called_once_with(BELOW)
        self.assertEqual(second.set_value.call_args_list, [call(BELOW), call(NORMAL)])
        self.assertEqual(self.act(view, 0), {"status":"unavailable"})

    def test_observed_external_change_blocks_restore_and_no_reopen_same_view(self):
        view = self.scan()["view"]
        self.assertEqual(self.act(view), {"status":"applied"})
        self.port.priority = NORMAL
        self.assertEqual(self.act(view, restore=True), {"status":"changed_or_unavailable"})
        self.assertEqual(self.act(view), {"status":"unavailable"})
        self.port.set_value.assert_called_once_with(BELOW)

    def test_close_or_expiry_during_native_confirmation_releases_without_dispatch(self):
        for reason in ("close", "deadline"):
            with self.subTest(reason=reason):
                self.port = _Port()
                view = self.scan()["view"]
                def confirm(phase):
                    if reason == "close":
                        self.inspect.close(view)
                    else:
                        self.now += 60
                    return True
                self.port.confirm.side_effect = confirm
                self.assertEqual(self.act(view), {"status":"unavailable"})
                self.port.set_value.assert_not_called()
                self.port.close.assert_called_once()

    def test_uncertain_write_or_cleanup_blocks_more_manual_actions_but_not_reads(self):
        view = self.scan()["view"]
        self.port.set_value.return_value = False
        self.port.set_value.side_effect = None
        self.port.close.return_value = False
        self.assertEqual(self.act(view), {"status":"write_cleanup_unconfirmed"})
        result = self.scan()
        self.assertEqual(result["manual_priority"], "restart_required")
        self.assertEqual(self.act(result["view"]), {"status":"restart_required"})
        self.assertEqual(self.inspect.observe(result["view"], 0, scope=self.scope),
                         {"status":"available", "priority":"normal"})
        self.open.assert_called_once()
        self.port.set_value.assert_called_once_with(BELOW)


if __name__ == "__main__":
    unittest.main()
