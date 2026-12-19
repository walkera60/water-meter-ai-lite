# Water Meter AI Lite

**Local-first Home Assistant water-meter camera reader** for Kamstrup Multical
21 meters. It captures camera images, stores readings and costs locally, and
provides history, calibration, fallback estimates, sustained-flow leak alerts,
and an optional SD-card image archive.

This is a beta release. Meter recognition is advisory: verify every reading
against the physical meter and keep your normal utility billing records.

## Install

1. Follow [Installation and setup](docs/INSTALLATION.md).
2. Install the Home Assistant app from the repository's Add-on/App store entry.
3. Configure the ESP32-CAM image URL in the app settings.
4. Add the Water Meter AI Lite integration and enter the app URL.
5. Add a dashboard from [`dashboards/`](dashboards/).

HACS custom repository installation is documented alongside the Home Assistant
app-store method. HACS/Marketplace must be installed or available in your Home
Assistant version.

## Features

- On-device camera capture and local OCR proposal for meter readings.
- Human-reviewed/validated readings, local history and configurable costs.
- Optional missing-reading fallback with explicit status.
- Sustained-flow leak monitoring; no bath or bathing detection is included.
- Camera and SD-card diagnostics, image archive, and calibration tools.
- Responsive example dashboards using built-in Home Assistant cards.
- ESP32-CAM firmware source and microSD archive helper.

## Hardware and limits

See [supported hardware and limitations](docs/LIMITATIONS.md). The beta target
is an AI Thinker ESP32-CAM with OV2640 and microSD, plus a Home Assistant
installation on amd64 or aarch64. The reader is tuned for Kamstrup Multical 21
LCD presentation; other meters need independent validation.

## Privacy and storage

Camera frames, database records and calibration are stored in the Home
Assistant app's `/data` volume. The integration polls the local app endpoint.
No cloud service is required for normal reading. Do not publish real meter
images, credentials, or database files in issue reports.

## License

Project code and documentation are Apache-2.0. The bundled PP-OCRv5 model is
identified as Apache-2.0 by its publisher and includes its attribution and
license copy under `water-meter-ai-lite/app/training/models/`. See [NOTICE](NOTICE).

## Documentation

- [Installation (English)](docs/INSTALLATION.md)
- [Installationsvejledning (dansk)](docs/INSTALLATION.da.md)
- [User guide (English)](docs/USER_GUIDE.md)
- [Brugervejledning (dansk)](docs/USER_GUIDE.da.md)
- [Known limitations](docs/LIMITATIONS.md)
- [Beta acceptance and security report](docs/ACCEPTANCE.md)
- [Dashboard screenshots](docs/GALLERY.md)
- [Contributing and running tests](CONTRIBUTING.md)
