"""Local icon bridge: bounded exact evidence, file proof and cleanup boundaries."""
import base64
from contextlib import contextmanager
import ctypes as C
import struct
import unittest
from unittest.mock import Mock, patch

import support
from core.scheduling.process_metrics import ApplicationObservation, InstanceObservation
from desktop.scheduling import process_application_icons as icons


class IconServiceTests(unittest.TestCase):
    def setUp(self):
        self.expected = InstanceObservation(7,132000000000001234,
            ApplicationObservation(r"c:\apps\editor.exe", "private", 2))
        self.sampler = Mock()
        self.sampler._observed_instance.return_value = self.expected
        self.sampler._application_key.return_value = "a" * 64
        self.version = "file-v1"
        self.render = Mock(return_value=icons._png_from_backgrounds(bytes(4096), bytes([255]) * 4096))
        self.verify = Mock(return_value=True)
        self.closed = True
        self.held = []
        @contextmanager
        def hold(identity):
            self.held.append(identity)
            try:
                yield self.version, self.render, self.verify
            finally:
                if not self.closed:
                    raise icons._CleanupUnconfirmed()
        self.service = icons.ProcessApplicationIcons(native=lambda: Mock(hold=hold))

    def target(self, key="a" * 64):
        return {"application_key": key, "operation_token": "b" * 32, "snapshot_version": "c" * 32}

    def run_icons(self, targets=None, allowed=lambda: True):
        return self.service.get([self.target()] if targets is None else targets,
                                sampler=self.sampler, allowed=allowed)

    def test_no_path_or_arbitrary_application_key_and_denial(self):
        self.assertEqual(self.run_icons([dict(self.target(), path=r"c:\other.exe")])["status"],"invalid")
        self.assertEqual(self.run_icons([self.target()] * 9)["status"],"invalid")
        self.assertEqual(self.run_icons(allowed=lambda: False)["status"],"unavailable")
        self.assertEqual(self.run_icons([self.target("d"*64)])["icons"][0]["status"],"unavailable")
        self.sampler._observed_instance.return_value = None
        self.assertEqual(self.run_icons()["icons"][0]["status"],"unavailable")
        self.assertEqual(self.held, [])
        self.render.assert_not_called()

    def test_cache_revalidates_current_version_and_cleanup(self):
        first = self.run_icons()["icons"][0]
        self.assertEqual(first["status"],"available")
        self.assertTrue(first["data_uri"].startswith("data:image/png;base64,"))
        self.assertNotIn("private", repr(first))
        self.assertNotIn("editor.exe", repr(first))
        self.assertEqual(self.run_icons()["icons"][0], first)
        self.assertEqual(self.render.call_count, 1)
        self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(self.held, [self.expected, self.expected])
        self.version = "file-v2"
        self.assertEqual(self.run_icons()["icons"][0]["status"],"available")
        self.assertEqual(self.render.call_count, 2)
        self.verify.return_value = False
        self.assertEqual(self.run_icons()["icons"][0]["status"],"unavailable")
        self.verify.return_value = True
        self.closed = False
        self.assertEqual(self.run_icons()["status"],"unavailable")
        self.assertEqual(self.service._cache, {})
        self.closed = True
        self.assertEqual(self.run_icons()["status"],"unavailable")

    def test_bounded_busy_stale_scope_and_cache_limit(self):
        with patch.object(icons, "_CACHE_LIMIT", 2):
            for version in ("one","two","three"):
                self.version = version
                self.assertEqual(self.run_icons()["status"],"ready")
            self.assertEqual(len(self.service._cache),2)
            self.assertNotIn(("a"*64,"one"), self.service._cache)
        self.service._lock.acquire()
        try:
            self.assertEqual(self.run_icons()["status"],"busy")
        finally:
            self.service._lock.release()
        allowed = Mock(side_effect=[True,True,False,False])
        self.assertEqual(self.run_icons(allowed=allowed)["status"],"unavailable")


    def test_instance_lost_during_cleanup_does_not_publish_or_cache(self):
        @contextmanager
        def hold(identity):
            yield self.version, self.render, self.verify
            self.sampler._observed_instance.return_value = None
        self.service._native = lambda: Mock(hold=hold)
        result = self.run_icons()
        self.assertEqual(result["icons"][0]["status"], "unavailable")
        self.assertEqual(self.service._cache, {})


class IconRasterTests(unittest.TestCase):
    def test_valid_png_and_alpha_rgb(self):
        black = bytes([0,0,128,0]) * 1024  # half-alpha red, composited on black
        white = bytes([127,127,255,255]) * 1024
        raw = base64.b64decode(icons._png_from_backgrounds(black,white).split(",")[1])
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", raw[16:24]),(32,32))
        size = struct.unpack(">I", raw[33:37])[0]
        self.assertEqual(raw[37:41], b"IDAT")
        rows = icons.zlib.decompress(raw[41:41+size])
        self.assertEqual(rows[:5],bytes([0,255,0,0,128]))

    def resources(self):
        port = object.__new__(icons._IconResources)
        for name in ("extract","destroy","draw","create_dc","delete_dc","create_dib",
                     "select","delete","flush"):
            setattr(port,name,Mock(return_value=1))
        buffer = (C.c_ubyte * 4096)()
        def extract(path,index,large,small,count):
            large._obj.value=44
            return 1
        def dib(dc,header,color,bits,section,offset):
            bits._obj.value=C.addressof(buffer)
            return 22
        port.extract.side_effect=extract
        port.create_dc.return_value=11
        port.create_dib.side_effect=dib
        port.select.side_effect=[33,22]
        return port,buffer

    def test_draw_failure_releases_all_native_handles(self):
        port, buffer = self.resources()
        port.draw.side_effect=OSError("draw")
        with self.assertRaises(OSError):
            port.render(r"c:\verified.exe")
        self.assertEqual(port.select.call_args_list[-1].args,(11,33))
        port.delete.assert_called_once_with(22)
        port.delete_dc.assert_called_once_with(11)
        self.assertEqual(port.destroy.call_args.args[0].value,44)

    def test_success_and_failed_cleanup_fence(self):
        port, buffer = self.resources()
        self.assertTrue(port.render(r"c:\verified.exe").startswith(icons._PREFIX))
        port.delete.assert_called_once_with(22)
        port.delete_dc.assert_called_once_with(11)
        self.assertEqual(port.destroy.call_args.args[0].value,44)
        port, buffer = self.resources()
        port.delete.return_value=0
        with self.assertRaises(icons._CleanupUnconfirmed):
            port.render(r"c:\verified.exe")
        port.delete_dc.assert_called_once_with(11)
        self.assertEqual(port.destroy.call_args.args[0].value,44)
