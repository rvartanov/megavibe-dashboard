# Changelog / Wijzigingen

## Unreleased / Niet uitgebracht

- Passkey sign-in and browser sessions in core: people sign in with a passkey (WebAuthn, `webauthn` 3.0.1) or a token and then use an HttpOnly session cookie (`__Host-mvd_session`; only a digest is stored, a session ends with its token and never outlives it); each passkey stores the RP ID it was registered with and owns a token, so removing it ends its sessions; challenges are single use, expire after five minutes and are bound to the browser; cookie requests that change something must come from our own origin; `mvd serve --origin https://...` sets the public addresses (none: passkeys answer 404, tokens keep working); `mvd link` makes a one-time sign-in link for recovery; the sign-in screen offers the passkey, a Passkeys page adds and removes your own, and there is a sign-out button. Session rules: the cookies are `__Host-mvd_session` and `__Secure-mvd_passkey_binding`; a session ends after 30 minutes without requests; only a fresh (at most 15 minutes), full browser session, never a bearer token or a restricted token, lists, adds or removes passkeys; failed sign-ins are throttled per client address (30 per 10 minutes, 429) and their audit is bounded per minute; with configured origins only those count as same origin; a passkey needs its user handle at sign-in. Throttling never blocks a valid token, counts IPv6 per /64, and reads the client address from a proxy only when it is named with `mvd serve --trusted-proxy`.
- Passkey-inloggen en browsersessies in core: mensen loggen in met een passkey (WebAuthn, `webauthn` 3.0.1) of een token en gebruiken daarna een HttpOnly-sessiecookie (`__Host-mvd_session`; alleen een digest wordt bewaard, een sessie eindigt met zijn token en duurt nooit langer); elke passkey bewaart de RP-ID waarmee hij is aangemaakt en heeft een eigen token, dus verwijderen beëindigt de sessies ervan; challenges zijn eenmalig, verlopen na vijf minuten en horen bij de browser; cookie-verzoeken die iets wijzigen moeten van onze eigen origin komen; `mvd serve --origin https://...` stelt de openbare adressen in (geen: passkeys geven 404, tokens blijven werken); `mvd link` maakt een inloglink voor één keer voor herstel; het inlogscherm biedt de passkey aan, een pagina Passkeys voegt eigen passkeys toe en verwijdert ze, en er is een uitlogknop. Sessieregels: de cookies heten `__Host-mvd_session` en `__Secure-mvd_passkey_binding`; een sessie eindigt na 30 minuten zonder verzoeken; alleen een verse (hoogstens 15 minuten), volledige browsersessie, nooit een bearer-token of beperkt token, toont, voegt toe of verwijdert passkeys; mislukte logins worden per clientadres afgeremd (30 per 10 minuten, 429) en hun audit is per minuut begrensd; met ingestelde origins telt alleen een daarvan als eigen origin; een passkey heeft bij het inloggen zijn user handle nodig. De rem blokkeert nooit een geldig token, telt IPv6 per /64 en neemt het clientadres alleen over van een proxy die met `mvd serve --trusted-proxy` is genoemd.

- MVD skeleton: the `mvd` package with a sub-package per domain and the `mvd-agent` workspace member; core with the action registry, role templates and scoped grants, principals and tokens (hub-compatible digests), one checked and audited path per action, events and the domain contract; FastAPI app with security headers, `/health`, the core API, the shell in the design-system domain layout with the Reception and the Concierge chat panel (answers without AI); commands `mvd init` and `mvd serve`. Removed the old `led` package, the Unix-socket protocol and the module stubs. Opening a new store no longer fails when several processes switch it to WAL at once. Review hardening: grants and tokens never exceed the granter (action, wildcard and scope), tokens can be restricted to actions and a scope, an action and its audit entry commit together, refused sign-ins and refused reads are audited.
- MVD-skelet: het pakket `mvd` met een deelpakket per domein en `mvd-agent` als workspace-lid; core met acties, rolsjablonen en grants met scope, mensen en agents met tokens (compatibel met de hub), één gecontroleerd en geaudit pad per actie, events en het domeincontract; FastAPI-app met beveiligingsheaders, `/health`, de core-API, de shell in de domeinindeling van het design system met de Receptie en het Concierge-chatvenster (antwoordt ook zonder AI); commando's `mvd init` en `mvd serve`. Het oude pakket `led`, het Unix-socketprotocol en de modulestubs zijn weg. Een nieuwe opslag openen faalt niet meer als meerdere processen tegelijk naar WAL schakelen. Na review: grants en tokens gaan nooit verder dan wat de gever heeft (actie, wildcard en scope), tokens kunnen beperkt worden tot acties en een scope, een actie en haar auditregel worden samen opgeslagen, geweigerde logins en leesacties komen in de audit.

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
