"""The ``mvd-agent`` command (ADR 0006).

    mvd-agent enrol --url URL --machine NAME --token-file PATH   (code on standard input)
    mvd-agent report --url URL --token-file PATH [--caddy-admin URL] [--caddy PATH]
                     [--tailscale PATH] [--interval SECONDS] [--once]

``enrol`` trades a one-time code from MVD for the machine's token and stores it in a private
file. ``report`` reads what the local Caddy serves (read only) and reports it to MVD, once or
every ``--interval`` seconds. The agent changes nothing on the machine yet.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mvd_agent import __version__, collect
from mvd_agent.client import AgentError, call, check_url, read_token, write_token
from mvd_agent.messages import text

DEFAULT_ADMIN = "http://127.0.0.1:2019"


def build_report(
    caddy_admin: str,
    caddy: str | None,
    tailscale: str | None,
    certificate: Callable[[list[str]], list[dict[str, Any]]] = collect.certificates,
) -> dict[str, Any]:
    found = collect.sites(collect.caddy_config(caddy_admin))
    return fit(
        {
            "version": __version__,
            "caddy": {"version": collect.caddy_version(caddy), "sites": found},
            "listeners": collect.listeners(),
            "certificates": certificate([s["host"] for s in found]),
            "tailscale": collect.tailscale_entries(tailscale),
        }
    )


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
    lists = [
        (report["caddy"], "sites"),
        (report, "listeners"),
        (report, "certificates"),
        (report, "tailscale"),
    ]
    while _size(report) > budget:
        holder, key = max(lists, key=lambda hk: len(hk[0][hk[1]]))
        if not holder[key]:
            break
        holder[key] = holder[key][: len(holder[key]) // 2]
    return report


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


def report(args: argparse.Namespace) -> int:
    base = check_url(args.url)
    while True:
        try:
            token = read_token(args.token_file)
            call(base, "GET", f"/api/system/agent/desired?version={__version__}", token=token)
            body = build_report(args.caddy_admin, args.caddy, args.tailscale)
            answer = call(base, "POST", "/api/system/agent/report", body, token=token)
            if args.once:
                print(text("cli.report.changed" if answer.get("changed") else "cli.report.done"))
                return 0
        except AgentError as exc:
            if args.once:
                raise
            print(f"mvd-agent: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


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
    p_report.add_argument("--once", action="store_true", help=text("cli.once.help"))
    p_report.set_defaults(run=report)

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
