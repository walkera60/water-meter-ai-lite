# Known limitations

- Beta recognition is tuned and evaluated for Kamstrup Multical 21 LCD images.
  Other meters, digit styles, glare, condensation, motion blur, camera angles,
  and poor network or lighting conditions can reduce accuracy.
- PP-OCRv5 is a general English text recognizer. It is an experimental proposal
  component, not a meter-specific model and not a billing authority.
- The included firmware configuration is tested only for AI Thinker ESP32-CAM
  with OV2640. Other pin maps, camera modules, SD cards, and ESPHome versions
  may require changes.
- The add-on target is Home Assistant OS/Supervised on amd64 or aarch64. Home
  Assistant Container/Core without the Supervisor app store is not covered by
  the add-on installation path; manual deployment needs Docker adaptation.
- The image archive browser test has not completed a fully verified 20-minute
  observation. Earlier acceptance observation was interrupted when the kiosk
  navigated away. Short checks and targeted regression tests passed, but this
  does not establish long-term browser stability.
- No standalone bath detection is included. Leak monitoring is based on
  sustained flow thresholds and can produce false positives or miss low-flow
  leaks.
- Responsive sample dashboards use built-in cards. Entity IDs may differ if
  they were customized or already existed; select the integration's matching
  entities in the Home Assistant dashboard editor.
- Costs are estimates from configured prices and readings; they do not replace
  utility billing. Fallback data is an estimate, not a confirmed meter reading.
