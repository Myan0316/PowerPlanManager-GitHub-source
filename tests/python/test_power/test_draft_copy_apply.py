from unittest.mock import Mock, patch, call
import unittest

import support
from core.power import draft_copy_apply as application
from core.platform import elevation, elevation_server
from core.power.draft_copy_review import MAX_REVIEW_AGE_MS, bound_copy_digest, observed_source_digest, reviewed_source_digest
from test_power.test_draft_copy_review import ACTIVE, BASE, DISPLAY, MAXIMUM, OEM, evidence, prepare, raw


NEW = support.PLAN_B


class DraftCopyApplyTests(unittest.TestCase):
    def setUp(self):
        self.review = prepare(proposals=raw((MAXIMUM, "%", 85), (DISPLAY, "s", 180), side="dc"))
        self.lookup = self.enterContext(patch.object(application.power_plans, "list_plans",
                                                    return_value=evidence().plans))
        self.active = self.enterContext(patch.object(application.power_plans, "get_active_plan_id",
                                                    return_value=ACTIVE))
        self.managed = self.enterContext(patch.object(application.plans, "get_managed_plan",
                                                     return_value=evidence().plans[0]))
        self.confirm = self.enterContext(patch.object(application.plans, "_confirm_plan",
                                                     return_value={"id": NEW, "name": self.review.base_name}))
        self.backup = self.enterContext(patch.object(application.plans, "backup_plan",
                                                    return_value="fixture.pow"))
        self.session = Mock()
        self.session.__enter__ = Mock(return_value=self.session)
        self.session.__exit__ = Mock(return_value=False)
        self.open = self.enterContext(patch.object(application.privileged, "open_session",
                                                  return_value=self.session))
        self.check = Mock(return_value=self.review)
        self.snapshot = self.enterContext(patch.object(application.settings, "snapshot"))
        self.copy_before = {**evidence().snapshot, "PlanId": NEW}
        self.copy_after = {**evidence().snapshot, "PlanId": NEW}
        self.copy_after["Settings"][1]["DcValue"] = 85
        self.copy_after["Settings"][2]["DcValue"] = 180

    def apply(self):
        return application.create_inactive(self.review, NEW, recheck=self.check)

    def test_one_bound_inactive_copy_backup_then_readback(self):
        self.snapshot.side_effect = [self.copy_before, self.copy_after]
        result = self.apply()
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["backup_path"], "fixture.pow")
        self.assertEqual(len(result["applied"]), 2)
        manifest = self.session.duplicate_reviewed.call_args.args[0]
        self.assertEqual(manifest["SourceId"], BASE)
        self.assertEqual(manifest["NewId"], NEW)
        self.assertEqual(manifest["ExpectedSourceName"], self.review.base_name)
        self.assertEqual(manifest["ExpectedActive"], ACTIVE)
        self.assertEqual(manifest["SourceSettingsDigest"], reviewed_source_digest(self.review))
        self.assertEqual(manifest["ExpiresMonotonicMs"], self.review.observed_at_ms + MAX_REVIEW_AGE_MS)
        self.open.assert_called_once_with("draftCopy", plan_id=BASE, new_id=NEW, name=self.review.target_name,
                                          batch_digest=bound_copy_digest(manifest))
        self.assertEqual(self.check.call_count, 2)
        self.assertCountEqual(self.session.set_plan_value.call_args_list, [
            call(NEW, *MAXIMUM, "Dc", 85, 100, 95), call(NEW, *DISPLAY, "Dc", 180, 300, 0)])
        self.session.set_active.assert_not_called()

    def test_backup_or_fresh_read_failure_does_not_copy(self):
        self.backup.side_effect = OSError("backup denied")
        self.assertEqual(self.apply()["status"], "not_executed")
        self.session.duplicate_reviewed.assert_not_called()
        self.backup.side_effect = None
        self.check.side_effect = [self.review, ValueError("baseline changed")]
        self.assertEqual(self.apply()["status"], "not_executed")
        self.session.duplicate_reviewed.assert_not_called()

    def test_post_duplicate_drift_stops_before_rename_or_writes(self):
        self.copy_before["Settings"][-1]["DcValue"] = 7
        self.snapshot.return_value = self.copy_before
        result = self.apply()
        self.assertEqual((result["status"], result["plan_id"]), ("unknown", NEW))
        self.session.rename.assert_not_called()
        self.session.set_plan_value.assert_not_called()

    def test_partial_requires_independent_readback_and_never_activates(self):
        self.session.rename.side_effect = elevation.ElevationDenied("rename denied")
        self.snapshot.side_effect = [self.copy_before, self.copy_before]
        result = self.apply()
        self.assertEqual((result["status"], result["plan_id"]), ("partial", NEW))
        self.session.set_plan_value.assert_not_called()
        self.session.set_active.assert_not_called()

    def test_external_activation_never_gets_reported_as_verified_inactive_copy(self):
        self.snapshot.side_effect = [self.copy_before, self.copy_after]
        self.active.return_value = NEW
        self.assertEqual(self.apply()["status"], "unknown")
        self.session.set_active.assert_not_called()

    def test_generic_duplicate_failure_is_not_misreported_as_no_write(self):
        self.session.duplicate_reviewed.side_effect = elevation.ElevationDenied("native failure", code="command_failed")
        result = self.apply()
        self.assertEqual((result["status"], result["plan_id"]), ("unknown", NEW))

    def test_uncertain_duplicate_preserves_owned_candidate_without_repeating(self):
        self.session.duplicate_reviewed.side_effect = elevation.ElevationUnconfirmed("lost response")
        result = self.apply()
        self.assertEqual((result["status"], result["plan_id"]), ("unknown", NEW))
        self.session.duplicate_reviewed.assert_called_once()
        self.session.set_active.assert_not_called()


def manifest():
    target = {"PlanId": NEW, "GroupId": MAXIMUM[0], "SettingId": MAXIMUM[1],
              "Side": "Dc", "Value": 85, "ExpectedAc": 100, "ExpectedDc": 95}
    return {"SourceId": BASE, "NewId": NEW, "ExpectedActive": ACTIVE,
            "ExpectedSourceName": "自定义基底", "SourceSettingsDigest": "a" * 64,
            "Writes": [target], "ExpiresMonotonicMs": 100_000}


def draft_session(payload):
    return elevation.SessionConfig("draftCopy", plan_id=BASE, new_id=NEW, name="复制",
                                   batch_digest=bound_copy_digest(payload)).validate()


class DraftCopyAuthorizationTests(unittest.TestCase):
    def test_bound_scheme_allows_neither_activation_old_plan_writes_nor_unlisted_settings(self):
        session = draft_session(manifest())
        def normalize(command, payload):
            return elevation_server._normalize(session, command, payload)
        self.assertEqual(normalize("export", {"PlanId": BASE}), {"PlanId": BASE})
        with self.assertRaises(elevation.PrimitiveDenied):
            normalize("export", {"PlanId": NEW})
        with self.assertRaises(elevation.PrimitiveDenied):
            normalize("setactive", {"PlanId": NEW, "ExpectedActive": ACTIVE})
        with self.assertRaises(elevation.PrimitiveDenied):
            normalize("duplicate", {"SourceId": BASE, "NewId": NEW})
        change = {"PlanId": NEW, "GroupId": MAXIMUM[0], "SettingId": MAXIMUM[1],
                  "Side": "Dc", "Value": 85, "ExpectedAc": 100, "ExpectedDc": 95}
        self.assertEqual(normalize("setvalue", change), change)
        for extras in ({"PlanId": BASE}, {"GroupId": OEM[0], "SettingId": OEM[1]}):
            with self.subTest(extras=extras), self.assertRaises(elevation.PrimitiveDenied):
                normalize("setvalue", {**change, **extras})

    def test_helper_refuses_to_adopt_existing_copy_or_replay_duplicate_or_change_manifest(self):
        payload = manifest()
        session = draft_session(payload)
        commands = elevation_server.DraftCopyCommands(session)
        rename = {"PlanId": NEW, "Name": "复制", "ExpectedName": "自定义基底"}
        expected = payload["Writes"][0]
        early_write = {**expected, "Value": 80}
        with patch.object(elevation_server, "_execute", return_value={"Changed": True}) as execute:
            for command, value in (("changename", rename), ("setvalue", expected)):
                with self.subTest(command=command), self.assertRaises(elevation.PrimitiveDenied):
                    commands.execute(session, command, value)
            with self.assertRaises(elevation.PrimitiveDenied):
                commands.execute(session, "duplicate", {**payload, "Writes": [early_write]})
            execute.assert_not_called()
            commands.execute(session, "duplicate", payload)
            with self.assertRaises(elevation.PrimitiveDenied):
                commands.execute(session, "duplicate", payload)
            commands.execute(session, "changename", rename)
            for invalid in (early_write, {**expected, "Side": "Ac"}, {**expected, "ExpectedAc": 20}):
                with self.assertRaises(elevation.PrimitiveDenied):
                    commands.execute(session, "setvalue", invalid)
            commands.execute(session, "setvalue", expected)
            with self.assertRaises(elevation.PrimitiveDenied):
                commands.execute(session, "setvalue", expected)
            self.assertEqual([item.args[1] for item in execute.call_args_list],
                             ["duplicate", "changename", "setvalue"])

    def test_genuine_local_duplicate_is_not_adopted_by_new_elevated_helper(self):
        with patch.object(elevation, "is_process_elevated", return_value=False), \
                patch.object(elevation_server, "_execute") as execute:
            payload = manifest()
            session = application.privileged.open_session("draftCopy", plan_id=BASE, new_id=NEW, name="复制",
                                                          batch_digest=bound_copy_digest(payload))
            execute.side_effect = [{"Changed": True}, elevation.PrimitiveDenied("denied", code="access_denied")]
            with patch.object(session, "_start_remote") as start:
                session.duplicate_reviewed(payload)
                with self.assertRaisesRegex(elevation.ElevationDenied, "未重新申请授权"):
                    session.rename(NEW, "复制", "原始")
            start.assert_not_called()

    def test_revoked_window_during_helper_connection_does_not_send_duplicate(self):
        payload = manifest()
        valid = True
        client = Mock()

        def check():
            if not valid:
                raise ValueError("窗口状态已变化")

        with patch.object(elevation, "is_process_elevated", return_value=False), \
                patch.object(elevation_server, "_execute",
                             side_effect=elevation.PrimitiveDenied("denied", code="access_denied")), \
                patch.object(elevation_server, "assert_unchanged"):
            with application.privileged.open_session(
                    "draftCopy", plan_id=BASE, new_id=NEW, name="复制",
                    batch_digest=bound_copy_digest(payload), before_draft_dispatch=check) as writer:
                def connect():
                    nonlocal valid
                    writer._client = client
                    valid = False

                with patch.object(writer, "_start_remote", side_effect=connect):
                    with self.assertRaises(elevation.OperationStateChanged):
                        writer.duplicate_reviewed(payload)
                client.request.assert_not_called()
        client.close.assert_called_once()

    def test_local_activation_checks_window_after_final_native_read(self):
        source = evidence()
        rows = [{**row, "active": row["id"] == ACTIVE} for row in source.plans]
        rows.append({"id": NEW, "name": "复制", "active": False})

        def guard():
            # This final active-plan read may have blocked long enough for a
            # native hide/show. The callback must be later than that read.
            current.assert_called_once()
            raise ValueError("窗口状态已变化")

        with patch.object(application.power_plans, "list_plans", return_value=rows), \
                patch.object(elevation_server, "_active_plan", return_value=ACTIVE) as current, \
                patch.object(elevation_server, "_run_powercfg") as setter:
            with self.assertRaisesRegex(ValueError, "窗口状态已变化"):
                application.power_plans.activate(NEW, expected_active=ACTIVE, local_only=True,
                                                 before_local_submit=guard)
            setter.assert_not_called()

    def test_helper_rechecks_native_source_digest_independent_of_desktop_review(self):
        session = draft_session(manifest())
        source = evidence()
        values = {**manifest(), "SourceSettingsDigest": observed_source_digest(BASE, source.snapshot)}
        with patch.object(elevation_server, "_plans", return_value=source.plans), \
                patch.object(elevation_server, "_active_plan", return_value=ACTIVE), \
                patch.object(elevation_server.time, "monotonic_ns", return_value=50_000_000_000), \
                patch.object(elevation_server, "_current_plan", return_value=source.plans[0]), \
                patch.object(elevation_server.settings, "snapshot", return_value=source.snapshot) as read:
            elevation_server._verify_reviewed_source(session, values)
            read.assert_called_once_with(BASE, True)
            source.snapshot["Settings"][-1]["AcValue"] = 129
            with self.assertRaisesRegex(elevation.PrimitiveDenied, "未执行复制"):
                elevation_server._verify_reviewed_source(session, values)
            read.reset_mock()
            with self.assertRaises(elevation.PrimitiveDenied):
                elevation_server._verify_reviewed_source(session, {**values, "ExpiresMonotonicMs": 49_999})
            read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
