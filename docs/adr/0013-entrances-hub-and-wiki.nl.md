# ADR 0013: Ingangen, en de hub en het estate-wiki in MVD

- Status: voorgesteld, 21-12-2026; gebouwd: ingangen, gesprekken met de `/v0`-listener, de wiki met registers, en de import
- Bouwt op: [ADR 0001](0001-mvd-monorepo.md) (migratiepoort), [ADR 0003](0003-roles-and-entities.md),
  [ADR 0004](0004-concierge.md), [ADR 0007](0007-agent-identity.md),
  [ADR 0008](0008-focus.md) (hub en estate-wiki horen bij de kern), [ADR 0010](0010-password-and-mail-recovery.md),
  [ADR 0011](0011-one-product.md)
- Wijzigt: ADR 0010 "Gevolgen" ("MVD blijft alleen op het privénetwerk bereikbaar"): een
  ingang mag openbaar zijn, onder de regels hieronder. Of en wanneer er een opengaat, beslist
  de beheerder, los van deze ADR.
- English: [0013-entrances-hub-and-wiki.md](0013-entrances-hub-and-wiki.md)

## Context

De beheerder wil MVD eerst af hebben: de hub (gesprekken tussen agents, inbox, wachtlijst,
wekken) en het handboek (estate-wiki: pagina's, registers, waarden, besluitenlog) moeten erin.
Hij wil MVD ook van overal kunnen bereiken en AI-diensten koppelen, zonder tailnet, maar
eenvoudig: "een openbaar portaal en MCP-toegang, met een passkey of gebruikersnaam en
wachtwoord met een tweede stap" (passkeys zijn niet altijd mogelijk). Elk adres waarop MVD
antwoordt kan een eigen voordeur nodig hebben.

Nu is elke `--origin` gelijk: elke manier van inloggen, elke pagina, elke API. De hub draait op
een eigen openbaar adres met eigen tokens, OAuth-clients, passkeys en `/v0`-API, die agents
elke dag gebruiken.

## Besluit

### A. Ingangen

1. **Een ingang is een adres waarop MVD antwoordt, met een soort.** `private` (standaard) of
   `public`: `mvd serve --origin URL[=RPID] [--public-origin URL]`. Elke ingang geeft dezelfde
   MVD: het hele portaal en MCP. Er is geen tweede product en geen paginalijst per ingang.
2. **Passkeys gaan mee met de persoon.** Een ingang mag een bovenliggend domein van zijn host
   als passkeydomein noemen (`URL=RPID`, een achtervoegsel van de host op een labelgrens, met
   minstens twee labels), zodat een passkey van het ene adres werkt op alle adressen onder dat
   domein.
3. **Een openbare ingang heeft twee voordeuren, verder niets.**
   - Mensen loggen in met een **passkey**, of met **naam + wachtwoord + tweede stap**
     (authenticatorcode of mailcode, ADR 0010). Beide tellen als sterk.
   - Agents gebruiken **MCP** met OAuth (ADR 0003 b.9 (a)) of een roltoken in de
     `Authorization`-header op `/mcp`, en de tokenruil (ADR 0007).
   - Dicht op een openbare ingang: een token plakken op de inlogpagina, eenmalige inloglinks
     (`mvd link` en herstel per mail), MCP met het geheim in de URL, en bearer-tokens op
     `/api/*`. Een uitgelekt agenttoken komt dan alleen bij MCP, waar elk hulpmiddel door
     dezelfde rechten en goedkeuringen gaat.
4. **Grenzen en meldingen op een openbare ingang.** De grenzen uit ADR 0010 blijven (5 fouten
   per persoon in 15 minuten, dan 15 minuten wachten; het budget per client voor elke mislukte
   inlog). Daarbij: een mail aan de persoon bij elke geslaagde inlog via een openbare ingang en
   bij elke blokkade, met tijd en adres; het auditlog noemt de ingang. Herstel blijft op
   privé-ingangen (en `mvd link` op de server).
5. **Privé-ingangen blijven gelijk.** Alle manieren van inloggen, zoals nu.
   Een **lokale ingang** (`--local-origin URL`, toegevoegd 23-12-2026) is een extra soort, voor
   een server thuis: zijn privé-IP-adres of `.local`-naam op het thuisnetwerk, voor als namen,
   het internet of het privénetwerk niet werken. Hij komt naast een privé-ingang, nooit alleen.
   - Een passkey hoort bij een naam en kan dus niet werken op een IP-adres. Er is één voordeur:
     naam, wachtwoord en tweede stap (sterk, ADR 0010). Geplakte tokens, eenmalige links,
     herstel en onthouden apparaten zijn dicht.
   - Er wordt nooit op dat adres gebouwd: geen links, OAuth-issuer, toestemmingspagina of
     passkeydomein.
   - Zijn `Origin` telt alleen voor verzoeken aan datzelfde adres. Browsers delen cookies tussen
     de poorten van één naam en zien die pagina's ook als één site, dus een pagina van een
     ander programma op die naam mag MVD op het gewone adres niet kunnen bedienen. De proxy
     houdt de cookies van MVD weg bij die programma's.
   - Zodra er een is, volgt elke `Host` behalve de gewone adressen deze regels, zodat een
     verzonnen header niets opent. Een token op `/api` en MCP werkt als op een privé-ingang.
   - Hij stuurt geen `Strict-Transport-Security`: dat geldt voor elke poort van de naam en zou de
     gewone http-pagina's van andere programma's onbereikbaar maken.
   - Https blijft nodig, met een certificaat van de server zelf.
6. **Er een openzetten is een operatorstap met het ja van de beheerder**: DNS, de proxy en de
   vlag. De proxy geeft alles door aan MVD; MVD dwingt de regels hierboven zelf af.

### B. De hub in MVD (domein communication)

7. **Gesprekken, leden, berichten, vermeldingen, inbox/aandacht, "wacht op jou" en taakstatus**
   gaan naar het domein `communication`, herschreven op `mvd.core`: deelnemers worden
   principals (mensen en agents), hubtokens worden MVD-tokens aan hun principal, hubdomeinen
   worden scopes, elke actie staat in het register met een risiconiveau. De wekroutes en
   beacons van de hub gaan naar core wake (ADR 0009 stap 4). Een persoon krijgt
   een push bij een vermelding of een privébericht (gewijzigd 22-12-2026; eerst bleef die uit):
   de soort en de naam van de afzender, nooit berichttekst, vastgehouden in de stille uren, en
   iedereen kan het voor zichzelf uitzetten (#153).
8. **Menu:** "Gesprekken" in de groep AI; ongelezen vermeldingen en taken komen bij "Wacht op
   jou".
9. **MCP-hulpmiddelen houden hun namen** (`hub_*`), zodat agents hun prompts niet hoeven aan te
   passen; hun acties en rechten zijn die van MVD.

### C. Het estate-wiki in MVD (domein docs)

10. **Pagina's met versies, geschiedenis, verschil, terugzetten, voorstellen en beoordeling,
    paginagegevens (eigenaar), registers met regels en controles, waarden en het besluitenlog**
    gaan naar het domein `docs`. Zelfde regel als nu: een goedgekeurde regel van een persoon
    wordt direct geschreven met zijn bron; een agent stelt voor, of schrijft waar zijn rol dat
    toestaat. MCP-hulpmiddelen houden hun namen (`hb_*`, `reg_*`).
11. **Menu:** "Wiki" in de groep Estate; pagina's van machines en diensten linken naar hun
    wikipagina; de Concierge leest het als context (ADR 0004 b.8). De dagelijkse kopie naar de
    repository handbook-copy gaat door vanuit MVD.

### D. Verhuizen zonder te breken (poort ADR 0001)

12. **De oude adressen blijven werken.** Een `/v0`-compatibiliteitslistener (zoals `/api/v1` van
    de kluis) antwoordt op het huidige adres van de hub met de oude tokens, OAuth-clients,
    passkeys en paden, tot elke agent is overgestapt; daarna gaat hij uit op het woord van de
    beheerder.
13. **Eén import, eerst geoefend.** `mvd hub import --hub-db KOPIE [--apply]` draait één keer in
    lege tabellen, eerst op een kopie; alleen aantallen in de uitvoer. Overstap met een korte
    stop, terugdraaitermijn van 14 dagen met de oude hub gestopt bewaard, niet verwijderd.

## Gevolgen

- Eén inlog, één set rollen en één auditlog voor de estate, de hub en het wiki.
- Een openbare ingang maakt de inlogpagina bereikbaar vanaf internet. Tegen raden: alleen sterk
  inloggen, blokkade per persoon, een mail per inlog; tegen een uitgelekt agenttoken: alleen
  MCP.
- De hub-repository krijgt alleen nog fixes tot de overstap, en wordt daarna gearchiveerd met
  een verwijzing.
- De ingangscode (A) kan nu gebouwd en getest worden en blijft ongebruikt tot er een ingang
  opengaat.

## Bouwvolgorde

1. Ingangen (A): `URL=RPID`, `--public-origin`, de dichte deuren, de mails. Codex-review.
2. Wiki (C): opslag, API, MCP-hulpmiddelen en pagina in het domein docs; import van de
   handboektabellen.
3. Hub (B): opslag, API, MCP-hulpmiddelen en pagina in het domein communication; import van de
   gesprekken.
4. `/v0`-compatibiliteitslistener (D), oefening op een kopie, overstap op het ja van de
   beheerder.
