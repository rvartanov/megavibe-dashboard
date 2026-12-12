# 14 Landscape: what already exists

[Back to the design index](README.md)

Added on 5 December 2026 on a question: does the idea of LED already exist, in whatever shape, what do those products offer, and what can LED learn from them?

**How this was made, and how far to trust it.** A survey of public comparison articles and project pages on one evening, plus general knowledge of the better-known projects. No product was installed or tested. Many of the articles are written by vendors or by sites that earn from recommendations. Before LED adopts a format, connects to a product or depends on one, that product's own documentation and current state are checked first. Sources are listed at the end.

> Reviewed on 5 December 2026. [15 Safeguards](15-safeguards.md) supplies the mechanisms behind this page and decides where the two disagree.

## The short answer

LED as a whole was not found: one place for hardware, services, routes, secrets, AI providers, agents, projects, knowledge, the house and personal feeds, with one sign-in for people and agents, that also works without AI.

Every part of it exists, in eight families of products. Each family does its own part well and stops at its border. Someone who wants the whole today runs five to ten of them side by side, each with its own sign-in, its own idea of what a "service" is and its own notifications. That gap is what LED fills.

The consequence for the design: **LED should be the layer that knows and connects, not a rebuild of each family.** Where a mature product exists and the owner already runs it, LED reads from it and links into it.

## The families

### 1. Start pages and dashboards

Homepage, Homarr, Dashy, Glance, Heimdall.

| They offer | LED learns | LED does differently |
|---|---|---|
| One page with all apps as tiles | The application catalogue in Infrastructure is the first thing people expect, and it must be fast | A tile in LED is a thing with a page, a steward and signals |
| Live widgets: a small status read from each app's own API, for a hundred or more apps | A wide, simple adapter catalogue is what makes such a page feel alive. Adapters must be cheap to write | Every reading is an observation with source and time; unknown is never shown as fine |
| Discovery from container labels | A service can announce itself: name, icon, address, health path | Discovered things arrive as "new, not yet confirmed" (a change signal) |
| Configuration as one text file, or fully in the browser | Both groups of users exist | Settings in the interface, and `led export` writes them as text |
| Feeds and status on one page (Glance) | Confirms that Lounge and Infrastructure can share a front page | Personal data keeps its own data class |

They have no identity for agents, no actions, no model of what things are, and no signals that reach a person.

### 2. Monitoring and alerting

Uptime Kuma, Gatus, Beszel, Netdata, Prometheus with Alertmanager and Grafana, Checkmk, Zabbix. For delivery: ntfy, Gotify, Apprise.

| They offer | LED learns |
|---|---|
| Two views that complete each other: from outside ("can a user reach it") and from inside ("how is the machine") | LED needs both for every important service. The collector gives the inside view; the outside view needs a check from another place, which the outside heartbeat in [03](03-modules.md#notifications) only partly covers |
| Push monitors: a job reports "I ran", silence is the alarm | Already the model for scheduled jobs ([13](13-signals.md)) |
| A status page for others | A candidate: a read-only status view for chosen things, private by default |
| Grouping, inhibition and silences (Alertmanager) | The same three exist in [13](13-signals.md) as root signal, storm guard and mute. Grafana's own documentation warns that inhibition can hide real problems: LED's rule that grouping never hides severity 1 stays |
| Checks kept as text under version control (Gatus) | Checks the owner adds are exportable and importable |
| Unusual-behaviour detection without thresholds (Netdata) | A later refinement for measurements; never the only signal |
| Priorities and many channels (ntfy, Apprise) | Use them as channels. ntfy's priority levels map onto the four severities |

**Connect:** an owner who already runs one of these keeps it. LED gets adapters that read a metrics endpoint in the common Prometheus format and the state of an uptime monitor, and shows them as observations with that product as the source.

### 3. Home-server platforms

Cosmos Cloud, CasaOS, Umbrel, Runtipi, YunoHost; for deployment Coolify and Dokploy.

| They offer | LED learns | LED does differently |
|---|---|---|
| An app store: install an app with one click | People value "open, install, update" in one place | Out of scope. LED observes and steers what runs; it does not package or install apps |
| Reverse proxy, certificates and sign-in in front of every app, in one product (Cosmos Cloud is the closest to LED on this side) | Routes and sign-in belong together: publishing a route and choosing who may reach it is one act | Already so in Routes ([03](03-modules.md)); see "sign in with LED" below |
| Their own format for what runs | Reviews name this as a drawback: the platform owns your apps | LED never takes ownership of how an app is deployed. It reads the system as it is |

### 4. Sign-in, secrets and proxies

Authentik, Authelia, Pocket ID; Vaultwarden, Infisical, OpenBao; Nginx Proxy Manager, Caddy, Pangolin.

| They offer | LED learns |
|---|---|
| One sign-in for many apps, with an application portal | A candidate with large effect on daily use: **"sign in with LED"** for the owner's own apps, so a route can require LED's sign-in without each app having its own. It widens what a break-in at LED means, so it needs its own design round and threat model |
| Passkey-only sign-in (Pocket ID) | Supports decision D3: the passkey as the normal way in |
| Short-lived secrets made on demand (OpenBao) | A later step for the Vault. "Use a secret without seeing it" covers the main need first |
| A proxy with a form per host (Nginx Proxy Manager) | Preview before apply and roll back, which Routes has, is what these lack |

### 5. Catalogues and registers

Backstage, Port, Cortex, OpsLevel; NetBox, Snipe-IT, GLPI.

| They offer | LED learns |
|---|---|
| A catalogue where every entry has a kind, an owner and relations (Backstage) | The same shape as LED's things, kinds and stewards. Confirms the model |
| A small description file inside each repository; the catalogue reads it | **Adopt:** a project registers itself with a short `led.yaml` in its repository (name, kind, steward, runbook, health path). The register stays truthful without hand work |
| Scorecards: per entry, which of the house rules it meets (Port, Cortex) | **Adopt:** a scorecard per thing and per project: has a steward, a runbook, a backup, a license, a health check. Each missing point is a finding ([13](13-signals.md)). This is also how MegaVibe's project standard becomes visible |
| Documentation kept beside the code and shown in the catalogue | Already the plan for Knowledge and records: read from files |
| Intended state next to observed state (NetBox) | LED records what the owner intends (this route is private, this service should run) and reports the difference. "Changed outside LED" is already a signal for routes; make it general |

A warning from the same sources: a catalogue that needs a team to keep it running fails for one person. LED stays one install, one command.

### 6. AI: gateways, tracing, chat

LiteLLM, Portkey, OpenRouter; Langfuse, Phoenix, Helicone; Open WebUI, LibreChat.

| They offer | LED learns |
|---|---|
| One address for all model providers, with a key per user or agent, a budget per key, fallbacks and logging | This is what `led-egress` with budgets per agent must do. Whether LED builds the routing itself or can sit behind such a gateway is a choice for phase 4. The design keeps both open by treating a gateway as one more provider |
| Tracing: per request, which steps ran and what each cost | A task in the Hub should show its steps and cost in the same way |
| A chat window with many models | The Concierge chat is narrower on purpose: it speaks about the estate, through the same door as every agent |

A caution that supports earlier choices: a gateway holds every provider key, so its own dependencies and release chain are part of the risk. LED keeps keys in the vault, calls go out through one small worker, and the Concierge process has neither.

### 7. Agent control rooms

Mission Control, Codeman, Agent Cockpit, Hubcode, CrewDock and others. All young, most from 2026.

| They offer | LED learns |
|---|---|
| A board with tasks per agent, approvals, cost per task, and adapters for the common coding agents | The Hub's interface: a board is the expected view of tasks. Cost and approval belong on the card |
| Starting and watching agent sessions from the browser | A candidate for later. LED first shows sessions and lets the owner end one |

They know agents and nothing else: not the machines the agents run on, not the secrets they use, not the routes they publish. That link is LED's reason to exist.

### 8. Home automation

Home Assistant above all; also openHAB, Homey, Domoticz.

This family is the nearest to LED in spirit: one place for everything in the house, built to work locally and without a cloud.

| They offer | LED learns |
|---|---|
| A model of areas, devices and their separate readings and switches | The same as room, thing and measurement. Consider "location" as a fact every thing can have, also a server |
| Thousands of integrations, kept by a community, with a quality scale per integration | Never rebuild this. A quality mark per adapter is worth copying |
| A "repairs" list: things the system itself found wrong, each with a fix | The same idea as findings with a next step |
| Per device, a switch for whether an AI assistant may see and control it | Sharper than LED's policy per module. **Adopt:** the data policy can be set per thing or per room, at least in House |
| An MCP server of its own, so an AI client can read and control the house | An agent can already reach the house without LED. LED's part is the overview, the stewards and the signals, and one policy for what agents may do |
| An energy dashboard | Read its figures; do not rebuild the measuring |

**Connect:** the House domain ([11](11-domains.md#the-house-domain-in-short)) reads from the home-automation system through one adapter.

### 9. Machine consoles

Cockpit, Portainer, Proxmox, Webmin.

They manage one machine or one cluster in depth, often with a terminal in the browser. LED links into them ("open in…") from the thing's page and does not copy them. LED keeps its own rule: typed actions only, no free command line.

## What LED combines

Not found together in one product in this survey. That is a statement about the survey, not proof that no such product exists.

- One identity and one policy table for people **and** agents, across every domain.
- Every thing, in any domain, has a steward, and signals go to that steward, who may be an agent.
- An agent can use a secret without seeing it.
- Everything works by rules without AI; the AI is a module that can be off.
- The estate's knowledge (runbooks, decisions, the handbook) sits beside the things it describes.

## What changes in the design

| # | Lesson | Status |
|---|---|---|
| L1 | House as a domain; connect to the home-automation system | Added in [11](11-domains.md), [12](12-inventory.md), [13](13-signals.md) |
| L2 | Data policy per thing or room, not only per module | Added for House; proposed for all domains |
| L3 | A description file per repository (`led.yaml`) | Proposed for phase 2 |
| L4 | A scorecard per thing and project, feeding findings | Proposed for phase 2 |
| L5 | Read from existing monitors (metrics endpoint, uptime monitor) | Proposed for phase 1 or 2 |
| L6 | Discovery from container labels, arriving as "new, not confirmed" | Proposed for phase 2 |
| L7 | ntfy as the first push channel | Proposed for phase 1 |
| L8 | Intended state next to observed state, for all kinds | Proposed for phase 2 |
| L9 | A check from outside for important services | Proposed for phase 2 |
| L10 | A private status view for chosen things | Later |
| L11 | "Sign in with LED" for the owner's own apps | Later, with its own design round |
| L12 | Own routing in `led-egress`, or behind an existing gateway | Decide at phase 4 |
| L13 | Location as a fact for every thing | Later |

"Proposed" meant: recommended by this design, not yet confirmed. **After the second review the decisions per lesson are in [15](15-safeguards.md#11-lessons-from-the-landscape-after-review); that table replaces the status column above.** "Sign in with LED" (L11) is no longer part of this design.

## Sources

Comparison articles and project pages, read on 5 December 2026. Several are vendor or affiliate pages.

- Dashboards: [selfhosting.sh on dashboards](https://selfhosting.sh/best/dashboards/), [awesome-selfhosted, personal dashboards](https://awesome-selfhosted.net/tags/personal-dashboards.html), [a 2026 comparison of start pages](https://codeshrew.github.io/ai-lab-notes/posts/2026-02-08_homepage-dashboards-self-hosters-comparison)
- Monitoring: [selfhosting.sh on monitoring](https://selfhosting.sh/best/monitoring/), [Uptime Kuma and Beszel compared](https://selfhosting.sh/compare/uptime-kuma-vs-beszel/), [Uptime Kuma and Gatus compared](https://www.bitdoze.com/uptime-kuma-vs-gatus/), [Alertmanager documentation](https://prometheus.io/docs/alerting/alertmanager/), [Grafana on inhibition rules](https://grafana.com/docs/grafana/latest/alerting/configure-notifications/inhibition-rules/)
- Home-server platforms: [Cosmos Cloud, CasaOS and Umbrel compared](https://cloudzy.com/blog/cosmos-cloud-vs-casaos-vs-umbrel)
- Catalogues: [Roadie's guide to Backstage alternatives](https://roadie.io/blog/backstage-alternatives/), [a guide to developer portals](https://www.qovery.com/blog/backstage-alternatives-developer-portals-buyers-guide)
- AI gateways and tracing: [Langfuse on gateways](https://langfuse.com/resources/engineering/llm-gateway), [LiteLLM and Open WebUI compared](https://markaicode.com/vs/litellm-vs-open-webui/), [Tyk on LiteLLM alternatives](https://tyk.io/learning-center/litellm-alternatives.md)
- Agent control rooms: [Mission Control](https://raw.githubusercontent.com/builderz-labs/mission-control/main/README.md), [Codeman](https://github.com/Ark0N/Codeman), [Hubcode](https://github.com/hubtool/hubcode), [LiteLLM agent control plane](https://github.com/LiteLLM-Labs/litellm-agent-control-plane), [an overview of agent orchestrators](https://augmentcode.com/tools/open-source-agent-orchestrators)
- Home automation: [Home Assistant's MCP server](https://www.home-assistant.io/integrations/mcp_server/), [ha-mcp](https://github.com/homeassistant-ai/ha-mcp)
