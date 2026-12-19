# Development and regression tests

Use Python 3.12. Install app and test dependencies:

```sh
python -m pip install -r water-meter-ai-lite/requirements.txt -r requirements-test.txt
```

Set the import path to the packaged application source:

```sh
# macOS/Linux
export PYTHONPATH=water-meter-ai-lite/app
python -m pytest -q

# PowerShell
$env:PYTHONPATH = "water-meter-ai-lite/app"
python -m pytest -q
```

The tests use temporary databases and synthetic fixtures. They do not connect
to a Home Assistant instance or a physical water meter. Firmware compilation
requires ESPHome and the local secrets described in `docs/ESP32-CAM.md`.
