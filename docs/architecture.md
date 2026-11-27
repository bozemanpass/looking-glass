# Architecture and decisions

## The problem

Administering production from a network that only passes HTTPS, with nothing
installed on the client but a browser. The tools involved are SSH with
hardware-token keys, HTTPS management interfaces, and a legacy Java KVM viewer,
all of which normally sit behind WireGuard.

## Shape

```
 laptop (browser)  ──HTTPS:443──▶  bastion VM
                                    │  Caddy  ─ forward_auth ─▶ Authelia (WebAuthn/TOTP)
                                    │    ├─ <domain>/          landing page
                                    │    ├─ term.<domain>      ttyd + tmux  ─ ssh ─┐
                                    │    ├─ console.<domain>   launcher ─ spawns ──┤
                                    │    ├─ kvm-<target>.<domain> ipmi-connect ────┤
                                    │    ├─ <target>.<domain>  reverse proxy ──────┤
                                    │    └─ <domain>/<secret>  wstunnel ───────────┤ (UDP, to WG servers only)
                                    │                                              │
                                    └── netns with wg0, wg1, ... ◀─────────────────┘
                                                 │
                                       site A    │    site B
                                   (BMCs, hosts, routers)
```

Every service runs as a container that joins one network namespace, held by the
`netns` service, which also runs the WireGuard tunnels. The effect is a pod:
services talk on 127.0.0.1, and all of them see the tunnels as if they were
running on a host with `wg-quick up` done. Only 443 is published from that
namespace. The bastion VM's own management plane (its sshd, the VPN its
operators use) is untouched by any of this.

## Transport tiers

Restricted networks differ in what they allow. Three tiers, from most to least
compatible:

1. **Plain request/response HTTPS.** The landing page and the reverse-proxied
   web interfaces. Nothing to block short of TLS interception.
2. **Long-lived connection inside TLS.** WebSockets for the terminal, HTTP/2 or
   WebSocket for wstunnel. A middlebox that cannot see inside TLS can only react
   to connection shape; some do. The remote desktop (planned) will use
   Guacamole, whose tunnel falls back from WebSocket to HTTP long-polling
   automatically, and the terminal will get the same fallback via Guacamole's
   SSH support.
3. **The laptop's own WireGuard over wstunnel.** Restores the whole normal
   toolkit when the network merely blocks UDP. Needs a client on the laptop, so
   it is a complement to the browser tier, not a replacement.

HTTP/3 is disabled: it is UDP, which is exactly what these networks drop, and a
failed attempt only adds latency.

## Decisions

**Containers, not native packages.** Guacamole and Authelia are not in Debian;
pinned container images are the simplest way to get reproducible, upgradeable
installs on a clean VM. The install script is therefore mostly "install Docker,
render config, start the stack".

**One namespace for all tunnels.** Per-site namespaces would allow overlapping
RFC1918 ranges across sites, at the cost of a proxy hop per site. All tunnels
share one routing table for now; `lg check` refuses overlapping `AllowedIPs`.
Per-site namespaces remain a possible later refinement.

**Subdomain per target, never path prefixes.** BMC and router web UIs use
absolute paths and WebSockets; path rewriting does not survive contact with
them. The cost is a wildcard certificate, obtained with DNS-01 so target names
stay out of certificate-transparency logs. Certificates are supplied as files;
the project does not pick an ACME client or DNS provider for you.

**Authelia for authentication.** Self-hosted, single binary, WebAuthn with the
same hardware tokens used for SSH, forward-auth integration with Caddy.
Policy is `two_factor` by default; the test harness uses `one_factor` because
WebAuthn cannot be driven from curl.

**No third-party services in the path.** No hosted identity, no tunnel
brokers, no SaaS access proxies. Everything runs on the bastion.

**SSH credentials.** The hardware token cannot be reached from the bastion, so
the bastion needs its own credential:
- Linux hosts: a bastion-run SSH CA issuing short-lived certificates after
  WebAuthn (planned). Hosts trust the CA with one `sshd_config` line.
- Routers without CA support, and any emergency: a break-glass private key
  pasted into the browser and held only in a per-login ssh-agent with a
  lifetime, never on disk (planned).
- Until then, the shell container uses whatever keys are placed in
  `/etc/looking-glass/ssh`.

**Terminals survive disconnects.** ttyd always attaches to tmux; the landing
page's SSH buttons open a tmux session named after the destination. In-flight
Wi-Fi drops constantly, and reattaching beats re-logging-in.

**BMC consoles via ipmi-connect, not the Java viewer.** ipmi-connect speaks the
ATEN and Avocent KVM protocols itself and renders in the browser, which moves
the legacy iKVM out of the streamed-desktop tier entirely. How it is wrapped
follows from how it protects itself:
- One process serves one BMC and binds a loopback port (`--web-port`), so
  `lg render` assigns a fixed port per console and Caddy's routes stay static.
- It only accepts requests whose Host, and for writes Origin, are loopback.
  Caddy rewrites both headers; the page uses relative URLs and
  `window.location.host` for its WebSocket, so proxying it at the root of its
  own subdomain works unchanged.
- It prints a launch link whose one-time code the page exchanges for a bearer
  token kept in that browser's localStorage. The launcher captures the link
  from the process output and redirects the browser to the public hostname with
  the code in the fragment, which never reaches a server.
- The BMC password is read from the environment, so the launcher passes it to
  the child process only and keeps it out of logs and argument lists.
The binary is compiled at image build from a configurable repository and ref,
because site-specific fixes live in a fork. Its video is a WebSocket, so the
pure-HTTPS fallback for consoles remains the streamed desktop running a browser.

**Streamed desktop (planned).** Now needed only for WinBox and for web UIs the
reverse proxy cannot handle: Xvnc, a small window manager and Firefox inside the
namespace, streamed through Guacamole for its HTTP long-polling fallback.

## Configuration model

`config.yaml` declares the domain, listener, TLS file locations, auth policy,
wstunnel allow-list, and sites. Each site references a wg-quick file and lists
targets; each target has a host and any of `web`, `ssh`, `ikvm`, `winbox`.
`lg render` turns this into the Caddyfile, Authelia configuration, landing page
and a compose env file. Nothing generated is edited by hand.

## Testing

`test/run.sh` builds a fake site on an internal Docker network: a WireGuard
concentrator that NATs into the site LAN, an nginx "BMC" over HTTPS, and an
sshd host. The bastion stack runs unchanged with an overlay that attaches its
namespace to the same "internet" network as the concentrator. Checks run from
outside with curl against the published port, plus one ssh from inside the
shell container. No real keys, hosts or addresses are involved.
