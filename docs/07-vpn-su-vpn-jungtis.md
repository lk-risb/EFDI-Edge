# 07 — VPN su VPN jungtis

Router'is gali sujungti savo NetBird mesh su kitos vietos IPsec VPN (pvz., FortiGate). Tai paprastas IP maršrutizavimas, ne Zenoh. Viena mašina – vienas vaidmuo: Zenoh router'is arba bridge.

```
NetBird peer -> wt0 -> router host -> br-vpn -> konteineris efdi-vpn-bridge (strongSwan) -> IPsec -> nuotolinis gateway
```

- Routing peer yra paties router'io NetBird. Docker'yje NetBird nėra.
- strongSwan veikia konteineryje su savo network namespace (`efdi-vpn`, `br-vpn`, `172.30.50.0/29`, konteineris `.2`). RutOS host namespace'e tunelis pakyla, bet paketų neperduoda.
- Srautas iš mesh išeina su tunelio virtualiu IP (source NAT).

## Diegimas

1. Docker su duomenimis eMMC'e ([05](05-edge-iranga.md)).
2. Paleiskite `sh scripts/edge-setup.sh` ir atsakykite `vpn`, arba `sh scripts/router/vpn-bridge.sh`. Nurodykite nuotolinį gateway'ų, nuotolinius tinklus, IKE versiją (2 arba 1 aggressive) ir PSK ar sertifikatus.
3. NetBird: Network Routing, pridėkite network su nuotoliniais tinklais, šį router'į kaip routing peer (masquerade on) ir access policy.
4. Patikra: `sh scripts/router/vpn-bridge.sh status`.

`vpn-bridge.sh remove` sustabdo konteinerį ir pašalina route'us; config'as lieka. Script'as įrašo `swanctl.conf` ir `secrets.conf` (mode 600) į `VPN_DIR`, sutvarko RutOS firewall'ą ir įdiegia paslaugą, kuri po restart grąžina route'us.

Išbandytas tik IKEv2 su pre-shared key. IKEv1 su XAuth ir sertifikatai neišbandyti.

## Nustatymai

| Kintamasis | Reikšmė |
|---|---|
| `VPN_REMOTE_GW` | nuotolinis gateway'as (privalomas) |
| `VPN_REMOTE_NETS` | tinklai už jo, CIDR (privalomas) |
| `VPN_MODE` | `nat` (numatyta) arba `routed` |
| `VPN_LOCAL_NETS` | vietiniai tinklai routed režime |
| `VPN_IKE_VERSION` | 2 arba 1 |
| `VPN_AUTH` | `psk` arba `cert` (`VPN_CERT_FILE`, `VPN_KEY_FILE`) |
| `VPN_PSK_FILE`, `VPN_XAUTH_PASSWORD_FILE` | slaptos reikšmės tik failuose |
| `VPN_LOCAL_ID`, `VPN_REMOTE_ID` | IKE tapatybės (`%any` priima bet kurią) |
| `VPN_PROPOSALS`, `VPN_ESP` | 1 ir 2 fazės proposal'ai; ESP be DH grupės reiškia PFS off |
| `VPN_IKE_LIFETIME`, `VPN_ESP_LIFETIME` | sekundės |
| `VPN_PUBLISH` | mesh paslaugos, atvertos nuotolinei pusei |

`EFDI_SETUP_DRY_RUN=1` parodo planą, `EFDI_SETUP_YES=1` patvirtina. Visi kintamieji – script'o antraštėje.

## Prisijungimas prie partnerio

1. Paprašykite partnerio atskiro local ID ir rakto router'iui bei jų tinklų CIDR. Su bendru ID jų gateway'as atjungia vieną klientą.
2. Turėkite antrą kelią iki router'io. Padarykite `/etc/config/firewall` kopiją.
3. Nuotoliniam router'iui įjunkite automatinį atšaukimą per cron. RutOS'e background job miršta kartu su SSH sesija.
   ```sh
   cp /etc/config/firewall /root/firewall.bak-vpn; cp /etc/crontabs/root /root/crontab.bak-vpn
   cat > /root/vpn-undo.sh <<EOF
   #!/bin/sh
   [ -f /tmp/vpn-undo-armed ] || exit 0
   [ \$(( \$(date +%s) - \$(cat /tmp/vpn-undo-armed) )) -ge 900 ] || exit 0
   rm -f /tmp/vpn-undo-armed
   sh $PWD/scripts/router/vpn-bridge.sh remove; cp /root/firewall.bak-vpn /etc/config/firewall; /etc/init.d/firewall restart
   EOF
   chmod 700 /root/vpn-undo.sh; date +%s > /tmp/vpn-undo-armed
   echo "* * * * * /root/vpn-undo.sh" >> /etc/crontabs/root
   ```
   Prieš pasikliaudami, vieną kartą išbandykite atšaukimą. Kol jis įjungtas, neperkraukite: `/tmp` išvalomas ir atšaukimas išsijungia.
4. Raktą įrašykite į failą: `umask 077; cat > /root/vpn.psk`, įklijuokite, Ctrl-D.
5. Dry run, tada diegimas:
   ```sh
   VPN_REMOTE_GW=<address> VPN_REMOTE_NETS=<CIDR> VPN_IKE_VERSION=2 VPN_AUTH=psk VPN_PSK_FILE=/root/vpn.psk \
   VPN_LOCAL_ID=<router ID> VPN_REMOTE_ID=%any VPN_PROPOSALS=aes256-sha256-modp4096 VPN_ESP=aes256-sha256 \
   VPN_IKE_LIFETIME=86400 VPN_ESP_LIFETIME=3600 sh scripts/router/vpn-bridge.sh install
   ```
   Installer'is atmeta tinklą, kurį router'is jau pasiekia, arba platesnį nei /8.
6. Patikrinkite `status` ir iš NetBird peer'io pingnite partnerio adresą.
7. Kai veikia nauja SSH sesija: `cp /root/crontab.bak-vpn /etc/crontabs/root; rm -f /tmp/vpn-undo-armed; rm /root/vpn.psk`.

Atšaukimas: `vpn-bridge.sh remove`, atkurkite firewall'ą, paprašykite partnerio pašalinti ID. Partnerio nustatymų ir rakto nedėkite į šią repozitoriją.

## Rankomis

Naudokite script'ą. Rezultatą tikrinkite `swanctl.conf` faile (`VPN_DIR`) ir `docker exec efdi-vpn-bridge swanctl --list-sas` (tunelis `ESTABLISHED`). Tie patys parametrai tinka Teltonika IPsec puslapiui ar FortiClient, bet jie neperduoda mesh srauto.

## Abi kryptys

| Režimas | Elgsena | Kada |
|---|---|---|
| `nat` (numatyta) | mesh pasiekia nuotolinius tinklus vienu adresu; nuotolinė pusė ryšio pradėti negali | kitos pusės nevaldote |
| `nat` + `VPN_PUBLISH` | pasirinktos mesh paslaugos atviros tunelio adresu: `[tcp:\|udp:]<port>=<NetBird address>:<port>` | kitai pusei reikia kelių paslaugų |
| `routed` | be NAT; kiekvienas peer'is matomas savo adresu | abi pusės jūsų; reikia return route'ų ir nesikertančių diapazonų |

Publikuota paslauga atvira visiems, kas pasiekia tunelio adresą tuo port'u.

Paklauskite kitos pusės: ar jie turi pradėti ryšius, į kuriuos port'us, kokius tinklus leidžia, IKE versiją ir autentikaciją, ar diapazonai nesikerta.

## RutOS problemos, kurias tvarko script'as

- Firewall'o zona `docker` nepririšta prie device, neturi forwarding į `wan`, o `DOCKER-USER` atmeta atsakymus.
- Konteineriui reikia legacy `iptables`.
- Image'ai build'inami su `--network host`.
