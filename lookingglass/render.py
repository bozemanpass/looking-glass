"""Render the generated artefacts (Caddyfile, Authelia config, landing page, compose env)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from jinja2 import Environment, PackageLoader, StrictUndefined

from .config import Config

_env = Environment(
    loader=PackageLoader("lookingglass", "templates"),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    autoescape=False,
)


def _read_secret(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"secret {path} not found; run 'lg secrets init'")
    return path.read_text().strip()


def _write(path: Path, content: str, mode: int = 0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content)
    os.chmod(tmp, mode)
    tmp.replace(path)


def _consoles(cfg: Config) -> dict:
    """What the console launcher needs to know about each ikvm target."""
    return {
        "landing_url": cfg.url(cfg.domain),
        "consoles": [
            {
                "name": t.name,
                "site": site.name,
                "description": t.description,
                "host": t.ikvm.host_spec(t.host),
                "user": t.ikvm.user,
                "type": t.ikvm.type,
                "web_port": t.ikvm.web_port,
                "public_url": cfg.url(t.kvm_fqdn(cfg.domain)),
            }
            for site, t in cfg.ikvm_targets()
        ],
    }


def render_all(cfg: Config, out: Path) -> list[Path]:
    """Write every generated file under `out`; return the paths written."""
    written: list[Path] = []
    wst_prefix = ""
    if cfg.wstunnel.enabled:
        wst_prefix = _read_secret(cfg.resolve(cfg.wstunnel.path_prefix_file))

    ctx = {
        "cfg": cfg,
        "wstunnel_prefix": wst_prefix,
        "listen_port": cfg.public_port,
        "consoles_json": json.dumps(_consoles(cfg), indent=2),
    }

    files = {
        "caddy/Caddyfile": ("Caddyfile.j2", 0o644),
        "authelia/configuration.yml": ("authelia.yml.j2", 0o644),
        "www/index.html": ("index.html.j2", 0o644),
        "www/style.css": ("style.css", 0o644),
        "compose.env": ("compose.env.j2", 0o600),
        "console/consoles.json": ("consoles.json.j2", 0o644),
    }
    for rel, (tmpl, mode) in files.items():
        text = _env.get_template(tmpl).render(**ctx)
        p = out / rel
        _write(p, text, mode)
        written.append(p)
    return written
