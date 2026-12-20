"""The daily export of the desired state (ADR 0006 decision 10).

MVD is the place to change routes; the export is the record outside MVD, so a rebuild never
depends on MVD alone. ``mvd system export --data DIR --out DIR`` writes, without secrets:

- ``machines/<name>.json``: the machine's revision and desired routes;
- ``machines/<name>.caddy``: the exact import file its agent writes;
- ``dns.json``: the DNS records MVD manages and their revision;
- ``README.md``: what the directory is.

The files hold no timestamps, so committing the directory to the operations repository shows
a difference only when the desired state changed. A machine that is no longer in MVD loses
its files. Every file is written next to its final name and then renamed into place, so a
reader never sees half a file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from mvd.core.context import Core
from mvd.system.machine_routes import MachineRoutes
from mvd.system.machines import MACHINE, Machines

README = """# MVD export

Written by `mvd system export`. Do not edit: MVD is the place to change routes and DNS
records, and the next export overwrites this directory.

- `machines/<name>.json`: the machine's revision and desired routes.
- `machines/<name>.caddy`: the import file the machine's agent writes for its Caddy.
- `dns.json`: the DNS records MVD manages, per zone, and their revision.
"""


def _write(path: Path, text: str) -> bool:
    """Write ``text`` to ``path`` when it differs; True when the file changed."""
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except FileNotFoundError:
        pass
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)
    return True


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _dns(core: Core) -> dict[str, Any]:
    with core.store.reading() as conn:
        row = conn.execute("SELECT revision FROM system_dns_state WHERE id = 1").fetchone()
        rows = conn.execute(
            "SELECT zone, name, type, content, ttl FROM system_dns_record"
            " ORDER BY zone, name, type, content"
        ).fetchall()
    zones: dict[str, list[dict[str, Any]]] = {}
    for zone, name, kind, content, ttl in rows:
        zones.setdefault(str(zone), []).append(
            {"name": name, "type": kind, "content": content, "ttl": int(ttl)}
        )
    return {"revision": int(row[0]) if row else 0, "zones": zones}


def export(core: Core, out: Path) -> dict[str, int]:
    """Write the export into ``out``; answers how many machines and how many files changed."""
    machines_dir = out / "machines"
    machines_dir.mkdir(parents=True, exist_ok=True)
    wanted = MachineRoutes(core)
    names = [str(m["name"]) for m in Machines(core).all()]
    changed = 0
    keep: set[str] = set()
    for name in names:
        desired = wanted.desired(name)
        state = {
            "machine": desired["machine"],
            "revision": desired["revision"],
            "routes": desired["routes"],
        }
        for file, text in ((f"{name}.json", _json(state)), (f"{name}.caddy", desired["file"])):
            keep.add(file)
            changed += _write(machines_dir / file, text)
    for path in machines_dir.iterdir():
        stem, _, suffix = path.name.rpartition(".")
        ours = suffix in ("json", "caddy") and MACHINE.fullmatch(stem) is not None
        if ours and path.name not in keep and path.is_file() and not path.is_symlink():
            path.unlink()
            changed += 1
    changed += _write(out / "dns.json", _json(_dns(core)))
    changed += _write(out / "README.md", README)
    return {"machines": len(names), "changed": changed}
