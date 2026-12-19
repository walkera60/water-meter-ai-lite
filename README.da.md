# Water Meter AI Lite

**Lokal Home Assistant-aflæsning af vandmåler med kamera** til Kamstrup
Multical 21. Systemet optager billeder, gemmer målinger og omkostninger lokalt
og tilbyder historik, kalibrering, fallback-aflæsning, lækageadvarsel ved
vedvarende flow samt et valgfrit SD-billedarkiv.

Dette er en betaversion. AI-forslag er vejledende: kontrollér aflæsninger mod
den fysiske måler, og behold dine normale forbrugsoplysninger.

## Installation

Følg [installationsvejledningen på dansk](docs/INSTALLATION.da.md). Den
beskriver både Home Assistants add-on-/app-butik og HACS som custom repository.
Efter installation af appen tilføjes integrationen under **Indstillinger →
Enheder og tjenester**. Se derefter [brugervejledningen](docs/USER_GUIDE.da.md).

## Funktioner

- Lokal kameraoptagelse og OCR-forslag til målerstanden.
- Kontrollerede aflæsninger, lokal historik og konfigurerbare omkostninger.
- Valgfri fallback med tydelig status.
- Lækageovervågning ved vedvarende flow. Badedetektering er fjernet og indgår ikke.
- Kamera- og SD-kortstatus, billedarkiv og kalibreringsværktøjer.
- Responsive eksempeldashboards med indbyggede Home Assistant-kort.
- ESP32-CAM-firmwarekilde og SD-arkivhjælper.

Se også [understøttet hardware og begrænsninger](docs/LIMITATIONS.md) samt
[accept-, sikkerheds- og licensrapporten](docs/ACCEPTANCE.md).
Se [dashboardbillederne](docs/GALLERY.md).
Se også [testvejledning for bidragydere](CONTRIBUTING.md).

## Licens og privatliv

Projektets kildekode og dokumentation udgives under Apache-2.0. Den medfølgende
PP-OCRv5-model er identificeret som Apache-2.0 af udgiveren og har licens- og
attributionsfil i appens modelmappe. Kameraoptagelser, database og kalibrering
gemmes i Home Assistant-appens `/data`-område. Del aldrig målerbilleder,
adgangskoder eller databaser i offentlige fejlrapporter.
