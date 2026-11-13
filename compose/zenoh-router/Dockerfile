# Upstream router, same zenohd as the pinned digest; only the Alpine packages are brought up to date at build time
# (the upstream tag is not rebuilt when a base-image CVE is fixed). The router binary and its config path are unchanged.
FROM eclipse/zenoh:1.9.0@sha256:157965d71e0bfd0a044d76a985ff0e5c306ad3968929168fb9678cd2a7fec23f
RUN apk upgrade --no-cache
