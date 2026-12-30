# 03 — Diegimas

Šis puslapis skirtas Linux mašinai su `apt` arba `dnf` ir `bash`. Router'io OS'ui, pvz., Teltonika RutOS, žr. [05](05-edge-iranga.md). Visas checklist'as: [06](06-edge-router-paruosimas.md). Router'is be gateway'o, taip pat Windows ir macOS: [09](09-savarankiskas-router.md).

## Prieš pradedant

| Reikia | Pastabos |
|---|---|
| Debian 13 | RHEL, Rocky ir Alma palaikomi tik kiek įmanoma |
| NetBird setup key ir management URL | installer'is prisijungia prie mesh |
| Gateway'o WebUI URL | pvz., `https://gateway.example.org` |
| Zenoh endpoint'as | pvz., `tls/gateway1.example.org:7447`. Keli atskiriami tarpais: router'is siunčia visiems |
| Router'io vardas | baigiasi `-edge`, pvz., `site-a-edge` |
| Sertifikatas | vienkartinis step-ca token'as, enrollment token'as arba sertifikato failai |

## Paleidimas

```bash
curl -fsSL https://raw.githubusercontent.com/lk-risb/EFDI-Edge/main/scripts/install.sh | bash
```

Pirmas paleidimas klonuoja į `/edge` (keičia `INSTALL_DIR`). Po klaidos paleiskite dar kartą; ankstesni atsakymai lieka numatytieji.

Installer'is:

1. Atnaujina OS'ą ir įjungia automatinius saugumo atnaujinimus (`EFDI_OS_AUTO_SECURITY=0` praleidžia). Jei prašo reboot, perkraukite ir paleiskite iš naujo.
2. Įdiegia Python 3.10+, OpenSSL, Docker Engine ir Compose iš Docker repozitorijos. Po naujo Docker diegimo prisijunkite iš naujo ir paleiskite dar kartą.
3. Paklausia, ar router'is bus stack'o dalis, ar savarankiškas ([09](09-savarankiskas-router.md)). Stack'e jis jungiasi prie gateway'o tiesiai arba per T2. Savarankiškam nereikia NetBird, gateway'o URL ir sertifikato.
4. Jei reikia, prisijungia prie NetBird (`scripts/_netbird.sh`). Paprašo peer'io vardo ir setup key, tada patikrina rezultatą. Sustoja, jei mašina jau turi kitą NetBird tapatybę.
5. Paprašo `POD_STATE_DIR` (numatyta `~/efdi-edge-state`).
6. Paprašo gateway'o URL, router'io vardo, endpoint'o, namespace prefix'o (numatyta `EFDI`), duomenų port'ų ([09](09-savarankiskas-router.md)), UDP klausymo adreso ir sensorių tinklo.
7. Gauna sertifikatą.
8. Įrašo router'io config'ą ir `compose/.env`, tada paleidžia paslaugas.

Router'io image'as: `efdi-zenoh-router:1.10.2-pq-crl-acl-3` (`compose/zenoh-router/`, zenohd 1.10.2 su X25519MLKEM768 ir X25519 fallback'u). Jis veikia kaip 10001:10001.

Host'e su systemd installer'is įjungia `efdi-edge.service`, kuris boot'o metu paleidžia `start.sh --restore`.

## Sertifikatai

| Būdas | Kaip |
|---|---|
| step-ca (numatytas) | Atsakykite `1`. Įveskite CA URL, root fingerprint'ą ir token'ą. Atnaujina `cert-renewer` |
| Gateway'o enrollment | Atsakykite `2`. Įveskite enrollment token'ą. Raktai sukuriami router'yje; išeina tik CSR |
| Failai | Prieš diegdami įdėkite `<vardas>-cert.pem`, `<vardas>-key.pem`, `efdi-ca-root.pem` į `<POD_STATE_DIR>/certs/efdi/`. Be step-ca URL neatnaujinami |

CA provisioner slaptažodžio turėtojas sukuria token'ą su `step` CLI:

```bash
scripts/pki/new-token.sh https://ca.example.org:9000 <root-fingerprint> site-a-edge
```

Token'as veikia vieną kartą, kelias minutes, tik tam vardui. `EFDI_STEP_EXTRA_SANS=192.0.2.5,router.example.org` prideda vardų. Sertifikatą galima gauti ir be installer'io:

```bash
EFDI_STEP_TOKEN=<token> scripts/pki/request-cert.sh <ca-url> <root-fingerprint> site-a-edge ~/efdi-edge-state/certs/efdi
```

`cert-renewer` atnaujina likus trečdaliui sertifikato galiojimo ir perkrauna router'į. Žiūrėkite `<POD_STATE_DIR>/logs/cert-renewer.log`. Pasibaigusiam sertifikatui reikia naujo token'o.

CA rodo savo užšifruotus pasirašymo raktus kiekvienam, kas ją pasiekia. Router'is, kuris neturi pasiekti CA, sertifikatą atnaujina per efdi-join servisą: `compose/.env` faile nustatykite `EFDI_RENEW_URLS` (adresai atskirti tarpais) ir perkraukite `cert-renewer`. Router'is sukuria naują raktą ir siunčia užklausą į `<adresas>/certificate`. Servisas router'į atpažįsta pagal adresą, todėl atnaujina ir pasibaigusį sertifikatą. Senasis sertifikatas naudojamas tol, kol naujasis praeina patikrą. Pirmasis sertifikatas vis tiek gaunamas iš CA arba kaip failai.

## Firewall'as

Debian pagal nutylėjimą firewall'o neturi. Jei jo nėra, jį nustato `bootstrap.sh`, `install.sh` ir Ansible playbook'as. Po `scripts/edge.py`, anksčiau įdiegtame router'yje arba pakeitus port'us paleiskite:

```bash
sudo python3 scripts/firewall.py --settings compose/.env
```

Įeina tik tai, ir po perkrovimo: SSH iš privačių tinklų ir NetBird, sensoriai ir kiti edge router'iai (7447, ne už T2). Kitos mašinos paslaugos tampa nepasiekiamos; jų port'us pridėkite komandos gale, pvz., `tcp/443`. Jei jūsų SSH sesija nebegalėtų prisijungti iš naujo, niekas nepakeičiama; tada pridėkite `tcp/22@<jūsų adresas>/32`.

## CRL tikrinimas

Router'is gali atmesti atšauktą sertifikatą. `compose/.env` nurodykite mirror'us ir paleiskite `scripts/update.sh`:

```
EFDI_CRL_MIRRORS="http://pki.example.org http://192.0.2.80"
```

- `scripts/install-crl-fetch.sh` įdiegia kas valandą veikiantį `efdi-crl-fetch.timer`. Jis rašo `<POD_STATE_DIR>/zenoh/tls/crl.pem`, patikrintą pagal `ca-root.pem` (`EFDI_CRL_ROOT`). `EFDI_CRL_CAS` turi išvardyti jūsų CA CRL vardus, pavyzdžiui `root:My-Root-CA ca1`.
  Router'is, įdiegtas su ankstesniu įmontuotu sąrašu, jį išlaiko: atnaujinimas įrašo jį į `compose/.env`.
- Router'io config'e `revocation_list` atsiranda tik kol failas yra ir netuščias.
- Tuščias `EFDI_CRL_MIRRORS` reiškia, kad netikrinama. Native router'is (pod'as) CRL netikrina.

`scripts/install-journald-cap.sh` riboja sistemos journal'ą (`EFDI_JOURNAL_MAX`, `EFDI_JOURNAL_RUNTIME_MAX`, `EFDI_JOURNAL_KEEP`; `--print` parodo failą).

## Diegimas be klausimų

`EFDI_INSTALL_UNATTENDED=1` kiekvieną atsakymą ima iš to paties vardo aplinkos kintamojo arba numatytosios reikšmės. Jei trūksta privalomos reikšmės, diegimas sustoja.

| Kintamasis | Reikšmė |
|---|---|
| `EDGE_MODE` | `gateway` (numatyta), `t2` arba `standalone` |
| `UDP_INGRESS_PORT`, `EDGE_LOCAL_PORTS` | duomenų port'ai ([09](09-savarankiskas-router.md)) |
| `EFDI_INSTALL_ACTION` | `reconfigure` arba `cancel`, kai jau įdiegta |
| `EFDI_INSTALL_CONNECT` | `yes` arba `no` (jungtis prie NetBird) |
| `EFDI_INSTALL_YES` | `1` priima paskutinį klausimą |
| `NETBIRD_PEER_NAME`, `NETBIRD_SETUP_KEY`, `NETBIRD_MGMT_URL` | NetBird prisijungimas |
| `EFDI_REPO_URL` | pirmo klono repozitorija |

Slaptas reikšmes perduokite paleidimo metu; nesaugokite jų. Daugeliui router'ių naudokite [Ansible](../ansible/README.md).

## Vienas enrollment kodas (`bootstrap.sh`)

Taip švari Debian mašina tampa edge'u su vienu kodu. CA reikia JWK provisioner `edge-enroll`, apriboto `*-edge` vardais, ir NetBird API token'o, galinčio kurti setup key.

1. Centre, kur veikia `step` ir NetBird API:
   ```bash
   scripts/pki/make-enroll-code.sh site-a-edge https://netbird.example.org EDGE https://ca.example.org:9000 <root-fingerprint> > code.txt
   ```
   Paklausia provisioner slaptažodžio ir API token'o (arba skaito `EFDI_ENROLL_PW_FILE`, `NETBIRD_API_TOKEN_FILE`). Kode yra vienkartinis NetBird key ir step-ca token'as, galiojantys 24 h (`EFDI_ENROLL_TTL`). `EFDI_ENROLL_ALLOW=tcp/22,udp/50000,udp/50010` nurodo port'us, kuriuos atveria firewall'as; UDP port'uose router'is laukia duomenų.
2. Įrenginyje: `sudo scripts/bootstrap.sh code.txt` (`--check` tik parodo planą).

Jis nustato nftables firewall'ą (įeinantis deny; 22/tcp ir sensorių port'ai, numatyta 50000/udp, iš privačių tinklų ir NetBird; 7447/tcp iš NetBird; `EFDI_BOOTSTRAP_ADMIN_CIDR` prideda vieną SSH diapazoną), prisijungia prie NetBird, deda sertifikatą į `<POD_STATE_DIR>/certs/efdi/` (numatyta `~/efdi-edge-state`) ir pasitikrina. `EFDI_BOOTSTRAP_INSTALL=1` paleidžia ir `install.sh`; jam reikia `ZENOH_FABRIC_ENDPOINT` ir, jei virš jo yra gateway'as, `GATEWAY_WEBUI_URL`. Toliau router'is sertifikatą atnaujina pats.

## Priklausomybės

`compose/requirements.lock` fiksuoja versijas ir SHA-256. Script'ai diegia su `--require-hashes`. Pakeitę reikalavimus, paleiskite `tools/relock.sh` ir commit'inkite; tai tikrina `tests/test_lock_fresh.py`.

Problemos: [04](04-dazniausios-problemos.md).
