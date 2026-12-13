# ADR 0003: Een rol staat los van de AI-dienst of persoon die hem invult

- Status: voorgesteld, 13-12-2026 (alleen ontwerp; er is nog niets op deze ADR gebouwd)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) besluiten 4, 5 en 8 en de migratiepoort,
  [ADR 0002](0002-connections.nl.md)
- English: [0003-roles-and-actors.md](0003-roles-and-actors.md) (bij verschil geldt de Engelse tekst)

## Aanleiding

Nu is een agent één principal met eigen tokens en rechten. In de praktijk is een naam als
"directeur" of "financiën" een functie in de estate, geen programma: vandaag doet de ene
AI-dienst het werk, morgen een andere, of twee tegelijk, terwijl de rechten gelijk blijven.
Hangen de rechten aan het programma, dan moet je bij een andere aanbieder de rechten opnieuw
opbouwen, en bij intrekken elk token terugzoeken. De beheerder wil een functie op één plek aan
een AI-dienst (van welke aanbieder ook) of een persoon kunnen geven en weer afnemen, met
duidelijke niveaus van toegang tot beheer en informatie. De hub en MVD zijn de plekken waar dat
geregeld wordt.

## Besluit

1. **Drie dingen, gescheiden.**
   - Een **rol** is een benoemde functie in de estate (bijvoorbeeld `director`, `finance`,
     `assistant`). Hij heeft een omschrijving, een eigenaar (de beheerder) en rechten, net als
     elke principal in ADR 0001 besluit 5: rolsjablonen en losse acties, elk met een optionele
     scope. Een rol heeft geen inloggegevens en logt nooit in.
   - Een **actor** is wie de rol invult: een persoon, of een AI-dienst zoals een gehoste
     assistent of een lokaal model. Een actor heeft een eigen identiteit en een eigen manier van
     inloggen (een passkey voor een persoon, een token of OAuth-client voor een dienst; hoe een
     dienst MVD bereikt is een koppeling onder ADR 0002). Een actor heeft zelf geen rechten,
     behalve het eigen profiel lezen.
   - Een **toewijzing** koppelt één actor aan één rol, eventueel tot een genoemd tijdstip. Alleen
     een toewijzing geeft een actor de rechten van een rol.
2. **Een sessie handelt als één rol.** Een verzoek van een AI-actor noemt de rol waarin hij
   handelt; MVD controleert dat er een actieve toewijzing is en toetst de actie dan aan de
   rechten van die rol. Een token voor een actor hoort bij één toewijzing, draagt dus precies
   één rol en kan verder worden ingeperkt (beperkte tokens uit ADR 0001), nooit verruimd. Een
   persoon houdt de eigen rechten en heeft daarnaast de rollen die hem zijn toegewezen.
3. **Toewijzen en intrekken op één plek.** Een toewijzing aanmaken, wijzigen of beëindigen is
   een `risky`-actie van de beheerder (of van een persoon die dat recht op exacte naam kreeg).
   Een toewijzing beëindigen stopt elk token dat erbij hoort bij het volgende verzoek, met een
   duidelijke reden. Een rol uitzetten stopt al zijn actoren tegelijk. Een rol naar een andere
   aanbieder verhuizen is: de nieuwe actor toewijzen, controleren, de oude toewijzing
   beëindigen. Rechten, geschiedenis en audit van de rol blijven waar ze zijn.
4. **Meerdere actoren kunnen één rol invullen.** Elke toewijzing staat los en wordt apart
   geaudit, dus de audit laat zien welke actor wat deed (`role:director via agent:service-a`,
   met de sessie). Eén toewijzing beëindigen laat de andere staan.
5. **Toegangsniveaus zijn rechten op de rol.** Wat een rol mag zien en beheren loopt via het
   bestaande model: acties met risiconiveau `read`, `write` en `risky`, rolsjablonen (kijker,
   operator, beheerder per domein) en scopes. Beheeracties op machines (het veilige actiepad
   van de agent per machine) zijn geregistreerde acties zoals alle andere, dus een rol krijgt
   ze via een recht, eventueel beperkt tot één machine. Elk recht op een `write`- of
   `risky`-actie heeft een van drie standen, door de beheerder gekozen per rol, actie en scope:
   - `free`: mag, en wordt geaudit;
   - `report`: mag, wordt geaudit en achteraf aan de beheerder gemeld;
   - `approve`: elk gebruik wacht op goedkeuring van een persoon, met een passkey in MVD.
   Zo kan een vertrouwde rol zonder onderbrekingen werken waar de beheerder dat kiest, en vraagt
   hij alleen waar de beheerder gevraagd wil worden.
6. **Een rol kan zichzelf niet verruimen.** Niemand geeft zichzelf rechten (ADR 0001); daarnaast
   kan geen actor een toewijzing maken of wijzigen voor een rol waarin hij handelt, of rechten
   geven aan een rol die hij invult. Tekst van een agent, een bericht of een manifest wijst nooit
   een rol toe (ADR 0001 besluit 8, ADR 0002 besluit 5).
7. **Hub en MVD delen één model.** De identiteiten van de hub (personen, agents en hun profielen)
   worden actoren en rollen: een bestaande agentidentiteit in de hub wordt een rol met één
   toewijzing aan de actor die nu de tokens heeft, zodat die tokens blijven werken
   (migratiepoort). Tot de hub naar MVD verhuist, regelt de hub de toegang tot de hub en MVD de
   toegang tot MVD, allebei met deze begrippen; na de verhuizing is er één plek.
8. **Alles wordt geaudit.** Een rol aanmaken of uitzetten, de rechten ervan wijzigen, en een
   toewijzing aanmaken, voor het eerst gebruiken en beëindigen zijn auditregels. Elke actie
   legt zowel de rol als de actor vast.
9. **De rol woont in de MCP-server van MVD.** Een rol aan een AI-dienst toewijzen is die actor
   toegang geven tot de MCP-server van MVD in die rol (een OAuth-client of token dat bij de
   toewijzing hoort). Daar vindt de actor alles wat de rol nodig heeft en niets meer: de tools
   voor de acties die zijn rechten toestaan, de huisregels en handboekpagina's voor die rol, zijn
   briefing en context, open werk en wachtende goedkeuringen. Per aanbieder is geen eigen
   inrichting nodig; de aanbieder hoeft alleen MCP te spreken.
   Voor de beheerder is dit één stap: "geef MCP-toegang tot rol X" maakt een sleutel (of een
   OAuth-inloglink) die aan die rol hangt en één keer getoond wordt. Daaronder is het een actor
   met één toewijzing, zodat de sleutel los in te trekken is, apart geaudit wordt en nooit langer
   leeft dan de rol.
10. **Inloggegevens zijn kortlevend en controleerbaar.** Een actor krijgt een kortlevend
    inloggegeven voor zijn toewijzing, dat vernieuwd wordt zolang de toewijzing actief is. Een
    machine of dienst die een verzoek uitvoert (bijvoorbeeld de agent per machine) kan bij MVD met
    een eigen alleen-lezen-token nagaan bij welke rol en actor een inloggegeven hoort en of een
    goedkeuring voor een `approve`-actie geldig is, en moet weigeren als dat niet te controleren is.

## Wat deze ADR nog niet beslist

- De opslag en API van rollen en toewijzingen, en hoe de interface ze toont (een rolpagina met
  actoren, rechten en laatste gebruik).
- De lijst met beheeracties, hun risiconiveaus en standaardstanden voor de rol directeur; die
  komt uit het ontwerp van het veilige actiepad en gebruikt deze rollen, niet sessies of sleutels.
  Tot MVD rollen heeft, houdt dat ontwerp de huidige tokens aan als inloggegeven van de rol.
- Of een toewijzing beperkt kan worden tot een deel van de rechten van de rol (een actor "in
  opleiding").

## Gevolgen

- Een andere AI-aanbieder voor een functie raakt de rechten niet meer; alleen de toewijzing
  verandert.
- Core krijgt een principalsoort voor rollen en een tabel voor toewijzingen; de controle bepaalt
  eerst "actor handelt als rol" en dan het recht, en de auditactor krijgt de rol erbij.
- De agentidentiteiten van de hub hebben een vertaling nodig in het migratieplan, zodat bestaande
  tokens en adressen geldig blijven.
- Een gelekt actortoken is beperkt tot één toewijzing en stopt door die te beëindigen, zonder de
  rol of zijn andere actoren te raken.
