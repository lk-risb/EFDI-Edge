# 05 — Hardware, pod'as, UDP port'as ir buferiai

Edge'ui reikia 64 bitų CPU (x86_64 arba arm64), Linux arba router'io OS'o su Docker ir tinklo kelio iki gateway'o.

| Įrenginys | Kelias |
|---|---|
| Linux su `apt` arba `dnf` (mini PC, vienplokštis kompiuteris, VM) | tiesiai `scripts/install.sh` ([03](03-diegimas-ir-paruosimas.md)) |
| Router'io OS be `bash`, `apt`, `systemd` (Teltonika RutOS) | vienas Debian 13 konteineris (pod'as), žemiau |

## Pod'as (pavyzdys: Teltonika RUTC50)

```
router'is (RutOS): NetBird (wt0)
└── Docker: konteineris efdi-edge (--network host, volume efdi-edge-home -> /home/efdi)
    ├── zenohd 1.9.0 (native), Python paslaugos
    └── repozitorija, sertifikatai, būsena
```

Kai pod'e nėra `docker` komandos, script'ai Zenoh paleidžia native. Tai keičia `EFDI_ZENOH_MODE=docker|native`.

### Reikalavimai

- Įdiegtas Docker paketas ir prijungtas NetBird: `ip -4 addr show wt0` rodo mesh adresą. Kitas interface'o vardas: `EFDI_NETBIRD_IFACE`.
- `uname -m` rodo `aarch64` arba `x86_64`.
- SSH kaip `root`.

### 1. Perkelkite Docker duomenis į eMMC

Vidinis flash (apie 440 MB) per mažas. Router'yje:

```sh
df -h
mkdir -p /usr/local/mnt/mmcblk0p3/docker
uci set dockerd.globals.data_root='/usr/local/mnt/mmcblk0p3/docker/'
uci commit dockerd
/etc/init.d/dockerd restart
docker info | grep -i 'root dir'        # turi rodyti eMMC kelią
```

Po reboot patikrinkite kelią dar kartą.

ĮSPĖJIMAS: atkūrus RutOS konfigūracijos backup'ą, Docker įdiegiamas iš naujo ir data katalogas atstatomas. Pod'as ir jo volume prarandami. Backup'as taip pat nukopijuoja NetBird raktą, slaptažodžius, LAN adresą ir host name. Niekada neatkurkite vieno router'io backup'o kitame.

### 2. Sukurkite image'ą

Iš klono savo kompiuteryje:

```sh
tar -C docker/pod -c . | ssh root@<router> 'docker build --network host -t efdi-edge-pod:1.9.0 -'
```

`--network host` būtinas: numatytasis Docker tinklas RutOS'e neišsprendžia vardų. Image'as tikrina `zenohd`, `step` ir `gitleaks` pagal prisegtas SHA-256. Kitur sukurtas image'as šiam router'iui turi būti `linux/arm64`: `docker save ... | gzip | ssh root@<router> 'gunzip | docker load'`.

### 3. Paleiskite pod'ą

```sh
scp scripts/router/pod-run.sh root@<router>:/tmp/
ssh root@<router> 'sh /tmp/pod-run.sh'
```

Reikia 1 GiB laisvos vietos (`EFDI_POD_MIN_FREE_MB`). Paleidus dar kartą, konteineris pakeičiamas, volume lieka.

### 4. Įdiekite pod'e

```sh
docker exec -it efdi-edge bash
git clone --recurse-submodules https://github.com/lk-risb/EFDI-Edge.git
cd EFDI-Edge && scripts/install.sh
```

Pod'as naudoja router'io DNS, kuris nežino NetBird vardų. Endpoint'ą nurodykite IP adresu (`tls/192.0.2.10:7447`) arba router'yje pridėkite DNS įrašą:

```sh
uci add dhcp domain
uci set dhcp.@domain[-1].name='ca.example.org'
uci set dhcp.@domain[-1].ip='192.0.2.20'
uci commit dhcp
/etc/init.d/dnsmasq restart
```

Konteineris pasileidžia kartu su router'iu, o jo entrypoint'as paleidžia `start.sh --restore`.

### Image'o perbuild'inimas

Nukopijuokite `pod-run.sh` ir `pod-rebuild.sh` į router'į ir paleiskite `sh pod-rebuild.sh`. Jis pirma build'ina, tada pakeičia pod'ą su tuo pačiu volume. Jei naujas pod'as nepasileidžia, grąžina seną image'ą.

### Izoliuotas pod'o tinklas (nebūtina)

Pagal nutylėjimą pod'as dalijasi router'io tinklu. Apribojimas:

```sh
EFDI_POD_ISOLATED=1 EFDI_POD_UDP_BIND=<LAN adresas> EFDI_POD_UDP_PORT=50000,50010 sh pod-run.sh
sh isolate-pod.sh --gateway-ip <gateway IP> [--quic] [--webui-port N] [--ca <ip>] [--forgejo <ip>] [--dns <ip>]
```

Antra komanda tik parodo firewall'o taisykles; `--execute` jas pritaiko, `--remove --execute` pašalina. Visas išeinantis pod'o srautas, išskyrus šias paskirtis, atmetamas. Taisyklės neišlieka po firewall'o perkrovimo, todėl pritaikykite jas boot'o metu.

## Duomenų port'ai

`edge-udp-ingress` kiekvieną datagramą nepakeistą publikuoja RawEnvelope (baitai, siuntėjas, laikas, eilės numeris) eilėje `<prefix>/<vardas>/raw/udp/ingress`. Dekoduoja gateway'as.

| Nustatymas `compose/.env` | Numatyta | Reikšmė |
|---|---|---|
| `UDP_INGRESS_PORT` | 50000 | port'ai sensoriams tinkle, per kablelį; `none`: tokio port'o nėra |
| `EDGE_LOCAL_PORTS` | nėra | port'ai programoms toje pačioje mašinoje ([09](09-savarankiskas-router.md)) |
| `UDP_INGRESS_BIND` | LAN adresas (paklausia installer'is) | klausymo adresas; port'as nematomas iš WAN ir mesh |
| `UDP_INGRESS_ALLOW_SOURCE` | LAN tinklas (paklausia) | leidžiami siuntėjai, per kablelį. Tuščias: paslauga nestartuoja, nebent `UDP_INGRESS_ALLOW_ANY=1` |
| `UDP_INGRESS_DISPATCH` | installer'is įrašo `asterix,cot,nvg,json` | protokolai, publikuojami ir į savo eilę |
| `ASTERIX_CATEGORIES` | visos | kategorijos į `raw/asterix/cat<N>` |
| `UDP_INGRESS_MULTICAST_GROUP`, `UDP_INGRESS_MULTICAST_INTERFACE` | išjungta | multicast |

Paprastas UDP neturi slaptažodžio, todėl apsauga yra tinklas. Naudokite mažą sensorių LAN (pvz., `/29`) ir nedarykite port forward. Testas iš to LAN:

```sh
echo hello | nc -u -w1 <router LAN adresas> 50000
```

`<root>/_meta/streams` turi skaitiklius pagal tipą ir siuntėją.

## Buferiai nutrūkus ryšiui

| Nustatymas | Numatyta | Reikšmė |
|---|---|---|
| `EDGE_BUFFER_SAMPLES` | 5000 (0 = išjungta) | paskutiniai N sample'ų eilei RAM'e. Padengia N, padalytą iš datagramų per sekundę. Dingsta po restart |
| `EDGE_BUFFER_MAX_DATAGRAM` | 4096 | didesni sample'ai išsiunčiami, bet nesaugomi |

Buferį gateway'as atkuria, nebent jo `EFDI_RECOVER_RAW=0`. Kas netelpa į buferį, prarandama: router'is duomenų diske nesaugo.
