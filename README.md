# looking-glass

A browser-reachable bastion for administering infrastructure that lives behind
WireGuard VPNs, from networks where WireGuard itself cannot be used (in-flight
Wi-Fi, captive portals, corporate egress that only allows HTTPS).

The bastion brings up the VPN tunnels itself and exposes a single HTTPS port.
Behind a WebAuthn-protected login you get:

| Function                              | How                                                     | Status      |
| ------------------------------------- | ------------------------------------------------------- | ----------- |
| Web interfaces behind the VPN (BMCs, routers) | Reverse proxy, one hostname per target            | working     |
| SSH to Linux hosts and routers        | Browser terminal (ttyd + tmux) running ssh on the bastion | working   |
| Your own WireGuard client over HTTPS  | wstunnel on the same port, secret path, destination allow-list | working |
| BMC consoles without Java (Supermicro/ATEN, Dell/Avocent) | [ipmi-connect](https://github.com/mhamzahkhan/ipmi-connect) built from your repo/ref, one instance per console started on demand | working |
| WinBox, stubborn web UIs              | Headless desktop streamed to the browser                | planned     |
| Break-glass SSH keys held in RAM      | Per-login ssh-agent fed from the browser                | planned     |
| SSH certificate authority             | Short-lived certs after WebAuthn                        | planned     |

The project contains nothing specific to any real installation. Everything about
your sites lives in `/etc/looking-glass`, which is never part of this repository.

See [docs/architecture.md](docs/architecture.md) for the design and the reasoning
behind it.

## Layout

```
install.sh              idempotent installer for Debian 12+ / Ubuntu 24.04+
compose.yml             the service stack (Docker Compose)
images/                 the containers built locally (netns holder, shell, console)
lookingglass/           the `lg` tool: config schema, validation, file generation
bin/lg                  entry point
etc/looking-glass/      example configuration files
systemd/                service unit
test/                   Docker end-to-end harness with a fake site
docs/                   design notes
```

## Install

On a clean VM, as root:

```
git clone <this repo> looking-glass
cd looking-glass
./install.sh
```

This installs Docker (from download.docker.com unless `--no-docker-repo`),
copies the project to `/opt/looking-glass`, creates `/etc/looking-glass` with
example files, generates secrets, builds the images and installs a systemd
unit. It then tells you what is still missing. Fill in:

1. `/etc/looking-glass/config.yaml` from the example: your domain, sites and targets.
2. One tunnel per site. Generate the bastion's key on the bastion and add the
   printed peer to the site's WireGuard endpoint (RouterOS and wg-quick snippets
   are printed):
   ```
   lg wg init site1 --endpoint vpn.example.com:51820 --address 10.200.0.2/24 \
       --allowed-ips 10.0.0.0/16 --public-key <endpoint's public key>
   ```
   The private key is written to `/etc/looking-glass/wireguard/site1.conf` and
   never leaves the host. Hand-written wg-quick files work too.
3. `/etc/looking-glass/tls/fullchain.pem` and `privkey.pem`: a wildcard certificate
   for `*.<domain>` and `<domain>`. Use DNS-01 so target hostnames never appear
   in public certificate-transparency logs. Any ACME client works; reload with
   `systemctl reload looking-glass` from its deploy hook.
4. `/etc/looking-glass/users.yaml`: at least one user, hash made with `lg hash-password`.
5. DNS: `<domain>` and `*.<domain>` pointing at the bastion.

Then:

```
lg check
systemctl start looking-glass
```

Visit `https://<domain>/`, log in, and register your hardware token under
Account before setting `auth.policy` to `two_factor` (the default) if you had
lowered it.

Re-run `install.sh` to upgrade. Re-run `lg render && systemctl reload looking-glass`
after changing the configuration.

## The `lg` tool

```
lg check                 validate config, WireGuard files, certificates, secrets
lg render                write generated/ (Caddyfile, Authelia config, landing page, compose env)
lg secrets init          create missing secrets (--rotate to replace)
lg hash-password         argon2id hash for users.yaml
lg wg init <site> ...    generate a keypair here, write wireguard/<site>.conf, print the peer snippet
lg wg peer <site> --public-key K   set the endpoint's key later
lg wg show <site>        print the bastion's public key and peer snippet again
```

Tunnel files are re-read by the running stack within about twenty seconds, so
adding a site or fixing a key needs no restart (a `REPLACE_ME` placeholder is
skipped until filled in).

`lg` uses `/etc/looking-glass` or `$LG_CONFIG_DIR` or `-c <dir>`.

## Test harness

Needs Docker with Compose v2 and a kernel with WireGuard (any modern distro, WSL2 included).

```
test/run.sh all          # setup, start, check, tear down
KEEP=1 test/run.sh all   # leave it running to poke at
test/run.sh check        # re-run checks against a running harness
test/run.sh down
```

The harness builds a fake site (a WireGuard concentrator, an HTTPS "BMC", an SSH
host) on an isolated Docker network, configures the bastion to tunnel to it,
and checks from the outside: unauthenticated requests redirect to the portal,
login works, the landing page lists targets, the fake BMC is reachable through
the tunnel via the reverse proxy, the browser terminal is served, ssh from the
shell container reaches the fake host, and the wstunnel path bypasses browser
auth while everything else does not. All keys, certificates and passwords are
generated under `test/.run` on each run.

The bastion is reachable at `https://lg.test:8443` with the harness running;
add `lg.test`, `auth.lg.test`, `term.lg.test` and `bmc1.lg.test` to your hosts
file and trust `test/.run/ca/ca.pem` to use it from a browser. User `admin`,
password `testpassword`.

## BMC consoles

Targets with an `ikvm:` entry get a KVM button. It opens `console.<domain>`,
where you enter the BMC credentials; the bastion starts an ipmi-connect process
for that BMC inside the VPN namespace and redirects you to
`kvm-<target>.<domain>`, the console itself. Stop it from the same page when
done (the BMC session is logged out cleanly). The BMC password goes only to that
process's environment and is never stored or logged.

ipmi-connect is compiled from the repository and ref named under `console:` in
`config.yaml`, so a fork with site-specific fixes is a one-line change. Files
placed in `/etc/looking-glass/media` are visible to the console for virtual
media, which is far quicker than uploading an ISO over a slow link.

## Running it on a workstation (WSL2 included)

Nothing here needs a dedicated VM. The stack runs anywhere Docker runs with a
WireGuard-capable kernel, and WSL2's kernel qualifies; the test harness is
developed on WSL2. For trying it against machines on your own LAN:

1. Install Docker in the WSL2 distro and run `install.sh`, or skip the installer
   and use the repository checkout directly with `LG_CONFIG_DIR` pointing at a
   config directory and `docker compose --env-file <config>/generated/compose.env up -d`.
2. Use `listen: 127.0.0.1:8443` and a test domain such as `lg.test`. Add
   `lg.test`, `auth.lg.test`, `term.lg.test`, `console.lg.test` and each target's
   name to the Windows hosts file, all pointing at 127.0.0.1 (WSL2 forwards
   localhost ports to Windows).
3. Make a private CA and wildcard certificate as `test/run.sh setup` does, and
   import the CA into the Windows certificate store so WebAuthn gets the secure
   context it requires.
4. A site needs no `wireguard:` entry; its targets are then reached directly over
   the container's default route, which is your LAN.

Reaching the bastion from other devices on the LAN additionally needs a Windows
port forward to the WSL2 address; a Linux VM is the intended deployment target.

## Using wstunnel from a laptop

With `wstunnel.enabled: true`, run on the laptop (prefix from
`/etc/looking-glass/secrets/wstunnel_path_prefix`):

```
wstunnel client -L 'udp://51820:vpn.example.com:51820' \
  --http-upgrade-path-prefix <prefix> wss://<domain>:443
```

and point the laptop's WireGuard endpoint at `127.0.0.1:51820`. Only endpoints
listed in `wstunnel.allowed_endpoints` are reachable.

## Status

Early. The reverse proxy, terminal, authentication, BMC console and wstunnel
tiers work and are covered by the harness (the console against a stand-in that
makes ipmi-connect fail, since there is no real BMC in Docker). The break-glass
key flow, the SSH CA and the streamed desktop are next. Hardening of the bastion VM itself is out of
scope here and handled by whatever provisions the VM.
