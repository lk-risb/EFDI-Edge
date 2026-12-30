# 04 — Problemos, atnaujinimas ir grįžimas atgal

Pradėkite nuo `scripts/health.sh` ir `<POD_STATE_DIR>/logs/<paslauga>.log`. Didesnis nei 100 MB log'as (mažame diske: penkiasdešimtoji jo dalis) apkarpomas; ankstesnis turinys lieka faile `<paslauga>.log.old`.

## Problemos

| Požymis | Priežastis ir sprendimas |
|---|---|
| `no space left on device` build'inant pod'ą | Docker duomenys mažame flash'e. Perkelkite ([05](05-edge-iranga.md)) |
| Po restarto neveikia Docker ar kita tarnyba, o jos log'e klaidos nėra | Edge'as įdiegtas prieš v0.2.1: jo firewall'o unit'as paleidžiant sistemą sudarė ratą. `sudo python3 scripts/firewall.py --add`, tada `sudo systemctl start docker`. Nuo v0.2.3 pirmą žingsnį atlieka update'as |
| Pod'o build'as stringa ties `Ign:` | Build'inkite su `--network host` |
| Router'is neprisijungia ir nieko nerašo | Host'as neišsprendžia endpoint'o vardo. Naudokite NetBird IP |
| `Address already in use` paleidžiant Zenoh | Senas `zenohd` laiko 7447. `ps -eo pid,args \| grep [z]enohd`, `kill <pid>`, `scripts/start.sh` |
| NetBird peer'is rodo „Connecting", `No route to host` | Vieną kartą pingnite ir bandykite iš naujo. Patikrinkite peer'io vardą; jis keičiasi pridėjus peer'į iš naujo |
| Sertifikatas „not yet valid" | Blogas laikrodis. Žr. žemiau |
| `edge-udp-ingress` užsidaro paleidžiant | `UDP_INGRESS_ALLOW_SOURCE` tuščias arba `UDP_INGRESS_BIND` nėra šio host'o adresas |
| Datagrama išsiųsta, bet nieko nėra | Siuntėjas už leidžiamo tinklo arba siunčia broadcast'u. Siųskite į bind adresą |
| Log'e `not enrolled yet: dropped` | Pridėkite router'į gateway'o Config puslapyje, **Edge routers**. Atsidaro su pirma gateway'o komanda, maždaug po 5 min. Jokiu nustatymu to neišjungsite |
| Gateway'o komanda atmesta kaip „stale" | Patikrinkite router'io laikrodį |

## Laikrodis po maitinimo dingimo

Plokštė be baterinio laikrodžio pasileidžia praeityje. Tada sertifikatai atrodo dar negaliojantys, o pasirašytos komandos atmetamos. Sertifikatų dėl to neatnaujinkite.

- `edge-control` kas 5 minutes įrašo laiką į `<POD_STATE_DIR>/last-known-time`.
- `start.sh` pasuka vėluojantį laikrodį į tą laiką arba checkout'o commit'o laiką. Konteineris be `CAP_SYS_TIME` tik įspėja.
- `EFDI_CLOCK_RESTORE=0` tik įspėja. `EFDI_CLOCK_STRICT=1` nestartuoja, kol laikrodis vėluoja.
- Įrašytas laikas, vėlesnis už commit'ą daugiau nei `EFDI_CLOCK_MAX_AHEAD_DAYS` (730), ignoruojamas. Jei įrašytas blogas laikas, ištrinkite failą.
- Patikra: `python3 compose/control/clock_guard.py check` (exit 3, kai vėluoja).
- Rankomis: `date -u -s '2030-01-31 12:00:00'`, tada `scripts/start.sh --restore`. Likusį skirtumą ištaiso NTP.

Gateway'as tokį router'į rodo kaip `clock-behind`.

## Atnaujinimas

```bash
scripts/update.sh                 # branch'o galas; parodo pakeitimus ir klausia
scripts/update.sh --to v1.2.3     # pasirašytas tag'as
scripts/update.sh --rollback      # versija prieš paskutinį atnaujinimą
```

| Opcija | Daro |
|---|---|
| `--yes` arba `EFDI_UPDATE_YES=1` | neklausia |
| `--os` | po kodo atnaujina ir OS'ą |
| `--os-only` | atnaujina tik OS'ą |
| `--force` | perbuild'ina ir perkrauna, nors niekas nepasikeitė |

- Atnaujinimas pirma viską atsisiunčia, kol veikia senoji versija. Tada sustabdo paslaugas, atnaujina, paleidžia ir patikrina Zenoh sesiją. Jei naujos versijos router'is ar paslaugos neveikia, pats grįžta prie ankstesnės versijos ir baigia su klaida. Jei ką nors randa tik health check, pavyzdžiui, pilną diską, nauja versija lieka.
- Router'io image build'inamas tik tada, kai tokiu vardu jo dar nėra; `--force` build'ina iš naujo.
- `--rollback` git serverio nereikia.
- Tag'ui reikia pasirašytojų failo (`EFDI_ALLOWED_SIGNERS`, `<POD_STATE_DIR>/allowed_signers` arba `<POD_STATE_DIR>/zenoh/allowed_signers`). Praleisti tikrinimo negalima. Šį sąrašą router'iui atsiunčia gateway'as.
- Rollback grąžina tik kodą, ne duomenis. Atsisako, jei checkout'e yra commit'ų, kurių nėra jokiame remote. Pirma padarykite backup ([06](06-edge-router-paruosimas.md#backup)).
- Script'as niekada neperkrauna mašinos. Praneša apie `/var/run/reboot-required`.

## Privati repozitorija

Token'o į URL nedėkite. Paleiskite `update.sh` terminale; jis paprašo vartotojo vardo ir tik skaitymo token'o ir laiko juos tik atmintyje. Be terminalo sustoja. Gateway'o paleistas atnaujinimas skaitymo kredencialą gauna iš gateway'o.

Programa kataloge `transformer/` atsiunčiama iš GitHub, prisijungti nereikia. Jei jos atsiųsti nepavyksta, niekas neišjungiama: paleiskite `update.sh` dar kartą arba `update.sh --rollback`. Jei router'is nepasiekia GitHub, vieną kartą nurodykite savo mirror'ą:

```bash
git config --global url."https://git.example.org/efdi/transformer.git".insteadOf https://github.com/lk-risb/transformer.git
```

Automatiniam atnaujinimui be gateway'o naudokite atskirą tik skaitymo vartotoją su `git config --global credential.helper store`; token'as tada lieka `~/.git-credentials`.

## Diegimo atšaukimas

`install.sh` pirma išsaugo `compose/.env`, Zenoh config'ą, TLS failus ir sertifikatus į `<POD_STATE_DIR>/backups/install-<laikas>/` (laikomi 5).

```bash
scripts/restore-install.sh              # sąrašas
scripts/restore-install.sh <backup-dir> # atkurti
```

## Releases

`tools/release.sh [major|minor|patch] [--yes] [--dry-run]` sukuria pasirašytą tag'ą ir jį išsiunčia. Paleiskite savo mašinoje; pasirašymo raktas lieka joje. Script'as atspausdina `allowed_signers` eilutę. Siunčia į `git config remote.pushDefault` (kitu atveju `origin`), o testus paleidžia su `.venv/bin/python`, jei jis yra: `uv venv .venv && uv pip install -p .venv -r compose/requirements.txt -r compose/requirements-translate.txt pytest pyyaml`.
