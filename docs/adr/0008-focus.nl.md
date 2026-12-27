# ADR 0008: Waar MVD voor is, en wat het aan andere producten laat

- Status: aangenomen, 19-12-2026 (richting van de beheerder); gewijzigd 22-12-2026: bezoekcijfers
  van de publieke sites horen bij MVD; tools buiten MVD kunnen sinds
  [ADR 0027](0027-modules.nl.md) als module meedoen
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

1. **MVD is de estate zoals de Concierge hem ziet en runt.** De kern, in de woorden van de
   beheerder (19-12-2026):
   - De Concierge, die alles kan (ADR 0004), binnen de goedkeuringen hieronder.
   - De hub: gesprekken tussen agents en mensen.
   - De kluis (de voormalige Secrets Service).
   - De estate-wiki.
   - Toegang van agents tot de onderdelen van de estate, en bewijs van wie ze zijn (ADR 0003,
     ADR 0007), met toegang voor AI-diensten via MCP, per rol.

   Rond die kern, ook in MVD:
   - Eén keer inloggen voor mensen (ADR 0005).
   - Rollen en rechten met goedkeuring: risicovolle stappen wachten op een mens, en alles komt
     in het logboek.
   - Bewaking van machines en diensten, met meldingen (monitoring).
   - De mvd-agent op elke machine: meldt de stand van de machine, past de Caddy-routes toe
     (ADR 0006) en draagt de tunnel naar de machine; later volgen meer modules.
   - Een overzicht voor de beheerder van de diensten, de machines en DNS (alleen lezen; records
     wijzigen alleen als de Concierge erom gevraagd wordt, ADR 0006 besluit 6, nooit vanaf een
     pagina).
   - Een takenlijst (kanban).
   - Wekken per agent: push, webhook of een vaste ronde.

   Alles werkt ook zonder AI.
2. **Het dashboard toont wat de Concierge bewaakt en beheert.** Elke pagina beantwoordt "hoe
   staat de estate ervoor en waar is een besluit nodig"; het is geen tweede controlepaneel voor
   een product dat er zelf een heeft.
3. **Overgelaten aan andere producten.** MVD heeft geen DNS-bewerkscherm (de eigen console van
   de provider is er een; ADR 0006 besluit 6) en kopieert geen serverconsoles, hostingpanelen of
   andere beheerdashboards. Waar zo'n product bestaat,
   linkt MVD ernaar of laat het de Concierge het gebruiken via een koppeling (ADR 0002), met een
   actie in het register en de gewone rechtencontrole.
4. **Een nieuw domein of nieuwe pagina begint met deze toets.** Gaat het over de estate als
   geheel, over AI die erop handelt, of over wie wat mag? Als het alleen het scherm van een
   bestaand product herhaalt, blijft het eruit.
5. **Bezoekcijfers van de publieke sites horen erbij** (22-12-2026, in plaats van de eerdere keuze
   om webstatistieken buiten MVD te laten). Of iemand een dienst gebruikt hoort bij de stand van de
   estate, en de toegangslogs staan al op de machine. Het blijft klein: totalen per site en dag,
   geen adres bewaard, geen script of cookie in de sites, en niemand gevolgd van de ene op de andere
   dag. Een campagne, een trechter of een profiel van een bezoeker blijft bij producten die daarvoor
   gemaakt zijn.

## Gevolgen

- De DNS-pagina blijft, alleen lezen; een DNS-wijziging is een actie van de Concierge op
  verzoek (ADR 0006).
- De pagina Bezoekers toont de cijfers (`docs/domains/monitoring.md`), met een eigen recht.
- RelaySynergy hoort niet bij de kern; later (lage prioriteit) kan het de stem van MVD en de Concierge worden.
- Monitoring, routes per machine, de machinelijst en het dienstenoverzicht blijven en groeien
  naar wat de Concierge nodig heeft om te bewaken en te handelen.
