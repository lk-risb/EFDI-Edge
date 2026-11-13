#!/bin/sh
# Join NetBird once, with the setup key written beside this script, then remove the key. Does nothing without a key or when already joined.
set -eu
KEY=/root/.netbird-setup-key
[ -s "$KEY" ] || exit 0
# cloud-init keeps its own copy of the whole seed, and the Debian installer keeps every preseed answer in its debconf log (the key is in both):
# remove those copies too, whatever happens below.
scrub() { rm -f "$KEY" /var/lib/cloud/instances/*/user-data.txt* /var/lib/cloud/instances/*/cloud-config.txt /var/lib/cloud/instances/*/vendor-cloud-config.txt /var/lib/cloud/instances/*/scripts/* /var/lib/cloud/instances/*/obj.pkl /var/lib/cloud/instance/obj.pkl /run/cloud-init/combined-cloud-config.json /run/cloud-init/instance-data*.json /var/log/installer/cdebconf/questions.dat /var/log/installer/cdebconf/templates.dat 2>/dev/null || true; }
trap scrub EXIT
if ip -4 -o addr show wt0 >/dev/null 2>&1; then exit 0; fi
install -d -m 0755 /usr/share/keyrings
curl -fsSL https://pkgs.netbird.io/debian/public.key -o /usr/share/keyrings/netbird-archive-keyring.asc
echo "deb [signed-by=/usr/share/keyrings/netbird-archive-keyring.asc] https://pkgs.netbird.io/debian stable main" > /etc/apt/sources.list.d/netbird.list
timeout 300 sh -c "apt-get update -qq && apt-get install -y -qq netbird"
timeout 120 netbird up --hostname "@HOSTNAME@" --management-url "@NETBIRD_URL@" --setup-key-file "$KEY" >/dev/null
