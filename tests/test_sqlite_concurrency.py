import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

_tmp = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = _tmp.name
os.environ["OPTIONS_PATH"] = str(Path(_tmp.name) / "options.json")
from water_meter_ai_lite import runtime
from water_meter_ai_lite.runtime import MeterService


class SQLiteConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        runtime.DATA = Path(self.tmp.name)
        runtime.OPTIONS_PATH = runtime.DATA / "options.json"
        runtime.OPTIONS_PATH.write_text("{}", encoding="utf-8")
        (runtime.DATA / "production-state.json").write_text(
            json.dumps({"automatic_recording": True, "events": []}), encoding="utf-8"
        )
        self.service = MeterService(start_worker=False)
        self.service.options["time_zone"] = "Europe/Copenhagen"

    def tearDown(self):
        try:
            self.service.db.close()
        finally:
            self.tmp.cleanup()

    def test_chart_requests_and_automatic_readings_share_sqlite_safely(self):
        now = runtime.time.time()
        self.service.commit(48.000, 0.99, now - 60)
        failures = []
        start = threading.Barrier(7)

        def chart_reader():
            try:
                start.wait()
                for _ in range(35):
                    chart = self.service.chart_buckets("last24h")
                    self.assertEqual(len(chart["water_m3"]), len(chart["labels"]))
                    self.service._estimated_intervals()
                    self.service.period_stats()
            except Exception as exc:  # captured across worker threads
                failures.append(exc)

        def automatic_reader():
            try:
                start.wait()
                for index in range(1, 26):
                    self.service.commit(48.000 + index / 1000, 0.99, now + index)
            except Exception as exc:
                failures.append(exc)

        threads = [threading.Thread(target=chart_reader) for _ in range(6)]
        threads.append(threading.Thread(target=automatic_reader))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
        self.assertFalse(any(thread.is_alive() for thread in threads), "database operation deadlocked")
        self.assertEqual(failures, [])
        self.assertEqual(self.service.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0], 26)
        self.assertAlmostEqual(self.service.status["last_valid"]["value_m3"], 48.025)
        self.assertTrue(self.service.leak_status()["leak_monitoring_status"] in {
            "active", "limited", "insufficient_data", "paused", "disabled", "unavailable"
        })

    def test_estimated_intervals_and_charts_skip_null_and_malformed_legacy_rows(self):
        now = runtime.time.time()
        self.service.commit(10.0, 0.99, now - 3600)
        self.service.commit(10.010, 0.99, now - 1800)
        malformed = json.dumps([
            {"start": None, "end": now - 100, "liters": None, "cost_dkk": None},
            None,
        ])
        with self.service.db_lock:
            self.service.db.execute("INSERT INTO outage_distributions(reading_ts,payload) VALUES(NULL,?)", (malformed,))
            self.service.db.execute("INSERT INTO outage_distributions(reading_ts,payload) VALUES(?,?)", (None, malformed))
            self.service.db.execute(
                "INSERT INTO outage_distributions(reading_ts,payload) VALUES(?,?)",
                (now - 100, json.dumps([{"start": None, "end": now, "liters": None, "cost_dkk": None}]))
            )
            # Legacy SQLite tables permit NULL in a REAL PRIMARY KEY. It has no
            # usable time bucket and must not break chart generation.
            self.service.db.execute("INSERT INTO readings(ts,value_m3,confidence,cost) VALUES(NULL,11,0.9,0)")
            self.service.db.commit()
        self.service.production_state["events"] = [
            {"type": "estimated_outage_interval", "from_timestamp": None,
             "to_timestamp": None, "documented_delta_liters": None}
        ]
        recovered = self.service._estimated_intervals()
        self.assertEqual(len(recovered), 1)
        self.assertAlmostEqual(recovered[0]["documented_delta_liters"], 10.0)
        self.assertIsNone(self.service.production_state["events"][0]["from_timestamp"])
        chart = self.service.chart_buckets("last24h")
        self.assertEqual(len(chart["labels"]), len(chart["water_m3"]))
        self.assertGreaterEqual(sum(value or 0 for value in chart["water_m3"]), 0)

    def test_worker_retries_after_a_transient_database_error(self):
        class FakeStopEvent:
            stopped = False
            def is_set(self): return self.stopped
            def wait(self, _seconds): return False

        calls = []
        stop = FakeStopEvent()
        self.service.stop_event = stop

        def capture():
            calls.append(1)
            if len(calls) == 1:
                raise runtime.sqlite3.InterfaceError("temporary sqlite interface error")
            stop.stopped = True

        self.service.capture = capture
        ticks = iter(range(0, 100000, 301))
        with patch.object(runtime.time, "monotonic", side_effect=lambda: next(ticks)):
            self.service.loop()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.service.status["failures"], 1)
        self.assertIn("Midlertidig fejl", self.service.status["error"])


if __name__ == "__main__":
    unittest.main()
