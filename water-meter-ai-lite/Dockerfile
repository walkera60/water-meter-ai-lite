ARG BUILD_FROM=python:3.12-slim-bookworm
FROM ${BUILD_FROM}
ARG BUILD_VERSION=1.0.0-beta.1
ARG BUILD_ARCH
LABEL io.hass.version="${BUILD_VERSION}" io.hass.type="app" io.hass.arch="${BUILD_ARCH}"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENCV_FOR_THREADS_NUM=1 DATA_DIR=/data
WORKDIR /app
COPY requirements.txt ./
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir -r requirements.txt
COPY app/water_meter_ai_lite ./water_meter_ai_lite
COPY app/training/models ./training/models
CMD ["python3", "-m", "water_meter_ai_lite.runtime"]
