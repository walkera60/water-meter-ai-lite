# v1.0.0-beta.1 acceptance, security and license report

## Release scope

The release is built from a new, single-commit Git history. Private reports,
other production meter photos, live configs, runtime databases, archive
fixtures, logs, backups, training data and credentials were excluded. At the
user's later explicit request, two dashboard screenshots are included in
`docs/images/` as privacy-redacted documentation copies. Numeric readings,
dates, costs, chart data, meter photos, labels and unique markings are covered.
Firmware examples use ESPHome `!secret` references only. The
camera URL has no preset private network address.

The shipped code has no bath-detection feature. Sustained-flow leak monitoring,
meter history, costs, fallback, calibration and SD archive are retained.

## Archive stability

The 20-minute uninterrupted browser observation is not fully verified. A
previous observation was interrupted by an automatic kiosk dashboard change.
Short checks and focused regressions passed, but this beta makes no claim that
long-term SD image archive browser stability has been proven.

## Security scan

Before publishing, scan the final staging tree and its clean Git history for
credentials, private network addresses, personal information, real meter data,
and production images. Record the scanner versions, findings, and remediation
here before the upload.

## License review

The project is Apache-2.0. The bundled PP-OCRv5 English mobile recognition ONNX
model is distributed by PaddlePaddle and its model repository declares
Apache-2.0; the model license copy and attribution are included. Runtime
packages are referenced, not vendored: NumPy (BSD-3-Clause), OpenCV (Apache-2.0),
and ONNX Runtime (MIT). Their package metadata and notices remain with the
installed distributions. ESPHome is an independently installed toolchain and
is not redistributed here. The ESPHome project uses GPL-3.0; this release's
firmware source is a separate configuration/helper and does not copy ESPHome
source. Users should review licenses for any extra ESPHome components they add.

## Test results

Final pre-publication results are recorded below:

- Clean dependency install and regression suite: **65 passed** on Python
  3.12.10 / Windows in a new isolated virtual environment, installing directly
  from the release requirement files. Resolved versions: NumPy 2.5.5,
  OpenCV headless 4.14.0.94, ONNX Runtime 1.32.0, tzdata 2026.6, pytest 8.4.2,
  and PyYAML 6.0.5.
- Public-package metadata, dashboard YAML parsing, ESPHome configuration
  checks, archive-card cache identity, and private-address/credential pattern
  checks: passed as part of that suite.
- Python syntax compilation for the runtime and integration: passed.
- detect-secrets 1.5.0: **0 findings** across the final release staging tree
  after screenshot redaction. The two requested screenshot copies were visually reviewed
  after redaction; opaque panels cover production meter imagery, readings,
  timestamps, costs, and unique identifiers.
- Manual text scan: zero private IPv4 addresses, MAC addresses, user-folder
  paths, email addresses, GitHub token patterns, or private-key headers in
  text files. The staged image list contains only the two requested redacted screenshots
  and the two generated Home Assistant integration icons.
- License review: project source and included OCR model are Apache-2.0;
  dependencies use BSD-3-Clause/MIT/Apache-2.0 with the OpenCV wheel's FFmpeg
  LGPL-2.1 notices documented in `THIRD_PARTY_NOTICES.md`. No incompatible
  license was identified.
- The clean Windows dependency-install check initially exposed missing IANA
  time-zone data for `ZoneInfo`; the app requirements now include the Apache-2.0
  `tzdata` package so UTC/local archive and billing dates work on systems
  without an operating-system time-zone database.
- Add-on Docker image build, ESPHome firmware compilation, installation into a
  disposable Home Assistant instance, and live integration setup could not be
  run in this workstation environment. Docker and ESPHome are unavailable.
  The static package layout and portable regression tests passed.

The private 20-minute archive browser observation is excluded from this beta
gate as requested and remains a documented limitation.
