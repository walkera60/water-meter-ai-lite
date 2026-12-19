import os
import tempfile
import unittest
from pathlib import Path
from io import BytesIO
import hashlib
import json
import base64
import threading
from unittest.mock import patch

import cv2
import numpy as np

_tmp=tempfile.TemporaryDirectory()
os.environ['DATA_DIR']=_tmp.name
os.environ['OPTIONS_PATH']=str(Path(_tmp.name)/'options.json')
from water_meter_ai_lite import runtime
from water_meter_ai_lite.runtime import MeterService

class RuntimePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        runtime.DATA=Path(self.tmp.name)
        runtime.OPTIONS_PATH=runtime.DATA/'options.json'
        runtime.OPTIONS_PATH.write_text('{"service_mode":false}')
        (runtime.DATA/'production-state.json').write_text(json.dumps({'mode':'normal','started_at_epoch':runtime.time.time(),'events':[]}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_latest_value_and_cost_survive_restart(self):
        first=MeterService(start_worker=False)
        tariff,code=first.update_tariff({"water_price_per_m3":8.0,"wastewater_fee_per_m3":4.5})
        first.commit(12.345,.98)
        self.assertEqual(code,200)
        self.assertEqual(tariff["price_per_m3"],12.5)
        first.commit(12.445,.99)
        dbpath=first.db.execute('PRAGMA database_list').fetchone()[2]
        first.db.close()
        second=MeterService(start_worker=False)
        self.assertAlmostEqual(second.status['last_valid']['value_m3'],12.445)
        stats=second.period_stats()
        self.assertAlmostEqual(stats['cost_total'],1.25,places=6)
        before=stats['cost_total']
        result,code=second.update_tariff({"water_price_per_m3":40,"wastewater_fee_per_m3":10})
        self.assertEqual(code,200)
        self.assertAlmostEqual(second.period_stats()['cost_total'],before,places=6)
        self.assertTrue(Path(dbpath).exists())
        second.db.close()

    def test_archive_ocr_metadata_is_bound_to_exact_sd_image_path(self):
        from datetime import datetime, timezone
        service=MeterService(start_worker=False)
        captured=datetime(2024,12,19,15,20,0,tzinfo=timezone.utc).timestamp()
        path="/WATERMTR/2024/12/19/15200001.JPG"
        service.sd_card["newest_image"]=path
        sample={"archive_path":path,"captured_at_epoch":captured,"image_id":"sample-1",
                "capture_source":"automatic",
                "ai_diagnostics":{"sequence_ocr":{"large":{"text":"00049"},
                    "small":{"text":"924"},"confidence":0.998}}}
        self.assertTrue(service._save_archive_reading(sample,"accepted"))
        result=service.archive_reading(path)
        self.assertEqual(result["path"],path)
        self.assertEqual(result["decision"],"accepted")
        self.assertEqual(result["value_liters"],49924)
        self.assertAlmostEqual(result["value_m3"],49.924)
        self.assertEqual(result["image_id"],"sample-1")
        unrelated=service.archive_reading("/WATERMTR/2024/12/19/15250001.JPG")
        self.assertEqual(unrelated["decision"],"unknown")
        self.assertIsNone(unrelated["value_liters"])
        service.db.close()

    def test_calendar_period_consumption_uses_injected_time_without_touching_live_history(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.history_available=True
        before=service.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        tz=ZoneInfo("Europe/Copenhagen")
        rows=[
            ("2025-12-30T23:59:00",99.0),
            ("2025-12-31T00:00:00",99.1),
            ("2025-12-31T23:59:00",99.2),
            ("2026-01-01T00:00:00",99.3),
            ("2026-01-07T00:00:00",99.4),
            ("2026-01-14T00:00:00",99.5),
        ]
        for stamp,value in rows:
            ts=datetime.fromisoformat(stamp).replace(tzinfo=tz).timestamp()
            service.db.execute("INSERT INTO readings VALUES(?,?,1,?)",(ts,value,(value-99)*10))
        service.db.commit()
        now=datetime(2026,1,14,12,0,tzinfo=tz)
        stats=service._period_stats_at(now)
        self.assertAlmostEqual(stats["today_m3"],.1)
        self.assertEqual(stats["yesterday_m3"],0)
        self.assertAlmostEqual(stats["last_24_hours_m3"],.1)
        self.assertAlmostEqual(stats["week_m3"],.1)
        self.assertAlmostEqual(stats["last_week_m3"],.1)
        self.assertAlmostEqual(stats["month_m3"],.3)
        self.assertAlmostEqual(stats["last_month_m3"],.2)
        self.assertAlmostEqual(stats["year_m3"],.3)
        self.assertAlmostEqual(stats["last_year_m3"],.2)
        self.assertGreater(stats["cost_total"],0)
        self.assertEqual(service.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0],before+len(rows))
        service.db.close()

    def test_chart_buckets_use_stored_cost_and_leave_empty_periods_missing(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.history_available=True
        tz=ZoneInfo("Europe/Copenhagen")
        for stamp,value,cost in (("2026-03-01T00:05:00",10.0,0.0),
                                 ("2026-03-01T12:00:00",10.005,0.04),
                                 ("2026-03-03T08:00:00",10.007,0.02)):
            ts=datetime.fromisoformat(stamp).replace(tzinfo=tz).timestamp()
            service.db.execute("INSERT INTO readings VALUES(?,?,1,?)",(ts,value,cost))
        service.db.commit()
        result=service.chart_buckets("day","2026-03")
        self.assertAlmostEqual(result["water_m3"][0],.005)
        self.assertIsNone(result["water_m3"][1])
        self.assertAlmostEqual(result["water_m3"][2],.002)
        self.assertAlmostEqual(result["cost_dkk"][0],.04)
        self.assertAlmostEqual(result["total_cost_dkk"],.06)
        service.db.close()

    def test_chart_keeps_legacy_null_costs_unknown_without_failing(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.db.execute("DROP TABLE readings")
        service.db.execute("CREATE TABLE readings(ts REAL PRIMARY KEY,value_m3 REAL NOT NULL,confidence REAL NOT NULL,cost REAL)")
        tz=ZoneInfo("Europe/Copenhagen")
        base=datetime(2026,3,1,0,5,tzinfo=tz).timestamp()
        service.db.executemany("INSERT INTO readings VALUES(?,?,?,?)",[
            (base,10.0,1.0,0.0),(base+3600,10.005,1.0,None),(base+7200,10.007,1.0,0.02)])
        service.db.commit()
        result=service.chart_buckets("day","2026-03")
        self.assertAlmostEqual(result["water_m3"][0],.007)
        self.assertIsNone(result["cost_dkk"][0])
        self.assertIsNone(result["total_cost_dkk"])
        self.assertFalse(result["cost_data_complete"])
        service.db.close()

    def test_chart_skips_legacy_null_meter_values_without_losing_unknown_cost(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.db.execute("DROP TABLE readings")
        service.db.execute("CREATE TABLE readings(ts REAL PRIMARY KEY,value_m3 REAL,confidence REAL NOT NULL,cost REAL)")
        tz=ZoneInfo("Europe/Copenhagen")
        base=datetime(2026,3,1,0,5,tzinfo=tz).timestamp()
        service.db.executemany("INSERT INTO readings VALUES(?,?,?,?)",[
            (base,10.0,1.0,0.0),(base+3600,None,1.0,None),(base+7200,10.007,1.0,0.02)])
        service.db.commit()
        result=service.chart_buckets("day","2026-03")
        self.assertAlmostEqual(result["water_m3"][0],.007)
        self.assertIsNone(result["cost_dkk"][0])
        self.assertIsNone(result["total_cost_dkk"])
        self.assertFalse(result["cost_data_complete"])
        service.db.execute("DELETE FROM readings WHERE value_m3 IS NOT NULL")
        service.db.commit()
        result=service.chart_buckets("day","2026-03")
        self.assertIsNone(result["water_m3"][0])
        self.assertIsNone(result["cost_dkk"][0])
        service.db.close()

    def test_dashboard_chart_periods_cover_the_six_standalone_views_and_dst(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.history_available=True
        expected={"last24h":25,"last30d":30,"last12w":12,"last12m":12,"calendar_year":12}
        for period,count in expected.items():
            chart=service.chart_buckets(period)
            self.assertEqual(len(chart["labels"]),count,period)
            self.assertEqual(len(chart["water_m3"]),count,period)
            self.assertTrue(all(value is None for value in chart["water_m3"]),period)
        yearly=service.chart_buckets("year_to_year")
        self.assertEqual(len(yearly["labels"]),1)
        self.assertIsNone(yearly["water_m3"][0])
        self.assertEqual(len(service.chart_buckets("last24h","2026-03-29")["labels"]),23)
        self.assertEqual(len(service.chart_buckets("last24h","2026-10-25")["labels"]),25)

        tz=ZoneInfo("Europe/Copenhagen"); now=datetime.now(tz)
        before=(now.timestamp()-7200); after=(now.timestamp()-3600)
        service.db.executemany("INSERT INTO readings VALUES(?,?,1,?)",[(before,10.0,0.0),(after,10.005,0.47)])
        service.db.commit()
        for period in ("last24h","last30d","last12w","last12m","calendar_year","year_to_year"):
            chart=service.chart_buckets(period)
            self.assertAlmostEqual(chart["total_m3"],.005,places=7, msg=period)
            self.assertAlmostEqual(chart["total_cost_dkk"],.47,places=7, msg=period)
        service.db.close()

    def test_live_hour_chart_uses_local_clock_hour_for_registration(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.history_available=True
        tz=ZoneInfo("Europe/Copenhagen")
        rows=[
            (datetime(2024,12,17,13,55,tzinfo=tz).timestamp(),48.969,0.0),
            (datetime(2024,12,17,14,0,53,tzinfo=tz).timestamp(),48.975,.564),
            (datetime(2024,12,17,14,5,tzinfo=tz).timestamp(),48.975,0.0),
        ]
        service.db.executemany("INSERT INTO readings VALUES(?,?,1,?)",rows)
        service.db.commit()
        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                value=datetime(2024,12,17,14,6,tzinfo=ZoneInfo("Europe/Copenhagen"))
                return value.astimezone(tz) if tz else value.replace(tzinfo=None)
        with patch.object(runtime,"datetime",FixedDateTime):
            chart=service.chart_buckets("last24h","2024-12-17")
        detail="2024-12-17 14:00 +0100"
        index=chart["bucket_details"].index(detail)
        self.assertEqual(chart["labels"][index],"14")
        self.assertAlmostEqual(chart["water_measured_m3"][index],.006,places=7)
        self.assertEqual(len(chart["labels"]),25)  # Exact 24h window split on local hour boundaries.
        self.assertEqual(len(chart["bucket_timestamps"]),len(chart["labels"]))
        service.db.close()

    def test_dst_hour_chart_labels_are_hh_and_distinguish_repeated_hour_in_tooltip(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        service=MeterService(start_worker=False)
        service.history_available=True
        spring=service.chart_buckets("last24h","2026-03-29")
        fall=service.chart_buckets("last24h","2026-10-25")
        self.assertEqual(len(spring["labels"]),23)
        self.assertNotIn("02",spring["labels"])
        self.assertEqual(len(fall["labels"]),25)
        repeated=[i for i,label in enumerate(fall["labels"]) if label=="02"]
        self.assertEqual(len(repeated),2)
        self.assertNotEqual(fall["bucket_details"][repeated[0]],fall["bucket_details"][repeated[1]])
        self.assertNotEqual(fall["bucket_timestamps"][repeated[0]],fall["bucket_timestamps"][repeated[1]])
        service.db.close()

    def test_runtime_interval_and_tariff_survive_supervisor_option_rewrite(self):
        service=MeterService(start_worker=False)
        service.update_options({"interval":300})
        service.update_tariff({"water_price_per_m3":7.25,"wastewater_fee_per_m3":5.5})
        service.db.close()
        # Supervisor still has legacy add-on settings; runtime-owned values persist separately.
        runtime.OPTIONS_PATH.write_text(json.dumps({"service_mode":True,"interval":60,"price_per_m3":0}))
        restored=MeterService(start_worker=False)
        recovered=dict(restored.options); restored.db.close()
        self.assertEqual(recovered["interval"],300)
        self.assertEqual(recovered["water_price_per_m3"],7.25)
        self.assertEqual(recovered["wastewater_fee_per_m3"],5.5)
        self.assertTrue(recovered["service_mode"])
        restored.db.close()

    def test_latest_reading_correction_keeps_audit_and_requires_physical_confirmation(self):
        service=MeterService(start_worker=False)
        service.update_tariff({"water_price_per_m3":10,"wastewater_fee_per_m3":0})
        service.commit(12.345,.98); service.commit(12.346,.99)
        service.update_tariff({"water_price_per_m3":25,"wastewater_fee_per_m3":0})
        before=service.db.execute("SELECT ts,value_m3,cost FROM readings ORDER BY ts").fetchall()
        self.assertEqual(service.correct(12347)[1],400)
        result,code=service.correct(12347,{"physical_confirmation":True,"confirmation":"KORRIGER SENESTE AFL\u00c6SNING"})
        self.assertEqual(code,200)
        rows=service.db.execute("SELECT ts,value_m3,cost FROM readings ORDER BY ts").fetchall()
        self.assertEqual(rows[0],before[0])
        self.assertEqual(rows[1][0],before[1][0]); self.assertAlmostEqual(rows[1][1],12.347)
        self.assertAlmostEqual(rows[1][2],.02,places=7)
        self.assertEqual(service.db.execute("SELECT value_m3 FROM corrections").fetchone()[0],12.346)
        self.assertEqual(service.production_state["events"][-1]["type"],"manual_correction")
        service.db.close()


class CameraSampleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        runtime.DATA=Path(self.tmp.name)
        runtime.OPTIONS_PATH=runtime.DATA/'options.json'
        runtime.OPTIONS_PATH.write_text(json.dumps({'service_mode':False}))
        (runtime.DATA/'production-state.json').write_text(json.dumps({'mode':'normal','started_at_epoch':runtime.time.time(),'events':[]}))
        bootstrap=MeterService(start_worker=False)
        bootstrap.commit(12.345,.98)
        bootstrap.db.close()
        self.readings_path=runtime.DATA/'readings.db'
        self.readings_hash=hashlib.sha256(self.readings_path.read_bytes()).hexdigest()
        runtime.OPTIONS_PATH.write_text(json.dumps({'service_mode':True}))
        self.service=MeterService(start_worker=False)

    def tearDown(self):
        self.service.db.close()
        self.tmp.cleanup()

    @staticmethod
    def jpeg():
        image=np.zeros((480,640,3),dtype=np.uint8)
        cv2.putText(image,'12345678',(100,250),cv2.FONT_HERSHEY_SIMPLEX,1,(255,255,255),2)
        ok,encoded=cv2.imencode('.jpg',image)
        assert ok
        return encoded.tobytes()

    def test_paused_sample_runs_ppocr_preview_without_writing_history(self):
        payload=self.jpeg()
        seq={"large":{"text":"00048"},"small":{"text":"746"},"candidate":"00048.746",
             "shape_ok":True,"uncertain":False,"confidence":.97,"inference_ms":650}
        analysis={"resolution":"640x480","quality":{"brightness":81.0,"highlights":0.0,
            "clipped_ratio":0.0,"sharpness":12.0,"p98":113.0,"scope":"full_frame"},
            "diagnostic":{"found":True,"digits":"00048.746","confidence":.97,
                "error":None,"rotation":0.0,"roi":[10,20,300,120],"localization":{"quality_passes":2},
                "orientation":{"sequence_angle":0}},"ai_diagnostics":{"sequence_ocr":seq},
            "display_jpeg":base64.b64encode(payload).decode(),"recognized_jpeg":base64.b64encode(payload).decode()}
        before=self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone()
        with patch.object(runtime.urllib.request,'urlopen',return_value=BytesIO(payload)), \
             patch.object(runtime,'_analyze_sample',return_value=analysis):
            data,code=self.service.capture_sample()
        self.assertEqual(code,200)
        self.assertEqual(data['sample']['status'],'ready')
        self.assertEqual(data['sample']['lcd_digits'],'00048.746')
        self.assertEqual(self.service.images['sample.jpg'],payload)
        self.assertEqual(before,self.service.db.execute('SELECT COUNT(*),SUM(cost) FROM readings').fetchone())
        self.assertEqual(self.service.production_state['automatic_recording'],False)

    def test_incomplete_jpeg_is_retried_and_success_reports_content_length(self):
        payload=self.jpeg()
        short=BytesIO(payload[:-12]); short.headers={"Content-Length":str(len(payload))}
        good=BytesIO(payload); good.headers={"Content-Length":str(len(payload))}
        analysis={"resolution":"640x480","quality":{"brightness":80,"highlights":0,"clipped_ratio":0,
                  "sharpness":12,"p98":100},"diagnostic":{"found":False,"digits":"?????.???",
                  "confidence":0,"digit_confidences":[],"error":"LCD not found","rotation":0,
                  "roi":None,"corners":None},"display_jpeg":None,"recognized_jpeg":None}
        with patch.object(runtime.urllib.request,'urlopen',side_effect=[short,good]) as opened, \
             patch.object(runtime,'_analyze_sample',return_value=analysis), \
             patch.object(self.service,'refresh_sd_status',return_value=self.service.sd_card):
            data,code=self.service.capture_sample()
        self.assertEqual(code,200)
        self.assertEqual(opened.call_count,2)
        self.assertEqual(data['sample']['status'],'ready')
        self.assertEqual(data['sample']['transfer_attempts'],2)
        self.assertEqual(data['sample']['content_length'],len(payload))
        self.assertEqual(data['sample']['received_length'],len(payload))
        self.assertEqual(hashlib.sha256(self.readings_path.read_bytes()).hexdigest(),self.readings_hash)
        self.assertIsNone(self.service.worker)

    def test_adaptive_recapture_accepts_a_plausible_rise_and_uses_second_frame_time(self):
        payload=self.jpeg()
        now=runtime.time.time()
        def result(value,confidence):
            digits=f"{value//1000:05d}.{value%1000:03d}"
            large,small=digits.split(".")
            return {"resolution":"640x480","quality":{"brightness":85,"highlights":0,
                "clipped_ratio":0,"sharpness":7,"p98":120},
                "diagnostic":{"found":True,"digits":digits,"confidence":confidence,
                    "error":None,"rotation":0,"roi":[10,20,300,120],
                    "localization":{"quality_passes":2},"orientation":{"sequence_angle":0}},
                "ai_diagnostics":{"sequence_ocr":{"large":{"text":large},"small":{"text":small},
                    "candidate":digits,"shape_ok":True,"uncertain":confidence<.9,
                    "recapture_recommended":confidence<.9,"confidence":confidence,"inference_ms":40}},
                "display_jpeg":None,"recognized_jpeg":None}
        analyses=[result(12346,.88),result(12347,.97)]
        self.service.status["last_valid"]={"timestamp":now-300,"value_m3":12.345}
        def image_response(*args,**kwargs):
            if not hasattr(image_response,"count"):
                image_response.count=0
            image_response.count+=1
            if image_response.count==2:
                runtime.time.sleep(.02)
            return BytesIO(payload)
        with patch.object(runtime.urllib.request,"urlopen",side_effect=image_response) as opened, \
             patch.object(runtime,"_analyze_sample",side_effect=analyses), \
             patch.object(self.service,"refresh_sd_status",return_value=self.service.sd_card):
            data,code=self.service.capture_sample()
        sample=data["sample"]
        self.assertEqual(code,200)
        self.assertEqual(opened.call_count,2)
        self.assertTrue(sample["adaptive_recapture"]["attempted"])
        self.assertTrue(sample["adaptive_recapture"]["credible_sequence"],sample["adaptive_recapture"])
        self.assertEqual(sample["adaptive_recapture"]["selected"],2)
        self.assertEqual(sample["lcd_digits"],"00012.347")
        self.assertGreater(sample["captured_at_epoch"],sample["adaptive_recapture"]["first_frame"]["timestamp"])







    def test_calibration_persists_only_with_complete_oriented_two_sequence_evidence(self):
        candidate={"reference_patches":[{"xywh":[1,2,30,30]},{"xywh":[40,2,30,30]}]}
        good={"calibration":candidate,"diagnostic":{"found":True,
              "localization":{"quality_passes":2,"confidence":1},
              "orientation":{"sequence_angle":0}},
              "ai_diagnostics":{"sequence_ocr":{"large":{"text":"00048"},"small":{"text":"433"},"shape_ok":True,"confidence":.99}}}
        self.assertTrue(MeterService._calibration_candidate_is_valid(good))
        bad=json.loads(json.dumps(good)); bad["ai_diagnostics"]["sequence_ocr"]["shape_ok"]=False
        self.assertFalse(MeterService._calibration_candidate_is_valid(bad))
        bad=json.loads(json.dumps(good)); bad["diagnostic"]["localization"]["quality_passes"]=1
        self.assertFalse(MeterService._calibration_candidate_is_valid(bad))

    @staticmethod
    def production_sample(orientation="five-large/three-small glyph geometry"):
        aligned=orientation=="five-large/three-small glyph geometry"
        return {"status":"ready","image_id":"9"*32,"lcd_found":True,"sequence_localization":{"quality_passes":2,"confidence":1},
            "orientation_diagnostics":{"sequence_angle":0 if aligned else None},
            "ai_diagnostics":{"sequence_ocr":{"large":{"text":"00048"},"small":{"text":"554"},"shape_ok":aligned,
                "confidence":.97,"uncertain":False,"recapture_recommended":False,"inference_ms":800}},
            "adaptive_recapture":{"attempted":False},"sharpness":7,"brightness":85,"clipped_ratio":0}

    def test_enabled_recording_uses_validated_ppocr_and_keeps_liters_integer_until_commit(self):
        self.service.set_recording_enabled({"enabled":True})
        self.service.camera_quality={"sharpness":7,"brightness":85,"clipped_ratio":0}
        sample=self.production_sample()
        with patch.object(self.service,"capture_sample",return_value=({"sample":sample},200)), \
             patch.object(self.service,"validate",return_value=(True,None)), \
             patch.object(self.service,"commit") as commit:
            data,code=self.service.capture()
        self.assertEqual(code,200)
        commit.assert_called_once_with(48.554,.97)
        self.assertEqual(data["reading"]["value_liters"],48554)
        self.assertEqual(data["reading"]["display"],"00048.554")
        self.assertEqual(data["reading"]["model"],"PP-OCRv5 English mobile_rec ONNX")









    def test_leak_warning_requires_a_complete_sustained_valid_reading_window(self):
        import sqlite3
        service=MeterService.__new__(MeterService)
        service.options={"interval":300,"leak_duration_minutes":30,"leak_lpm":.1}
        service.history_available=True
        service.db=sqlite3.connect(":memory:")
        service.db.execute("CREATE TABLE readings(ts REAL,value_m3 REAL,confidence REAL,cost REAL)")
        service.db.execute("CREATE TABLE outage_distributions(reading_ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
        now=10_000_000.0
        for i in range(7):
            service.db.execute("INSERT INTO readings VALUES(?,?,1,0)",(now-1800+i*300,i*.004))
        service.db.commit()
        result=service.leak_status(now)
        self.assertTrue(result["possible_leak"])
        self.assertAlmostEqual(result["leak_average_lpm"],.8,places=2)
        # Isolate the incomplete-window assertion from intentional alarm
        # retention while measurements are stale or unavailable.
        service._last_confirmed_leak=False
        service.db.execute("DELETE FROM readings WHERE ts>=? AND ts<=?",(now-600,now))
        service.db.commit()
        result=service.leak_status(now)
        self.assertFalse(result["possible_leak"])
        service.db.close()

    def test_one_liter_increment_and_integer_rollover(self):
        self.assertEqual(self.service._sequence_value({"large":{"text":"00047"},"small":{"text":"848"}}),47848)
        self.assertEqual(self.service._sequence_value({"large":{"text":"00048"},"small":{"text":"000"}}),48000)
        self.assertEqual(self.service._sequence_value({"large":{"text":"00047"},"small":{"text":"999"}})+1,48000)

    def test_failed_sample_keeps_last_valid_image_and_marks_it_stale(self):
        payload=self.jpeg()
        with patch.object(runtime.urllib.request,'urlopen',return_value=BytesIO(payload)):
            self.service.capture_sample()
        previous_time=self.service.sample['last_success']
        with patch.object(runtime.urllib.request,'urlopen',side_effect=TimeoutError('camera timeout')) as opened:
            data,code=self.service.capture_sample()
        self.assertEqual(opened.call_count,3)
        self.assertEqual(code,200)
        self.assertEqual(data['sample']['status'],'error')
        self.assertTrue(data['sample']['stale'])
        self.assertIn('camera timeout',data['sample']['error'])
        self.assertEqual(data['sample']['last_success'],previous_time)
        self.assertEqual(self.service.images['sample.jpg'],payload)

    def test_concurrent_capture_waits_and_runs_after_active_capture(self):
        payload=self.jpeg()
        with patch.object(runtime.urllib.request,'urlopen',return_value=BytesIO(payload)):
            self.service.capture_sample()
        self.service.busy=True
        def finish_active_capture():
            with self.service.capture_condition:
                self.service.busy=False
                self.service.capture_condition.notify_all()
        release=threading.Timer(.05,finish_active_capture)
        release.start()
        with patch.object(runtime.urllib.request,'urlopen',return_value=BytesIO(payload)):
            data,code=self.service.capture_sample()
        release.join()
        self.assertEqual(code,200)
        self.assertEqual(data['sample']['status'],'ready')
        self.assertFalse(data['sample']['stale'])
        self.assertEqual(self.service.images['sample.jpg'],payload)


if __name__=='__main__': unittest.main()
