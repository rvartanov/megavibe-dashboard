"""mvd-agent: the MegaVibe Dashboard program that runs on each machine.

It reports what the machine's own Caddy serves (ADR 0006) and will carry the
machine checks (from Argos), the tunnel to the machine and the estate peers. It talks to
MVD over HTTPS with its own token and imports nothing from the ``mvd``
package, so it installs on a machine without the dashboard.
"""

__version__ = "0.0.1-alpha.1"
