# User guide (English)

## First readings

Open the app page and confirm the camera is reachable. Review the image
orientation and meter digit region in calibration. Run a test capture, compare
the proposed reading with the physical display, then enable automatic capture.
Do not treat an OCR proposal as a utility-grade measurement until it has been
validated for your camera position and meter.

## History and costs

The integration exposes total, daily and period usage, costs, and reading
status. Set water and wastewater prices in the app options if you want cost
estimates. Values are calculated locally from accepted meter readings and the
configured prices. Existing costs do not include unconfigured fees.

## Fallback and leak monitoring

Fallback estimates can fill gaps when a fresh reading is unavailable. Their
status is separate from accepted readings and should be interpreted as an
estimate. Sustained-flow monitoring evaluates a time window and configured
thresholds; it can miss leaks below thresholds or raise an alert during normal
continuous use. No bath-use classification or bath detection is provided.

## Camera and SD archive

Camera and microSD diagnostics are exposed as integration entities and in the
app page. The SD archive stores images from the ESP32-CAM. Archive timestamps
are stored in UTC and displayed using the Home Assistant time zone. The
long-duration browser stability test for the archive has not yet been fully
verified; see [known limitations](LIMITATIONS.md).

## Calibration and backups

Use the app calibration flow with a clear, correctly aligned meter image.
Keep a backup of the add-on `/data` directory before changing hardware or
reinstalling; it contains local history and calibration data.
