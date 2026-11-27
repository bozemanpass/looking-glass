#!/bin/bash
# Docker-based end-to-end harness. No real infrastructure or secrets involved.
#
#   test/run.sh setup   # generate keys, certs, users, config under test/.run
#   test/run.sh up      # build and start the bastion plus the fake site
#   test/run.sh check   # run the end-to-end checks
#   test/run.sh down    # stop and remove everything
#   test/run.sh all     # setup + up + check (+ down unless KEEP=1)
#
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
RUN="$HERE/.run"
ETC="$RUN/etc"
export LG_CONFIG_DIR="$ETC"
export TEST_RUN_DIR="$RUN"
LG="$ROOT/bin/lg"
DOMAIN=lg.test
PORT=8443
PASSWORD=testpassword
CURL=(curl -sS --cacert "$RUN/ca/ca.pem" --resolve "*:$PORT:127.0.0.1" --max-time 20)

compose() {
  docker compose -f "$ROOT/compose.yml" -f "$HERE/compose.test.yml" \
    --env-file "$ETC/generated/compose.env" --env-file "$RUN/test.env" "$@"
}

urldecode() { local d="${1//+/ }"; printf '%b' "${d//%/\\x}"; }
say()  { printf '\033[1;34m==> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32mPASS\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mFAIL\033[0m %s\n' "$*"; FAILED=1; }

do_setup() {
  say "building helper image"
  docker build -q -t looking-glass/netns "$ROOT/images/netns" >/dev/null
  wg() { docker run --rm -i --entrypoint wg looking-glass/netns "$@"; }

  rm -rf "$RUN"; mkdir -p "$ETC"/{wireguard,tls,ssh,secrets,media} "$RUN"/{ca,bmc-certs,ssh-keys}
  chmod 700 "$ETC/secrets"

  say "WireGuard keys (bastion side via 'lg wg init', as an operator would)"
  server_key=$(wg genkey);  server_pub=$(printf '%s' "$server_key"  | wg pubkey)
  "$LG" wg init lab --endpoint wg-server:51820 --address 10.98.0.2/24 \
    --allowed-ips 10.98.0.0/24,10.99.0.0/24 --public-key "$server_pub" >/dev/null
  bastion_pub=$("$LG" wg show lab | awk '/bastion public key:/ {print $4}')
  [ -n "$bastion_pub" ] || { echo "lg wg show did not print a public key" >&2; exit 1; }
  cat > "$RUN/test.env" <<ENV
TEST_RUN_DIR=$RUN
TEST_WG_SERVER_KEY=$server_key
TEST_WG_BASTION_PUBKEY=$bastion_pub
ENV

  say "TLS: private CA, wildcard cert for $DOMAIN, fake BMC cert"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 \
    -subj "/CN=looking-glass test CA" -keyout "$RUN/ca/ca.key" -out "$RUN/ca/ca.pem" 2>/dev/null
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -subj "/CN=*.$DOMAIN" -keyout "$ETC/tls/privkey.pem" -out "$RUN/ca/lg.csr" 2>/dev/null
  printf 'subjectAltName=DNS:%s,DNS:*.%s\n' "$DOMAIN" "$DOMAIN" > "$RUN/ca/lg.ext"
  openssl x509 -req -in "$RUN/ca/lg.csr" -CA "$RUN/ca/ca.pem" -CAkey "$RUN/ca/ca.key" -CAcreateserial \
    -days 30 -extfile "$RUN/ca/lg.ext" -out "$ETC/tls/fullchain.pem" 2>/dev/null
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 30 \
    -subj "/CN=fake-bmc" -keyout "$RUN/bmc-certs/bmc.key" -out "$RUN/bmc-certs/bmc.crt" 2>/dev/null
  chmod 644 "$RUN/bmc-certs/bmc.key"   # nginx in the container runs as a different uid

  say "SSH key for the shell container -> fake host"
  ssh-keygen -q -t ed25519 -N '' -C lg-test -f "$ETC/ssh/id_ed25519"
  cp "$ETC/ssh/id_ed25519.pub" "$RUN/ssh-keys/authorized_keys"
  chmod 700 "$ETC/ssh"

  say "secrets and users"
  "$LG" secrets init >/dev/null
  hash=$("$LG" hash-password --password "$PASSWORD")
  cat > "$ETC/users.yaml" <<USERS
users:
  admin:
    disabled: false
    displayname: Test Admin
    password: "$hash"
    email: admin@$DOMAIN
    groups: [admins]
USERS

  say "config.yaml"
  cat > "$ETC/config.yaml" <<CFG
domain: $DOMAIN
listen: 127.0.0.1:$PORT
auth:
  policy: one_factor      # WebAuthn cannot be driven from curl
wstunnel:
  enabled: true
  allowed_endpoints: [wg-server:51820]
sites:
  - name: lab
    description: Docker fake site
    wireguard: lab
    targets:
      - name: bmc1
        description: fake BMC
        host: 10.99.0.10
        web: {scheme: https, port: 443, insecure_skip_verify: true}
        ikvm: {user: ADMIN}
      - name: host1
        description: fake Linux host
        host: 10.99.0.11
        ssh: {user: lg}
CFG
  "$LG" check
  "$LG" render >/dev/null
  # The shell container runs as uid 1000 and needs to read the key.
  [ "$(id -u)" = 1000 ] || chmod 644 "$ETC/ssh/id_ed25519"
}

do_up() {
  say "compose up"
  compose up -d --build --quiet-pull
  say "waiting for services"
  for i in $(seq 1 30); do
    if "${CURL[@]}" -o /dev/null -w '%{http_code}' "https://auth.$DOMAIN:$PORT/api/health" 2>/dev/null | grep -q 200; then
      break
    fi
    sleep 1
  done
  compose ps
}

do_check() {
  FAILED=0
  set +e   # individual checks report their own failures
  JAR="$RUN/cookies.txt"; rm -f "$JAR"

  say "tunnel is up inside the bastion namespace"
  # A handshake only happens on traffic, and the tunnel may still be coming up: provoke and wait.
  if compose exec -T netns sh -c 'for i in $(seq 1 15); do ping -c1 -W2 10.99.0.10 >/dev/null 2>&1 && exit 0; sleep 1; done; exit 1'; then
    ok "ping fake BMC through tunnel"
  else
    fail "no connectivity through tunnel: $(compose exec -T netns wg show 2>&1 | head -5)"
  fi

  say "unauthenticated requests are redirected to the auth portal"
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://$DOMAIN:$PORT/")
  loc=$("${CURL[@]}" -o /dev/null -w '%{redirect_url}' "https://$DOMAIN:$PORT/")
  if [ "$code" = 302 ] && [[ "$loc" == https://auth.$DOMAIN:$PORT/* ]]; then ok "landing -> $loc"; else fail "landing: code=$code loc=$loc"; fi
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://bmc1.$DOMAIN:$PORT/")
  [ "$code" = 302 ] && ok "proxied target redirects (302)" || fail "proxied target without auth: $code"

  say "login (first factor)"
  code=$("${CURL[@]}" -c "$JAR" -o "$RUN/login.json" -w '%{http_code}' -H 'Content-Type: application/json' \
    -d "{\"username\":\"admin\",\"password\":\"$PASSWORD\",\"keepMeLoggedIn\":false}" \
    "https://auth.$DOMAIN:$PORT/api/firstfactor")
  [ "$code" = 200 ] && ok "firstfactor 200" || { fail "firstfactor: $code $(cat "$RUN/login.json")"; }

  say "authenticated access"
  body=$("${CURL[@]}" -b "$JAR" "https://$DOMAIN:$PORT/")
  grep -q 'bmc1' <<<"$body" && grep -q 'host1' <<<"$body" && ok "landing page lists targets" || fail "landing page content"
  body=$("${CURL[@]}" -b "$JAR" "https://bmc1.$DOMAIN:$PORT/")
  grep -q 'FAKE-BMC OK' <<<"$body" && ok "fake BMC reached through tunnel via reverse proxy" || fail "bmc1 proxy: $(head -c 200 <<<"$body")"
  body=$("${CURL[@]}" -b "$JAR" "https://bmc1.$DOMAIN:$PORT/whoami")
  # The concentrator masquerades, so the BMC sees the concentrator's LAN address.
  grep -q 'remote=10.99.0.2' <<<"$body" && ok "upstream sees the request arriving via the site concentrator ($body)" || fail "whoami: $body"
  body=$("${CURL[@]}" -b "$JAR" "https://term.$DOMAIN:$PORT/")
  grep -qi 'ttyd' <<<"$body" && ok "terminal page served" || fail "terminal page"

  say "ssh from the shell container to the fake host through the tunnel"
  out=$(compose exec -T shell ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new lg@10.99.0.11 hostname 2>/dev/null || true)
  [ "$out" = fake-host ] && ok "ssh works" || fail "ssh: $out"

  say "BMC console launcher (ipmi-connect)"
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://console.$DOMAIN:$PORT/")
  [ "$code" = 302 ] && ok "console page requires auth" || fail "console page without auth: $code"
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://kvm-bmc1.$DOMAIN:$PORT/")
  [ "$code" = 302 ] && ok "console proxy requires auth" || fail "console proxy without auth: $code"
  body=$("${CURL[@]}" -b "$JAR" "https://console.$DOMAIN:$PORT/?target=bmc1")
  grep -q 'name="name" value="bmc1"' <<<"$body" && grep -q 'stopped' <<<"$body" && ok "launcher lists bmc1 as stopped" || fail "launcher page: $(head -c 300 <<<"$body")"
  # The fake BMC is nginx, so ipmi-connect must fail cleanly and the launcher must report it.
  loc=$("${CURL[@]}" -b "$JAR" -o /dev/null -w '%{redirect_url}' -H 'Sec-Fetch-Site: same-origin' \
    --data-urlencode name=bmc1 --data-urlencode user=ADMIN --data-urlencode password=wrong \
    "https://console.$DOMAIN:$PORT/start")
  [[ "$loc" == *error=* ]] && ok "launch against non-BMC fails cleanly ($(urldecode "${loc#*error=}" | head -c 120))" || fail "launch redirect: $loc"
  body=$("${CURL[@]}" -b "$JAR" "https://console.$DOMAIN:$PORT/?target=bmc1")
  grep -q 'ipmi-connect log' <<<"$body" && ok "launcher shows the ipmi-connect log" || fail "no log shown"
  code=$("${CURL[@]}" -b "$JAR" -o /dev/null -w '%{http_code}' -H 'Sec-Fetch-Site: cross-site' --data-urlencode name=bmc1 "https://console.$DOMAIN:$PORT/stop")
  [ "$code" = 403 ] && ok "cross-site form post refused" || fail "cross-site post: $code"

  say "wstunnel endpoint is reachable without browser auth"
  prefix=$(cat "$ETC/secrets/wstunnel_path_prefix")
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://$DOMAIN:$PORT/$prefix/")
  [ "$code" != 302 ] && ok "wstunnel path not redirected to auth (code $code)" || fail "wstunnel path redirected"
  code=$("${CURL[@]}" -o /dev/null -w '%{http_code}' "https://$DOMAIN:$PORT/not-the-prefix/")
  [ "$code" = 302 ] && ok "other paths still require auth" || fail "unexpected code $code for random path"

  set -e
  echo
  if [ "$FAILED" = 0 ]; then say "ALL CHECKS PASSED"; else say "SOME CHECKS FAILED"; return 1; fi
}

do_down() {
  say "compose down"
  compose down -v --remove-orphans 2>/dev/null || true
}

case "${1:-all}" in
  setup) do_setup ;;
  up) do_up ;;
  check) do_check ;;
  down) do_down ;;
  logs) shift; compose logs "$@" ;;
  compose) shift; compose "$@" ;;
  all)
    do_setup; do_up
    rc=0; do_check || rc=$?
    [ "${KEEP:-0}" = 1 ] || do_down
    exit $rc ;;
  *) echo "usage: $0 {setup|up|check|down|logs|compose|all}" >&2; exit 2 ;;
esac
