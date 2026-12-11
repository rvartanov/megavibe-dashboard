# Changelog / Wijzigingen

## Unreleased / Niet uitgebracht

- ADR 0001: LED becomes the MegaVibe Dashboard (MVD), one monorepo and one app with domains, one sign-in, one permission model and the VibeSynergy look. New README and agent rules.
- ADR 0001: LED wordt de MegaVibe Dashboard (MVD), één monorepo en één app met domeinen, één login, één rechtenmodel en het uiterlijk van VibeSynergy. Nieuwe README en agentregels.

- Modules keep their own repositories (decision of 11 December 2026): removed the empty `led/hub`, `led/vault` and `led/proxy` packages, and updated the README and migration roadmap.
- Modules houden hun eigen repo (besluit van 11 december 2026): de lege pakketten `led/hub`, `led/vault` en `led/proxy` verwijderd, README en migratieplan bijgewerkt.

- Phase 1, piece 1: the package layout, the `led` command (`--version`, `audit verify`), CI on x86-64 and arm64, and the shared foundation: storage with migrations and the backup marker, the audit chain, the internal protocol with operation journal, and English and Dutch texts.
- Fase 1, stuk 1: de pakketindeling, het commando `led` (`--version`, `audit verify`), CI op x86-64 en arm64, en de gedeelde basis: opslag met migraties en de back-upmarkering, de auditketen, het interne protocol met operatiejournaal, en teksten in het Engels en Nederlands.

- Added the phase 1 plan: twelve pieces, their order and what each must prove. Choosing what the phone shows moves to phase 1 with the first channel, Web Push.
- Plan voor fase 1 toegevoegd: twaalf stukken, hun volgorde en wat elk moet bewijzen. Kiezen wat de telefoon laat zien komt in fase 1, samen met het eerste kanaal, Web Push.

- Second independent review of the domain, inventory, signal and landscape pages; all fifteen findings adopted in a new Safeguards page.
- Tweede onafhankelijke beoordeling van de pagina's over domeinen, inventaris, signalen en landschap; alle vijftien bevindingen verwerkt in een nieuwe pagina Waarborgen.

- Added the Memory domain (the personal database of the owners).
- Het domein Geheugen (de persoonlijke database van de eigenaren) toegevoegd.

- Added the House domain (home automation) and a survey of existing products with what LED learns from them.
- Het domein Huis (domotica) toegevoegd, en een overzicht van bestaande producten met wat LED ervan leert.

- Defined a standalone LED product, adapter boundaries and optional installation bundle.
- Zelfstandig LED-product beschreven, inclusief grenzen voor koppelingen en de optionele installatiebundel.

- Added the Hotel Luxor mascot to both READMEs.
- De mascotte Hotel Luxor toegevoegd aan beide README-bestanden.

- Rewrote the design: LED becomes the single product with Routes, Vault, Agents and Hub as modules, one sign-in, one API and MCP server, and the Concierge.
- Ontwerp herschreven: LED wordt het ene product met Routes, Kluis, Agents en Hub als onderdelen, één aanmelding, één API en MCP-server, en de Conciërge.
