# ESP32-CAM firmware

## Supported board

The included ESPHome configuration targets the AI Thinker ESP32-CAM module
with an OV2640 camera. Other ESP32-CAM pin layouts are not tested and require
editing the camera pin map.

## Hardware

- AI Thinker ESP32-CAM board and OV2640 camera.
- microSD card supported by ESP32 SD_MMC; FAT32 is recommended. The firmware
  uses one-bit SD mode to leave the flash LED available.
- Stable 5 V supply sized for camera and Wi-Fi current peaks.
- USB-to-serial adapter for initial flashing, with 3.3 V serial logic. Connect
  adapter TX to ESP32 RX, adapter RX to ESP32 TX, common ground, and GPIO0 to
  ground for flashing. Disconnect GPIO0 from ground for normal boot.

## Configure and flash

1. Install ESPHome and create a local `secrets.yaml` next to the YAML file.
2. Define `wifi_ssid`, `wifi_password`, `water_meter_api_key`,
   `water_meter_ota_password`, and `water_meter_ap_password` in that file.
   Use ESPHome's API key generator. Keep `secrets.yaml` private.
3. Review the `esphome.name`, network recovery AP name, and camera pins for your
   board. The firmware sets its clock to UTC; Home Assistant converts stored
   timestamps to its configured time zone.
4. Compile `esphome/water-meter-cam.yaml` with ESPHome and flash the firmware.
5. Insert the SD card, reboot, and verify the ESPHome logs report the SD card
   ready. Confirm the snapshot endpoint at `http://<camera-host>:8080/`.
6. Configure this URL in the Home Assistant app's `camera_url` setting.

The SD archive helper is `esphome/water_meter_sd.h`. It stores JPEG images and
an index on the card. Do not remove the card while writing. Format or replace
the card only after saving any images you need.

## Security

Keep the camera on a trusted local network. ESPHome API encryption and OTA
authentication are enabled in the sample. Change generated secrets before
flashing and never commit real credentials. Do not forward the camera's HTTP
snapshot endpoint from your router to the internet.
