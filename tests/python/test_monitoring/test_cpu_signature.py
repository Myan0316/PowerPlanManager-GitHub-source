"""Only corroborated raw firmware FMS reaches the local CPU inventory."""

import json
import struct
import unittest
from unittest.mock import Mock

import support
from core.monitoring import cpu_signature, hardware_inventory as inventory
from core.monitoring.hardware_inventory_windows import InventoryUnavailable


def record(eax, edx, *, manufacturer=b"AuthenticAMD", handle=4, populated=True, enabled=True):
    body = bytearray(0x2A)
    struct.pack_into("<BBH", body, 0, 4, len(body), handle)
    body[5] = 3
    body[7] = 1
    struct.pack_into("<II", body, 8, eax, edx)
    body[0x18] = (0x40 if populated else 0) | (1 if enabled else 2)
    return bytes(body) + manufacturer + b"\x00\x00"


def firmware(*records):
    end = b"\x7f\x04\xff\xff\x00\x00"
    data = b"".join(records) + end
    return struct.pack("<BBBBI", 0, 3, 8, 0, len(data)) + data


def processor(eax, edx, *, vendor="AuthenticAMD", architecture=9):
    return {"Name": "CPU fixture", "Manufacturer": vendor, "Architecture": architecture,
            "ProcessorId": f"{edx:08X}{eax:08X}"}


def system(count=1, hypervisor=False):
    return [{"NumberOfProcessors": count, "HypervisorPresent": hypervisor}]


class CpuSignatureTests(unittest.TestCase):
    def test_amd_and_intel_family_model_stepping_use_vendor_rules(self):
        for vendor, vendor_text, eax, edx, expected in (
            ("amd", "AuthenticAMD", 0x00A60F12, 0x178BFBFF, (0x19, 0x61, 2)),
            ("intel", "GenuineIntel", 0x00090672, 0xBFEBFBFF, (6, 0x97, 2)),
        ):
            with self.subTest(vendor=vendor):
                row = processor(eax, edx, vendor=vendor_text)
                result = cpu_signature.package_cpuid([row], query=lambda _: system(),
                    read_firmware=lambda: firmware(record(eax, edx, manufacturer=vendor_text.encode())),
                    read_identity=lambda: (vendor, "CPU fixture"))
                self.assertEqual(result["status"], "available")
                self.assertEqual((result["family"], result["model"], result["stepping"]), expected)
                self.assertEqual(result["scope"], "single_package_firmware_report")
                self.assertNotIn("ProcessorId", result)
                self.assertNotIn(row["ProcessorId"], json.dumps(result))

    def test_unknown_arch_hypervisor_or_multisocket_refuses_firmware_read(self):
        row = processor(0x00A60F12, 0x178BFBFF)
        read = Mock(side_effect=AssertionError("must not read firmware"))
        for rows, env, want in (
            ([row, row], system(), "processor_package_ambiguous"),
            ([row | {"Architecture": 12}], system(), "processor_architecture_unverified"),
            ([row], system(hypervisor=True), "virtualization_unverified"),
            ([row], system(hypervisor=None), "virtualization_unverified"),
            ([row], system(count=2), "processor_package_ambiguous"),
            ([row | {"Manufacturer": "Other"}], system(), "processor_vendor_unverified"),
            ([row | {"ProcessorId": "secret"}], system(), "processor_signature_not_reported"),
        ):
            with self.subTest(reason=want):
                result = cpu_signature.package_cpuid(rows, query=lambda _: env, read_firmware=read,
                    read_identity=lambda: ("amd", "CPU fixture"))
                self.assertEqual((result["status"], result["reason"]), ("unknown", want))
                self.assertIsNone(result["family"])
        read.assert_not_called()

    def test_invalid_firmware_and_identity_never_emit_fms(self):
        eax, edx = 0x00A60F12, 0x178BFBFF
        row = processor(eax, edx)
        good = firmware(record(eax, edx))
        for raw, reason in (
            (good[:-1], "invalid_firmware_table"),
            (firmware(record(eax, edx), record(eax, edx, handle=5)), "processor_package_ambiguous"),
            (firmware(record(eax, edx, enabled=False)), "processor_package_ambiguous"),
            (firmware(record(eax, edx, manufacturer=b"GenuineIntel")), "processor_vendor_unverified"),
            (firmware(record(eax + 1, edx)), "processor_signature_mismatch"),
        ):
            with self.subTest(reason=reason):
                result = cpu_signature.package_cpuid([row], query=lambda _: system(),
                    read_firmware=lambda: raw, read_identity=lambda: ("amd", "CPU fixture"))
                self.assertEqual(result["reason"], reason)
                self.assertIsNone(result["family"])
        mismatch = cpu_signature.package_cpuid([row], query=lambda _: system(),
            read_firmware=lambda: good, read_identity=lambda: ("intel", "CPU fixture"))
        self.assertEqual(mismatch["reason"], "processor_vendor_unverified")
        reset_dx = cpu_signature.package_cpuid([processor(0x0f12, 0)], query=lambda _: system(),
            read_firmware=lambda: firmware(record(0x0f12, 0)), read_identity=lambda: ("amd", "CPU fixture"))
        self.assertEqual(reset_dx["reason"], "invalid_processor_signature")

    def test_cpu_inventory_uses_reported_signature_without_exposing_raw_ids(self):
        eax, edx = 0x00A60F12, 0x178BFBFF
        row = processor(eax, edx) | {"SerialNumber": "not-rendered"}
        raw = firmware(record(eax, edx))
        seen = []
        def query(kind):
            seen.append(kind)
            return [row] if kind == "cpu" else system()
        result = inventory.scan_category("cpu", query=query,
            topology=lambda: {"status":"available", "physical_core_count": 8, "logical_processor_count":16},
            cpuid=lambda rows, **kw: cpu_signature.package_cpuid(rows, **kw,
                read_firmware=lambda: raw, read_identity=lambda: ("amd", "CPU fixture")),
            clock=lambda: 12345)
        self.assertEqual(seen, ["cpu", "cpu_environment"])
        fields = result["summary"]
        self.assertEqual(fields["cpuid_family"]["value"], 0x19)
        self.assertEqual(fields["cpuid_family"]["scope"], "single_package_firmware_report")
        self.assertEqual(fields["cpuid_stepping"]["observed_at_ms"], 12345)
        self.assertEqual(fields["physical_cores"]["value"], 8)
        self.assertNotIn(row["ProcessorId"], json.dumps(result))
        self.assertNotIn(row["SerialNumber"], json.dumps(result))

    def test_read_failure_does_not_leak_details_and_bounds_buffer(self):
        row = processor(0x00A60F12, 0x178BFBFF)
        failure = cpu_signature.package_cpuid([row], query=lambda _: system(),
                    read_firmware=Mock(side_effect=InventoryUnavailable("private path")),
                    read_identity=lambda: ("amd", "CPU fixture"))
        self.assertEqual(failure["reason"], "processor_signature_unavailable")
        native = Mock(return_value=cpu_signature.MAX_FIRMWARE_BYTES + 1)
        with self.assertRaises(InventoryUnavailable):
            cpu_signature._collect_firmware(native)
        native.assert_called_once_with(None, 0)
