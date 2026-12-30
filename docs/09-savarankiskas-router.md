# 09 — Stack'as ar savarankiškas router'is, bet kurioje sistemoje

Pirmiausia installer'is paklausia, kaip router'is bus naudojamas.

| Atsakymas | Kas tai |
|---|---|
| `1` Stack | Duomenys eina į gateway'ų, kuris juos išverčia. Kitas klausimas: tiesiai ar per T2 (tarpinį router'į) |
| `2` Standalone | Zenoh router'is ir vertėjas šioje mašinoje. Gateway'o nereikia. Viską gali siųsti ir į kitą Zenoh router'į |

Per T2 router'iui reikia sertifikato ir T2 adreso, bet nereikia NetBird.

Stack'e router'is nesiunčia sensorių duomenų, kol gateway'as jo nepatvirtina. Iki tol gateway'as ir T2 mato tik jo vardą, būseną ir žinučių skaičius. Duomenys atmetami, o ne kaupiami. Naujam vardui reikia naujo patvirtinimo. Pašalinęs router'į, gateway'as liepia jam nebesiųsti; naujas patvirtinimas vėl leidžia siųsti. Tai nesustabdo šios mašinos programos, kuri rašo tiesiai į Zenoh: visą mašiną T2 atjungia komanda `remove-edge.sh`.

| | Debian (`scripts/install.sh`) | Windows, macOS, kitas Linux (`scripts/edge.py`) |
|---|---|---|
| Savarankiškas (standalone) | taip | taip |
| Stack: siunčia į gateway'ų tiesiai arba per T2 | taip | taip |
| Pasirašytos gateway'o komandos | taip | taip: status, log'ai, nustatymai, restart, atnaujinimas |
| Reikia | Docker arba native `zenohd` | Python 3.11 ar naujesnio, git |
| Router'is | mūsų image'as su atšauktų sertifikatų tikrinimu ir post-quantum raktų apsikeitimu | `eclipse-zenoh` paketas, be šių dviejų. Kitų mašinų jungčių jis nepriima |

## Diegimas Windows, macOS ar kitame Linux

```bash
git clone --recurse-submodules https://github.com/lk-risb/EFDI-Edge.git
cd EFDI-Edge
python3 scripts/edge.py install
```

Debian ir Ubuntu sistemose pirmiausia paleiskite `sudo apt install git python3-venv nftables`. Windows'uose komanda yra `python`, ne `python3`. Už T2 naudokite join failą, kurį duoda T2: `python3 scripts/edge.py install --join <failas>`. Jis klausia tik duomenų port'ų.

Kai T2 neturi gateway'o, tai įrašyta join faile. Tada router'is įdiegiamas kaip savarankiškas: duomenis jis verčia pats ir siunčia į T2 iš karto, be patvirtinimo, ir niekas jo nevaldo. Kai tas T2 vėliau prisijungia prie gateway'o, router'is jį perima pats. Kas 15 minučių jis kreipiasi į savo T2 sertifikavimo instituciją (CA). Kai ši parodo gateway'ų root, router'is pasilieka savo sertifikatą, pasileidžia iš naujo kaip stack'o router'is ir laukia patvirtinimo; iki tol sensorių duomenų nesiunčia. Naujo join failo nereikia. Jis priima tik vieną root, tik vieną kartą, ir turimo gateway'o niekada nepakeičia. Todėl tas, kas valdo T2 be gateway'o, gali vieną kartą nurodyti, kas valdo jo router'ius ir kas pasirašo jų release'us. Gateway'ų vardai turi būti `gateway<numeris>`; jei vardai kitokie, prijunkite router'į iš naujo su nauju join failu.

Mac'e su Intel procesoriumi tai neveikia: dviem paketams nėra paruoštos versijos.

Paketai įdiegiami į `compose/venv`, tada užduodami toliau aprašyti klausimai. Pabaigoje parodomos dvi komandos: viena router'iui išbandyti dabar, kita administratoriui, kad router'is startuotų kartu su mašina.

| Vėliau | Komanda |
|---|---|
| Pakeisti atsakymus | `python3 scripts/edge.py configure`, tada paleiskite router'į iš naujo |
| Paleisti šiame lange | `compose/venv/bin/python scripts/edge.py run` (Windows: `compose\venv\Scripts\python.exe scripts\edge.py run`); sustabdo Ctrl-C |
| Atnaujinti | pasirašyta komanda (žr. žemiau) arba `compose/venv/bin/python scripts/edge.py update --to <tag>`, kai router'is veikia. Abu būdai priima tik pasirašytus release'us ir grįžta atgal, jei nauja versija nestartuoja. `--rollback` grįžta į ankstesnę versiją |
| Ieškoti gedimo | `<POD_STATE_DIR>/logs/`: `router.log`, `data-ports.log`, `translate.log`, `commands.log`, `update.log` |

## Prisijungimas prie T2

Join faile yra router'io vardas, T2 adresas, sertifikavimo institucijos (CA), raktai, kuriais galima pasirašyti release'ą, ir vienkartinis token'as. Installer'is su token'u gauna sertifikatą ir token'ą iš failo ištrina. Sugadintą, pasenusį ar svetimą failą jis atmeta. Be join failo `scripts/edge.py` router'io už T2 neįdiegia.

## Komandos

| Komanda | Ką daro |
|---|---|
| `status` | kas veikia, toliau išvardyti nustatymai, versija, laikrodis |
| `logs` | vienos dalies log'as |
| `config` | keičia `EDGE_TRANSLATE`, `EDGE_TRANSLATE_CATEGORIES`, `EDGE_BUFFER_SAMPLES`. Kad nauja reikšmė galiotų, perkraukite tą dalį. Po `EDGE_TRANSLATE` perkraukite vertėją ir duomenų port'us |
| `restart` | perkrauna router'į, duomenų port'us arba vertėją |
| `update` | pereina į pasirašytą release tag'ą arba grįžta į ankstesnę versiją. Jei nauja versija nestartuoja, router'is grįžta atgal |

Daugiau nieko nedaroma: shell'o nėra. Už T2 router'is irgi klauso tik gateway'o: T2 jo komandas perduoda, bet pats sukurti negali.

Atnaujinimas atmetamas, jei checkout'o failas pakeistas ranka. Tiesiai prie gateway'o prijungtas router'is atnaujinimą priima tik tada, kai į `<POD_STATE_DIR>/allowed_signers` įrašote raktus, kuriais galima pasirašyti release'ą. Join failas tai padaro pats.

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

### Bendras port'as: 50000

Kiekvieną sensorių ir programą, kurioje galima pasirinkti tikslą, nukreipkite į UDP port'ą 50000: iš sensorių tinklo į router'io adresą, iš programos šioje mašinoje į `127.0.0.1:50000`. Router'is atpažįsta formatą iš turinio. Nepažįstamą formatą jis palieka nepakeistą `raw/udp/ingress` kaip `unknown` ir skaičiuoja pagal siuntėją. TCP priėmimo nėra; TCP naudoja tik AARTOS skaitymas.

### Siuntėjas, kurio port'o pakeisti negalite

Linux'e router'is gali 20 sekundžių klausytis (paprašo `sudo`) ir parodyti, į kokius kitus UDP port'us ateina duomenys, iš kur, kokiu formatu ir kaip dažnai. Jis mato packet'us, kuriuos firewall'as atmeta, ir port'us, kurių nelaiko jokia programa. Windows ir macOS to nedaro: port'ą įrašykite patys.

- Diegiant: installer'is parodo, ką rado, ir prieš pasiūlydamas paklausia. Port'as 50000 lieka.
- Įdiegtame router'yje: `python3 scripts/data_ports.py change` parodo, klausia `y/N`, įrašo `compose/.env`, atveria firewall'ą ir perkrauna duomenų relay.
- Su Ansible: play tik išspausdina, ką rado. Port'us įrašykite inventory (`efdi_udp_ports`, `efdi_local_ports`, `efdi_udp_multicast_group` kartu su `efdi_udp_bind: 0.0.0.0`) ir paleiskite su `-e efdi_reinstall=true`.

Siūloma: ASTERIX, CoT, NVG ir JSON su pozicija. NFFI, FFI, CAP, SAPIENT, STANAG 4609 ir TAK JSON atpažįstami, kai įdiegti router'io Python paketai, bet nesiūlomi: tokį port'ą įrašykite patys, jei jūsų gateway'as juos skaito. Nerandama: sistemos port'ai žemiau 1024, mDNS, SSDP, NetBird ir paties router'io port'ai; multicast, kurio switch'as neperduoda; multicast, kurį siunčia programa šioje mašinoje. Multicast ar broadcast duomenims nustatoma `UDP_INGRESS_BIND=0.0.0.0` (leidžiami siuntėjai galioja toliau). Router'is prisijungia prie vienos multicast grupės.

## Kas verčiama čia

ASTERIX, CoT, NVG ir JSON router'is atpažįsta iš turinio, bet kuriame port'e. Paruošti track'ai yra `<prefix>/<vardas>/…/tracks/v1`.

- Savarankiškas: visi šie ir AARTOS. `EDGE_TRANSLATE_CATEGORIES` apriboja ASTERIX kategorijas, `EDGE_TRANSLATE=0` vertimą išjungia.
- Stack: tik AARTOS, visa kita verčia gateway'as. Su `EDGE_TRANSLATE=1` dar ASTERIX ir CoT: žr. [08](08-vertimas-edge-ir-router-galimybes.md).

Ko neatpažįsta, lieka nepakeista: `<prefix>/<vardas>/raw/udp/ingress`.

## Duomenų skaitymas

Toje pačioje mašinoje juos skaito bet kuris Zenoh klientas: endpoint'as `tcp/127.0.0.1:7448`, raktai `<prefix>/<vardas>/**`. [Transformer'is](../transformer/README.md) gali juos siųsti ir tiesiai į TAK ar SitaWare (`direct.py`).

## Siuntimas toliau

Kai installer'is paklausia, įveskite adresą (`tls/router.example.org:7447`). Stack'ui jis būtinas. Reikia sertifikato, nes iš mašinos duomenys išeina tik šifruoti:

- iš step-ca: jos adresas, root sertifikato SHA-256 ir vienkartinis token'as. Sertifikatą router'is atnaujina pats;
- arba trys failai `<POD_STATE_DIR>/certs/efdi/` prieš diegimą: `<vardas>-cert.pem`, `<vardas>-key.pem`, `efdi-ca-root.pem`. Jų niekas neatnaujina.

Kitas router'is turi pasitikėti ta pačia CA ir leisti šio router'io raktus. Gateway'as tai daro, kai router'is yra jo edge router'ių sąraše.

Iš router'io išeina tik jo paties raktai. Kitas router'is į jį duomenų įrašyti negali; žemyn ateina tik komandų raktas.

Jei kita pusė nėra mūsų gateway'as, atsakykite `2`. Atsakius `1`, router'is laukia gateway'o patvirtinimo ir iki tol duomenis atmeta. Savarankiško router'io, siunčiančio į gateway'ų, CoT ir ASTERIX ten matytųsi du kartus.

## Iš savarankiško į stack'ą

Dar kartą paleiskite installer'į ir atsakykite `1`.
