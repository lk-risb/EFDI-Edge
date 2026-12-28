# 06 — Edge router'io paruošimas ir valdymas

*router* pažymėtos komandos vykdomos router'io OS'e, *pod* – `docker exec -it efdi-edge bash`, *gateway* – gateway'uje.

## `edge-setup.sh`

`sh scripts/edge-setup.sh` (paprastas `sh`) paklausia CPU, kur veikia, paketų tvarkyklės ir vaidmens (`zenoh` arba `vpn`, žr. [07](07-vpn-su-vpn-jungtis.md)).

| Kur | Ką daro |
|---|---|
| `hardware` | Linux mašina ar VM: paleidžia `install.sh` |
| `container` | Debian ar Ubuntu konteineris: patikrina `/home/efdi` volume ir host tinklą, tada `install.sh` |
| `router` | Router'io OS su `opkg` ar `apk`: įdiegia Docker, jei jo nėra, siūlo didesnį diską, sukuria ir paleidžia pod'ą |

Be klausimų: `EFDI_SETUP_ARCH`, `EFDI_SETUP_ENV`, `EFDI_SETUP_PM`, `EFDI_SETUP_ROLE`, `EFDI_SETUP_YES=1`. `EFDI_SETUP_DRY_RUN=1` nieko nekeičia.

## Checklist'as

1. *router*: teisingas laikrodis (`date -u`), prijungtas NetBird. Router'io OS'ui reikia ir pod'o ([05](05-edge-iranga.md)).
2. Nebūtinas sensorių LAN: pvz., `10.0.0.1/29`, DHCP start 2, limit 5. Keiskite prisijungę per NetBird. RutOS'e sensorių port'ams nedarykite port forward ir nenaudokite „Open ports on router".
3. *gateway*: **Config → Edge routers** pridėkite router'io namespace (`xx/org/site-a-edge`) ir pritaikykite.
4. *gateway*: kad būtų dekoduotas šio router'io ASTERIX, nustatykite (WebUI, Sensors and data sources) ir perkraukite `asterix-bridge`:
   ```
   ASTERIX_ZENOH_UPSTREAM_ENDPOINT=tcp/127.0.0.1:7448
   ASTERIX_ZENOH_UPSTREAM_ROOT=xx/org/site-a-edge
   ```
5. Įdiekite ([03](03-diegimas-ir-paruosimas.md)).
6. `scripts/start.sh`, Enter, tada `scripts/health.sh`.
7. Patikra: router'is matomas gateway'o topology puslapyje. Iš sensorių LAN išsiųskite test datagramą; ji atsiranda `<root>/raw/udp/ingress`. Kol gateway'as router'io nepatvirtino, duomenys atmetami.

## Ką gateway'as leidžia edge'ui

Tai užtikrina gateway'o Zenoh ACL, nustatomas jo Config puslapyje:

- Router'is publikuoja ir atsako tik savo namespace'e.
- Gauna tik `<namespace>/ctl/cmd` (pasirašytas komandas).
- Kitų duomenų iš gateway'o negauna.
- Kai gateway'uje užpildyti **Trusted peers**, neįrašytas sertifikatas negauna nieko.

## NetBird policy

| Taisyklė | Reikšmė |
|---|---|
| Edge'as į gateway'ų | grupės `EDGE` → `GATEWAY`, TCP 7447, viena kryptis (UDP 7449 tik QUIC) |
| Edge'as į gateway'o konsolę | `EDGE` → `GATEWAY`, TCP 443 (intent, enrollment, deploy kredencialas) |
| Sertifikato atnaujinimas | su `EFDI_RENEW_URLS`: `EDGE` → efdi-join host'ai, TCP 8000. Be jo: `EDGE` → CA host'as, TCP 9000; kas jį pasiekia, gali pasiimti užšifruotus CA raktus |
| Privatus git remote | `EDGE` → git host'as, TCP 443 |
| Administravimas | admin grupė → `EDGE`, TCP 22 ir 443 |
| Edge su edge (tik mesh) | `EDGE` ↔ `EDGE`, TCP 7447 |
| Niekada | `All` kaip source ar destination; `GATEWAY` → `EDGE` visais port'ais |

Kiekvieną router'į dėkite tik į `EDGE`. Ištrinkite numatytąją „All to All" policy, bet palikite savo SSH kelią. Patikra iš router'io: `nc -zv gateway.example.org 7447`. `ping` reikia ICMP taisyklės.

## Pasirašytos komandos (`edge-control`)

Router'is vykdo komandą eilėje `<root>/ctl/cmd` tik jei:

- ją pasirašė sertifikatas, kurio grandinė veda į `efdi-ca-root.pem`;
- pasirašytojas yra `EDGE_CONTROL_SIGNERS` (numatyta `EFDI_PARENT_NAMESPACE`, kitaip `gateway1`), gateway'ų sąraše arba vadinasi `gateway<N>`;
- ji skirta šiam router'iui, jaunesnė nei 5 minutės ir turi didesnį skaitiklį už paskutinį.

Atsakymai siunčiami į `<root>/ctl/status`. Gateway'as siunčia per `POST /api/edge-control/send` arba Fleet puslapį.

| Veiksmas | Daro |
|---|---|
| `status` | paslaugos, versija, laikrodis, sertifikato pabaiga, diskas, nustatymai, atnaujinimų rezultatai, diegimų istorija |
| `restart` | perkrauna vieną paslaugą |
| `restart_pod` | perkrauna konteinerį |
| `reboot` | perkrauna įrenginį (konteineryje reikia `EFDI_HOST_REBOOT_CMD`) |
| `config` | nustato `.env` raktus (`args.set`) |
| `logs` | paskutinės paslaugos log'o eilutės (iki 500) |
| `exec` | paleidžia `argv` arba `shell`, 1–900 s, išvestis apkarpoma ties 16 kB |
| `update` | `{"to": tag}` arba `{"rollback": true}` per `update.sh`; atsako `started`, rezultatas `status` |
| `os_update` | `update.sh --os-only`; rezultatas `status` |
| `self_destruct` | ištrynimas, žr. žemiau |

`config` palieka `.bak-edge-control` kopiją. `EDGE_CONTROL_ROOT` ir `EDGE_CONTROL_SIGNERS` visada atmetami. `EDGE_TRANSLATE`, `EDGE_TRANSLATE_CATEGORIES` ir `EDGE_BUFFER_SAMPLES` turi ribų tikrinimą. Viena bloga reikšmė atmeta visą komandą. Po to perkraukite paveiktą paslaugą.

Kas valdo jūsų CA išduotą `gateway<N>` sertifikatą, gali komanduoti visiems router'iams. Saugokite provisioner slaptažodį. Kai gateway'as gauna naują CA ar vardą, pirma atnaujinkite router'ius.

### Iš gateway'o traukiami nustatymai ir release'ai

Maždaug kas 5 minutes `edge-control` prašo `$GATEWAY_WEBUI_URL/api/intent/fetch` pasirašyto dokumento: nustatymai, release, rollback, gateway'ų sąrašas, mesh ir release pasirašytojai. Pritaiko tik galiojantį ir naujesnį. `EDGE_INTENT_PULL=0` išjungia. Būsena: `<POD_STATE_DIR>/intent-applied.json`; istorija: `deploy-history.jsonl`.

Privataus git remote skaitymo kredencialą router'is gauna iš gateway'o, tik kol yra gateway'o sąraše. Router'yje niekas nesaugoma.

## Edge mesh

Edge router'iai gali nešti vienas kito duomenis, kai vienas praranda gateway'o ryšį. Gateway'o Edge routers sąraše įrašykite du ar daugiau router'ių; mesh įsijungia ir kiekvienas router'is susikonfigūruoja pats (kopija `.bak-mesh-<laikas>`, grąžinama, jei router'is nepasileidžia). Būsena: `<POD_STATE_DIR>/mesh.json`.

Be gateway'o įrašykite `compose/.env` ir paleiskite `install.sh` arba `update.sh`:

```
EDGE_MESH_PEERS=north-edge=tls/north-edge.example.org:7447,south-edge
EDGE_MESH_KEYS=xx/org/north-edge/**,xx/org/south-edge/**
EDGE_MESH_UPSTREAM=gateway1
```

`vardas=endpoint` reiškia, kad jungiasi šis router'is; vien vardas – kad jungiasi peer'is. `EDGE_MESH_UPSTREAM` neša mesh raktus ir į gateway'ų. Vienas `**` ir `@` raktai atmetami.

ĮSPĖJIMAS: mesh narys gali publikuoti kito nario vardu. Įrašykite tik vienodai patikimus router'ius ir pašalinkite prarastą.

## Paslaugų izoliavimas

Paslaugų naudotojas yra `docker` grupėje, o tai prilygsta root. Todėl `scripts/confine.sh` paleidžia `edge-udp-ingress`, `edge-translate`
ir `presence` be Docker, `sudo` ir raktų, o diskas joms tik skaitomas. `edge-control`, `supervisor`, `router-watchdog` ir `cert-renewer`
neribojami. `scripts/health.sh` praneša klaidą, jei paslauga neizoliuota. Pod konteineryje Docker nėra, todėl ten šis patikrinimas praleidžiamas.

Paslaugą, kuri rašo naują būsenos failą, reikia įrašyti į `scripts/confine.sh`.

## Backup

```bash
scripts/backup.sh                    # sukurti
scripts/backup.sh list
scripts/backup.sh restore <archive>
```

- Turinys: `compose/.env`, sertifikatai ir pasitikėjimo failai, Zenoh config'as ir TLS. Be log'ų, cache'o, storage ir radaro pozicijų.
- AES-256 su passphrase iš paslėptos užklausos arba `BACKUP_PASSPHRASE_FILE`. Be jos archyvas nenaudingas.
- `BACKUP_DIR` (numatyta `<POD_STATE_DIR>/backups/app`), `BACKUP_KEEP` (14). `BACKUP_SCP=user@host:/path/` kopijuoja už router'io ribų (žinomas host key; `BACKUP_SCP_KEY`).
- Restore parodo archyvą, prašo įrašyti `restore` (`BACKUP_YES=1` praleidžia), išsaugo perrašomus failus; po to paleiskite `scripts/start.sh`.

Darykite backup prieš sertifikato keitimą ar config'ą keičiantį atnaujinimą.

## Ištrynimas

ĮSPĖJIMAS: šių komandų atšaukti negalima. Flash'as laiko senus blokus, todėl tai tik sumažina žalą. Pirma paleiskite dry run.

| Kur | Komanda |
|---|---|
| Linux host'as ar pod'as | `sudo scripts/self-destruct.sh` (dry run), `--execute`. Be `sudo` servisų failai lieka `/etc/systemd/system` kataloge |
| RutOS host'as | `sh scripts/router/self-destruct-host.sh`, tada `--execute` |

`--execute` paprašo įrašyti `WIPE <hostname>` arba priima `--confirm "WIPE <hostname>"`. Host script'as turi ir `--discard <device>` (`blkdiscard` skaidiniui, kuriame tik EFDI).

Iš gateway'o `self_destruct` reikia `WIPE <router hostname>`. Pod'e nustatykite `EFDI_HOST_WIPE_CMD` (ssh komanda host script'ui); be jos ištrinamas tik pod'as.

Po ištrynimo ar praradimo: pašalinkite NetBird peer'į, pašalinkite router'į iš gateway'o Config puslapio ir atšaukite sertifikatą.
