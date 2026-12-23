# 09 — Stack'as ar savarankiškas router'is, bet kurioje sistemoje

Pirmiausia installer'is paklausia, kaip router'is bus naudojamas.

| Atsakymas | Kas tai |
|---|---|
| `1` Stack | Duomenys eina į gateway'ų, kuris juos išverčia. Kitas klausimas: tiesiai ar per T2 (tarpinį router'į) |
| `2` Standalone | Zenoh router'is ir vertėjas šioje mašinoje. Gateway'o nereikia. Viską gali siųsti ir į kitą Zenoh router'į |

Per T2 router'iui reikia sertifikato ir T2 adreso, bet nereikia NetBird. Debian sistemoje jis duomenis atmeta, kol gauna pirmą gateway'o komandą, todėl T2 turi komandas perduoti.

| | Debian (`scripts/install.sh`) | Windows, macOS, kitas Linux (`scripts/edge.py`) |
|---|---|---|
| Savarankiškas (standalone) | taip | taip |
| Stack: siunčia į gateway'ų tiesiai arba per T2 | taip | taip |
| Valdomas iš gateway'o (nustatymai, atnaujinimai, restart) | taip | ne |
| Reikia | Docker arba native `zenohd` | Python 3.11 ar naujesnio, git |
| Router'is | mūsų image'as su atšauktų sertifikatų tikrinimu ir post-quantum raktų apsikeitimu | `eclipse-zenoh` paketas, be šių dviejų. Kitų mašinų jungčių jis nepriima |

## Diegimas Windows, macOS ar kitame Linux

```bash
git clone --recurse-submodules https://github.com/lk-risb/EFDI-Edge.git
cd EFDI-Edge
python scripts/edge.py install
```

Mac'e su Intel procesoriumi tai neveikia: dviem paketams nėra paruoštos versijos.

Paketai įdiegiami į `compose/venv`, tada užduodami toliau aprašyti klausimai. Pabaigoje parodomos dvi komandos: viena router'iui išbandyti dabar, kita administratoriui, kad router'is startuotų kartu su mašina.

| Vėliau | Komanda |
|---|---|
| Pakeisti atsakymus | `python scripts/edge.py configure`, tada paleiskite router'į iš naujo |
| Paleisti šiame lange | `compose/venv/bin/python scripts/edge.py run` (Windows: `compose\venv\Scripts\python.exe scripts\edge.py run`); sustabdo Ctrl-C |
| Atnaujinti | `git pull --recurse-submodules`, tada `python scripts/edge.py install` |
| Ieškoti gedimo | `<POD_STATE_DIR>/logs/router.log`, `data-ports.log`, `translate.log` |

## Port'ai

Installer'iai klausia dviejų rūšių port'ų. Kiekvienas patikrinamas: tik nuo 1024 iki 65535, ne paties router'io ar NetBird, ir ne toks, kurį laiko kita programa.

| Klausimas | Nustatymas | Reikšmė |
|---|---|---|
| Port'ai sensoriams tinkle | `UDP_INGRESS_PORT=50000,50010` | router'is ten laukia UDP iš sensorių tinklo. `none`: tokių sensorių nėra |
| Port'ai šioje mašinoje | `EDGE_LOCAL_PORTS=udp:50020,aartos:54664` | programai toje pačioje mašinoje. Kitos mašinos jų nepasiekia |

Port'ui šioje mašinoje užtenka numerio. Installer'is pasižiūri, kas ten yra:

- Laisvas: router'is ten laukia UDP (`udp:`).
- Atsako AARTOS programa: router'is skaito jos duomenis (`aartos:`). Installer'is pats paieško AARTOS šioje mašinoje ir pasiūlo, ką rado. AARTOS programoje pridėkite HTTP Server bloką su tuo port'u ir prijunkite prie jo dronų duomenis.
- Laiko kita programa: installer'is atsisako ir pasako kodėl. Jos formatui pirma reikia dekoderio.

Jei programa dar neveikia, įrašykite `aartos:54664`.

## Kas verčiama čia

ASTERIX, CoT, NVG ir JSON router'is atpažįsta iš turinio, bet kuriame port'e. Paruošti track'ai yra `<prefix>/<vardas>/…/tracks/v1`.

- Savarankiškas: visi šie ir AARTOS. `EDGE_TRANSLATE_CATEGORIES` apriboja ASTERIX kategorijas, `EDGE_TRANSLATE=0` vertimą išjungia.
- Stack: tik AARTOS, visa kita verčia gateway'as. Apie ASTERIX žr. [08](08-vertimas-edge-ir-router-galimybes.md).

Ko neatpažįsta, lieka nepakeista: `<prefix>/<vardas>/raw/udp/ingress`.

## Duomenų skaitymas

Toje pačioje mašinoje juos skaito bet kuris Zenoh klientas: endpoint'as `tcp/127.0.0.1:7448`, raktai `<prefix>/<vardas>/**`. [Transformer'is](../transformer/README.md) gali juos siųsti ir tiesiai į TAK ar SitaWare (`direct.py`).

## Siuntimas toliau

Kai installer'is paklausia, įveskite adresą (`tls/router.example.org:7447`). Stack'ui jis būtinas. Reikia sertifikato, nes iš mašinos duomenys išeina tik šifruoti:

- iš step-ca: jos adresas, root sertifikato SHA-256 ir vienkartinis token'as. Sertifikatą router'is atnaujina pats;
- arba trys failai `<POD_STATE_DIR>/certs/efdi/` prieš diegimą: `<vardas>-cert.pem`, `<vardas>-key.pem`, `efdi-ca-root.pem`. Jų niekas neatnaujina.

Kitas router'is turi pasitikėti ta pačia CA ir leisti šio router'io raktus. Gateway'as tai daro, kai router'is yra jo edge router'ių sąraše.

Iš router'io išeina tik jo paties raktai. Kitas router'is į jį duomenų įrašyti negali.

Jei kita pusė nėra mūsų gateway'as, atsakykite `2`. Atsakius `1` Debian sistemoje, router'is laukia pirmos gateway'o komandos ir iki tol duomenis atmeta. Savarankiško router'io, siunčiančio į gateway'ų, CoT ir ASTERIX ten matytųsi du kartus.

## Iš savarankiško į stack'ą

Dar kartą paleiskite installer'į ir atsakykite `1`.
