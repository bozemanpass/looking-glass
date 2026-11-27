#!/bin/bash
# Install or upgrade looking-glass on a clean Debian 12+ or Ubuntu 24.04+ host.
# Idempotent: safe to re-run. Installs to /opt/looking-glass, config in /etc/looking-glass.
#
#   sudo ./install.sh [--no-docker-repo] [--no-start]
#
set -euo pipefail

INSTALL_DIR=/opt/looking-glass
CONFIG_DIR=/etc/looking-glass
USE_DOCKER_REPO=1
START=1
for a in "$@"; do
  case "$a" in
    --no-docker-repo) USE_DOCKER_REPO=0 ;;   # use the distro's docker packages instead
    --no-start) START=0 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "unknown option $a" >&2; exit 2 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
SRC=$(cd "$(dirname "$0")" && pwd)

. /etc/os-release
case "$ID" in
  debian|ubuntu) ;;
  *) echo "unsupported distribution: $ID" >&2; exit 1 ;;
esac

echo "==> packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends ca-certificates curl gnupg python3 python3-yaml python3-jinja2 wireguard-tools openssl

if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  if [ "$USE_DOCKER_REPO" = 1 ]; then
    echo "==> docker (from download.docker.com)"
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" \
      > /etc/apt/sources.list.d/docker.list
    apt-get update -q
    apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
  else
    echo "==> docker (distro packages)"
    apt-get install -y -q docker.io docker-compose-v2
  fi
fi
systemctl enable --now docker

echo "==> files -> $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
rsync_opts=(-a --delete --exclude .git --exclude 'test/.run' --exclude '__pycache__')
if command -v rsync >/dev/null; then
  rsync "${rsync_opts[@]}" "$SRC/" "$INSTALL_DIR/"
else
  rm -rf "$INSTALL_DIR".new; mkdir -p "$INSTALL_DIR".new
  (cd "$SRC" && tar --exclude=.git --exclude=test/.run --exclude=__pycache__ -cf - .) | tar -xf - -C "$INSTALL_DIR".new
  rm -rf "$INSTALL_DIR"; mv "$INSTALL_DIR".new "$INSTALL_DIR"
fi
ln -sfn "$INSTALL_DIR/bin/lg" /usr/local/bin/lg

echo "==> configuration skeleton in $CONFIG_DIR"
install -d -m 0750 "$CONFIG_DIR" "$CONFIG_DIR/wireguard" "$CONFIG_DIR/tls" "$CONFIG_DIR/ssh" "$CONFIG_DIR/media" "$CONFIG_DIR/generated"
install -d -m 0700 "$CONFIG_DIR/secrets"
chown 1000:1000 "$CONFIG_DIR/ssh" "$CONFIG_DIR/media"   # the shell/console containers' user
for f in config.yaml users.yaml; do
  [ -e "$CONFIG_DIR/$f" ] || install -m 0640 "$SRC/etc/looking-glass/$f.example" "$CONFIG_DIR/$f"
done
install -m 0600 "$SRC/etc/looking-glass/wireguard/site1.conf.example" "$CONFIG_DIR/wireguard/site1.conf.example"
lg secrets init >/dev/null

echo "==> container images"
(cd "$INSTALL_DIR" && docker compose build -q && docker compose pull -q --ignore-buildable) || echo "WARNING: image build/pull failed; retry with: cd $INSTALL_DIR && docker compose build && docker compose pull"

echo "==> systemd unit"
install -m 0644 "$SRC/systemd/looking-glass.service" /etc/systemd/system/looking-glass.service
systemctl daemon-reload
systemctl enable looking-glass.service >/dev/null

echo
if lg check >/dev/null 2>&1; then
  if [ "$START" = 1 ]; then
    echo "==> starting"
    systemctl restart looking-glass.service
  fi
  echo "looking-glass installed and configured."
else
  echo "looking-glass installed. Configuration is incomplete; finish it, then run:"
  echo "    lg check && systemctl start looking-glass"
  echo
  lg check || true
fi
