# Installation and setup (English)

## Requirements

- Home Assistant OS or Supervised with the Add-on/App store and Docker support.
- amd64 or aarch64 host.
- An AI Thinker ESP32-CAM with OV2640 camera and a supported microSD card for
  the camera firmware and archive. Without the SD archive, capture can still be
  used if the camera firmware exposes its snapshot endpoint.
- A local network connection between Home Assistant and the camera.

## 1. Add the Home Assistant app repository

In Home Assistant, open **Settings → Add-ons → Add-on Store** (some versions
call these Apps). Open the menu, choose **Repositories**, and add:

`https://github.com/walkera60/water-meter-ai-lite`

Open the Water Meter AI Lite listing and install it. In its Configuration tab,
set `camera_url` to the ESP32-CAM snapshot endpoint, for example
`http://<camera-host-or-ip>:8080/`. Enter the hostname or address used in your
own network. Do not expose this endpoint to the public internet. Save and start
the app. Open its web UI and check that camera status is online.

## 2. Install the Home Assistant integration

### HACS custom repository

In HACS, open **Integrations → menu → Custom repositories**. Add
`https://github.com/walkera60/water-meter-ai-lite` and select **Integration**.
Download Water Meter AI Lite and restart Home Assistant. On Home Assistant
2026.11 and later, use the built-in Marketplace's custom repository flow if
the standalone HACS integration is no longer available.

Alternatively, manually copy `custom_components/water_meter_ai_lite` into the
Home Assistant configuration's `custom_components/water_meter_ai_lite`
directory, then restart Home Assistant.

### Configure the integration

Go to **Settings → Devices & services → Add integration**, search for Water
Meter AI Lite, and enter the app URL. For a standard app installation this is
`http://local-water-meter-ai-lite:8099`. If your installation uses another
network name or port, enter the URL shown in your Home Assistant app settings.

## 3. Add a dashboard

Import or copy a YAML example from [`../dashboards/`](../dashboards/). The
examples use built-in cards and reflow on narrow screens. If an entity ID in a
sample differs on your system, choose the corresponding Water Meter AI Lite
entity in the dashboard editor.

## 4. ESP32-CAM firmware

Source files are in [`../esphome/`](../esphome/). Install ESPHome, open
`water-meter-cam.yaml`, provide Wi-Fi, API encryption and OTA secrets in your
ESPHome secrets file, and compile/flash. See
[`ESP32-CAM.md`](ESP32-CAM.md) for the wiring, firmware configuration, and SD
card requirements. Firmware secrets must remain local and must not be committed.

## Uninstall

Back up the app's `/data` directory if you need its history. Remove the
integration, then stop and uninstall the app. Removing the app can remove its
local database and calibration data.
