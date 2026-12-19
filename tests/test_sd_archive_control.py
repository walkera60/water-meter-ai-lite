import io
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from unittest.mock import patch
from zoneinfo import ZoneInfo

from water_meter_ai_lite import runtime
from water_meter_ai_lite.runtime import MeterService


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class SdArchiveControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_data, self.old_options = runtime.DATA, runtime.OPTIONS_PATH
        runtime.DATA = Path(self.temp.name)
        runtime.OPTIONS_PATH = runtime.DATA / "options.json"
        self.service = MeterService(start_worker=False)

    def tearDown(self):
        self.service.db.close()
        runtime.DATA, runtime.OPTIONS_PATH = self.old_data, self.old_options
        self.temp.cleanup()

    def test_format_requires_exact_phrase_and_does_not_contact_camera(self):
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen") as open_url:
            data, code = self.service.format_sd_card("FORMAT SD")
        self.assertEqual(code, 400)
        self.assertIn("confirmation", data["error"])
        open_url.assert_not_called()

    def test_unmounted_card_is_never_formatted(self):
        self.service.refresh_sd_status = lambda: {"mounted": False, "available": False, "image_count": 0}
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen") as open_url:
            data, code = self.service.format_sd_card("FORMAT\u00c9R SD-KORT")
        self.assertEqual(code, 409)
        self.assertFalse(data.get("history_changed", True))
        open_url.assert_not_called()

    def test_explicit_format_can_recover_mounted_card_without_archive_root(self):
        statuses = iter((
            {"mounted": True, "available": False, "capacity_bytes": 8_000_000_000, "image_count": 0},
            {"mounted": True, "available": True, "capacity_bytes": 8_000_000_000, "image_count": 0},
        ))
        self.service.refresh_sd_status = lambda: next(statuses)
        reply = FakeResponse(json.dumps({"ok": True}).encode())
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen", return_value=reply) as open_url:
            data, code = self.service.format_sd_card("FORMAT\u00c9R SD-KORT")
        self.assertEqual(code, 200)
        self.assertFalse(data["history_changed"])
        self.assertTrue(open_url.call_args.args[0].full_url.endswith(":8081/admin/format"))

    def test_busy_camera_rejects_format(self):
        self.service.busy = True
        with patch.object(self.service.capture_condition, "wait_for", return_value=False):
            data, code = self.service.format_sd_card("FORMAT\u00c9R SD-KORT")
        self.assertEqual(code, 409)
        self.assertIn("not formatted", data["error"])

    def test_confirmed_request_targets_only_camera_sd_endpoint(self):
        card_before = {"mounted": True, "available": True, "image_count": 12}
        card_after = {"mounted": True, "available": True, "image_count": 0}
        statuses = iter((card_before, card_after))
        self.service.refresh_sd_status = lambda: next(statuses)
        reply = FakeResponse(json.dumps({"ok": True}).encode())
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen", return_value=reply) as open_url:
            data, code = self.service.format_sd_card("FORMAT\u00c9R SD-KORT")
        self.assertEqual(code, 200)
        request = open_url.call_args.args[0]
        self.assertTrue(request.full_url.endswith(":8081/admin/format"))
        self.assertEqual(request.data.decode("utf-8"), "FORMAT\u00c9R SD-KORT")
        self.assertFalse(data["history_changed"])
        tables = self.service.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        self.assertIn(("readings",), tables)

    def test_isolated_fifo_confirmation_rejects_other_text(self):
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen") as open_url:
            data, code = self.service.test_sd_fifo("DELETE OLD PHOTOS")
        self.assertEqual(code, 400)
        self.assertFalse(data.get("production_archive_touched", True))
        open_url.assert_not_called()

    def test_format_during_active_recording_pauses_then_resumes_without_history_change(self):
        self.service.production_state.update(automatic_recording=True,recording_state="active")
        self.service._save_production_state()
        statuses=iter((
            {"mounted":True,"available":True,"capacity_bytes":8_000_000_000,"image_count":12},
            {"mounted":True,"available":True,"capacity_bytes":8_000_000_000,"image_count":0},
        ))
        self.service.refresh_sd_status=lambda:next(statuses)
        reply=FakeResponse(json.dumps({"ok":True}).encode())
        def fake_open(request,timeout):
            self.assertFalse(self.service.production_state["automatic_recording"])
            self.assertEqual(self.service.production_state["recording_state"],"paused")
            return reply
        before=self.service.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0]
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen",side_effect=fake_open):
            data,code=self.service.format_sd_card("FORMAT\u00c9R SD-KORT")
        self.assertEqual(code,200)
        self.assertTrue(self.service.production_state["automatic_recording"])
        self.assertEqual(self.service.db.execute("SELECT COUNT(*) FROM readings").fetchone()[0],before)
        self.assertFalse(data["history_changed"])

    def test_archive_local_date_includes_utc_previous_folder_and_filters_by_local_day(self):
        self.service.options["time_zone"]="Europe/Copenhagen"
        self.service.sd_card["image_count"]=4
        by_date={
            "2024-12-16":[
                {"path":"/WATERMTR/2024/12/16/22000001.JPG","size":100},
                {"path":"/WATERMTR/2024/12/16/23300002.JPG","size":100},
            ],
            "2024-12-17":[
                {"path":"/WATERMTR/2024/12/17/21590003.JPG","size":100},
                {"path":"/WATERMTR/2024/12/17/23000004.JPG","size":100},
            ],
        }
        def fake_open(request,timeout=0):
            query=parse_qs(urlparse(request.full_url).query)
            date=query["date"][0]
            return FakeResponse(json.dumps({"available":True,"image_count":4,
                "match_count":len(by_date[date]),"images":by_date[date]}).encode())
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen",side_effect=fake_open) as opened:
            result,code=self.service.archive_for_local_date("2024-12-17")
        self.assertEqual(code,200)
        self.assertEqual(opened.call_count,2)
        self.assertEqual([item["path"] for item in result["images"]],[
            "/WATERMTR/2024/12/16/23300002.JPG",
            "/WATERMTR/2024/12/17/21590003.JPG",
        ])
        self.assertEqual(result["match_count"],2)
        self.assertEqual(result["timezone"],"Europe/Copenhagen")

    def test_archive_newest_page_and_concurrent_same_day_scans_are_cached_in_ram(self):
        self.service.options["time_zone"]="Europe/Copenhagen"
        paths=[]
        for date,hour,minute,n in (("16",23,0,120),("17",0,0,105)):
            for i in range(n):
                seconds=(i//100)%60
                paths.append({"path":f"/WATERMTR/2024/12/{date}/{hour:02d}{minute:02d}{seconds:02d}{i%100:02d}.JPG","size":100})
        by_date={"2024-12-16":[x for x in paths if "/12/16/" in x["path"]],
                 "2024-12-17":[x for x in paths if "/12/17/" in x["path"]]}
        self.service.sd_card.update(image_count=len(paths),newest_image=paths[-1]["path"])
        def fake_open(request,timeout=0):
            query=parse_qs(urlparse(request.full_url).query)
            date=query["date"][0]; offset=int(query.get("offset",[0])[0])
            images=by_date[date]
            return FakeResponse(json.dumps({"available":True,"image_count":len(paths),
                "match_count":len(images),"offset":offset,
                "images":images[offset:offset+100]}).encode())
        with patch("water_meter_ai_lite.runtime.urllib.request.urlopen",side_effect=fake_open) as opened:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results=list(pool.map(lambda _:self.service.archive_for_local_date("2024-12-17",newest=True),range(2)))
        self.assertEqual(opened.call_count,4)  # two source-folder pages per UTC day, one scan total
        for result,code in results:
            self.assertEqual(code,200)
            self.assertEqual(result["offset"],200)
            self.assertEqual(result["match_count"],225)
            self.assertEqual(len(result["images"]),25)
            self.assertEqual(result["images"][-1]["path"],paths[-1]["path"])

    def test_local_archive_day_uses_zone_rules_across_dst_changes(self):
        winter=runtime._utc_dates_for_local_date("2024-12-17",ZoneInfo("Europe/Copenhagen"))
        spring=runtime._utc_dates_for_local_date("2026-03-29",ZoneInfo("Europe/Copenhagen"))
        autumn=runtime._utc_dates_for_local_date("2026-10-25",ZoneInfo("Europe/Copenhagen"))
        self.assertEqual(winter[0],["2024-12-16","2024-12-17"])
        self.assertEqual(spring[0],["2026-03-28","2026-03-29"])
        self.assertEqual(autumn[0],["2026-10-24","2026-10-25"])
        self.assertEqual(spring[2]-spring[1],23*3600)
        self.assertEqual(autumn[2]-autumn[1],25*3600)


if __name__ == "__main__":
    unittest.main()
