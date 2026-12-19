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
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from mvd_agent import __version__, collect
from mvd_agent.client import AgentError, call, check_url, read_token, write_token

DEFAULT_ADMIN = "http://127.0.0.1:2019"


def build_report(
    caddy_admin: str,
    caddy: str | None,
    tailscale: str | None,
    certificate: Callable[[list[str]], list[dict[str, Any]]] = collect.certificates,
) -> dict[str, Any]:
    found = collect.sites(collect.caddy_config(caddy_admin))
    return {
        "version": __version__,
        "caddy": {"version": collect.caddy_version(caddy), "sites": found},
        "listeners": collect.listeners(),
        "certificates": certificate([s["host"] for s in found]),
        "tailscale": collect.tailscale_entries(tailscale),
    }


def enrol(args: argparse.Namespace) -> int:
    base = check_url(args.url)
    if args.token_file.exists():
        raise AgentError("the token file exists already; remove it to enrol again")
    code = sys.stdin.readline().strip()
    answer = call(
        base,
        "POST",
        "/api/system/agent/enrol",
        {"machine": args.machine, "code": code, "version": __version__},
    )
    write_token(args.token_file, str(answer["token"]))
    print(f"enrolled as {answer['machine']}; token stored in {args.token_file}")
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
                print("reported" + (" (changed)" if answer.get("changed") else ""))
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

    p_enrol = sub.add_parser("enrol", help="trade a one-time code (on stdin) for a token")
    p_enrol.add_argument("--url", required=True, help="the MVD address, https://...")
    p_enrol.add_argument("--machine", required=True, help="the machine's name in MVD")
    p_enrol.add_argument("--token-file", type=Path, required=True)
    p_enrol.set_defaults(run=enrol)

    p_report = sub.add_parser("report", help="report what the local Caddy serves")
    p_report.add_argument("--url", required=True)
    p_report.add_argument("--token-file", type=Path, required=True)
    p_report.add_argument("--caddy-admin", default=DEFAULT_ADMIN)
    p_report.add_argument("--caddy", help="the caddy program, for its version")
    p_report.add_argument("--tailscale", help="the tailscale program")
    p_report.add_argument(
        "--interval", type=int, default=60, choices=range(10, 3601), metavar="10-3600"
    )
    p_report.add_argument("--once", action="store_true")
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
