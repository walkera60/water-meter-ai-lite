"""A valid transport JPEG keeps camera health separate from local OCR health."""

import threading

import water_meter_ai_lite.runtime as runtime


def test_camera_remains_online_when_local_image_analysis_raises(monkeypatch):
    raw = b"\xff\xd8ok\xff\xd9"

    class Response:
        headers = {"Content-Length": str(len(raw))}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return raw

    monkeypatch.setattr(runtime.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    monkeypatch.setattr(runtime.time, "sleep", lambda *_: None)
    monkeypatch.setattr(runtime, "_analyze_sample", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        RuntimeError("OCR worker failed")))

    service = runtime.MeterService.__new__(runtime.MeterService)
    service.options = {"camera_url": "http://camera.local:8080/", "camera_timeout": 2}
    service.capture_condition = threading.Condition(threading.Lock())
    service.busy = False
    service.images = {"sample.jpg": None}
    service.sample = {"status": "waiting"}
    service.status = {"online": False}
    service.sd_card = {"save_pending": False}
    service.last_calibration = None
    service.refresh_sd_status = lambda: service.sd_card
    service.measure_resources = lambda: None
    service.public_status = lambda: {"online": service.status["online"], "sample": service.sample}

    status, code = service.capture_sample()

    assert code == 200
    assert status["online"] is True
    assert status["sample"]["status"] == "error"
    assert "OCR worker failed" in status["sample"]["error"]
