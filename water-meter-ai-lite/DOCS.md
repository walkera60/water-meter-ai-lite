# Home Assistant app notes

- **Camera URL:** URL of the ESP32-CAM snapshot endpoint. The sample firmware
  defaults to `http://water-meter-cam.local:8080/` on the local network.
- **Capture interval:** seconds between automatic reading attempts.
- **Digits and decimal places:** meter display format.
- **Prices:** water and wastewater prices per cubic metre.
- **Fallback:** enables estimated values when fresh data is missing; the
  integration reports fallback status separately.
- **Leak monitoring:** thresholds for sustained-flow warnings. This does not
  classify bath use.
- **Data:** `/data` stores the local database, settings, and calibration.

The integration polls the local service at `http://local-water-meter-ai-lite:8099`.
If the add-on slug changes, use the corresponding local Home Assistant service
name shown by Supervisor.
