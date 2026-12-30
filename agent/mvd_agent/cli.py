"""The ``mvd-agent`` command (ADR 0006).

    mvd-agent enrol --url URL --machine NAME --token-file PATH   (code on standard input)
    mvd-agent report --url URL --token-file PATH [--caddy-admin URL] [--caddy PATH]
                     [--tailscale PATH] [--interval SECONDS] [--once]
                     [--managed-file PATH --caddyfile PATH] [--vault-token-file PATH]
                     [--devices] [--facts PATH]
                     [--version-file NAME=PATH ...] [--backup-marker NAME=PATH ...]
    mvd-agent orders --url URL --token-file PATH [--runner-socket PATH]

``enrol`` trades a one-time code from MVD for the machine's token and stores it in a private
file. ``report`` reads what the local Caddy serves and what runs (read only) and reports it to
MVD, once or every ``--interval`` seconds. With ``--managed-file`` it also applies the routes
MVD wants on this machine to that one file and reloads the local Caddy (:mod:`mvd_agent.apply`);
without it the agent changes nothing on the machine. It also measures the checks that MVD's
monitoring asks of this machine (:mod:`mvd_agent.checks`) and reports their results. A check
that signs in to a device reads that sign-in from the vault with the token in
``--vault-token-file``, never with the machine's own token. ``orders`` carries signed orders to
``mvd-agent-runner``, on a machine that has one (:mod:`mvd_agent.courier`).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mvd_agent import __version__, collect, devices, inventory, macos
from mvd_agent.apply import Applier
from mvd_agent.checks import Rounds, types
from mvd_agent.checks.backup import markers
from mvd_agent.checks.snmp import SnmpCheck
from mvd_agent.client import AgentError, call, check_url, read_token, write_token
from mvd_agent.courier import RUNNER_SOCKET, Courier
from mvd_agent.facts import DEFAULT_OUT
from mvd_agent.logs import DEFAULT_OUT as ERRORS_FILE
from mvd_agent.messages import text
from mvd_agent.vault import VaultReader
from mvd_agent.visits import DEFAULT_OUT as VISITS_FILE
from mvd_agent.visits import for_mvd

DEFAULT_ADMIN = "http://127.0.0.1:2019"
MAX_VISIT_MARKS = 2000
DEVICES_EVERY = 290  # seconds
_sleep = time.sleep


def build_report(
    caddy_admin: str,
    caddy: str | None,
    tailscale: str | None,
    certificate: Callable[[list[str]], list[dict[str, Any]]] = collect.certificates,
    facts: Path = DEFAULT_OUT,
    versions: Mapping[str, Path] | None = None,
    errors: Path = ERRORS_FILE,
) -> dict[str, Any]:
    found = collect.sites(collect.caddy_config(caddy_admin))
    ports, whole = macos.listeners() if macos.ACTIVE else (collect.listeners(), True)
    return fit(
        {
            "version": __version__,
            "caddy": {"version": collect.caddy_version(caddy), "sites": found},
            "listeners": ports,
            # Only the ports of the agent's own user, because the rest was not told.
            "listeners_own_only": ports is not None and not whole,
            "certificates": certificate([s["host"] for s in found]),
            "tailscale": collect.tailscale_entries(macos.tailscale(tailscale)),
            "inventory": inventory.collect(facts, versions or {}, datetime.now(UTC)),
            "errors": inventory.errors(errors, datetime.now(UTC)),
        }
    )


LATE_ROUNDS = 10  # of 50 results per report, so catching up does not take over
REPORT_BUDGET = 240 * 1024  # below the server's 256 KiB limit on a report


def _size(report: dict[str, Any]) -> int:
    return len(json.dumps(report, separators=(",", ":")).encode("utf-8"))


def fit(report: dict[str, Any], budget: int = REPORT_BUDGET) -> dict[str, Any]:
    """Shorten a report until it fits the server's limit, so it is never refused for size.

    First fewer upstreams per site, then shorter lists, longest first. A shortened report
    still shows the first items of every list.
    """
    if _size(report) <= budget:
        return report
    for site in report["caddy"]["sites"]:
        site["upstreams"] = site["upstreams"][:3]
    inventory = report.get("inventory") or {}
    lists = [
        (holder, key)
        for holder, key in (
            (report["caddy"], "sites"),
            (report, "listeners"),
            (report, "certificates"),
            (report, "tailscale"),
        )
        if holder[key] is not None
    ]
    # Half a list here would look as if the rest went away. "Not read" says nothing.
    for holder, key in (
        (report, "errors"),
        *((inventory, key) for key in ("containers", "timers", "services")),
    ):
        if _size(report) > budget and key in holder:
            holder[key] = None
    while _size(report) > budget:
        holder, key = max(lists, key=lambda hk: len(hk[0][hk[1]]))
        if not holder[key]:
            break
        holder[key] = holder[key][: len(holder[key]) // 2]
    return report


def for_older_server(report: dict[str, Any]) -> dict[str, Any]:
    """The report in the shape of the first protocol: certificates without ``not_before`` and
    ``verified``. There a date meant a verified certificate, so others are unknown again. Ports
    that could not be read were an empty list."""
    certificates = [
        {
            "host": c["host"],
            "issuer": c["issuer"] if c["verified"] else None,
            "not_after": c["not_after"] if c["verified"] else None,
        }
        for c in report["certificates"]
    ]
    old = {key: value for key, value in report.items() if key != "listeners_own_only"}
    return {**old, "listeners": report.get("listeners") or [], "certificates": certificates}


def send_report(base: str, body: dict[str, Any], token: str) -> Any:
    """Send the report. MVD refuses a report with a field it does not know (400, or 422), so
    an agent newer than its MVD sends it once more in the first shape; the next report starts
    with the full one again, so an update of MVD is noticed by itself."""
    try:
        return call(base, "POST", "/api/system/agent/report", body, token=token)
    except AgentError as exc:
        if exc.key != "error.http" or exc.params.get("status") not in (400, 422):
            raise
    return call(base, "POST", "/api/system/agent/report", for_older_server(body), token=token)


def enrol(args: argparse.Namespace) -> int:
    base = check_url(args.url)
    if args.token_file.exists():
        raise AgentError("error.token_exists")
    code = sys.stdin.readline().strip()
    answer = call(
        base,
        "POST",
        "/api/system/agent/enrol",
        {"machine": args.machine, "code": code, "version": __version__},
    )
    write_token(args.token_file, str(answer["token"]))
    print(text("cli.enrol.done", machine=answer["machine"], path=args.token_file))
    return 0


def applier(args: argparse.Namespace) -> Applier | None:
    if args.managed_file is None:
        return None
    return Applier(
        managed=args.managed_file,
        caddyfile=args.caddyfile,
        caddy=args.caddy or "caddy",
        admin=args.caddy_admin,
    )


def rounds_for(args: argparse.Namespace, marks: dict[str, Path]) -> Rounds:
    """The checks this agent can measure."""
    if args.vault_token_file is None:
        snmp = SnmpCheck(None)
    else:
        if args.vault_token_file.resolve() == args.token_file.resolve():
            raise AgentError("error.vault_token_same")
        vault = VaultReader(args.url, args.vault_token_file)
        snmp = SnmpCheck(vault.read, vault.forget)
    found = {**types(args.facts, marks), "snmp": snmp.measure}
    if args.devices:
        found["device"] = devices.measure
    return Rounds(found)


def send_late(base: str, token: str, rounds: Rounds) -> None:
    """What was measured while MVD could not be reached, after the results of now."""
    for _ in range(LATE_ROUNDS):
        late = rounds.late()
        if not late:
            return
        try:
            call(base, "POST", "/api/system/agent/checks/late", {"results": late}, token=token)
        except AgentError as exc:
            if exc.away:
                raise
            # An MVD that does not take them never will; the next ones may be fine.
            print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)
        rounds.late_delivered(len(late))


def send_visits(base: str, token: str, path: Path, sent: dict[str, str]) -> None:
    """The visitors per site and day, as far as they changed since this agent told them."""
    try:
        for name, mark, body in for_mvd(path, sent):
            try:
                call(base, "POST", "/api/system/agent/visits", body, token=token)
            except AgentError as exc:
                if exc.away:
                    raise
                # An MVD that does not take it never will; the totals change soon enough.
                print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)
            sent[name] = mark
        for old in sorted(sent)[: -MAX_VISIT_MARKS or None]:
            del sent[old]
    except (OSError, ValueError, TypeError) as exc:
        reason = text("visits.unreadable", path=path, kind=type(exc).__name__)
        print(f"mvd-agent: {reason}", file=sys.stderr, flush=True)


def send_devices(base: str, token: str, desired: object) -> None:
    """What is on the machine's own network (:mod:`mvd_agent.devices`)."""
    added = desired.get("devices") if isinstance(desired, dict) else None
    found = devices.collect(added if isinstance(added, list) else [])
    if found is None:
        print(f"mvd-agent: {text('devices.unreadable')}", file=sys.stderr, flush=True)
        return
    try:
        call(base, "POST", "/api/system/agent/devices", {"devices": found}, token=token)
    except AgentError as exc:
        if exc.away:
            raise
        # An older MVD keeps no such list.
        print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)


def report(args: argparse.Namespace) -> int:
    base = check_url(args.url)
    applying = applier(args)
    try:
        versions = inventory.version_files(args.version_file)
    except ValueError:
        raise AgentError("error.version_file") from None
    try:
        marks = markers(args.backup_marker)
    except ValueError:
        raise AgentError("error.backup_marker") from None
    rounds = rounds_for(args, marks)
    visits_sent: dict[str, str] = {}
    looked: float | None = None
    while True:
        measured = False
        try:
            token = read_token(args.token_file)
            desired = call(
                base, "GET", f"/api/system/agent/desired?version={__version__}", token=token
            )
            result = applying.step(desired) if applying and isinstance(desired, dict) else None
            if result is not None:
                revision, ok, code = result
                sent = {"revision": revision, "ok": ok, "code": code}
                call(base, "POST", "/api/system/agent/applied", sent, token=token)
                if applying is not None:
                    applying.delivered()  # only now: a lost answer is sent again next time
                print(
                    text(
                        "cli.apply.done" if ok else "cli.apply.failed", revision=revision, code=code
                    ),
                    file=sys.stdout if ok else sys.stderr,
                    flush=True,
                )
            body = build_report(
                args.caddy_admin,
                args.caddy,
                args.tailscale,
                facts=args.facts,
                versions=versions,
                errors=args.errors,
            )
            answer = send_report(base, body, token)
            # Last, so a slow check never holds up the routes or the report.
            results = rounds.run(desired.get("checks") if isinstance(desired, dict) else None)
            measured = True
            if results:
                stored = call(
                    base, "POST", "/api/system/agent/checks", {"results": results}, token=token
                )
                rounds.delivered(stored.get("answers") if isinstance(stored, dict) else None)
            send_late(base, token, rounds)
            send_visits(base, token, args.visits, visits_sent)
            if args.devices and (looked is None or time.monotonic() - looked >= DEVICES_EVERY):
                looked = time.monotonic()
                send_devices(base, token, desired)
            if args.once:
                print(text("cli.report.changed" if answer.get("changed") else "cli.report.done"))
                return 0
        except AgentError as exc:
            if args.once:
                raise
            print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)
            if exc.away:
                if not measured:
                    rounds.again()
                rounds.undelivered()
        except Exception as exc:  # one bad round never ends the agent
            if args.once:
                raise
            # Where, but not the message: that can hold what was read.
            here = Path(__file__).parent
            frames = traceback.extract_tb(exc.__traceback__)
            at = [f for f in frames if here in Path(f.filename).parents][-1]
            where = f"{type(exc).__name__} at {Path(at.filename).name}:{at.lineno}"
            print(f"mvd-agent: {where}", file=sys.stderr, flush=True)
        _sleep(args.interval)


def orders(args: argparse.Namespace) -> int:
    base = check_url(args.url)
    read_token(args.token_file)  # a missing token is told at once, not over and over
    Courier(base, args.token_file, args.runner_socket).run()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent")
    parser.add_argument("--version", action="version", version=f"mvd-agent {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_enrol = sub.add_parser("enrol", help=text("cli.enrol.help"))
    p_enrol.add_argument("--url", required=True, help=text("cli.url.help"))
    p_enrol.add_argument("--machine", required=True, help=text("cli.machine.help"))
    p_enrol.add_argument("--token-file", type=Path, required=True, help=text("cli.token_file.help"))
    p_enrol.set_defaults(run=enrol)

    p_report = sub.add_parser("report", help=text("cli.report.help"))
    p_report.add_argument("--url", required=True, help=text("cli.url.help"))
    p_report.add_argument(
        "--token-file", type=Path, required=True, help=text("cli.token_file.help")
    )
    p_report.add_argument("--caddy-admin", default=DEFAULT_ADMIN, help=text("cli.caddy_admin.help"))
    p_report.add_argument("--caddy", help=text("cli.caddy.help"))
    p_report.add_argument("--tailscale", help=text("cli.tailscale.help"))
    p_report.add_argument(
        "--interval",
        type=int,
        default=60,
        choices=range(10, 3601),
        metavar="10-3600",
        help=text("cli.interval.help"),
    )
    p_report.add_argument("--facts", type=Path, default=DEFAULT_OUT, help=text("cli.facts.help"))
    p_report.add_argument("--errors", type=Path, default=ERRORS_FILE, help=text("cli.errors.help"))
    p_report.add_argument("--visits", type=Path, default=VISITS_FILE, help=text("cli.visits.help"))
    p_report.add_argument(
        "--version-file",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help=text("cli.version_file.help"),
    )
    p_report.add_argument(
        "--backup-marker",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help=text("cli.backup_marker.help"),
    )
    p_report.add_argument("--devices", action="store_true", help=text("cli.devices.help"))
    p_report.add_argument("--once", action="store_true", help=text("cli.once.help"))
    p_report.add_argument("--managed-file", type=Path, help=text("cli.managed_file.help"))
    p_report.add_argument(
        "--caddyfile",
        type=Path,
        default=Path("/etc/caddy/Caddyfile"),
        help=text("cli.caddyfile.help"),
    )
    p_report.add_argument("--vault-token-file", type=Path, help=text("cli.vault_token_file.help"))
    p_report.set_defaults(run=report)

    p_orders = sub.add_parser("orders", help=text("cli.orders.help"))
    p_orders.add_argument("--url", required=True, help=text("cli.url.help"))
    p_orders.add_argument(
        "--token-file", type=Path, required=True, help=text("cli.token_file.help")
    )
    p_orders.add_argument(
        "--runner-socket", type=Path, default=RUNNER_SOCKET, help=text("cli.runner_socket.help")
    )
    p_orders.set_defaults(run=orders)

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        return int(args.run(args))
    except AgentError as exc:
        print(f"mvd-agent: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
