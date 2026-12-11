# ADR 0001: MegaVibe Dashboard (MVD) als één monorepo en één app

- Status: aangenomen door de beheerder, 11-12-2026
- Volledige tekst (Engels): [0001-mvd-monorepo.md](0001-mvd-monorepo.md)

## Besluit in het kort

- LED wordt de MegaVibe Dashboard (MVD): één repo, één app, één release. De repo is privé en
  gaat na de early-development-fase openbaar onder MIT, na een privacycheck van de hele
  geschiedenis.
- Eén Python-pakket `mvd` met een deelpakket per domein: communicatie, documentatie,
  beveiliging, monitoring, systeemdiensten, AI, plus Concierge en de UI (shell en Receptie).
  Een domein importeert alleen `mvd.core`; een test bewaakt dat.
- Eén login: passkeys voor mensen, tokens voor agents, OAuth voor MCP-clients. Tokens worden
  als SHA-256 opgeslagen, zoals in de hub, zodat bestaande tokens blijven werken.
- Eén rechtenmodel: elk domein registreert zijn acties, rolsjablonen bundelen ze, grants geven
  een rol of losse actie aan een mens of agent, eventueel beperkt tot een scope. Standaard
  geweigerd; elke schrijf- of risicovolle actie komt in de auditketen.
- FastAPI zoals VibeSynergy, één API, één MCP-server, één gezondheidsformaat.
- Uiterlijk en interfaceregels zoals VibeSynergy; het hotel-thema vervalt. De Concierge is een
  vast chatvenster. Alles werkt ook zonder AI.
- mvd-agent is het enige deel dat apart wordt geïnstalleerd (per machine), uit dezelfde repo
  en release.
- Bestaande code wordt per domein herzien en herschreven, niet gekopieerd.
- Overstappen gaat per dienst en is doorzichtig: dezelfde adressen, tokens, wachtwoorden en
  passkeys blijven werken. Een dienst gaat pas over als hij de migratiepoort haalt: tokens en
  rechten precies gelijk, passkeys op hun oorspronkelijke adres, wachtwoorden en sessies,
  OAuth-clients, oude adressen en paden, webhooks, en een geoefende terugweg die ook data
  van na de overstap meeneemt. Tot dan wordt de oude repo onderhouden.
