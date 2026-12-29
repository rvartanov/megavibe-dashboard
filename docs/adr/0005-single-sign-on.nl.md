# ADR 0005: Eén aanmelding voor elke dienst van het estate

- Status: voorgesteld, 18-12-2026. Gebouwd: stap 1 (OpenID Connect, dienstenregister,
  `core.service.use`, afmelden via het achterkanaal) en stap 2 (doorgestuurde aanmelding met
  het proxyrecept), beschreven in [docs/sso.md](../sso.md) (Engels). Niet gebouwd: de nooddeur en het draaiboek per dienst (besluit 9), een
  post-quantumhandtekening (besluit 10), en stap 3 en 4 (de proef en de overige diensten)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) besluit 4 (één aanmelding, van `core`),
  [ADR 0002](0002-connections.nl.md) (koppelingen), [ADR 0003](0003-roles-and-entities.nl.md)
  (rollen, groepen, rechten)
- English: [0005-single-sign-on.md](0005-single-sign-on.md)

## Aanleiding

De regel van de beheerder: MVD werkt met één aanmelding, en aanmelden bij MVD is aanmelden bij
elke dienst die bij het estate hoort. ADR 0001 geeft al één aanmelding voor alles *binnen* MVD,
maar zegt ook dat diensten hun eigen aanmelding houden tot ze verhuizen. Een aantal
webinterfaces blijft een tijd of voorgoed buiten MVD: de hub tot hij verhuist, de spraakrelay,
de bezoekersstatistieken, hulpmiddelen van derden achter de estate-proxy. Nu heeft elk een eigen
login, eigen passkeys en een eigen afmelding.

## Besluit

1. **MVD is de identiteitsdienst van het estate voor personen.** `core` voegt OpenID Connect
   toe bovenop de bestaande OAuth-server: autorisatiecode met PKCE (S256), de scope `openid`,
   een ID-token, discovery (`/.well-known/openid-configuration`) en een sleutelset
   (`/oidc/jwks`). Iemand meldt zich één keer aan bij MVD (passkey, zoals nu) en geen
   gekoppelde dienst vraagt het opnieuw zolang die aanmelding loopt.
2. **Een dienst is een geregistreerde client, nooit zelf aangemeld.** De beheerder (of een rol
   met `core.service.manage`) registreert elke dienst met zijn exacte terugkeeradressen en
   afmeldadres. Een dienst die een geheim kan bewaren is een vertrouwelijke client; het geheim
   wordt als digest bewaard en één keer getoond. Dynamische registratie blijft beperkt tot
   MCP-clients (ADR 0003 besluit 9a).
3. **Wie een dienst mag gebruiken is een recht.** Elke geregistreerde dienst heeft de actie
   `core.service.use` met scope `service:<naam>`, toe te kennen zoals elk recht: aan een
   persoon, een groep of een rol (ADR 0003). Zonder dat recht weigert MVD bij de aanmelding en
   ziet de dienst de persoon nooit. Een dienst krijgt alleen wat hij nodig heeft: een vaste
   subject-id per dienst (niet de principal-id van MVD) en de weergavenaam. Geen e-mailadres,
   tenzij de dienst niet zonder kan. **Wat iemand binnen een dienst mag, bepaalt de dienst zelf**
   (gewijzigd 29-12-2026; daarvoor zou MVD rollen per dienst meegeven). MVD zegt alleen wie het
   is en dat die binnen mag.
4. **Doorgestuurde aanmelding voor diensten zonder aanmeldcode.** Voor een webinterface zonder
   OpenID Connect vraagt de estate-proxy MVD vóór elk verzoek (`/api/core/forward-auth`, de
   forward-auth-functie van de proxy). MVD antwoordt ja met een ondoorzichtige gebruikers-id en
   naam in headers, of stuurt de browser naar de aanmelding van MVD. De dienst krijgt een eigen
   cookie op zijn eigen host via een eenmalige code; het sessiecookie van MVD verlaat de host
   van MVD nooit. De dienst accepteert die headers alleen van de proxy.
5. **Eén sessie, één keer afmelden.** Dienstsessies duren hooguit een uur en worden stil
   verlengd zolang de MVD-sessie loopt. Afmelden bij MVD (of de beheerder die een sessie
   beëindigt of een recht intrekt) beëindigt ze: OpenID Connect-clients krijgen een afmelding
   via het achterkanaal, en doorgestuurde aanmelding controleert de MVD-sessie minstens eens per
   minuut opnieuw. Een afmeldbericht houdt dezelfde `jti` als MVD het opnieuw stuurt, zodat een
   dienst een herhaling kan overslaan (gewijzigd 29-12-2026; eerder had elke poging een eigen
   `jti`).
6. **De sterkte reist mee met de aanmelding.** Het ID-token zegt hoe iemand zich aanmeldde
   (`amr`, `acr`: passkey of tweede stap) en wanneer (`auth_time`). Een dienst die voor een
   riskante stap een verse passkey nodig heeft, vraagt dat met `max_age`; MVD vraagt dan om de
   passkey, niet de dienst.
7. **Agents blijven zoals ze zijn.** Dit is voor personen in een browser. Agents en AI-diensten
   houden bearer-tokens en OAuth voor MCP; een dienst die een agent aanroept krijgt zijn
   toegang via een koppeling (ADR 0002), nooit via de aanmelding van een persoon.
8. **MVD is een optie, naast een andere ingang** (gewijzigd 28-12-2026; eerder ging de oude login
   uiteindelijk uit). Eén dienst tegelijk krijgt de MVD-aanmelding naast de eigen. Elk bestaand
   account wordt één keer aan een principal gekoppeld, door de persoon die er is aangemeld (geen
   automatische koppeling op naam of e-mailadres). De eigen aanmelding van de dienst blijft
   werken, en een dienst die er niet klaar voor is blijft zoals hij is.
   [connect-app.md](../connect-app.md) (Engels) zegt hoe.
9. **Een ingang als MVD plat ligt.** Voor een dienst met een eigen aanmelding is dat de andere
   ingang van besluit 8. Een dienst zonder, achter doorgestuurde aanmelding, houdt een nooddeur
   voor de beheerder: standaard uit, alleen aan te zetten vanaf de machine zelf, en zichtbaar in
   een logboek. Het [draaiboek](../emergency-door.nl.md) zegt hoe je hem opent en sluit.
10. **Sleutels en versleuteling.** ID-tokens worden ondertekend met Ed25519-sleutels van
    `core` (privésleutel versleuteld opgeslagen, jaarlijks vernieuwd, de oude sleutel blijft
    gepubliceerd tot zijn tokens verlopen zijn). Zodra JOSE een vaste post-quantum handtekening
    heeft (ML-DSA), voegt MVD die toe naast Ed25519 (huisregel over post-quantum versleuteling).
    Het transport blijft TLS met de hybride post-quantum sleuteluitwisseling.

## Wat deze ADR nog niet besluit

- Welke publieke producten met eigen eindgebruikers (zoals de trainingsapps) MVD alleen
  gebruiken voor de aanmelding van hun beheerder, en wanneer. Hun eindgebruikers houden eigen
  accounts.
- De volgorde van de diensten na de eerste; de eerste is die met de eenvoudigste login, als
  proef.

## Gevolgen

- Eén passkey en één keer afmelden voor alles; toegang tot een dienst is een zichtbaar recht in
  MVD.
- Het recht intrekken, of afmelden bij MVD, sluit alleen de weg via MVD. Wie bij een dienst een
  account met een eigen aanmelding heeft, houd je daar buiten.
- Elke gekoppelde dienst hangt voor zijn aanmelding af van MVD. Gezondheid en back-ups van MVD
  wegen zwaarder, en besluit 9 houdt een ingang open als MVD plat ligt.
- Een dienst die later in MVD verhuist, laat zijn clientregistratie gewoon vallen.

## Bouwvolgorde

1. `core`: OpenID Connect op de OAuth-server (ID-token, discovery, sleutelset,
   ondertekensleutels), dienstenregister, `core.service.use`, afmelden via het achterkanaal.
   Codex-review (beveiliging).
2. `core`: het eindpunt voor doorgestuurde aanmelding en het proxyrecept. Codex-review.
3. Proef: één dienst op de testmachine, met zijn nooddeur en draaiboek.
4. De overige diensten één voor één, elk na akkoord van de beheerder.
