import os
import tempfile
import unittest
from unittest.mock import patch

import support
import elevation_support as es
from core.platform import elevation, elevation_server
from core.power import power_plans
from core.platform import privileged, system


class FakeClient:
    instances = []
    fail_on_construct = False

    def __init__(self, config):
        if self.__class__.fail_on_construct:
            raise AssertionError("不应启动 Windows 授权 helper")
        self.config = config
        self.started = False
        self.closed = False
        self.calls = []
        self.error = None
        self.result = {"Changed": True}
        self.__class__.instances.append(self)

    def start(self):
        self.started = True
        return self

    def request(self, command, payload):
        self.calls.append((command, payload))
        if self.error is not None:
            raise self.error
        return self.result

    def close(self):
        self.closed = True


class WriteSessionTests(unittest.TestCase):
    def setUp(self):
        FakeClient.instances = []
        FakeClient.fail_on_construct = False
        self.elevated = patch.object(
            privileged.elevation, "is_process_elevated", return_value=False
        )
        self.elevated.start()
        self.addCleanup(self.elevated.stop)
        self.client = patch.object(
            privileged.elevation, "ElevationClient", FakeClient
        )
        self.client.start()
        self.addCleanup(self.client.stop)

    def session(self):
        return privileged.open_session("activate", plan_id=es.PLAN_B)

    def test_preset_keeps_one_bound_helper_after_denial(self):
        denied = elevation.PrimitiveDenied("拒绝访问", code="access_denied")
        with patch.object(elevation_server, "execute_local", side_effect=denied) as direct, \
                patch.object(elevation_server, "assert_unchanged"), \
                privileged.open_session("preset", plan_id=support.PLAN_A,
                                        new_id=support.PLAN_B, name="下载") as writer:
            writer.duplicate(support.PLAN_A, support.PLAN_B)
            writer.rename(support.PLAN_B, "下载", "平衡")
            writer.set_plan_value(support.PLAN_B, support.GROUP, support.RANGE, "Ac", 300, 60, 30)
            writer.set_active(support.PLAN_B, support.PLAN_A)
        direct.assert_called_once()
        self.assertEqual(1, len(FakeClient.instances))
        client = FakeClient.instances[0]
        self.assertTrue(client.closed)
        self.assertEqual(["duplicate", "changename", "setvalue", "setactive"],
                         [command for command, payload in client.calls])

    def test_direct_success_never_starts_helper(self):
        FakeClient.fail_on_construct = True
        with patch.object(elevation_server, "execute_local",
                          return_value={"Changed": True}) as local:
            with self.session() as writer:
                self.assertEqual({"Changed": True},
                                 writer.set_active(es.PLAN_B, support.PLAN_A))
        local.assert_called_once()
        self.assertEqual([], FakeClient.instances)

    def test_access_denied_with_unchanged_state_elevates_once(self):
        FakeClient.fail_on_construct = False
        with patch.object(elevation_server, "execute_local",
                          side_effect=[
                              elevation.PrimitiveDenied(
                                  "denied", code="access_denied"),
                              {"Changed": True},
                          ]), \
                patch.object(elevation_server, "assert_unchanged") as unchanged:
            with self.session() as writer:
                result = writer.set_active(es.PLAN_B, support.PLAN_A)
        self.assertEqual({"Changed": True}, result)
        unchanged.assert_called_once()
        self.assertEqual(1, len(FakeClient.instances))
        client = FakeClient.instances[0]
        self.assertTrue(client.started)
        self.assertTrue(client.closed)
        self.assertEqual(1, len(client.calls))
        self.assertEqual("setactive", client.calls[0][0])

    def test_target_reached_is_unconfirmed_and_never_retried(self):
        FakeClient.fail_on_construct = True
        with patch.object(elevation_server, "execute_local",
                          side_effect=elevation.PrimitiveDenied(
                              "denied", code="access_denied")), \
                patch.object(
                    elevation_server, "assert_unchanged",
                    side_effect=elevation.ElevationUnconfirmed("已到达目标")):
            with self.session() as writer:
                with self.assertRaises(elevation.ElevationUnconfirmed):
                    writer.set_active(es.PLAN_B, support.PLAN_A)
                with self.assertRaises(elevation.ElevationUnconfirmed):
                    writer.set_active(es.PLAN_B, support.PLAN_A)
        self.assertEqual([], FakeClient.instances)

    def test_policy_denial_never_elevates(self):
        FakeClient.fail_on_construct = True
        with patch.object(elevation_server, "execute_local",
                          side_effect=elevation.PrimitiveDenied(
                              "policy", code="policy_denied")):
            with self.session() as writer:
                with self.assertRaises(elevation.ElevationPolicyDenied):
                    writer.set_active(es.PLAN_B, support.PLAN_A)
        self.assertEqual([], FakeClient.instances)

    def test_already_elevated_does_not_recurse(self):
        with patch.object(privileged.elevation, "is_process_elevated",
                          return_value=True):
            FakeClient.fail_on_construct = True
            with patch.object(elevation_server, "execute_local",
                              side_effect=elevation.PrimitiveDenied(
                                  "denied", code="access_denied")):
                with self.session() as writer:
                    with self.assertRaises(elevation.ElevationDenied) as caught:
                        writer.set_active(es.PLAN_B, support.PLAN_A)
        self.assertIn("管理员", str(caught.exception))
        self.assertEqual([], FakeClient.instances)

    def test_remote_timeout_marks_session_broken_without_replay(self):
        FakeClient.fail_on_construct = False
        with patch.object(elevation_server, "execute_local",
                          side_effect=elevation.PrimitiveDenied(
                              "denied", code="access_denied")), \
                patch.object(elevation_server, "assert_unchanged"):
            with self.session() as writer:
                FakeClient.instances = []
                # Create the fake before its request error is configured.
                original_start = FakeClient.start

                def start(instance):
                    instance.error = elevation.ElevationExecutionTimeout("超时")
                    return original_start(instance)

                with patch.object(FakeClient, "start", start):
                    with self.assertRaises(elevation.ElevationExecutionTimeout):
                        writer.set_active(es.PLAN_B, support.PLAN_A)
                self.assertEqual(1, len(FakeClient.instances))
                with self.assertRaises(elevation.ElevationExecutionTimeout):
                    writer.set_active(es.PLAN_B, support.PLAN_A)
                self.assertEqual(1, len(FakeClient.instances[0].calls))


class CancellationTests(unittest.TestCase):
    def setUp(self):
        FakeClient.instances = []
        FakeClient.fail_on_construct = False
        self.stack = [
            patch.object(privileged.elevation, "is_process_elevated",
                         return_value=False),
            patch.object(privileged.elevation, "ElevationClient", FakeClient),
        ]
        for patcher in self.stack:
            patcher.start()
        self.addCleanup(lambda: [patcher.stop() for patcher in reversed(self.stack)])

    def test_cancel_on_first_write_does_not_rollback_or_reuse_session(self):
        with patch.object(elevation_server, "execute_local",
                          side_effect=elevation.PrimitiveDenied(
                              "denied", code="access_denied")), \
                patch.object(elevation_server, "assert_unchanged",
                             return_value=None):
            writer = privileged.open_session(
                "activate", plan_id=es.PLAN_B
            )

            def cancel(instance):
                instance.error = elevation.ElevationCancelled(
                    "已取消 Windows 授权，未执行写入；草稿已保留。"
                )
                instance.started = True
                return instance

            with patch.object(FakeClient, "start", cancel):
                with writer:
                    with self.assertRaises(elevation.ElevationCancelled):
                        writer.set_active(es.PLAN_B, support.PLAN_A)
                    with self.assertRaises(elevation.ElevationDenied):
                        writer.set_active(es.PLAN_B, support.PLAN_A)
            self.assertEqual(1, len(FakeClient.instances))
            self.assertEqual(1, len(FakeClient.instances[0].calls))

    def test_save_cancel_skips_rollback_and_keeps_backup(self):
        from core.power import settings
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fake = support.MockPowerCfg()
        with patch.dict(os.environ, {"LOCALAPPDATA": temp.name}), \
                patch.object(power_plans, "read_timeouts", return_value={}), \
                patch.object(power_plans, "_read_plan_name", side_effect=fake.native_plan_name), \
                patch.object(system, "powercfg", fake):
            baseline = settings.get_managed_setting(
                support.PLAN_B, support.GROUP, support.RANGE
            )
            with patch.object(elevation_server, "execute_local",
                              side_effect=elevation.PrimitiveDenied(
                                  "denied", code="access_denied")), \
                    patch.object(elevation_server, "assert_unchanged",
                                 return_value=None):
                def cancel(instance):
                    instance.error = elevation.ElevationCancelled(
                        "已取消 Windows 授权，未执行写入；草稿已保留。"
                    )
                    instance.started = True
                    return instance

                with patch.object(FakeClient, "start", cancel):
                    with self.assertRaises(RuntimeError) as caught:
                        settings.save_setting(
                            support.PLAN_B, baseline, "120", "65",
                            backup_root=temp.name + "\\Backups",
                        )
            self.assertIn("已取消 Windows 授权", str(caught.exception))
            self.assertIn("未开始写入设置值", str(caught.exception))
            self.assertNotIn("/setacvalueindex", fake.verbs())
            self.assertNotIn("/setdcvalueindex", fake.verbs())
            self.assertEqual(1, len(FakeClient.instances))
            self.assertGreaterEqual(
                len([call for call in fake.calls if call[0] == "/export"]), 1
            )


class ActivateRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fake = support.MockPowerCfg()
        self.stack = [
            patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}),
            patch.object(power_plans, "read_timeouts", return_value={}),
            patch.object(power_plans, "_read_plan_name", side_effect=self.fake.native_plan_name),
            patch.object(system, "powercfg", self.fake),
            patch.object(privileged.elevation, "is_process_elevated",
                         return_value=False),
        ]
        for patcher in self.stack:
            patcher.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for patcher in reversed(self.stack):
            patcher.stop()

    def test_activate_uses_direct_primitive_and_reads_back(self):
        result = power_plans.activate(es.PLAN_B)
        self.assertTrue(any(plan["id"] == es.PLAN_B and plan["active"]
                            for plan in result))
        self.assertIn("/setactive", self.fake.verbs())

    def test_activate_checks_final_state_after_an_ambiguous_command_failure(self):
        original = self.fake.__call__

        def failed_after_write(*arguments, **options):
            result = original(*arguments, **options)
            if arguments[0] == "/setactive":
                raise system.PowerCfgError("command failed", returncode=21)
            return result

        with patch.object(system, "powercfg", side_effect=failed_after_write):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                power_plans.activate(es.PLAN_B, expected_active=support.PLAN_A)
        self.assertEqual(es.PLAN_B, self.fake.active)

    def test_reviewed_activation_permission_denial_never_opens_a_helper(self):
        original = self.fake.__call__

        def call(*arguments, **options):
            if arguments[0] == "/setactive":
                raise system.PowerCfgError("denied", returncode=5, access_denied=True)
            return original(*arguments, **options)

        with patch.object(system, "powercfg", side_effect=call), \
                patch.object(privileged, "open_session") as open_session:
            with self.assertRaisesRegex(elevation.ElevationDenied, "未申请更高权限"):
                power_plans.activate(es.PLAN_B, expected_active=support.PLAN_A, local_only=True)
            open_session.assert_not_called()
        self.assertEqual(support.PLAN_A, self.fake.active)

    def test_access_denied_activate_uses_one_bound_session(self):
        FakeClient.instances = []
        FakeClient.fail_on_construct = False
        original = self.fake.__call__

        def call(*arguments, **options):
            if arguments and arguments[0] == "/setactive":
                raise system.PowerCfgError(
                    "Access is denied", returncode=5, access_denied=True
                )
            return original(*arguments, **options)

        with patch.object(system, "powercfg", side_effect=call), \
                patch.object(elevation_server, "assert_unchanged",
                             return_value=None), \
                patch.object(privileged.elevation, "ElevationClient", FakeClient):
            with self.assertRaises(elevation.ElevationUnconfirmed):
                power_plans.activate(es.PLAN_B)
        # The fake helper did not actually change the mock plan, so the final
        # business read-back correctly refuses to report success.
        self.assertEqual(1, len(FakeClient.instances))
        self.assertEqual("setactive", FakeClient.instances[0].calls[0][0])


if __name__ == "__main__":
    unittest.main()
