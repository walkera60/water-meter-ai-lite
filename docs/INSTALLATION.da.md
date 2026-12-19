# Installation og opsætning (dansk)

## Krav

- Home Assistant OS eller Supervised med add-on-/app-butik og Docker.
- Vært med amd64- eller aarch64-processor.
- AI Thinker ESP32-CAM med OV2640-kamera og et understøttet microSD-kort til
  firmware og billedarkiv. Kameraoptagelse kan også bruges uden SD-arkiv, hvis
  firmwaren tilbyder snapshot-adressen.
- Lokal netværksforbindelse mellem Home Assistant og kameraet.

## 1. Tilføj Home Assistant-appens repository

Åbn **Indstillinger → Tilføjelser → Add-on-butik** (nogle versioner kalder
tilføjelser for Apps). Åbn menuen, vælg **Repositories**, og tilføj:

`https://github.com/walkera60/water-meter-ai-lite`

Åbn Water Meter AI Lite, og installér appen. Under Konfiguration angives
`camera_url` til ESP32-CAM'ens snapshot-adresse, eksempelvis
`http://<kamera-værtsnavn-eller-ip>:8080/`. Brug værtsnavnet eller adressen fra
dit eget netværk. Eksponér ikke kameraadressen på internettet. Gem, start appen,
og kontrollér i dens webside, at kameraet er online.

## 2. Installér Home Assistant-integrationen

### HACS som custom repository

I HACS åbnes **Integrationer → menu → Custom repositories**. Tilføj
`https://github.com/walkera60/water-meter-ai-lite`, og vælg typen
**Integration**. Hent Water Meter AI Lite, og genstart Home Assistant. Fra
Home Assistant 2026.11 bruges Marketplace-flowet til custom repositories,
hvis den separate HACS-integration ikke længere er tilgængelig.

Alternativt kopieres mappen `custom_components/water_meter_ai_lite` til
Home Assistants `custom_components/water_meter_ai_lite`, hvorefter Home
Assistant genstartes.

### Konfigurér integrationen

Gå til **Indstillinger → Enheder og tjenester → Tilføj integration**, søg efter
Water Meter AI Lite, og indtast appens adresse. Standardadressen er
`http://local-water-meter-ai-lite:8099`. Hvis din installation bruger et andet
værtsnavn eller en anden port, anvendes adressen fra appens indstillinger.

## 3. Tilføj et dashboard

Importér eller kopiér et YAML-eksempel fra [`../dashboards/`](../dashboards/).
Eksemplerne bruger indbyggede kort og tilpasser sig smalle skærme. Hvis et
eksempel bruger et andet entity-id hos dig, vælges den tilsvarende Water Meter
AI Lite-entitet i dashboard-editoren.

## 4. ESP32-CAM-firmware

Kildekoden findes i [`../esphome/`](../esphome/). Installér ESPHome, åbn
`water-meter-cam.yaml`, og læg Wi-Fi-, API-krypterings- og OTA-hemmeligheder i
ESPHomes lokale secrets-fil. Kompilér og flash derefter firmwaren. Se
[`ESP32-CAM.md`](ESP32-CAM.md) om ledningsføring, firmware og SD-kort.
Hemmeligheder må ikke committes.

## Fjernelse

Tag backup af appens `/data`, hvis historikken skal bevares. Fjern integrationen,
stop derefter appen og afinstallér den. Fjernes appen, kan den lokale database
og kalibrering også blive slettet.
