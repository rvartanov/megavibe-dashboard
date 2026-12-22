"""mvd-agent: the MegaVibe Dashboard program that runs on each machine.

It reports the machine's health, what runs there and what its own Caddy serves
(ADR 0006), applies that Caddy's routes, and fetches the orders that a separate
root program carries out (ADR 0016). It talks to
MVD over HTTPS with its own token and imports nothing from the ``mvd``
package, so it installs on a machine without the dashboard.
"""

__version__ = "0.0.1-alpha.1"
