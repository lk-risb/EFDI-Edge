# 08 — Vertimas router'yje

Pagal nutylėjimą router'is siunčia raw duomenis, o dekoduoja gateway'as. Su `edge-translate` router'is verčia ir ASTERIX tuo pačiu kodu kaip gateway'as (`transformer/`).

## Įjungimas

`compose/.env`:

```
EDGE_TRANSLATE=1
EDGE_TRANSLATE_CATEGORIES=34,48     # numatyta
```

Paleiskite paslaugas. Pirmas paleidimas įdiegia `compose/requirements-translate.txt` (protobuf compiler) ir sugeneruoja bindings. Stabdymas: `scripts/stop.sh edge-translate`.

| Kas | Elgsena |
|---|---|
| Įėjimas | šio router'io `raw/asterix/cat<N>` iš `edge-udp-ingress` |
| Išėjimas | SAPIENT, JSON ir protobuf po paties router'io namespace |
| Raw kadrai | toliau siunčiami, kad gateway'as galėtų dekoduoti iš naujo |
| Kryptis | žemyn į translator niekas neateina |

Gateway'uje įrašykite router'į į išverstų root'ų sąrašus, kad track'ai nesidubliuotų (`TRANSLATED_ROOTS`, `EDGE_TRANSLATES_ROOTS`).

## Našumas

Vertimas kainuoja daug daugiau nei perdavimas. Įvertis, perskaičiuotas iš laptop'o, neišmatuotas router'yje: keli šimtai įrašų per sekundę vienam ARM branduoliui su visais trim vaizdais. Prieš įjungdami daugiau nei vieną ar dvi kategorijas, išmatuokite CPU ir atmintį savo įrenginyje.

## Router'io galimybės (RUTC50)

| Galimybė | Nauda |
|---|---|
| 5G/LTE, dvi SIM | antras uplink |
| 5 Ethernet port'ai, Wi-Fi 6 | sensorių LAN |
| GNSS su NMEA forwarding | gali siųsti savo poziciją į serverį. EFDI dar neskaito NMEA |
| 1 GB RAM, -40–75 °C, 9–50 V | ribos |
