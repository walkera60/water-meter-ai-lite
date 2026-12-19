# Third-party notices

This source repository does not vendor the Python runtime packages. The app
installs them from PyPI at image build time:

- [NumPy](https://pypi.org/project/numpy/): BSD-3-Clause, with additional
  component notices described by the upstream license expression.
- [`opencv-python-headless`](https://pypi.org/project/opencv-python-headless/):
  wrapper package MIT; OpenCV library Apache-2.0;
  Linux wheels bundle FFmpeg under LGPL-2.1 and ship upstream third-party
  notices.
- [ONNX Runtime](https://pypi.org/project/onnxruntime/): MIT.
- [`tzdata`](https://pypi.org/project/tzdata/): Apache-2.0. It supplies IANA time-zone data for systems without
  a system time-zone database.
- [PP-OCRv5 English mobile recognition model](https://huggingface.co/PaddlePaddle/en_PP-OCRv5_mobile_rec_onnx):
  Apache-2.0, with its license and attribution alongside the model file.

The Home Assistant integration uses the Home Assistant installation already
present on the user's system; Home Assistant is not copied into this project.
ESPHome is installed separately by the user and is not redistributed here.
The sample firmware references ESPHome-provided components and does not copy
ESPHome source code.

Package versions are constrained in `water-meter-ai-lite/requirements.txt`.
Review package wheel notices when redistributing built container images.
