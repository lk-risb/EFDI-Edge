# zenoh 1.10.2-pq-crl-acl-3: the ONE router image of EFDI (swarm, RouterIN, RouterOUT, the gateway and the edges; registry name
# efdi-zenoh-router, tag 1.10.2-pq-crl-acl-3 = upstream 1.10.2 + post-quantum key exchange + CRL check + stricter deny rules).
# zenohd 1.10.2 on Debian 13, built from the upstream tag plus patches/: the rustls aws-lc-rs provider, so every TLS and QUIC
# link offers hybrid post-quantum key exchange (X25519MLKEM768, SecP256r1MLKEM768) and still falls back to X25519 with a stock zenohd
# (Edge 1.9.0 and the peers' routers); the TLS/QUIC accept loops no longer pause on one failed handshake; and
# `transport.link.tls.revocation_list` (a PEM file of CRLs) refuses a revoked certificate (leaf or node CA) on every TLS and QUIC link,
# listen and connect (zenohd-revocation-1.10.2.patch; an issuer without a CRL in the file is accepted).
# A deny rule also stops a put, delete, reply or liveliness token whose key only overlaps it (`a/*/c` against a deny on `a/b/**`):
# zenohd-acl-deny-overlap-1.10.2.patch. Upstream lets it through, so a wildcard put reached keys the sender may not write.
# A dial or an accept that runs out of time (open_timeout, accept_timeout) after its sender started and before its reader did now closes the
# link (upstream-2829). Without it the link stays open and sends keepalives, nobody reads it, and the peer refuses every new dial
# (MAX_LINKS) until one side restarts.
# An admin query (`@/<zid>/router/**`) no longer holds the lock of the routing tables while it replies (upstream-2619). Without it a declaration at
# the same moment stops the router for good: it listens, but serves no link and accepts no session.
# The tag's toolchain is used (rust-toolchain.toml: 1.97.1); cargo runs one job per CPU (router VMs build it on the VM: 4 GB, not measured lower).
# The storage_manager plugin is built in the same cargo run (a plugin loads only
# when its rustc, zenoh version and features match zenohd's) and sits in /usr/lib (= /lib, in the gateway's search_dirs); the swarm
# and border routers keep plugins off. The gateway's optional MQTT plugin is the upstream glibc release zip (scripts/install-mqtt-plugin.sh).
# Runs as uid 10001: key files must be readable by it. No nc in the image: probe a port with bash (</dev/tcp/127.0.0.1/<port>).
# Set EFDI_ZENOH_KX_PQ_ONLY=true only when every peer of this router runs a patched zenohd: it refuses classical peers on every link.
# The source is the GitHub tag archive, pinned by SHA-256 (its tree is the one of commit cc839802639e3b7ebea50990f7a819fe8990b0fe).
# Byte-identical copies: EFDI-RouterIN and EFDI-RouterOUT docker/zenoh/, EFDI-Gateway and EFDI-Edge compose/zenoh-router/.
FROM rust:1.97.1-slim-trixie@sha256:8e8cf8f7fd54a2d23d5a743b3a03f56e26b6c774276c33fa0595111704ebb15c AS build
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git && rm -rf /var/lib/apt/lists/*
ARG ZENOH_TAG=1.10.2
ARG ZENOH_SHA256=45515fb64f6aaa0080521d2ea31362f13fc81302ce4f490659c5c3af84e45bd5
RUN curl -fsSL --proto '=https' -o /tmp/zenoh.tar.gz "https://github.com/eclipse-zenoh/zenoh/archive/refs/tags/${ZENOH_TAG}.tar.gz" \
 && echo "${ZENOH_SHA256}  /tmp/zenoh.tar.gz" | sha256sum -c - \
 && mkdir /src && tar -xzf /tmp/zenoh.tar.gz -C /src --strip-components=1
COPY patches/ /patches/
# "|| exit 1": without it a patch that no longer applies is skipped and the image builds without it
RUN cd /src && for p in /patches/*.patch; do git apply "$p" || exit 1; done \
 && cargo build --release --locked -p zenohd -p zenoh-plugin-storage-manager && ./target/release/zenohd --version \
 && test -f target/release/libzenoh_plugin_storage_manager.so
# The lock file patch brings rustls 0.23.47 and rustls-webpki 0.103.17 (RUSTSEC-2026-0349 and -0382). From 0.23.46 on, a zenoh that reads and writes
# one TLS connection at the same time crashes on ordinary traffic (goatcore GHSA-g8qm-wc43-r83h): the split stream of upstream-2910 must be there.
RUN grep -q 'WriteHalf<TlsStream' /src/io/zenoh-links/zenoh-link-tls/src/unicast.rs

FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* && useradd --system --uid 10001 --no-create-home zenoh
COPY --from=build /src/target/release/zenohd /usr/local/bin/zenohd
COPY --from=build /src/target/release/libzenoh_plugin_storage_manager.so /usr/lib/
USER 10001
ENTRYPOINT ["/usr/local/bin/zenohd"]
