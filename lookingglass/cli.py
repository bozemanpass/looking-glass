"""The `lg` command line."""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, check_wireguard, load
from .render import render_all

DEFAULT_CONFIG_DIR = Path(os.environ.get("LG_CONFIG_DIR", "/etc/looking-glass"))

SECRET_FILES = {
    # name -> (bytes of entropy, encoding)
    "authelia_jwt_secret": 48,
    "authelia_session_secret": 48,
    "authelia_storage_encryption_key": 48,
    "wstunnel_path_prefix": 24,
}


def _die(msg: str, code: int = 2):
    print(f"lg: {msg}", file=sys.stderr)
    sys.exit(code)


def cmd_check(args) -> int:
    try:
        cfg = load(args.config_dir)
    except ConfigError as e:
        _die(str(e))
    problems = check_wireguard(cfg)
    for rel in (cfg.tls.cert, cfg.tls.key, cfg.auth.users_file):
        if not cfg.resolve(rel).is_file():
            problems.append(f"missing file: {cfg.resolve(rel)}")
    for name in SECRET_FILES:
        if name.startswith("wstunnel") and not cfg.wstunnel.enabled:
            continue
        if not (cfg.config_dir / "secrets" / name).is_file():
            problems.append(f"missing secret: secrets/{name} (run 'lg secrets init')")
    n_targets = sum(1 for _ in cfg.all_targets())
    print(f"domain: {cfg.domain}")
    print(f"sites: {len(cfg.sites)}, targets: {n_targets}, auth policy: {cfg.auth.policy}")
    for p in problems:
        print(f"PROBLEM: {p}")
    return 1 if problems else 0


def cmd_render(args) -> int:
    try:
        cfg = load(args.config_dir)
    except ConfigError as e:
        _die(str(e))
    problems = check_wireguard(cfg)
    if problems and not args.force:
        for p in problems:
            print(f"PROBLEM: {p}", file=sys.stderr)
        _die("refusing to render with problems (use --force to override)")
    out = args.output or (cfg.config_dir / "generated")
    try:
        written = render_all(cfg, out)
    except FileNotFoundError as e:
        _die(str(e))
    for p in written:
        print(p)
    return 0


def cmd_secrets_init(args) -> int:
    sdir = args.config_dir / "secrets"
    sdir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(sdir, 0o700)
    for name, nbytes in SECRET_FILES.items():
        p = sdir / name
        if p.exists() and not args.rotate:
            print(f"keep   {p}")
            continue
        p.write_text(secrets.token_urlsafe(nbytes) + "\n")
        os.chmod(p, 0o600)
        print(f"wrote  {p}")
    return 0


# ----------------------------------------------------------------------
# WireGuard provisioning: the private key is generated here and never leaves.

WG_IMAGE = os.environ.get("LG_NETNS_IMAGE", "looking-glass/netns")


def _wg(*wg_args: str, stdin: str = "") -> str:
    """Run wireguard-tools' `wg`, natively if installed, else from the netns image."""
    if shutil.which("wg"):
        cmd = ["wg", *wg_args]
    elif shutil.which("docker"):
        cmd = ["docker", "run", "--rm", "-i", "--entrypoint", "wg", WG_IMAGE, *wg_args]
    else:
        _die("need either wireguard-tools (wg) or docker to generate keys")
    res = subprocess.run(cmd, input=stdin, capture_output=True, text=True)
    if res.returncode != 0:
        _die(f"{' '.join(cmd[:3])} failed: {res.stderr.strip()}")
    return res.stdout.strip()


def _wg_conf_path(args, site: str) -> Path:
    from .config import NAME_RE

    if not NAME_RE.match(site):
        _die(f"site name '{site}' must be a lowercase DNS label")
    return args.config_dir / "wireguard" / f"{site}.conf"


def _read_conf_value(path: Path, section: str, key: str) -> str | None:
    cur = None
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("["):
            cur = line.strip("[]").lower()
        elif "=" in line and cur == section.lower():
            k, v = (x.strip() for x in line.split("=", 1))
            if k.lower() == key.lower():
                return v
    return None


def _print_peer_instructions(site: str, conf: Path):
    priv = _read_conf_value(conf, "Interface", "PrivateKey")
    pub = _wg("pubkey", stdin=priv + "\n") if priv else "?"
    address = _read_conf_value(conf, "Interface", "Address") or "?"
    psk = _read_conf_value(conf, "Peer", "PresharedKey")
    peer_pub = _read_conf_value(conf, "Peer", "PublicKey") or "REPLACE_ME"
    ip = address.split("/", 1)[0]
    print(f"site:               {site}")
    print(f"bastion public key: {pub}")
    print(f"bastion tunnel IP:  {address}")
    if peer_pub == "REPLACE_ME":
        print("peer public key:    NOT SET (run: lg wg peer %s --public-key <router's key>)" % site)
    print()
    print("Add the bastion as a peer on the site's WireGuard endpoint.")
    print()
    print("  RouterOS 7 (replace wg0 with your interface):")
    psk_ros = f' preshared-key="{psk}"' if psk else ""
    print(f'    /interface/wireguard/peers/add interface=wg0 public-key="{pub}" '
          f'allowed-address={ip}/32{psk_ros} comment="looking-glass {site}"')
    print()
    print("  Linux wg-quick:")
    print("    [Peer]")
    print(f"    # looking-glass {site}")
    print(f"    PublicKey = {pub}")
    if psk:
        print(f"    PresharedKey = {psk}")
    print(f"    AllowedIPs = {ip}/32")


def cmd_wg_init(args) -> int:
    conf = _wg_conf_path(args, args.site)
    if conf.exists() and not args.force:
        _die(f"{conf} exists; use --force to replace it (this discards the current private key)")
    try:
        iface = ipaddress.ip_interface(args.address)
    except ValueError as e:
        _die(f"--address: {e}")
    if ":" not in args.endpoint:
        _die("--endpoint must be host:port")
    allowed = [a.strip() for a in args.allowed_ips.split(",")] if args.allowed_ips else []
    for a in allowed:
        try:
            ipaddress.ip_network(a, strict=False)
        except ValueError as e:
            _die(f"--allowed-ips: {e}")
    if not allowed:
        allowed = [str(iface.network)]
    peer_pub = args.public_key or "REPLACE_ME"
    if peer_pub != "REPLACE_ME" and not re.fullmatch(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=", peer_pub):
        _die("--public-key does not look like a WireGuard public key")

    priv = _wg("genkey")
    psk = _wg("genpsk") if args.preshared else None
    today = datetime.date.today().isoformat()
    lines = [
        f"# looking-glass tunnel for site '{args.site}'. Private key generated on this host {today};",
        "# it must never be copied elsewhere. Managed with: lg wg ...",
        "[Interface]",
        f"PrivateKey = {priv}",
        f"Address = {iface.with_prefixlen}",
    ]
    if args.listen_port:
        lines.append(f"ListenPort = {args.listen_port}")
    lines += [
        "",
        "[Peer]",
        f"PublicKey = {peer_pub}",
    ]
    if psk:
        lines.append(f"PresharedKey = {psk}")
    lines += [
        f"Endpoint = {args.endpoint}",
        f"AllowedIPs = {', '.join(allowed)}",
        f"PersistentKeepalive = {args.keepalive}",
        "",
    ]
    conf.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    tmp = conf.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    tmp.write_text("\n".join(lines))
    os.chmod(tmp, 0o600)
    tmp.replace(conf)
    print(f"wrote {conf}")
    print()
    _print_peer_instructions(args.site, conf)
    return 0


def cmd_wg_peer(args) -> int:
    conf = _wg_conf_path(args, args.site)
    if not conf.is_file():
        _die(f"{conf} not found; run 'lg wg init {args.site} ...' first")
    if not re.fullmatch(r"[A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]=", args.public_key):
        _die("--public-key does not look like a WireGuard public key")
    text = conf.read_text()
    new, n = re.subn(r"(?m)^(\s*PublicKey\s*=\s*).*$", lambda m: m.group(1) + args.public_key, text, count=1)
    if n == 0:
        _die(f"{conf}: no PublicKey line in [Peer]")
    conf.write_text(new)
    os.chmod(conf, 0o600)
    print(f"updated peer public key in {conf}")
    print("The tunnel holder re-reads this file within a minute; or: systemctl restart looking-glass")
    return 0


def cmd_wg_show(args) -> int:
    conf = _wg_conf_path(args, args.site)
    if not conf.is_file():
        _die(f"{conf} not found")
    _print_peer_instructions(args.site, conf)
    return 0


def cmd_hash_password(args) -> int:
    """Produce an argon2id hash with Authelia's own tool (via the pinned container image)."""
    image = os.environ.get("LG_AUTHELIA_IMAGE", "authelia/authelia:4.38")
    pw = args.password
    if pw is None:
        import getpass

        pw = getpass.getpass("Password: ")
        if getpass.getpass("Again: ") != pw:
            _die("passwords do not match")
    cmd = ["docker", "run", "--rm", image, "authelia", "crypto", "hash", "generate", "argon2", "--password", pw]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        _die(f"authelia hash failed: {res.stderr.strip()}")
    for line in res.stdout.splitlines():
        if line.startswith("Digest:"):
            print(line.split(":", 1)[1].strip())
            return 0
    _die(f"unexpected output: {res.stdout}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="lg", description="looking-glass bastion management")
    ap.add_argument("--version", action="version", version=f"lg {__version__}")
    ap.add_argument(
        "-c", "--config-dir", type=Path, default=DEFAULT_CONFIG_DIR,
        help=f"configuration directory (default: {DEFAULT_CONFIG_DIR}, or $LG_CONFIG_DIR)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("check", help="validate the configuration")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("render", help="generate Caddy/Authelia/compose files")
    p.add_argument("-o", "--output", type=Path, help="output directory (default: <config>/generated)")
    p.add_argument("--force", action="store_true", help="render even if checks fail")
    p.set_defaults(func=cmd_render)

    ps = sub.add_parser("secrets", help="manage generated secrets").add_subparsers(dest="scmd", required=True)
    p = ps.add_parser("init", help="create any missing secrets")
    p.add_argument("--rotate", action="store_true", help="replace existing secrets (invalidates sessions)")
    p.set_defaults(func=cmd_secrets_init)

    pw = sub.add_parser("wg", help="provision WireGuard tunnels (keys never leave this host)").add_subparsers(dest="wcmd", required=True)
    p = pw.add_parser("init", help="generate a keypair and write wireguard/<site>.conf")
    p.add_argument("site", help="site name (becomes the interface name)")
    p.add_argument("--endpoint", required=True, help="site WireGuard endpoint, host:port")
    p.add_argument("--address", required=True, help="bastion's tunnel address, e.g. 10.200.0.2/24")
    p.add_argument("--allowed-ips", help="comma-separated site ranges routed into the tunnel (default: the address's network)")
    p.add_argument("--public-key", help="the site endpoint's public key (can be set later with 'lg wg peer')")
    p.add_argument("--preshared", action="store_true", help="also generate a preshared key")
    p.add_argument("--keepalive", type=int, default=25, help="PersistentKeepalive seconds (default 25)")
    p.add_argument("--listen-port", type=int, help="fixed local ListenPort (default: random)")
    p.add_argument("--force", action="store_true", help="replace an existing file and its private key")
    p.set_defaults(func=cmd_wg_init)
    p = pw.add_parser("peer", help="set the site endpoint's public key in an existing tunnel file")
    p.add_argument("site")
    p.add_argument("--public-key", required=True)
    p.set_defaults(func=cmd_wg_peer)
    p = pw.add_parser("show", help="print the bastion's public key and the peer snippet for the router")
    p.add_argument("site")
    p.set_defaults(func=cmd_wg_show)

    p = sub.add_parser("hash-password", help="hash a password for users.yaml")
    p.add_argument("--password", help="password (prompted if omitted)")
    p.set_defaults(func=cmd_hash_password)

    args = ap.parse_args(argv)
    return args.func(args)
