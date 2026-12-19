import os, tempfile, unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

_tmp = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _tmp.name
os.environ["OPTIONS_PATH"] = str(Path(_tmp.name) / "options.json")
from water_meter_ai_lite import runtime
from water_meter_ai_lite.runtime import MeterService

class FallbackTariffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        runtime.DATA = Path(self.tmp.name)
        runtime.OPTIONS_PATH = runtime.DATA / "options.json"
        runtime.OPTIONS_PATH.write_text("{}", encoding="utf-8")
        self.service = MeterService(start_worker=False)
        self.service.production_state["automatic_recording"] = True

    def tearDown(self):
        try: self.service.db.close()
        except Exception: pass
        self.tmp.cleanup()

    def test_local_weekday_hour_fallback_includes_zero_intervals_and_pause_disables_it(self):
        tz=ZoneInfo("Europe/Copenhagen")
        target=datetime(2026,4,15,0,30,tzinfo=tz).timestamp()
        rows=[]
        for start in (datetime(2026,4,1,0,0,tzinfo=tz),datetime(2026,4,8,0,0,tzinfo=tz)):
            value=10.0
            for i in range(13):
                if i>1: value+=.0005
                rows.append((start.timestamp()+i*300,value,.99,0.0))
        self.service.db.executemany("INSERT INTO readings VALUES(?,?,?,?)",rows);self.service.db.commit()
        self.service.options.update(fallback_delay_minutes=15,fallback_history_days=28,interval=300)
        self.service.status["last_valid"]={"timestamp":target-1800,"value_m3":20.0}
        self.service.production_state["fallback_watch_since"]=target-1800
        slices=self.service._fallback_slices(target)
        self.assertAlmostEqual(sum(x["liters"] for x in slices),2.75,places=4)
        self.assertTrue(all(x["profile"]=="same_weekday" for x in slices))
        self.service.production_state["automatic_recording"]=False
        self.assertEqual(self.service._fallback_slices(target),[])

    def test_fallback_distribution_tracks_elapsed_hours_across_dst_transitions(self):
        tz=ZoneInfo("Europe/Copenhagen")
        # Fall-back day: the local 02 hour occurs twice, but the epoch intervals
        # remain contiguous and the elapsed duration is three hours.
        fall_start=datetime(2026,10,25,1,30,tzinfo=tz,fold=0).timestamp()
        fall_end=datetime(2026,10,25,3,30,tzinfo=tz).timestamp()
        fall=self.service._estimate_slices(fall_start,fall_end,profile_result={(6,1,True):(1.0,"same_weekday"),(6,2,True):(1.0,"same_weekday"),(6,3,True):(1.0,"same_weekday")},total_liters=3.0)
        self.assertEqual(len(fall),4)
        self.assertAlmostEqual(sum(x["end"]-x["start"] for x in fall),3*3600)
        self.assertTrue(all(fall[i]["end"]==fall[i+1]["start"] for i in range(len(fall)-1)))
        repeated=[datetime.fromtimestamp(x["start"],tz).strftime("%H %z") for x in fall]
        self.assertIn("02 +0200",repeated)
        self.assertIn("02 +0100",repeated)
        self.assertAlmostEqual(sum(x["liters"] for x in fall),3.0)

        # Spring-forward day skips local 02 while keeping the epoch interval exact.
        spring_start=datetime(2026,3,29,1,30,tzinfo=tz).timestamp()
        spring_end=datetime(2026,3,29,3,30,tzinfo=tz).timestamp()
        spring=self.service._estimate_slices(spring_start,spring_end,profile_result={(6,1,True):(1.0,"same_weekday"),(6,3,True):(1.0,"same_weekday")},total_liters=1.0)
        self.assertEqual(len(spring),2)
        self.assertAlmostEqual(sum(x["end"]-x["start"] for x in spring),3600)
        self.assertTrue(all(spring[i]["end"]==spring[i+1]["start"] for i in range(len(spring)-1)))
        self.assertNotIn("02",[datetime.fromtimestamp(x["start"],tz).strftime("%H") for x in spring])
        self.assertAlmostEqual(sum(x["liters"] for x in spring),1.0)

    def test_recovery_keeps_actual_meter_and_splits_cost_across_tariffs(self):
        start=datetime(2026,4,15,1,0,tzinfo=ZoneInfo("Europe/Copenhagen")).timestamp();end=start+3600
        self.service.options.update(water_price_per_m3=10.0,wastewater_fee_per_m3=0.0)
        self.service._record_tariff_change(start-1)
        self.service.db.execute("INSERT INTO readings VALUES(?,?,?,?)",(start,100.0,.99,0.0));self.service.db.commit()
        self.service.status["last_valid"]={"timestamp":start,"value_m3":100.0}
        self.service.options.update(water_price_per_m3=20.0);self.service._record_tariff_change(start+1800)
        with patch.object(runtime.time,"time",return_value=end): self.service.commit(100.010,.99)
        row=self.service.db.execute("SELECT value_m3,cost FROM readings ORDER BY ts DESC LIMIT 1").fetchone()
        self.assertAlmostEqual(row[0],100.010);self.assertAlmostEqual(row[1],.15,places=5)
        self.assertEqual(self.service.db.execute("SELECT COUNT(*) FROM outage_distributions").fetchone()[0],1)
        self.assertAlmostEqual(sum(x["liters"] for x in self.service._estimated_intervals()[0]["distribution"]),10)

    def test_tariff_change_does_not_reprice_previously_stored_cost(self):
        result,code=self.service.update_tariff({"water_price_per_m3":10.0,"wastewater_fee_per_m3":0.0})
        self.assertEqual(code,200)
        self.service.commit(1.0,.99)
        self.service.commit(1.1,.99)
        self.assertAlmostEqual(self.service.db.execute("SELECT cost FROM readings ORDER BY ts DESC LIMIT 1").fetchone()[0],1.0)
        before=self.service.db.execute("SELECT SUM(cost) FROM readings").fetchone()[0]
        self.service.update_tariff({"water_price_per_m3":50.0,"wastewater_fee_per_m3":0.0})
        self.assertAlmostEqual(self.service.db.execute("SELECT SUM(cost) FROM readings").fetchone()[0],before)

    def test_normal_reading_cost_splits_at_tariff_effective_time(self):
        start=datetime(2026,4,15,1,0,tzinfo=ZoneInfo("Europe/Copenhagen")).timestamp()
        end=start+300
        self.service.options.update(water_price_per_m3=10.0,wastewater_fee_per_m3=0.0)
        self.service._record_tariff_change(start-1)
        with patch.object(runtime.time,"time",return_value=start): self.service.commit(100.0,.99)
        self.service.options.update(water_price_per_m3=20.0)
        self.service._record_tariff_change(start+150)
        with patch.object(runtime.time,"time",return_value=end): self.service.commit(100.010,.99)
        cost=self.service.db.execute("SELECT cost FROM readings ORDER BY ts DESC LIMIT 1").fetchone()[0]
        self.assertAlmostEqual(cost,.15,places=6)
        self.assertEqual(self.service.db.execute("SELECT COUNT(*) FROM outage_distributions").fetchone()[0],0)

    def test_settings_validate_and_persist(self):
        _,code=self.service.update_options({"fallback_enabled":False,"fallback_delay_minutes":22,
            "fallback_history_days":35,"leakage_enabled":False,"leak_high_flow_lpm":18.5})
        self.assertEqual(code,200)
        self.service.db.close()
        restored=MeterService(start_worker=False)
        self.service=restored
        self.assertFalse(restored.options["fallback_enabled"])
        self.assertEqual(restored.options["fallback_delay_minutes"],22)
        self.assertFalse(restored.options["leakage_enabled"])
        self.assertEqual(restored.options["leak_high_flow_lpm"],18.5)

    def test_fallback_is_not_leak_evidence_during_outage(self):
        self.service.production_state.update(automatic_recording=True,fallback_status="active")
        self.service.status["stale"]=True
        result=self.service.leak_status(10_000_000)
        self.assertFalse(result["possible_leak"])
        self.assertEqual(result["leak_monitoring_status"],"limited")

if __name__=="__main__": unittest.main()
