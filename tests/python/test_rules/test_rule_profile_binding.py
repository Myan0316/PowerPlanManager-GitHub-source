"""Pure tests for supplied profile evidence, not native identity tests."""

from dataclasses import replace
import unittest

import support  # Adds the repository source tree for standalone discovery.

from desktop.rules.rule_profile_binding import (
    ChildState, DirectoryChain, DirectoryIdentity, ProfileSnapshot, ProfileStatus,
    TokenSnapshot, validate_profile,
)


SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
VOLUME = "\\\\?\\Volume{12345678-1111-2222-3333-aaaaaaaaaaaa}\\"
PROFILE = ("Users", "CaseSensitive", "AppData", "Local")


def token():
    return TokenSnapshot(SID, "S-1-16-8192", 4, 4, primary=True, elevated=False,
                         impersonating=False, active_session=True, visible_station=True,
                         input_desktop=True)


def directory(parts, number):
    return DirectoryIdentity(VOLUME + "\\".join(parts), 257, number.to_bytes(16, "little"), 0x10)


def chain():
    return DirectoryChain(
        direct_local=True, drive_type=3, filesystem="NTFS",
        ancestors=tuple(directory(PROFILE[:index], index + 1) for index in range(len(PROFILE) + 1)),
        child=directory((*PROFILE, "PowerPlanManager"), 62),
    )


def snapshot():
    return ProfileSnapshot(token(), chain(), chain())


class RuleProfileBindingTests(unittest.TestCase):
    def check(self, status, first, second=None):
        result = validate_profile(first, first if second is None else second)
        self.assertIs(result.status, status)
        if status is not ProfileStatus.MATCHED:
            self.assertIsNone(result._binding)
        return result

    def test_match_binds_private_parent_not_lifetime_of_child_or_session(self):
        good = snapshot()
        result = self.check(ProfileStatus.MATCHED, good)
        self.assertRegex(result._binding, r"^[0-9a-f]{64}$")
        other_child = replace(good.known_folder, child=directory((*PROFILE, "PowerPlanManager"), 63))
        other_session = replace(good.token, token_session=5, process_session=5)
        rechecked = self.check(ProfileStatus.MATCHED, ProfileSnapshot(other_session, other_child, other_child))
        self.assertEqual(result._binding, rechecked._binding)
        other_user = self.check(ProfileStatus.MATCHED, replace(good, token=replace(good.token, sid=SID[:-1] + "2")))
        self.assertNotEqual(result._binding, other_user._binding)
        for value in (repr(good), repr(good.token), repr(good.known_folder), repr(good.known_folder.child), repr(result)):
            for private in (SID, VOLUME, "CaseSensitive", result._binding, good.known_folder.child.file_id.hex()):
                self.assertNotIn(private, value)

    def test_same_handle_case_alias_matches_but_redirect_or_same_path_different_id_does_not(self):
        good = snapshot()
        native = good.known_folder
        alias = replace(native, ancestors=tuple(replace(item, path=item.path.lower()) for item in native.ancestors),
                        child=replace(native.child, path=native.child.path.lower()))
        self.check(ProfileStatus.MATCHED, replace(good, configured_folder=alias))
        changed_id = replace(alias, child=replace(alias.child, file_id=b"x" * 16))
        self.check(ProfileStatus.PATH_MISMATCH, replace(good, configured_folder=changed_id))
        moved = replace(alias, ancestors=tuple(
            replace(item, path=item.path.replace("casesensitive", "other")) for item in alias.ancestors),
            child=replace(alias.child, path=alias.child.path.replace("casesensitive", "other")))
        self.check(ProfileStatus.PATH_MISMATCH, replace(good, configured_folder=moved))
        # Even identical path spelling is not evidence of the same root object.
        swapped = replace(native, ancestors=(*native.ancestors[:-1],
                                            replace(native.ancestors[-1], file_id=b"z" * 16)))
        self.check(ProfileStatus.PATH_MISMATCH, replace(good, configured_folder=swapped))

    def test_only_an_exact_medium_non_impersonating_interactive_primary_token(self):
        good = snapshot()
        for changes in ({"integrity_sid": "S-1-16-12288"}, {"integrity_sid": "S-1-16-8448"},
                        {"elevated": True}, {"primary": False}, {"impersonating": True},
                        {"active_session": False}, {"visible_station": False}, {"input_desktop": False},
                        {"process_session": 0, "token_session": 0}, {"process_session": 0xFFFFFFFF},
                        {"process_session": 5}, {"sid": "S-1-5-18"}, {"sid": "S-1-5-20"}):
            with self.subTest(changes=changes):
                self.check(ProfileStatus.UNSUPPORTED_TOKEN, replace(good, token=replace(good.token, **changes)))
        for changes in ({"elevated": 0}, {"token_session": True}, {"integrity_sid": None},
                        {"sid": "Alice"}, {"sid": "S-1-5-21-4294967296"}, {"sid": "S-1-05-21-1001"}):
            with self.subTest(changes=changes):
                self.check(ProfileStatus.INVALID_EVIDENCE, replace(good, token=replace(good.token, **changes)))

    def test_any_reparse_or_nondirectory_ancestor_or_child_is_rejected_in_either_chain(self):
        good = snapshot()
        for side in ("known_folder", "configured_folder"):
            base = getattr(good, side)
            for index in range(len(base.ancestors) + 1):
                for attributes in (0x410, 0):
                    with self.subTest(side=side, index=index, attributes=attributes):
                        if index < len(base.ancestors):
                            layers = list(base.ancestors)
                            layers[index] = replace(layers[index], attributes=attributes)
                            changed = replace(base, ancestors=tuple(layers))
                        else:
                            changed = replace(base, child=replace(base.child, attributes=attributes))
                        self.check(ProfileStatus.UNSUPPORTED_STORAGE, replace(good, **{side: changed}))

    def test_only_direct_fixed_ntfs_and_normalized_volume_guid_paths(self):
        good = snapshot()
        native = good.known_folder
        for changes in ({"direct_local": False}, {"drive_type": 2}, {"drive_type": 4},
                        {"filesystem": "ReFS"}, {"filesystem": "exFAT"}):
            self.check(ProfileStatus.UNSUPPORTED_STORAGE,
                       replace(good, known_folder=replace(native, **changes)))
        for path in ("C:\\Users", "\\\\server\\profile\\", "\\\\?\\UNC\\server\\profile", "relative"):
            changed = replace(native, ancestors=(replace(native.ancestors[0], path=path), *native.ancestors[1:]))
            self.check(ProfileStatus.UNSUPPORTED_STORAGE, replace(good, known_folder=changed))
        for name in ("bad:name", "..", "trailing ", "\x00hidden", "ambiguous\\", "\ud800", "a" * 32768,
                     "\U0001F642" * 20000):
            changed = replace(native, child=replace(native.child, path=VOLUME + name))
            self.check(ProfileStatus.INVALID_EVIDENCE, replace(good, known_folder=changed))

    def test_missing_child_only_safe_status_when_both_parents_match_never_binding(self):
        good = snapshot()
        parent_only = replace(good.known_folder, child=ChildState.MISSING)
        missing = replace(good, known_folder=parent_only, configured_folder=parent_only)
        self.check(ProfileStatus.PARENT_ONLY, missing)
        self.check(ProfileStatus.PATH_MISMATCH, replace(good, known_folder=parent_only))
        self.check(ProfileStatus.UNAVAILABLE, replace(good, known_folder=replace(parent_only, child=None)))
        self.check(ProfileStatus.INVALID_EVIDENCE, replace(missing, known_folder=replace(parent_only, ancestors=())))

    def test_fail_closed_on_unavailable_incomplete_or_conflicting_identity(self):
        good, native = snapshot(), chain()
        self.check(ProfileStatus.UNAVAILABLE, None)
        for missing in (replace(good, token=None), replace(good, known_folder=None),
                        replace(good, configured_folder=None)):
            self.check(ProfileStatus.UNAVAILABLE, missing)
        self.check(ProfileStatus.INVALID_EVIDENCE, {"token": good.token})
        for layers, status in (
            ((native.ancestors[0], *native.ancestors[2:]), ProfileStatus.PATH_MISMATCH),
            ((replace(native.ancestors[0], path=VOLUME + "Users"), *native.ancestors[1:]),
             ProfileStatus.INVALID_EVIDENCE),
            ((replace(native.ancestors[0], file_id=b"\x00" * 16), *native.ancestors[1:]),
             ProfileStatus.INVALID_EVIDENCE),
            ((replace(native.ancestors[0], file_id="0" * 32), *native.ancestors[1:]),
             ProfileStatus.INVALID_EVIDENCE),
            ((replace(native.ancestors[0], volume_serial=True), *native.ancestors[1:]),
             ProfileStatus.INVALID_EVIDENCE),
            ((replace(native.ancestors[0], volume_serial=258), *native.ancestors[1:]),
             ProfileStatus.PATH_MISMATCH),
        ):
            with self.subTest(status=status):
                self.check(status, replace(good, known_folder=replace(native, ancestors=layers)))
        sibling = replace(native, child=directory((*PROFILE, "OtherPowerPlanManager"), 64))
        self.check(ProfileStatus.PATH_MISMATCH, replace(good, known_folder=sibling))

    def test_changed_second_observation_never_yields_binding(self):
        good, native = snapshot(), chain()
        changed = replace(native, ancestors=(*native.ancestors[:-1],
                                             replace(native.ancestors[-1], file_id=b"y" * 16)))
        self.check(ProfileStatus.UNSTABLE, good, replace(good, known_folder=changed, configured_folder=changed))
        self.check(ProfileStatus.UNSTABLE, good, replace(good, token=replace(good.token, sid=SID[:-1] + "2")))
        disappeared = replace(native, child=ChildState.MISSING)
        self.check(ProfileStatus.UNSTABLE, good, replace(good, known_folder=disappeared,
                                                       configured_folder=disappeared))
        self.check(ProfileStatus.UNAVAILABLE, good, replace(good, configured_folder=None))
        after_unavailable = validate_profile(good, None)
        self.assertIs(after_unavailable.status, ProfileStatus.UNAVAILABLE)
        self.assertIsNone(after_unavailable._binding)
