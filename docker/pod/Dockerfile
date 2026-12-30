# EFDI-Edge "pod" image: a Debian 13 userland (amd64 or arm64) that runs the unchanged Edge scripts with the Zenoh router as the
# native zenohd binary (no Docker inside). Built for a Teltonika RUTC50, where the one container runs with --network host and
# the repo and its state live on a volume mounted at /home/efdi. See docs/05-edge-hardware.md.
#
# The architecture comes from dpkg, so the classic `docker build` (no BuildKit, as on RutOS) works too:
#   docker build -t efdi-edge-pod:1.9.0 docker/pod
#   tar -C docker/pod -c . | ssh root@<router> 'docker build --network host -t efdi-edge-pod:1.9.0 -'     (build on the router itself)
# On a RutOS router the build needs --network host: on Docker's default bridge network apt cannot resolve deb.debian.org there.
FROM debian:13@sha256:913f6706df59a68922d1dd08f78c2476560a8d367897200a6005b00e5f67c2d5

# After FROM, so it applies inside the stage (an ARG before FROM does not).
ARG DEBIAN_FRONTEND=noninteractive
ARG ZENOH_VERSION=1.9.0
ARG ZENOH_SHA256_AMD64=f18081184b089e79e605f2c0cb3f7790fbf101ae94942988f716e19e1810a46e
ARG ZENOH_SHA256_ARM64=34e24153dcf69e18f407eb1d2921226a273960cfaa03cefceb452d16434341e7
ARG STEP_VERSION=0.30.2
ARG STEP_SHA256_AMD64=abf5ffe9a39c01c7b4e777d50a96f30f33f5bd8eeafa2dfeef22b8a4abeee14a
ARG STEP_SHA256_ARM64=7d66fa62949d64142b053db1c86ee29037088919cd329ac7966b15b09e914230
ARG GITLEAKS_VERSION=8.30.1
ARG GITLEAKS_SHA256_AMD64=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
ARG GITLEAKS_SHA256_ARM64=e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        bash sudo git curl ca-certificates python3 python3-venv python3-pip gettext-base openssl \
        netcat-openbsd iproute2 procps unzip shellcheck \
 && rm -rf /var/lib/apt/lists/*

# zenohd and its two plugins (storage_manager, rest), the same release the Docker image of the router is built from; step (asks for the first
# certificate) and gitleaks (the secret scan in health.sh), each checked against a pinned sha256.
RUN set -eu; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
        amd64) zarch=x86_64; zsha="$ZENOH_SHA256_AMD64"; sarch=amd64; ssha="$STEP_SHA256_AMD64"; garch=x64; gsha="$GITLEAKS_SHA256_AMD64" ;; \
        arm64) zarch=aarch64; zsha="$ZENOH_SHA256_ARM64"; sarch=arm64; ssha="$STEP_SHA256_ARM64"; garch=arm64; gsha="$GITLEAKS_SHA256_ARM64" ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    cd /tmp; \
    curl -fsSL -o zenoh.zip "https://github.com/eclipse-zenoh/zenoh/releases/download/${ZENOH_VERSION}/zenoh-${ZENOH_VERSION}-${zarch}-unknown-linux-gnu-standalone.zip"; \
    echo "${zsha}  zenoh.zip" | sha256sum -c -; \
    mkdir -p /opt/zenoh/plugins; \
    unzip -q zenoh.zip -d /tmp/zenoh; \
    install -m 755 /tmp/zenoh/zenohd /opt/zenoh/zenohd; \
    install -m 644 /tmp/zenoh/*.so /opt/zenoh/plugins/; \
    curl -fsSL -o step.tgz "https://github.com/smallstep/cli/releases/download/v${STEP_VERSION}/step_linux_${STEP_VERSION}_${sarch}.tar.gz"; \
    echo "${ssha}  step.tgz" | sha256sum -c -; \
    tar -xzf step.tgz -C /tmp; \
    install -m 755 "/tmp/step_${STEP_VERSION}/bin/step" /usr/local/bin/step; \
    curl -fsSL -o gitleaks.tgz "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${garch}.tar.gz"; \
    echo "${gsha}  gitleaks.tgz" | sha256sum -c -; \
    mkdir -p /tmp/gitleaks; tar -xzf gitleaks.tgz -C /tmp/gitleaks gitleaks; \
    install -m 755 /tmp/gitleaks/gitleaks /usr/local/bin/gitleaks; \
    rm -rf /tmp/*

RUN useradd -m -s /bin/bash efdi \
 && echo "efdi ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/efdi \
 && chmod 440 /etc/sudoers.d/efdi

COPY entrypoint.sh /usr/local/bin/pod-entrypoint
RUN chmod 755 /usr/local/bin/pod-entrypoint

ENV EFDI_ZENOH_MODE=native
USER efdi
WORKDIR /home/efdi
ENTRYPOINT ["/usr/local/bin/pod-entrypoint"]
