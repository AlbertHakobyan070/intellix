#!/bin/sh
# Renders the fixed squid.conf with DSA_EGRESS_DNS (M4a §9, default "1.1.1.1 9.9.9.9") and runs Squid in the foreground as PID 1,
# so that the SIGHUP sandboxd sends through the Engine API (POST /containers/<id>/kill?signal=SIGHUP) is `squid -k reconfigure`.
set -eu
dns="${DSA_EGRESS_DNS:-1.1.1.1 9.9.9.9}"
case "$dns" in
  *[!0-9a-fA-F.: ]*) echo "DSA_EGRESS_DNS holds an invalid character" >&2; exit 64 ;;
esac
sed "s|^dns_nameservers .*|dns_nameservers ${dns}|" /etc/squid/squid.conf > /run/squid/squid.rendered.conf
squid -k parse -f /run/squid/squid.rendered.conf
exec squid -N -f /run/squid/squid.rendered.conf
