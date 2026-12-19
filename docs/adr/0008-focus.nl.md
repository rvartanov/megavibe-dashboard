# ADR 0008: Waar MVD voor is, en wat het aan andere producten laat

- Status: aangenomen, 19-12-2026 (richting van de beheerder)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md), [ADR 0004](0004-concierge.nl.md) (Concierge),
  [ADR 0006](0006-central-routes-dns-certificates.nl.md) (routes per machine)
- English: [0008-focus.md](0008-focus.md)

## Aanleiding

MVD groeide door de eigen diensten van de estate een voor een over te nemen. Het risico is dat
het een kopie wordt van wat al als goed product bestaat: hostingpanelen, DNS-beheer,
serverconsoles, webstatistieken. De richting van de beheerder (19-12-2026): MVD richt zich op
wat uniek is voor een estate-dashboard dat door AI wordt gerund, en neemt geen bestaande
beheerdashboards of controlepanelen over. Bewaking van machines en diensten, Caddy-routes, een
overzicht van diensten en toegang tot machines horen wel bij de estate; een AI-conciërge
bewaakt en beheert alles op de estate, en het dashboard geeft daar het overzicht van.

## Besluiten

1. **MVD is de estate zoals de Concierge hem ziet en runt.** Wat in MVD hoort:
   - Rollen, entiteiten en identiteit van agents: wie wat mag, kortlevende bewijzen, intrekken
     (ADR 0003, ADR 0005, ADR 0007).
   - De Concierge met voorstellen en goedkeuringen: AI stelt voor en handelt binnen zijn rechten,
     een mens beslist over wat risicovol is (ADR 0004).
   - Toegang voor AI-diensten via MCP, per rol.
   - De kluis, zodat agents bij sleutels kunnen zonder meer te zien dan hun rol toestaat.
   - Gesprekken tussen agents en mensen (de hub, zodra die erin gaat).
   - Eén keer inloggen voor elke dienst van de estate.
   - Bewaking van machines en diensten, met meldingen (monitoring).
   - Caddy-routes per aangesloten machine, toegepast door de agent van die machine (ADR 0006).
   - Een overzicht van de diensten op de estate en toegang tot de machines.
   - Een DNS-overzicht voor de beheerder, alleen lezen: waar de namen van de estate naartoe
     wijzen. Records wijzigen alleen als de Concierge erom gevraagd wordt (ADR 0006 besluit 6),
     nooit vanaf een pagina.
2. **Het dashboard toont wat de Concierge bewaakt en beheert.** Elke pagina beantwoordt "hoe
   staat de estate ervoor en waar is een besluit nodig"; het is geen tweede controlepaneel voor
   een product dat er zelf een heeft.
3. **Overgelaten aan andere producten.** MVD heeft geen DNS-bewerkscherm (de eigen console van
   de provider is er een; ADR 0006 besluit 6), bouwt geen eigen webstatistieken en kopieert
   geen serverconsoles, hostingpanelen of andere beheerdashboards. Waar zo'n product bestaat,
   linkt MVD ernaar of laat het de Concierge het gebruiken via een koppeling (ADR 0002), met een
   actie in het register en de gewone rechtencontrole.
4. **Een nieuw domein of nieuwe pagina begint met deze toets.** Gaat het over de estate als
   geheel, over AI die erop handelt, of over wie wat mag? Als het alleen het scherm van een
   bestaand product herhaalt, blijft het eruit.

## Gevolgen

- De DNS-pagina blijft, alleen lezen; een DNS-wijziging is een actie van de Concierge op
  verzoek (ADR 0006).
- De pagina met bezoekersstatistieken wordt geparkeerd.
- Monitoring, routes per machine, de machinelijst en het dienstenoverzicht blijven en groeien
  naar wat de Concierge nodig heeft om te bewaken en te handelen.
