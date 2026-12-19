# Brugervejledning (dansk)

## Første aflæsninger

Åbn appens side, og kontrollér at kameraet svarer. Kontrollér billedretning og
målerdisplayets område i kalibreringen. Tag en prøveoptagelse, sammenlign
forslaget med den fysiske måler, og aktivér først derefter automatisk
optagelse. AI-forslaget er ikke en afregningsmåling, før det er valideret med
din kameravinkel og måler.

## Historik og omkostninger

Integrationen viser samlet, dagligt og periodisk forbrug, omkostninger og
aflæsningsstatus. Angiv vandpris og vandafledningsafgift i appens indstillinger
for at beregne omkostninger. Beregningen udføres lokalt på baggrund af
accepterede aflæsninger og angivne priser. Ikke-angivne gebyrer indgår ikke.

## Fallback og lækageovervågning

Fallback kan estimere manglende aflæsninger. Status skelner estimater fra
accepterede aflæsninger. Vedvarende-flow-overvågning bruger en tidsperiode og
indstillede grænser; den kan overse små lækager eller advare ved normalt,
vedvarende forbrug. Badedetektering findes ikke.

## Kamera og SD-arkiv

Kamera- og microSD-status vises i appen og som integrationens entiteter.
ESP32-CAM gemmer billeder på SD-kortet. Tidspunkter gemmes i UTC og vises i
Home Assistants tidszone. Den lange stabilitetstest af SD-arkivets browservisning
er endnu ikke fuldt verificeret; se [kendte begrænsninger](LIMITATIONS.md).

## Kalibrering og backup

Kalibrér med et tydeligt og korrekt justeret billede af måleren. Tag backup af
appens `/data` før ændringer af hardware eller geninstallation; området
indeholder lokal historik og kalibrering.
