# 09 — Stack or standalone, on any system

The installer first asks how the router is used.

| Answer | What it is |
|---|---|
| `1` Stack | The data goes to a gateway, which translates it. Next question: directly, or through a T2 (an intermediate router) |
| `2` Standalone | A Zenoh router and the translator on this machine. No gateway is needed. It can send everything on to another Zenoh router |

Through a T2 the router needs a certificate and the address of the T2, but no NetBird.

In a stack the router sends no sensor data until the gateway approves it. Until then the gateway and the T2 see only its name, state and message counts. Its data is dropped, not kept. The T2's own commands do not count as approval. A new name needs a new approval. When the gateway removes the router, it tells it to stop sending; a new approval lets it send again. A program on this machine that writes to Zenoh directly is not stopped by this: the T2 cuts the machine off with `inter edge remove`.

| | Debian (`scripts/install.sh`) | Windows, macOS, other Linux (`scripts/edge.py`) |
|---|---|---|
| Standalone | yes | yes |
| Stack: sends to a gateway, directly or through a T2 | yes | yes |
| Signed commands of a gateway or a T2 | yes | yes: status, logs, settings, restart, update |
| Needs | Docker, or a native `zenohd` | Python 3.11 or newer, git |
| Router | our image, with revocation check and post-quantum key exchange | the `eclipse-zenoh` package, without those two. It accepts no connection from other machines |

## Install on Windows, macOS or another Linux

```bash
git clone --recurse-submodules https://github.com/lk-risb/EFDI-Edge.git
cd EFDI-Edge
python scripts/edge.py install
```

Behind a T2, use the join file that the T2 gives you: `python scripts/edge.py install --join <file>`. It asks only for the data ports.

On a Mac with an Intel processor this does not work: two of the packages have no ready build for it.

It installs the packages into `compose/venv`, asks the questions below, and prints two commands: one to try the router now, one for an administrator that starts it with the machine.

| Later | Command |
|---|---|
| Change the answers | `python scripts/edge.py configure`, then start the router again |
| Run it in this window | `compose/venv/bin/python scripts/edge.py run` (Windows: `compose\venv\Scripts\python.exe scripts\edge.py run`); Ctrl-C stops it |
| Update | a signed command (below), or `git pull --recurse-submodules` and then `python scripts/edge.py install` |
| Look for a fault | `<POD_STATE_DIR>/logs/`: `router.log`, `data-ports.log`, `translate.log`, `commands.log`, `update.log` |

## Join a T2

The join file holds the name of the router, the address of the T2, the certificate authorities, who may sign a release, and a one-time token. The installer gets the certificate with the token and removes the token from the file. It refuses a damaged, old or foreign file. Without a join file `scripts/edge.py` installs no router behind a T2.

## Commands

| Command | Does |
|---|---|
| `status` | what runs, the settings below, version, clock |
| `logs` | the log of one part |
| `config` | changes `EDGE_TRANSLATE`, `EDGE_TRANSLATE_CATEGORIES`, `EDGE_BUFFER_SAMPLES`. Restart the part to use the new value. `EDGE_TRANSLATE` needs the translator and the data ports restarted |
| `restart` | restarts the router, the data ports or the translator |
| `update` | moves to a release tag that is signed, or back to the version before. When the new version does not start, the router goes back |

Nothing else is done: there is no shell. Behind a T2 the router obeys the T2 and the gateway, each only with its own certificate authority.

An update is refused when a file of the checkout was changed by hand. A router connected directly to a gateway takes an update only when you put the keys that may sign releases into `<POD_STATE_DIR>/allowed_signers`. A join file does this itself.

## The ports

The installers ask for two kinds of ports. Every port is checked: only 1024 to 65535, not one of the router itself or of NetBird, and not one that another program holds.

| Question | Setting | Meaning |
|---|---|---|
| Ports for sensors on the network | `UDP_INGRESS_PORT=50000,50010` | the router listens there for UDP from the sensor network. `none`: no such sensors |
| Ports on this machine | `EDGE_LOCAL_PORTS=udp:50020,aartos:54664` | for a program on the same machine. No other machine reaches them |

For a port on this machine a number is enough. The installer looks at it:

- It is free: the router listens there for UDP (`udp:`).
- An AARTOS program answers there: the router reads the data from it (`aartos:`). The installer looks for AARTOS on this machine itself and offers what it finds. In AARTOS, add an HTTP Server block with that port and connect the drone data to it.
- Another program holds it: the installer refuses it and says why. Its format needs a decoder first.

To name a program that does not run yet, write `aartos:54664`.

## What is translated here

The router recognises ASTERIX, CoT, NVG and JSON by their content, on any port. Finished tracks are on `<prefix>/<name>/…/tracks/v1`.

- Standalone: all of these and AARTOS. `EDGE_TRANSLATE_CATEGORIES` limits the ASTERIX categories, `EDGE_TRANSLATE=0` turns it off.
- Stack: only AARTOS, the gateway translates the rest. With `EDGE_TRANSLATE=1` also ASTERIX and CoT: see [08](08-translation-and-router-features.md).

What it does not recognise stays on `<prefix>/<name>/raw/udp/ingress`, unchanged.

## Read the data

On the same machine any Zenoh client reads it: endpoint `tcp/127.0.0.1:7448`, keys `<prefix>/<name>/**`. The [transformer](../transformer/README.md) can also send it straight to TAK or SitaWare (`direct.py`).

## Send it on

Give the address (`tls/router.example.org:7447`) when the installer asks. A stack always needs it. It needs a certificate, because data leaves the machine only encrypted:

- from a step-ca: its address, the SHA-256 of its root and a one-time token. The router renews the certificate itself;
- or three files in `<POD_STATE_DIR>/certs/efdi/` before you install: `<name>-cert.pem`, `<name>-key.pem`, `efdi-ca-root.pem`. Nobody renews these.

The other router must trust the same CA and allow this router's keys. A gateway does when the router is on its list of edge routers.

Only the router's own keys leave it. The other router can put no data in; only the command key comes down.

If the other side is not our gateway, answer `2`. With answer `1` the router waits for a gateway's approval and drops its data until then. A standalone router that sends to a gateway would show CoT and ASTERIX there twice.

## From standalone to the stack

Run the installer again and answer `1`.
