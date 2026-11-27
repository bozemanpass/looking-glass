#!/bin/sh
# A site's WireGuard concentrator: terminates the bastion's tunnel and NATs into the site LAN.
set -eu
: "${WG_SERVER_KEY:?}" "${WG_PEER_PUBKEY:?}"
cat > /etc/wireguard/wg0.conf <<CONF
[Interface]
PrivateKey = ${WG_SERVER_KEY}
Address = 10.98.0.1/24
ListenPort = 51820
PostUp = iptables -t nat -A POSTROUTING -s 10.98.0.0/24 ! -o wg0 -j MASQUERADE
PostDown = iptables -t nat -D POSTROUTING -s 10.98.0.0/24 ! -o wg0 -j MASQUERADE

[Peer]
PublicKey = ${WG_PEER_PUBKEY}
AllowedIPs = 10.98.0.2/32
CONF
chmod 600 /etc/wireguard/wg0.conf
wg-quick up wg0
wg show
trap 'wg-quick down wg0; exit 0' TERM INT
while :; do sleep 3600 & wait $!; done
