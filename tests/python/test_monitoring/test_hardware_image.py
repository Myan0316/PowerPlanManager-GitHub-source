"""Redacted hardware image export never accepts renderer pixels or paths."""
import base64
import ctypes as C
import struct
from contextlib import contextmanager
import unittest
from unittest.mock import Mock, patch

import support
from core.power.personal_preset_store import PersonalPresetError
from desktop.monitoring import hardware_image as image


class HardwareImageTests(unittest.TestCase):
    def setUp(self):
        self.now=10000; self.clock=50; self.scope=object(); self.allowed=True
        self.summary={"schema_version":1,"status":"partial","categories":[{
            "category":"cpu","status":"available","completed_at_ms":self.now,
            "summary":{"physical_cores":{"status":"available","value":8,"unit":"count"},
                       "serial_number":{"status":"available","value":"SECRET"}},
            "devices":[{"name":{"status":"available","value":"private-user"},
                        "model":{"status":"available","value":r"C:\private\person"},
                        "device_instance_id":{"status":"available","value":"DEV_SECRET"}}]
        }]}
        self.reading={"sensorSnapshot":{"status":"available","metrics":[
            {"target":"cpu.total","metric":"utilization","unit":"%","source":"windows.system_times",
             "status":"available","value":5,"observed_at_ms":self.now},
            {"target":"cpu.total","metric":"peak_frequency","unit":"GHz","source":"windows.processor_frequency",
             "status":"available","value":99,"observed_at_ms":self.now-6000},
            {"target":"gpu.observation.1","metric":"kernel_utilization","unit":"%","source":"nvidia.nvml",
             "status":"available","value":8,"observed_at_ms":self.now}]}}
        self.raw=image._png(bytes(image._WIDTH*64*3),image._WIDTH,64)
        self.render=Mock(return_value=(self.raw,image._WIDTH,64))
        self.files=Mock()
        self.files.choose.return_value="chosen.png"
        @contextmanager
        def native_publication():
            yield
        self.native_publication=native_publication
        self.service=image.HardwareImagePreview(render=self.render,files=self.files,
            clock=lambda:self.clock,now=lambda:self.now)
        def write(path,data,publication):
            with publication(): pass
            return {"status":"exported"}
        self.files.write.side_effect=write

    def preview(self):
        return self.service.preview(lambda:self.summary,lambda:self.reading,
            scope=self.scope,allowed=lambda:self.allowed)

    def save(self,id):
        return self.service.save(id,scope=self.scope,allowed=lambda:self.allowed,
                                 native_publication=self.native_publication)

    def test_numeric_only_and_fresh_readings_then_exact_backend_bytes(self):
        result=self.preview()
        self.assertEqual(result["status"],"ready")
        content="\n".join(self.render.call_args.args[0])
        for secret in ("private-user","SECRET","DEV_SECRET","C:\\private","99 GHz"):
            self.assertNotIn(secret,content)
        self.assertIn("物理核心 8",content)
        self.assertIn("CPU 利用率：5 %",content)
        self.assertIn("GPU 观测 1",content)
        self.files.choose.assert_not_called()
        self.files.write.assert_not_called()
        self.assertEqual(base64.b64decode(result["data_uri"].split(",")[1]),self.raw)
        self.assertEqual(self.save(result["preview_id"]),{"status":"exported"})
        path,raw,publish=self.files.write.call_args.args
        self.assertEqual((path,raw),("chosen.png",self.raw))
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")

    def test_preview_bound_to_scope_expiry_and_cancel(self):
        result=self.preview()
        self.clock+=60
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")
        result=self.preview()
        self.allowed=False
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")
        self.allowed=True
        result=self.preview()
        self.service.clear(result["preview_id"])
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")
        self.files.choose.assert_not_called()

    def test_close_during_picker_or_staging_blocks_publication(self):
        result=self.preview()
        def choose():
            self.service.clear(result["preview_id"])
            return "chosen.png"
        self.files.choose.side_effect=choose
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")
        self.files.write.assert_not_called()
        self.files.choose.side_effect=None
        result=self.preview()
        def write(path,data,publication):
            self.service.clear(result["preview_id"])
            with publication():
                self.fail("stale bytes published")
        self.files.write.side_effect=write
        self.assertEqual(self.save(result["preview_id"])["status"],"expired")

    def test_invalid_png_and_unknown_outcome_do_not_replay(self):
        self.render.return_value=(self.raw+b"junk",image._WIDTH,64)
        self.assertEqual(self.preview()["status"],"unavailable")
        self.render.return_value=(self.raw,image._WIDTH,64)
        result=self.preview()
        self.files.write.side_effect=PersonalPresetError("outcome_unknown")
        self.assertEqual(self.save(result["preview_id"])["status"],"outcome_unknown")
        self.assertEqual(self.preview()["status"],"unavailable")
        self.assertEqual(self.files.write.call_count,1)

class NativeRasterTests(unittest.TestCase):
    def test_memory_raster_does_not_capture_screen_and_all_resources_released_on_failure(self):
        functions={name:Mock(return_value=1) for name in ("CreateCompatibleDC","DeleteDC",
            "CreateDIBSection","SelectObject","DeleteObject","GdiFlush","CreateFontW","SetBkMode",
            "SetTextColor","DrawTextW")}
        functions["CreateCompatibleDC"].return_value=11
        buffers=[]
        def create_dib(dc,header,colors,bits,section,offset):
            _,width,height=struct.unpack_from("<Iii",header.raw)
            buffer=(C.c_ubyte*(width*abs(height)*4))()
            buffers.append(buffer)
            bits._obj.value=C.addressof(buffer)
            return 22
        functions["CreateDIBSection"].side_effect=create_dib
        functions["CreateFontW"].return_value=44
        functions["SelectObject"].side_effect=[33,55,44,22]
        functions["DrawTextW"].side_effect=OSError("mocked draw failure")
        with patch.object(image.C,"WinDLL",return_value=object(),create=True), \
             patch.object(image,"_bind",side_effect=lambda lib,name,*args:functions[name]):
            with self.assertRaises(OSError): image.render_hardware_image(("title",))
        functions["CreateCompatibleDC"].assert_called_once_with(None)
        self.assertEqual(functions["DeleteObject"].call_args_list[0].args,(44,))
        self.assertEqual(functions["DeleteObject"].call_args_list[1].args,(22,))
        functions["DeleteDC"].assert_called_once_with(11)
