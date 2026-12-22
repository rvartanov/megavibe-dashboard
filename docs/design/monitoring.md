# Monitoring page: critique and new design

The Monitoring page seen as the maintainer sees it, and its new design (part of ADR 0011;
replaces section 2.2 of [product.md](product.md) where they differ). Studied on 21-12-2026 with
made-up data: 17 systems, 18 checks of all five types, 8 open incidents.

## 1. What the page is today

Top to bottom at phone width (the page is 4268 px tall, about five screens):
1. Badge "Storing" + "8 van de 18 controles vragen aandacht." + "Controles nu uitvoeren".
2. Five number tiles: In orde 10, Verminderd 0, Mislukt 6, Onbekend 2, Open storingen 8.
3. "Systemen onder bewaking": a card per network, a group per machine, a tile per service;
   every tile is the same size whether it is fine or broken.
4. "Open incidenten": eight yellow cards "Incident 8 Back-up · backup.nightly / Ernst 2 · sinds ...".
5. "Laatste 7 dagen": the same eight things again as "backup.nightly werd storing".
6. History of one system (the worst one opens by itself): "Beschikbaarheid 0,00%", 90 day
   bars, a table of the latest measurements, then "Controles".

## 2. Critique, as the maintainer

He wants five answers, in this order: is everything OK? If not, what is broken? Since when and
how bad? What is being done about it? What must I do? The page answers the first one
half and the rest not at all.

**Where he is lost**
- **The same problem is shown four times** (number tiles, red tiles, incident cards, timeline)
  and none of them says in a sentence what is wrong. The actual reason ("Back-up mislukt:
  schijf vol") is at the very bottom, five screens down, and only for one system.
- **It counts checks, not things.** "8 van de 18 controles" means nothing to him; he has a
  wiki, a back-up, a server. In the test, 8 checks were 7 things.
- **The first thing he sees is arithmetic.** Five tiles, one of them "Verminderd 0". And
  "Mislukt 6" + "Onbekend 2" = "Open storingen 8" reads as three different facts.
- **Healthy takes as much room as broken.** He scrolls past "Foto's: In orde" to find trouble.
- **The grouping follows the registry, not the reader's head.** "Thuisnetwerk" and "Internet" as the
  top level, then machines, and inside "Internet" suddenly groups by kind ("Domeinen",
  "Extern"). A domain is filed under a network; a machine is a heading and also a tile
  called "Alles op Server B (thuis)" that shows "4 controles" while the machine has 1.
- **"Incident 8 ... Ernst 2"**: a ticket number he never asked for and a scale he must learn
  (is 1 or 3 the bad one?). The cards are yellow even when the icon says failure.
- **Nothing says what happens next**: no "mail sent", no "the Concierge is looking", no
  button on an incident. The page has one action, "Controles nu uitvoeren", unrelated to any
  problem. Incidents cannot even be tapped.
- **A fresh install looks like a disaster**: "Beschikbaarheid 0,00%" and "Dagen met een
  probleem (1)" after three minutes of measuring.
- **Raw machine text**: "Geen antwoord: [Errno 9] Bad file descriptor", "Geen TLS-verbinding:
  [Errno -2] Name or service not known".
- At phone width the "Laatste metingen" table is cut off at the right edge.

**Confusing words and their replacement**

| Now (NL) | What he thinks | Use instead (NL / EN) |
|---|---|---|
| Systemen onder bewaking | "systemen?" | no heading; the three section names below |
| Netwerk / Machine / Dienst / Extern (kinds) | filing categories | Websites en diensten · Machines · Domeinnamen |
| Extern | external what? | goes in "Websites en diensten", line "dienst van een ander" / "someone else's service" |
| Alles op Server B | "everything? it has 1" | the machine's own row: "Server B (thuis)" |
| Controle `web-app.http` (check id) | code | the type in words + target: "Website bereikbaar · app.example.test" |
| Webadres / Naamopzoeking / Gemeld door de dienst | half technical | Website bereikbaar / Naam wijst naar het juiste adres / Meldt zich |
| In orde (healthy) | fine | Werkt / Works |
| Verminderd (degraded) | reduced what? | Let op / Needs attention (+ the reason: "traag", "certificaat verloopt over 12 dagen") |
| Mislukt (KPI) vs Storing (badge) | two words, one thing | Werkt niet / Not working |
| Onbekend (unknown) | broken or not? | Geen meting / No reading; for a push check: Meldt zich niet / Not reporting |
| Verouderd (stale) | old what? | same as above: "Geen recente meting, laatste 21-12-2026 09:10" |
| Incident 8 | ticket | Storing / Problem, named by its thing: "Back-up werkt niet" |
| Open incidenten | jargon | Dit werkt nu niet / Not working now |
| Ernst 1 / 2 / 3 | which is worst? | Dringend / Gewoon / Kan wachten (Urgent / Normal / Can wait); only "Dringend" is shown as a label |
| X werd storing / werd onbekend | not Dutch | "Back-up werkt niet meer" / "Back-up werkt weer" |
| met de hand gesloten | closed what? | "Storing afgesloten door alex: <reden>" |
| Beschikbaarheid 0,00% | alarming, meaningless | "Laatste 90 dagen: 2 dagen met een storing" (percentage behind "Meer") |
| Laatste metingen / Uitkomst | lab report | behind "Alle metingen"; column "Resultaat" |
| Controles nu uitvoeren | which, why? | Nu opnieuw controleren / Check again now |
| Bijgewerkt 11:31 | the page or the checks? | Laatst gecontroleerd 21-12-2026 11:31 / Last checked |
| register / registerbestand, --monitoring-registry | config talk | gone from the page (plan principle 4) |
| observatie, push, pull, RDAP, TLS, schema | internal | never on the page; "certificaat", "domeinregistratie" |

Keep the word "Monitoring" as page name: he uses it himself.

## 3. The new page

No new concepts: a **thing** (a service, a machine, a domain name) either works, needs
attention, does not work, or cannot be measured. A **storing** is a thing that stayed wrong.
Tabs as in the plan (2.2): **Overzicht · Storingen · Controles** (Overview · Problems · Checks).

### 3.1 Overzicht (default), phone width, top to bottom

```
Monitoring
[icon] 3 dingen werken niet                      <- h2-size sentence, role=status
Laatst gecontroleerd 21-12-2026 11:31 (2 min geleden) · [Nu opnieuw controleren]

DIT WERKT NU NIET                                <- only when there is a problem
[!] Berichtenhub werkt niet            Dringend
    Geen antwoord van de server.
    Sinds 21-12-2026 11:29 (2 uur) · Concierge kijkt ernaar            >
[!] Back-up werkt niet
    Back-up mislukt: schijf vol.
    Sinds 21-12-2026 11:31 (2 uur) · Nog niemand heeft gekeken         >
[?] Desktop C meldt zich niet
    Laatste bericht 20-12-2026 23:02.                                  >

WEBSITES EN DIENSTEN            6 van 8 werken   <- section, a list, not tiles
[!] Berichtenhub        Werkt niet · op Server A                       >
[!] Back-up             Werkt niet · op Server B                       >
[v] Nog 6 werken                                 <- one collapsed line (details/summary)

MACHINES                        2 van 3 werken
[?] Desktop C           Meldt zich niet                                >
[v] Nog 2 werken

DOMEINNAMEN                     Alle 3 werken
[v] 3 werken · eerste verloopt 30-08-2027 (example.org)

RECENT                          (collapsed: "Wat er de laatste 7 dagen gebeurde")
```

- **The sentence at the top** (counts things, not checks):
  - all good: "Alles werkt." + muted "18 controles op 14 dingen, laatst 21-12-2026 11:31."
    EN "Everything works."
  - attention only: "Alles werkt, 1 ding vraagt aandacht." EN "Everything works, 1 thing needs attention."
  - broken: "1 ding werkt niet." / "{n} dingen werken niet." EN "{n} things are not working."
  - only unmeasurable: "{n} dingen kunnen niet gemeten worden." EN "{n} things cannot be measured."
  - checks not running (newest measurement older than 10 min): callout "Er is sinds
    21-12-2026 09:10 niets gecontroleerd. De bewaking zelf staat stil." EN "Nothing has been
    checked since ... Monitoring itself has stopped." This one matters most and is missing today.
- **"Dit werkt nu niet"** replaces the number tiles, the incident list and the timeline as
  the first block. One row per open problem, urgent first, then longest open. Line 1: thing +
  status in words. Line 2: the reason in a plain sentence (the check's summary). Line 3:
  since when (absolute, relative in brackets) and what is being done. The whole row is one link
  to the problem view (3.3).
- **One cause, one row.** When a machine does not report, the problems of services on it
  fold under it: "Server A meldt zich niet" + "Ook 4 diensten op deze machine" (details).
  Done in the page from the tree (parent of the system); no new idea for the person.
- **Three sections by what he recognises**: "Websites en diensten" (kinds service and
  external), "Machines" (kind machine, plus a network's own checks as a row "Thuisnetwerk"),
  "Domeinnamen" (kind domain). Networks are no level any more; where a thing runs is the
  muted "op Server A". A certificate check stays with its service or domain: it shows as that
  row's reason ("Certificaat verloopt over 12 dagen"), not as a section of its own; the
  full certificate list is the Domains page (plan 2.4), linked under the section.
- **Per section**: the things that do not work, then the ones that need attention, then one
  line "Nog 6 werken" that opens the rest. Section count: "6 van 8 werken" / "Alle 3 werken".
- **Recent** (collapsed, last 7 days): "21-12-2026 11:31 Back-up werkt niet meer" /
  "... Wiki werkt weer (na 14 min)" / "... Storing Media afgesloten door alex".
- Desktop: same order in one column of max about 720 px; the thing view opens beside it (two
  columns from the design system breakpoint). No tile grid.

### 3.2 Status words and icons (icon shape + word, never colour alone)

| State | Icon (Lucide, already loaded) | NL | EN |
|---|---|---|---|
| healthy | circle-check | Werkt | Works |
| degraded | triangle-alert | Let op | Needs attention |
| failed | octagon-alert | Werkt niet | Not working |
| unknown / stale | circle-help | Geen meting (push: Meldt zich niet) | No reading (Not reporting) |
| paused (plan 3.4) | pause (new to load) | Gepauzeerd tot 22-12-2026 08:00 | Paused until ... |
| never measured | clock | Nog niet gemeten | Not measured yet |

In rows: icon + word. Urgency: only "Dringend" as a text label; the row order carries the rest.
Under the label on the problem view, one line explains it: "Dringend: wordt ook 's nachts gemeld."
/ "Gewoon: wordt tussen 23:00 en 08:00 bewaard tot de ochtend." / "Kan wachten: idem".

### 3.3 Behind a tap

**A thing** (`#/monitoring/thing/<id>`; the old `?sel=<id>` redirects):
```
< Monitoring
Back-up                                 [!] Werkt niet
op Server B (thuis)
[callout when a problem is open: reason, since, link "Bekijk de storing"]

WAT WORDT GECONTROLEERD
[!] Meldt zich · elk uur          Back-up mislukt: schijf vol. 21-12-2026 11:31
[v] Website bereikbaar · app.example.test · elke minuut      Antwoord in 120 ms
[v] Certificaat · app.example.test       Geldig tot 14-03-2027 (83 dagen)
    per row behind a tap: [Nu controleren] [Bewerken] [Pauzeren]   (by permission)

LAATSTE 90 DAGEN
2 dagen met een storing · [bars] · "Dagen met een probleem (2)" list
(under 7 days of data: "Wordt gemeten sinds 21-12-2026. Te kort voor een overzicht.")
Reactietijd laatste 24 uur (only when there is a website check)
> Alle metingen           (collapsed; a list of rows, not a table, at phone width)
```

**A problem** (Storingen tab row, or a row in "Dit werkt nu niet"; `#/monitoring/problem/<id>`).
The five questions, in order:
```
Back-up werkt niet                              (Dringend, when so)
Wat is er:      Back-up mislukt: schijf vol.     (latest summary of the check)
Sinds:          21-12-2026 11:31 (2 uur)
Gemeld:         Mail verstuurd 21-12-2026 11:31
                / "Wacht tot 08:00 (nachtrust)" / "Er is geen mail ingesteld" + link Instellingen
Wat gebeurt er: Concierge: "<laatste notitie>" 21-12-2026 11:40   [Open de zaak]
                / "Nog niemand heeft gekeken."                    [Open de zaak]
                / (no Concierge permission: this line is absent)
Verloop:        11:28 eerste fout · 11:31 storing geopend · 11:31 mail verstuurd
[Nu opnieuw controleren]   [Storing afsluiten...]
```
- "Storing afsluiten" opens a sheet: "Waarom sluit je deze storing af?" (text, required by
  the API) + "Afsluiten". Under it one line: "Komt de fout terug, dan opent er een nieuwe storing."
- Closed problem: "Opgelost 21-12-2026 12:02, na 31 min." or "Afgesloten door alex: <reden>".
- EN: What is wrong / Since / Reported / What is happening / Course of events / Check again
  now / Close this problem / "Nobody has looked yet." / "Solved ..., after 31 min."

**Concierge link.** A monitoring incident already opens one case per check (kind
`monitoring.incident`, subject `check:<id>`, in `mvd/concierge/cases.py`). The page fetches
`GET /api/concierge/cases` only when the person holds the case read action, matches on that
subject, shows the last note and links to `#/concierge/cases/<id>`. The case links back to
`#/monitoring/problem/<id>` (the signal data already holds the incident number). Reception
shows the case, not the incident, as the plan says (section 4).

### 3.4 Storingen tab
Open first (same rows as "Dit werkt nu niet"), then "Opgelost, laatste 7 dagen" with
duration; "Ouder tonen" loads more. Empty: "Geen storingen. De laatste was op 14-12-2026."
/ "Er is nog nooit een storing geweest." EN "No problems. The last one was on ..."

### 3.5 Controles tab (entry point for plan 3.4)
The same three sections, every thing listed (nothing collapsed), each with its checks as
plain rows ("Website bereikbaar · app.example.test · elke minuut · Dringend"). Buttons:
"Iets toevoegen om te bewaken" at the top (EN "Add something to watch") and per thing
"Controle toevoegen". Adding asks in plain words, not in types:
"Wat wil je bewaken?" → Een website of dienst (http) · Een certificaat (tls) · Een domeinnaam
(domain) · Waar een naam naar wijst (dns) · Iets dat zichzelf meldt, zoals een back-up (push)
→ typed form with defaults → "Nu testen" → "Opslaan". Urgency is a choice of three with the
explanation lines from 3.2, not a number. "Hoe vaak" is a choice: elke minuut, elke 5 minuten,
elk uur, elke dag. A person without `monitoring.registry.manage` sees the list read only.
One-time import (plan 3.4): callout on this tab "Er staan 17 dingen en 18 controles in het
oude bestand. [Bekijk en neem over]".

### 3.6 Empty and error states
- Nothing watched: "Er wordt nog niets bewaakt." + [Voeg het eerste toe] (and [Neem het
  bestaande bestand over] when one is configured). EN "Nothing is watched yet." No variable names.
- Registry broken: "De lijst met controles heeft een fout, dus er wordt niets gemeten."
  + link to Controles / Instellingen. EN "The list of checks has an error, so nothing is measured."
- Things exist, nothing measured yet: "Nog niets gemeten. De eerste meting komt binnen een
  minuut." + [Nu controleren].
- All good: the one sentence, the three sections each as one collapsed line, "Recent"
  collapsed. The page fits on one phone screen.
- Run button: "Bezig met controleren..." → "Klaar: 18 gecontroleerd, 3 werken niet." / "Er
  loopt al een controle. Probeer het zo opnieuw."

### 3.7 Rules kept
Design-system classes and tokens only (list rows, callout, details, sheet); no tile colours
of its own. Each row is one link of at least 44 px; headings h1 > h2 per section; the status
sentence is `role="status"` and is not re-announced on the minute refresh unless it changed;
focus stays put on refresh (as now). Dates `dd-mm-yyyy`, 24 h, relative only in brackets.
All texts in both catalogues; old keys `monitoring.kpi.*`, `monitoring.group.all_on`,
`monitoring.incident.number`, `monitoring.incident.severity` go.

## 4. API: what exists, what to add

**Exists and is enough for most of it**
- `GET /status`: `configured`, `generated_at`, `status`, `counts` (per check), `tree` (per
  node: id, kind, name, status, counts, children, checks with id, type, severity, status,
  summary nl/en, observed_at, stale, measured, metrics, facts, incident), `incidents`
  (id, check, system, system_name, severity, status, opened_at), `timeline` (7 days).
- `GET /systems/{id}/history`: 90 days, response times, latest measurements, uptime.
- `GET /incidents?state=`, `POST /checks/run` (all or one), `POST /incidents/{id}/close`.
- Concierge: `GET /concierge/cases`, `/cases/{id}`, notes, close.
- The regrouping by kind, the "things" count, the folding under a silent machine and all
  wording can be done in the page from `tree`. No server change needed for the first version.

**Small additions (in order of value)**
1. `GET /status` → `last_run_at` (time of the newest generated observation), so the page can
   say "Laatst gecontroleerd" and warn when the timer stopped. Today `generated_at` is just now.
2. Incident rows (in `/status` and `/incidents`) and timeline rows: `summary` {nl, en} of the
   latest observation and `system_name` (timeline has only the check id), plus `type`.
3. Check entries: `target` (host of the url, host, or domain name; never the full url) and
   `interval_seconds`, for "Website bereikbaar · app.example.test · elke minuut".
4. Incident: notice state from the outbox: `notified_at`, `held_until` (quiet hours), and
   in `/status` `mail_configured` (boolean), for the "Gemeld" line.
5. `GET /incidents/{id}`: one incident with its course (first bad measurement, opened,
   notices, closed) so the problem view has an address that also works for closed ones.
6. History: `first_measured_at`, so a young system shows "te kort" instead of 0,00%.
7. Optional `label` on a check (plan 3.4 tables) for an own name; without it the page
   uses type + target.
8. Plain summaries in the runner for network errors instead of the raw exception text
   ("Geen antwoord van de server", "Deze naam bestaat niet", "Verbinding geweigerd").
9. Optional `GET /concierge/cases?kind=&subject=` filter (the page can filter itself first).
10. Plan 3.4 routes for the Controles tab (systems, checks, pause, test, import, export).

**Seen while testing (worth a look, not design)**
- An `http` check with `contains = "ok"` against a local test server that answered `ok`
  failed with "Geen antwoord: [Errno 9] Bad file descriptor", while two checks on the same
  address without `contains` were healthy. I did not look for the cause.
- An `http` check with `slow_ms = 1` answered in 1-2 ms and stayed healthy, so I got no
  "Verminderd" state on screen; the degraded wording above is designed from the code only.
