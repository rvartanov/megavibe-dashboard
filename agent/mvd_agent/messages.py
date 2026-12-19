"""The agent's own NL and EN texts.

The agent runs on machines without the dashboard package, so it keeps a small catalogue of
its own. The language follows ``MVD_LANG``, then ``LC_ALL``, ``LC_MESSAGES`` and ``LANG``,
like the ``mvd`` command; English when none of them names a supported language.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

DEFAULT_LANGUAGE = "en"

TEXTS: dict[str, dict[str, str]] = {
    "en": {
        "cli.enrol.help": "trade a one-time code (on standard input) for a token",
        "cli.enrol.done": "enrolled as {machine}; token stored in {path}",
        "cli.report.help": "report what the local Caddy serves",
        "cli.report.done": "reported",
        "cli.report.changed": "reported (changed)",
        "cli.url.help": "the MVD address, https://...",
        "cli.machine.help": "the machine's name in MVD",
        "cli.token_file.help": "the private file that holds the machine's token",
        "cli.caddy_admin.help": "the local Caddy admin address, read only",
        "cli.caddy.help": "the caddy program, for its version",
        "cli.tailscale.help": "the tailscale program",
        "cli.interval.help": "seconds between reports",
        "cli.once.help": "report once and stop",
        "error.url_scheme": "the MVD address must use https",
        "error.url_parts": "the MVD address takes no user, query or fragment",
        "error.token_exists": "the token file exists already; remove it to enrol again",
        "error.token_unreadable": "cannot read the token file ({kind})",
        "error.token_mode": "the token file must be a regular file of this user with mode 0600",
        "error.token_empty": "the token file is empty",
        "error.http": "MVD answered {status} {code}",
        "error.redirect": "MVD answered with a redirect; the agent does not follow it",
        "error.unreachable": "cannot reach MVD ({kind})",
    },
    "nl": {
        "cli.enrol.help": "ruil een eenmalige code (op standaardinvoer) voor een token",
        "cli.enrol.done": "aangemeld als {machine}; token bewaard in {path}",
        "cli.report.help": "meld wat de lokale Caddy serveert",
        "cli.report.done": "gemeld",
        "cli.report.changed": "gemeld (gewijzigd)",
        "cli.url.help": "het adres van MVD, https://...",
        "cli.machine.help": "de naam van de machine in MVD",
        "cli.token_file.help": "het privébestand met het token van de machine",
        "cli.caddy_admin.help": "het beheeradres van de lokale Caddy, alleen lezen",
        "cli.caddy.help": "het caddy-programma, voor de versie",
        "cli.tailscale.help": "het tailscale-programma",
        "cli.interval.help": "seconden tussen meldingen",
        "cli.once.help": "meld één keer en stop",
        "error.url_scheme": "het adres van MVD moet https gebruiken",
        "error.url_parts": "het adres van MVD heeft geen gebruiker, query of fragment",
        "error.token_exists": "het tokenbestand bestaat al; verwijder het om opnieuw aan te melden",
        "error.token_unreadable": "kan het tokenbestand niet lezen ({kind})",
        "error.token_mode": (
            "het tokenbestand moet een gewoon bestand van deze gebruiker zijn met modus 0600"
        ),
        "error.token_empty": "het tokenbestand is leeg",
        "error.http": "MVD antwoordde {status} {code}",
        "error.redirect": "MVD antwoordde met een doorverwijzing; de agent volgt die niet",
        "error.unreachable": "kan MVD niet bereiken ({kind})",
    },
}


def language(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    for name in ("MVD_LANG", "LC_ALL", "LC_MESSAGES", "LANG"):
        value = env.get(name)
        if value:
            code = value.split(".")[0].split("_")[0].split("-")[0].lower()
            return code if code in TEXTS else DEFAULT_LANGUAGE
    return DEFAULT_LANGUAGE


def text(key: str, /, **params: object) -> str:
    return text_in(language(), key, **params)


def text_in(lang: str, key: str, /, **params: object) -> str:
    texts = TEXTS[lang]
    return texts.get(key, TEXTS[DEFAULT_LANGUAGE][key]).format(**params).strip()
