# 08 — Translation on the router

In the stack the router sends raw data and the gateway decodes it. With `edge-translate` the router also translates ASTERIX and CoT, with the same code as the gateway (`transformer/`). The data of an AARTOS program on this machine is always translated here.

A standalone router translates everything by itself: see [09](09-on-its-own.md). The rest of this page is about the stack.

## Turn it on

In `compose/.env`:

```
EDGE_TRANSLATE=1
EDGE_TRANSLATE_CATEGORIES=34,48     # default, ASTERIX only
```

Start the services. The first start installs `compose/requirements-translate.txt` (protobuf compiler) and builds the bindings. Stop: `scripts/stop.sh edge-translate`.

| Item | Behaviour |
|---|---|
| Input | this router's `raw/asterix/cat<N>` and `raw/cot`, from `edge-udp-ingress` |
| Output | SAPIENT, JSON and protobuf under the router's own namespace |
| Raw frames | still sent, so the gateway can decode them again |
| Direction | nothing comes down to the translator |

The gateway takes the tracks of every router on its Config page list **Edge routers**. When this router translates ASTERIX, also name it in the gateway's `EDGE_TRANSLATES_ROOTS`, or its radar tracks appear twice.

CoT: the gateway makes no tracks from raw CoT. With translation on, the router sends each CoT target also as a track, so the gateway's approval and release rules apply to it, and SitaWare gets it. NVG and JSON stay with the gateway. After a `config` command, restart both `edge-translate` and `edge-udp-ingress`.

## Capacity

Translation costs much more than relaying. An estimate scaled from a laptop, not measured on a router: some hundreds of records per second per ARM core with all three views. Measure CPU and memory on your device before you enable more than one or two categories.

## Router features (RUTC50)

| Feature | Use |
|---|---|
| 5G/LTE, dual SIM | second uplink |
| 5 Ethernet ports, Wi-Fi 6 | sensor LAN |
| GNSS with NMEA forwarding | can send its position to a server. EFDI does not read NMEA yet |
| 1 GB RAM, -40 to 75 °C, 9 to 50 V | limits |
