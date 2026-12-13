# ADR 0002: Eén manier om diensten te koppelen en hun inloggegevens te verlenen

- Status: voorgesteld, 13-12-2026 (alleen ontwerp; er is nog niets op deze ADR gebouwd)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md), besluiten 4, 5, 8 en 9 en de migratiepoort
- English: [0002-connections.md](0002-connections.md) (bij verschil geldt de Engelse tekst)

## Aanleiding

Steeds meer diensten en apps moeten met elkaar en met externe aanbieders praten: de hub, de
bewakingscontroles, een spraakrelay-app, een apparaatbrug voor een headset, agents en later
spaces. Elk daarvan krijgt de neiging een eigen instellingenscherm, een eigen sleutelopslag en
een eigen manier van inloggen bij externe aanbieders te bouwen. Elke kopie is een extra plek
waar een geheim kan lekken, een extra plek om te roteren en een extra plek zonder audit. ADR
0001 zegt al dat er één inlog is, één rechtenmodel, en dat geheimen alleen in het domein
Beveiliging staan. Wat ontbreekt is één gedeeld antwoord op "hoe sluit een dienst aan bij MVD,
hoe beschrijf je een koppeling met een externe aanbieder, en hoe krijgt een persoon, agent of
dienst daar een token voor".

## Besluit

1. **Elke dienst meldt zich aan met een manifest.** Een dienst of app die met MVD werkt (een
   domein binnen MVD, een programma op een andere machine of een externe app) beschrijft
   zichzelf in een manifest: naam, versie, wat hij aanbiedt (zijn acties met risiconiveau en
   in- en uitvoerschema's), wat hij nodig heeft (de koppelingen en acties die hij wil
   gebruiken), zijn gezondheidseindpunt in de gedeelde statusvorm, en hoe hij bereikbaar is.
   Een manifest is gegevens: het vraagt, het verleent nooit. Een manifest registreren is zelf
   een risicovolle actie van de beheerder; een latere versie die om meer vraagt heeft opnieuw
   dezelfde goedkeuring nodig.
2. **Een koppeling is een record, geen geheim.** Een koppeling noemt een dienst (een aanbieder
   of een van de geregistreerde diensten), een inlogsoort en een verwijzing naar een geheim:
   `api_key`, `oauth` (clientregistratie, scopes, refresh-token), `session` (een inlog die een
   sessie bij een site of app vasthoudt) of `sdk` (een koppeling of token die de SDK van een
   leverancier uitgeeft). De koppeling bevat geen geheime waarde; ze verwijst naar een item in
   het domein Beveiliging. Wie de koppeling bezit (een persoon, een agent, een dienst of de
   installatie) hoort bij het record, net als de scope.
3. **Geheimen blijven in het domein Beveiliging.** Geheime waarden worden alleen via
   beveiligingsacties geschreven, gelezen en geroteerd, onder de envelopversleuteling van ADR
   0001 besluit 9. Geen ander domein, geen dienst en geen app houdt een eigen sleutelopslag;
   een waarde komt na invoer nooit in de auditlog, een logregel, een foutmelding, een manifest
   of de interface.
4. **Tokens worden uitgegeven via toestemming.** Als een persoon, agent of dienst via een
   koppeling moet handelen, vraagt hij het aan MVD. Het antwoord is een van drie toestemmingen:
   - `once`: één keer, voor één genoemde actie;
   - `temporary`: tot een genoemd tijdstip, hoogstens zo lang als de beheerder voor die
     koppeling toestaat;
   - `standing`: tot intrekking, alleen voor diensten en agents die de beheerder voor die
     koppeling vertrouwt, en zichtbaar op een lijst die altijd te bekijken en in te trekken is.
   Een toestemming noemt wie vraagt, welke koppeling, welke acties of scopes en hoe lang. MVD
   geeft het smalste inloggegeven dat kan: een kortlevend token afgeleid van het geheim (een
   OAuth-accesstoken, een API-token met beperkte scope) in plaats van het geheim zelf. Als een
   aanbieder alleen een langlevende sleutel kent, voert MVD het verzoek namens de dienst uit
   (MVD is de aanroeper), zodat elk gebruik toch langs de toestemmingscontrole en de audit gaat.
   **Geëxporteerde inloggegevens.** Een inloggegeven dat MVD verlaat kan gebruikt worden zonder
   MVD opnieuw te vragen, dus de grenzen van de toestemming, intrekken bij het volgende gebruik
   (besluit 8) en audit per gebruik (besluit 6) zijn daarvoor niet af te dwingen. MVD geeft een
   inloggegeven daarom alleen rechtstreeks uit als de aanbieder zelf een looptijd, scope en
   intrekking afdwingt die niet langer en niet ruimer zijn dan de toestemming (bijvoorbeeld een
   kortlevend OAuth-accesstoken). Een kale langlevende sleutel uitgeven is een export: daarvoor
   is een `risky`-recht van de beheerder nodig, het wordt geaudit als export (de overdracht,
   niet het latere gebruik), de koppeling toont hem als geëxporteerd, en intrekken betekent de
   sleutel bij de aanbieder roteren, waar MVD om vraagt en wat MVD bijhoudt. Tot dan geldt de
   sleutel als in handen van de dienst die hem kreeg.
5. **Wie toestemming mag geven.** Een toestemming geven is een actie in het rechtenmodel: een
   persoon geeft toestemming voor de eigen koppelingen; de beheerder voor koppelingen van de
   installatie en van diensten. Een agent kan vragen, nooit toestemming geven. Tekst van een
   agent, een bericht of een manifest telt nooit als toestemming (ADR 0001 besluit 8).
6. **Alles wordt geaudit.** Een manifest registreren, een koppeling aanmaken of wijzigen, een
   geheim invoeren of roteren, en een toestemming vragen, geven, weigeren, gebruiken en
   intrekken zijn allemaal auditregels, met de koppeling, de vrager en de toestemming, nooit de
   waarde. Ook elk gebruik van een `standing`-toestemming wordt geaudit.
7. **Identiteiten komen uit de hub.** Personen, agents en hun profielen zijn de identiteiten
   die de hub al gebruikt; als de hub naar MVD verhuist (domein Communicatie), neemt core ze
   ongewijzigd over onder de migratiepoort. Een eigenaar van een koppeling en een vrager zijn
   altijd een van die principals, en een dienst is een principal van een eigen soort.
8. **Intrekken werkt meteen en is zichtbaar.** Een toestemming of koppeling intrekken stopt
   elk gebruik via MVD en elk token dat MVD ervan afleidde bij het volgende gebruik (voor een
   geëxporteerde sleutel zie besluit 4: alleen roteren bij de aanbieder stopt die); een ingetrokken token wordt geweigerd
   met een duidelijke reden. De interface toont per koppeling wie welke toestemming heeft en
   wanneer die het laatst is gebruikt.

## Wat deze ADR nog niet beslist

- Het precieze manifestschema en de API-paden. Die volgen in een ontwerppagina en de eerste
  implementatie-pull request, die een beveiligingsreview krijgt.
- Welke aanbieders eerst komen. De eerste gebruikers zijn naar verwachting de spraakrelay-app
  (gesproken gesprekken met agents) en de apparaatbrug, die allebei later als deel van het
  domein `ai` of `communication` naar MVD verhuizen.
- Hoe een `session`-koppeling een sessie levend houdt zonder een wachtwoord op te slaan als
  een aanbieder geen tokenstroom biedt.

## Gevolgen

- Diensten bouwen geen eigen instellingenschermen en sleutelopslag meer; wat buiten MVD nu zo
  gebouwd wordt is tijdelijk en vervalt als de dienst verhuist.
- Het domein Beveiliging wordt een afhankelijkheid van elke koppeling, dus het verhuist vóór
  elke dienst die koppelingen nodig heeft, met eerst back-ups en een geteste sleutelherstel.
- Elk migratieplan onder ADR 0001 noemt de koppelingen en geheimen van de dienst en hoe elk
  daarvan een koppelingsrecord en een toestemming wordt, zodat bestaande tokens blijven werken.
- Een gecompromitteerde dienst kan alleen gebruiken wat zijn toestemmingen toestaan, en de
  auditlog laat zien wat hij deed.
