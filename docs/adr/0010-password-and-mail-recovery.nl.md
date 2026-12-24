# ADR 0010: Inloggen met wachtwoord en tweede stap, en herstel per mail

- Status: aangenomen, 20-12-2026 (op verzoek van de beheerder: een passkey werkt niet op elk
  apparaat, en zonder passkey of token kwam je er niet in)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) (één keer inloggen), de MegaVibe
  beveiligingsbasis paragraaf 3 en interfaceregel 47 van het design system (de tweede stap)
- Wijzigt: "alleen passkeys voor personen" in `docs/migration/production.md`
- English: [0010-password-and-mail-recovery.md](0010-password-and-mail-recovery.md)

## Aanleiding

Personen loggen in MVD in met een passkey; een geplakt token en een eenmalige link die op de
server is gemaakt (`mvd link`) zijn de andere wegen. Een passkey staat in een apparaat of een
wachtwoordmanager. Op een vers geïnstalleerde machine, of in een browser zonder passkey-opslag,
kan iemand pas inloggen als de beheerder op de server een link maakt. De basis vraagt om
passkeys en, bij een wachtwoord, een tweede factor; regel 47 beschrijft de tweede stap.

## Besluiten

1. **Een persoon kan een wachtwoord instellen.** De inlognaam is de MVD-naam van de persoon.
   Het wachtwoord wordt alleen als Argon2id-hash bewaard. 10 tot 200 tekens; geen andere
   samenstellingsregels en geen verloopdatum.
2. **Een wachtwoord werkt nooit alleen.** Na een goed wachtwoord vraagt het inloggen om een
   tweede stap: standaard een code uit een authenticator-app (TOTP, RFC 6238, 6 cijfers,
   30 seconden), met "stuur een code per mail"; een mailcode (6 cijfers, 10 minuten,
   5 pogingen) als er geen authenticator is. Een wachtwoord kan alleen worden ingesteld als er
   een tweede stap is (een bevestigde authenticator of een bevestigd mailadres), en de laatste
   tweede stap kan niet weg zolang er een wachtwoord is. Een fout wachtwoord en een onbekende
   naam krijgen hetzelfde antwoord.
3. **Herstel per mail.** "Geen toegang?" op de inlogpagina vraagt een naam. Heeft die persoon
   een bevestigd mailadres, dan stuurt MVD daar een eenmalige inloglink heen: dezelfde link als
   `mvd link` (werkt één keer, 15 minuten). De pagina geeft altijd hetzelfde antwoord, of de
   naam nu bestaat of een adres heeft of niet. Na de link voegt de persoon een passkey, een
   wachtwoord of een authenticator toe.
4. **Mailadres per persoon.** Een persoon voegt op de accountpagina een mailadres toe en
   bevestigt het met een code die erheen gaat. Alleen een bevestigd adres wordt gebruikt.
   Zonder mailinstellingen op de server zijn mailcodes en herstel niet beschikbaar en zegt de
   pagina waarom.
5. **Waar een inlog voor telt.** Een wachtwoord met tweede stap telt als sterke inlog, net als
   een passkey: het mag kluiswaarden tonen, instructies aan de Concierge geven en via single
   sign-on bij andere diensten inloggen (waar tot nu toe een passkey-sessie nodig was). Een
   eenmalige link (van `mvd link` of van herstel) en een geplakt token tellen niet als sterk.
6. **Inlogmethoden beheren.** Alleen de persoon zelf, in een verse browsersessie (minder dan
   15 minuten geleden ingelogd), stelt het wachtwoord, de authenticator en het mailadres in of
   haalt ze weg. Een authenticator die wordt ingesteld blijft op de server bewaard tot de eerste
   code is bevestigd (dus ook na herladen) en vervalt na 15 minuten. Dat geldt ook bij het
   vervangen van een authenticator: de huidige blijft werken tot de eerste code van de nieuwe
   is bevestigd. Een passkey is de uitzondering op het hervatten: die wordt in één stap gemaakt
   in het eigen venster van de browser, dat na herladen niet verder kan, dus er wordt niets
   bewaard om te hervatten; de challenge vervalt na 5 minuten en de persoon voegt de passkey
   opnieuw toe. Elke wijziging stuurt een
   beveiligingsmail naar het bevestigde adres (als dat er is) en beëindigt de andere
   wachtwoordsessies van de persoon.
7. **Grenzen.** Mislukte wachtwoorden en codes tellen mee voor de client (zoals elke mislukte
   inlog nu) en voor de persoon: na 5 mislukkingen in 15 minuten wacht het inloggen met
   wachtwoord voor die persoon 15 minuten. Hooguit 3 mailcodes of herstelmails per persoon per
   uur. Een TOTP-code werkt één keer. Alles wordt gelogd zonder geheimen of codes.

8. **Onthouden apparaten** (toegevoegd 22-12-2026). Iemand mag ingelogd blijven op een eigen
   apparaat: 30 dagen zonder gebruik, hooguit 90 dagen, alleen na een sterke login en niet op een
   openbare ingang. Zo'n sessie telt niet meer als sterk zodra een gewone sessie zou zijn
   gestopt; alles wat een sterke login vraagt, vraagt die dan opnieuw. Je ziet en beëindigt je
   apparaten onder Account.

## Gevolgen

- De beheerder stelt eenmalig de mailinstellingen van de server in (host, poort, `starttls` of
  `tls`, gebruiker, afzender, wachtwoord als systemd-credential). Hetzelfde mailaccount als voor
  de bewakingsmeldingen kan dienen.
- MVD blijft alleen bereikbaar op het privénetwerk; deze methoden maken het niet openbaar.
- Een verloren authenticator zonder mailadres vraagt nog steeds de server: `mvd link`, of `mvd password
  --new-authenticator`, dat ook zonder internet werkt.

## Bouwvolgorde

1. Core: wachtwoord, authenticator, de tweede stap, sterke sessies, de inlogpagina en de
   accountpagina.
2. Core: mailinstellingen, mailadres met bevestiging, mailcode, herstel, beveiligingsmails.
