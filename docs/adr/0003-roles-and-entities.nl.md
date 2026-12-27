# ADR 0003: Een rol staat los van de AI-dienst of persoon die hem invult

- Status: voorgesteld, 13-12-2026; besluiten 1 tot 7, 9, 15, 19 en 20 gebouwd in de kern (rollen, groepen, toewijzingen, standen, goedkeuringen, de MCP-server met roltokens, geheime URL's en OAuth, voorstellen); besluit 10 voor OAuth-koppelingen (toegangstokens van 15 minuten, wisselende verversingstokens). Uitvoeringsnoot bij besluit 3: een dienst koppelen (besluit 9) maakt de entiteit, haar toewijzing en haar sleutel in één stap door een persoon in een verse browsersessie; dat is het enige geval waarin wie een entiteit maakt haar ook toewijst, omdat geen rol of agent het kan
- Gewijzigd door: [ADR 0028](0028-who-roles-connections.nl.md), besluit 1, 2, 3, 4, 9, 15 en 19; nog niet gebouwd
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) besluiten 4, 5 en 8 en de migratiepoort,
  [ADR 0002](0002-connections.nl.md)
- English: [0003-roles-and-entities.md](0003-roles-and-entities.md) (bij verschil geldt de Engelse tekst)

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

1. **Vier dingen, gescheiden.**
   - Een **rol** is een benoemde functie in de estate (bijvoorbeeld `director`, `finance`,
     `assistant`). Hij heeft een omschrijving, een eigenaar (de beheerder) en rechten, net als
     elke principal in ADR 0001 besluit 5: rolsjablonen en losse acties, elk met een optionele
     scope. Een rol heeft geen inloggegevens en logt nooit in. Rollen en entiteiten zijn
     principals van verschillende soort met gescheiden namen (`role:director`,
     `agent:service-a`).
   - Een **entiteit** is een account of een token met rollen eraan: een persoon, een AI-dienst
     zoals een gehoste assistent of een lokaal model, of een dienst. Een entiteit heeft een eigen identiteit en een eigen manier van
     inloggen (een passkey voor een persoon, een token of OAuth-client voor een dienst; hoe een
     dienst MVD bereikt is een koppeling onder ADR 0002). Een AI-entiteit heeft zelf geen rechten,
     behalve het eigen profiel lezen. Een persoon houdt de eigen rechten. Diensten die geen rol
     invullen, zoals `mvd-agent` op een machine, blijven principals met hun eigen smalle rechten.
   - Een **groep** is een benoemde verzameling entiteiten (bijvoorbeeld "huishouden" of
     "beheeragents"). Een groep kan rechten en rollen krijgen; die gelden voor elk lid, en elk
     gebruik wordt per lid geaudit. Groepen bevatten nooit groepen; om groepen te bundelen is er
     een aparte soort, de **koepelgroep**, met groepen als leden en die zelf nooit lid is, zodat
     nesten één laag diep blijft. Een groep logt nooit in.
   - Een **toewijzing** koppelt één entiteit of groep aan één rol, eventueel tot een genoemd
     tijdstip, altijd met alle rechten van de rol; is er minder nodig, dan komt er een eigen,
     kleinere rol. Alleen een toewijzing geeft een entiteit de rechten van een rol.
   Toegang tot een middel kan dus aan een rol, een groep of een entiteit gegeven worden. Een
   entiteit kan lid zijn van groepen en via toewijzingen rollen hebben.
2. **Een sessie handelt als één rol, of als zichzelf.** Als zichzelf heeft een entiteit de eigen
   rechten plus die van haar groepen; als rol (een eigen rol of een rol van een van haar
   groepen) heeft ze alleen de rechten van de rol, en niets van zichzelf. Een token voor een entiteit hoort bij één
   toewijzing, draagt dus precies één rol en kan verder worden ingeperkt (beperkte tokens uit
   ADR 0001), nooit verruimd; een verzoek dat een andere rol noemt wordt geweigerd en geaudit.
   *Aangepast 21-12-2026 (planstap 0c, ADR 0011):* het token werkt ook als elke andere rol die
   de entiteit direct vervult (niet via een groep), rechten opgeteld; elke zo'n rol eindigt met
   zijn eigen toewijzing en het token met de zijne. Een ondertekend agenttoken noemt één rol
   en gebruikt alleen de rechten van die rol.
   Een persoon handelt per sessie als zichzelf of als één gekozen rol, nooit allebei tegelijk.
   Rechten via een toewijzing worden gebruikt, nooit doorgegeven aan iemand anders; een rol deelt
   alleen iets uit via een delegatieregel (besluit 16) of een aanvraagbaar recht (besluit 17), en
   dan is het gezag dat van de beheerder, niet van de rol.
3. **Toewijzen en intrekken op één plek.** Een toewijzing aanmaken, wijzigen of beëindigen, en een lid aan een
   groep toevoegen, is een `risky`-actie. Een toewijzing of groepslidmaatschap telt als het geven van de rechten van de rol of groep: wie
   hem maakt moet elk recht van die rol of groep op dezelfde of een ruimere scope hebben, en is nooit zelf de entiteit
   of degene die de entiteit aanmaakte (behalve binnen een delegatieregel, besluit 16). Een rol naar een andere aanbieder verhuizen is: de nieuwe
   entiteit toewijzen, controleren, de oude toewijzing beëindigen; rechten, geschiedenis en audit
   van de rol blijven.
4. **Intrekken is volledig.** Een toewijzing beëindigen, de rol of de entiteit uitzetten, of een
   recht van de rol weghalen stopt bij het volgende verzoek: elk inloggegeven van die
   toewijzing (ook vernieuwingsgegevens en open MCP-sessies), de wachtende goedkeuringen en
   opdrachten, en de toestemmingen uit ADR 0002 die via die toewijzing zijn verkregen.
   Inloggegevens die onder ADR 0002 naar die entiteit zijn geëxporteerd, komen op de lijst om te
   roteren. Een rol uitzetten stopt al zijn entiteiten tegelijk.
5. **Meerdere entiteiten kunnen één rol invullen.** Elke toewijzing staat los en wordt apart
   geaudit, dus de audit laat zien welke entiteit wat deed (`role:director via agent:service-a`,
   met de sessie). Eén toewijzing beëindigen laat de andere staan. Toestemmingen uit ADR 0002
   horen bij één toewijzing, niet bij de rol als geheel.
6. **Toegangsniveaus zijn rechten op de rol, elk met een stand.** Wat een rol mag zien en
   beheren loopt via het bestaande model: acties met risiconiveau `read`, `write` en `risky`,
   rolsjablonen en scopes. Beheeracties op machines (het veilige actiepad van de agent per
   machine) zijn geregistreerde acties zoals alle andere, dus een rol krijgt ze via een recht,
   eventueel beperkt tot één machine. Elk recht op een `write`- of `risky`-actie heeft een van
   drie standen, door de beheerder gekozen per rol, actie en scope:
   - `free`: mag, en wordt geaudit;
   - `report`: mag, wordt geaudit en achteraf aan de beheerder gemeld; MVD maakt de melding uit
     de auditlog en weigert de actie als de melding niet in de wachtrij kan;
   - `approve`: elk gebruik wacht op goedkeuring van een persoon (besluit 7).
   Dekken meerdere rechten één actie, dan wint de strengste stand; een beperkt token kan een
   stand strenger maken, nooit losser. Toewijzingen, groepen, rechten of standen wijzigen,
   toestemmingen geven en een geheim exporteren gaan naar een persoon, tenzij een
   delegatieregel (besluit 16) die wijziging voor de rol toestaat. Zo kan een
   vertrouwde rol zonder onderbrekingen werken waar de beheerder dat kiest, en vraagt hij alleen
   waar de beheerder gevraagd wil worden.
7. **Een goedkeuring geldt voor één verzoek.** Een goedkeuring noemt de actie, een digest van de
   precieze parameters, de scope, de rol, de entiteit en de toewijzing. Ze is eenmalig, verloopt, en
   wordt in dezelfde transactie als de actie verbruikt. MVD toont de goedkeurder de echte
   parameters die het gaat uitvoeren, nooit de beschrijving van een agent. De goedkeurder is een
   persoon die de actie zelf mag, inlogt met een passkey en er niet zelf om vroeg.
8. **Een rol kan zichzelf niet verruimen.** Niemand geeft zichzelf rechten (ADR 0001); geen entiteit
   kan een toewijzing, recht of stand maken of wijzigen voor een rol waarin hij handelt, of de
   regels aanpassen die die rol krijgt. Tekst van een agent, een bericht, een manifest of een
   getoonde pagina wijst nooit een rol toe en geeft nooit iets (ADR 0001 besluit 8, ADR 0002
   besluit 5).
9. **De rol woont in de MCP-server van MVD.** Een rol aan een AI-dienst toewijzen is die entiteit
   toegang geven tot de MCP-server van MVD in die rol. Daar vindt de entiteit wat de rol nodig heeft
   en niets meer: de tools voor de acties die zijn rechten toestaan, de huisregels en
   handboekpagina's voor die rol, zijn briefing en context, open werk, en de stand van zijn
   wachtende goedkeuringen (die hij nooit zelf kan geven). Elke aanroep wordt aan de rechten
   getoetst, niet alleen de lijst met tools. Een MCP-koppeling is een entiteit, op een van drie
   manieren ingericht: (a) OAuth, waarbij de beheerder bij het koppelen inlogt en de rol kiest;
   (b) een token dat bij het koppelen wordt ingevoerd, aan een rol hangt en één keer getoond
   wordt; (c) een geheime URL die aan een rol hangt, voor clients die alleen een URL aannemen.
   Een geheime URL is een bearer-inloggegeven: hij blijft uit logs, is altijd in te trekken en te
   vervangen, en wordt alleen aangeboden waar de client niets beters kan. De aanbieder hoeft
   alleen MCP te spreken.
10. **Inloggegevens zijn kortlevend; machines krijgen ze nooit.** Met de sleutel of link uit
    besluit 9 haalt de entiteit alleen kortlevende inloggegevens voor zijn toewijzing op (minuten,
    geen dagen), vernieuwd zolang de toewijzing actief is. Een machine of dienst die een actie
    voor een rol uitvoert (bijvoorbeeld de agent per machine) krijgt nooit het inloggegeven van
    de entiteit: MVD stuurt een eenmalige opdracht, gebonden aan die machine, de actie, de
    parameterdigest en een vervaltijd. De machine controleert de opdracht live bij MVD met een
    eigen alleen-lezen-token, bewaart het antwoord niet, en weigert als controleren niet lukt.
11. **De hele toegangsladder is per rol toe te kennen.** Elke soort toegang in de estate is een
    geregistreerde actie die een rol via een recht kan krijgen, op elke machine of elk object,
    elk met een eigen scope en stand (besluit 6). Voor machines is de ladder, van laag naar hoog,
    met als scope de knoop van de machine in de boom van middelen (besluit 12):
    - `system.machine.read`: status, logs en inventaris;
    - `system.machine.files`: lezen en schrijven in genoemde mappen;
    - `system.machine.actions`: toegestane beheeracties;
    - `system.machine.ssh`: een shell als eigen gebruiker van de rol, alleen via de tunnelmodule;
    - `system.machine.sudo` en `system.machine.root`: verhoogde rechten.
    Buiten machines geldt hetzelfde voor sleutels en geheimen (`security.secret.use` met scope
    `secret:<pad>`: namens de rol gebruikt, niet uitgegeven; ADR 0002), voor diensten (hun eigen
    acties) en voor domeinen en routes (`system.domain.*`, `system.route.*`). Alles vanaf
    `system.machine.files` is `risky` en alleen op exacte naam te geven. Geeft de beheerder zo'n
    recht aan een rol, dan werkt het zonder verdere stappen via dezelfde MCP-server; voor
    machines gedragen door de agent per machine en zijn tunnelmodule, die de rechten omzet in de
    eigen accounts, sudo-regels en maprechten van de machine. SSH-sleutels en wachtwoorden blijven
    in het domein Beveiliging: MVD opent een sessie namens de rol (ADR 0002 besluit 4, MVD is de
    aanroeper) en de entiteit krijgt ze nooit. Elke shellsessie wordt geaudit met rol, entiteit,
    machine, niveau, begin, einde en de verstuurde commando's. Het recht of de toewijzing
    beëindigen sluit open sessies en haalt de rechten bij de volgende synchronisatie van de
    machine weg.
12. **Eén boom van middelen per estate.** MVD houdt één hiërarchie bij van wat er in een estate is:
    netwerken, machines, de diensten erop, en daarnaast domeinen, routes en mappen met geheimen
    (de boom die het bewakingsregister al gebruikt voor netwerk, machine en dienst). Scopes zijn
    paden in die boom (`resource:home-net/server-a/service-x`), dus een recht op een knoop dekt
    alles eronder, en de rolpagina toont per knoop welke toegang een rol heeft, geërfd of direct.
    Een machine of dienst aan de boom toevoegen maakt hem meteen toe te kennen; weghalen beëindigt
    de rechten erop. De wortel van de boom is de estate, zodat één installatie later meerdere
    estates of huishoudens kan bedienen, elk met een eigen boom, rollen en groepen. Een `risky`-actie heeft nog steeds zijn exacte naam nodig, wat de scope ook is.
13. **Hub en MVD delen één model.** De identiteiten van de hub (personen, agents en hun
    profielen) worden onder de migratiepoort entiteiten en rollen: een bestaande agentidentiteit
    wordt een rol, met één toewijzing per bekende houder van een token. Geïmporteerde tokens
    houden hun vervaltijd, beperking en bereik, handelen als hun ene rol met stand `free` voor
    wat ze nu kunnen, en krijgen niets nieuws (geen nieuw MCP-bereik) tot de beheerder ze opnieuw
    toewijst. Tot de hub naar MVD verhuist, regelt de hub de toegang tot de hub en MVD de toegang
    tot MVD, allebei met deze begrippen, en de interface zegt dat een toewijzing in MVD beëindigen
    de toegang tot de hub niet beëindigt; na de verhuizing is er één plek.
14. **Alles wordt geaudit.** Een rol aanmaken of uitzetten, zijn rechten of standen wijzigen, een
    toewijzing aanmaken, voor het eerst gebruiken en beëindigen, een goedkeuring vragen, geven,
    gebruiken en laten verlopen, en elke opdracht aan een machine zijn auditregels. Elke actie
    legt zowel de rol als de entiteit vast.

15. **Zonder recht: een voorstel doen.** Een entiteit die een actie niet mag, kan er een voorstel
    voor indienen: de precieze actie, parameters (met digest) en scope, plus een reden. Een
    voorstel is gegevens en geeft niets. Het gaat naar de rol `concierge` (ingevuld door een
    persoon of een AI-dienst, zoals elke rol), die het kan goedkeuren, afkeuren of voorleggen aan
    een hogere beslisser (de beheerder, of een persoon die de beheerder per scope aanwijst).
    Goedkeuren betekent dat de actie precies zo wordt uitgevoerd als voorgesteld, onder het
    gezag en de stand van wie goedkeurt: de concierge kan alleen goedkeuren wat zijn eigen rechten
    op die scope toestaan, en een actie met stand `approve`, of die toewijzingen, groepen, rechten
    of standen wijzigt buiten zijn delegatieregels (besluit 16), gaat naar een persoon. In plaats
    van doorzetten kan de concierge ook antwoorden met een ander voorstel (een andere route naar
    hetzelfde doel) dat de indiener of de volgende beslisser kan overnemen. Wie een voorstel indient kan het niet zelf
    goedkeuren, en het wordt geaudit van indienen tot uitkomst, met indiener, elke beslisser en
    de gegeven reden.

16. **Alles is in te stellen met delegatieregels.** De beheerder kan een rol een delegatieregel
    geven: binnen een genoemd plafond mag de rol zelf entiteiten aanmaken (bijvoorbeeld een
    beperkt account voor één taak), ze aan groepen toevoegen, rollen toewijzen en rechten geven,
    met een eigen stand (`free`, `report` of `approve`). Een plafond noemt welke acties, scopes en
    niveaus mogen worden uitgedeeld (bijvoorbeeld "mappen en toegestane acties op elke machine
    onder dit netwerk, nooit `sudo` of `root`"), hoe lang hoogstens, en of het aan een taak moet
    hangen, waarna het vanzelf eindigt. Alles boven het plafond gaat als voorstel naar de
    beheerder, of de rol stelt een andere route voor. Een delegatieregel laat een rol nooit meer
    uitdelen dan hij zelf heeft, niets aan zichzelf of aan een rol die hij invult geven, en nooit
    de eigen delegatieregels wijzigen. Alleen de beheerder stelt delegatieregels in of wijzigt ze,
    met een passkey; zonder regel blijft de standaard: zulke wijzigingen gaan naar een persoon.
    Hoe het gecontroleerd wordt: een delegatieregel is zelf een recht van de beheerder, getoetst
    bij het instellen en opnieuw bij elk gebruik aan wat de beheerder dan heeft. Wat een rol eronder
    uitdeelt, wordt vastgelegd als gegeven door de beheerder via die regel
    (`person:<beheerder> via rule:<id>, namens role:<rol>`), dus de controle "niemand geeft meer dan
    hij heeft" loopt tegen de beheerder en het plafond van de regel, nooit tegen de eigen rechten van
    de rol. Het verbod om toe te wijzen aan een entiteit die je zelf aanmaakte vervalt alleen voor
    entiteiten die onder dezelfde regel zijn aangemaakt, en die moeten een einde hebben (een tijd of
    een taak). De rol kan nooit iets geven aan zichzelf, aan een entiteit die hem invult, of aan zijn
    eigen rol of groepen. De regel beëindigen of versmallen beëindigt of versmalt alles wat eronder
    is uitgedeeld. Aanvraagbare rechten (besluit 17) worden net zo getoetst: het gezag is de lijst
    van de beheerder, de concierge beslist alleen dat een aanvraag erin past.

17. **Rechten die een rol kan aanvragen.** Naast wat een rol heeft, kan de beheerder rechten
    vastleggen die de rol kan aanvragen als dat nodig is, als deel van de rol (bijvoorbeeld
    "`system.machine.root` op de servers die hij beheert, voor één taak, hoogstens vier uur").
    Zo'n aanvraag gaat naar de concierge of direct naar de taak, zoals de beheerder het instelde:
    de concierge (of, waar ingesteld, MVD zelf) controleert dat het past bij het vastgelegde recht
    en de taak, en dan krijgt de rol het recht alleen voor die taak en tijd, waarna het vanzelf
    eindigt. Omdat de beheerder het vooraf besliste, hoeft de concierge het recht niet zelf te
    hebben; hij controleert alleen of het past en kan weigeren of de aanvraag aan de beheerder
    voorleggen. Elke aanvraag, beslissing, gebruik en einde wordt geaudit.

18. **De concierge kan namens de beheerder handelen.** Geeft de beheerder, ingelogd, de concierge
    een opdracht in MVD zelf (de chat of een goedkeuringsscherm), dan mag de concierge die opdracht
    uitvoeren met de rechten van de beheerder, alleen voor dat verzoek. Het wordt geaudit als
    `role:concierge namens person:<beheerder>`, met de opdracht. Een actie met stand `approve` toont
    nog steeds de precieze actie voor de passkey van de beheerder. Een opdracht die op een andere
    manier binnenkomt (een doorgestuurd bericht, een mail, een pagina, een andere agent) is niet van
    de beheerder en telt alleen als voorstel.

19. **Een rol heet naar het werk; mensen zien één agent.** De naam van een rol zegt wat er gebeurt
    (`finance`, `devops`), nooit wie het doet. Een rol kan één alias hebben, een tweede naam waar
    hij op reageert, bijvoorbeeld die van de agent die hem vervult; namen en aliassen delen één
    ruimte. Bij hernoemen blijven het id, de rechten, de toewijzingen en de sleutels van de rol.
    Een entiteit kan worden aangemerkt als verbinding van een agent: ze houdt haar eigen
    inloggegeven, rollen en plek in de audit (besluiten 5 en 9), maar waar mensen zien of kiezen
    wie iets doet, staat de agent er één keer. Beide gaan over namen: ze geven, verruimen of
    delegeren geen recht.

20. **Mensen lezen een weergavenaam; al het andere houdt de naam.** Een agent en een rol kunnen één
    weergavenaam hebben (`Financiën`, `Agent A`), die de pagina's tonen in lijsten, taken en het
    logboek. Sleutels, bereiken, machineregels en de audit houden de naam, en niets wordt op een
    weergavenaam gevonden. Een agent heet nooit zoals een andere agent of een persoon, een rol nooit
    zoals een andere rol of een persoon, en geen van beide zoals woorden die de pagina's voor iets
    anders gebruiken, zodat niemand voor een ander wordt aangezien; hoofdletters, accenten, spaties,
    leestekens en tekens die op elkaar lijken maken geen verschil. Een agent en een rol mogen wel hetzelfde heten, zoals wanneer
    de een de ander vervult. Alleen een persoon zet hem, met een sterke aanmelding en het recht om
    agents of rollen te beheren, en niemand doet het voor een rol die hij zelf vervult.

## Wat deze ADR nog niet beslist

- De opslag en API van rollen, toewijzingen en goedkeuringen, de precieze levensduur van
  inloggegevens, en hoe de interface ze toont (een rolpagina met
  entiteiten, rechten en laatste gebruik).
- De lijst met beheeracties, hun risiconiveaus en standaardstanden voor de rol directeur; die
  komt uit het ontwerp van het veilige actiepad en gebruikt deze rollen, niet sessies of sleutels.
  Tot MVD rollen heeft, houdt dat ontwerp de huidige tokens aan als inloggegeven van de rol.

## Gevolgen

- Een andere AI-aanbieder voor een functie raakt de rechten niet meer; alleen de toewijzing
  verandert.
- Core krijgt een principalsoort voor rollen, tabellen voor toewijzingen en goedkeuringen, en een
  controle die eerst "entiteit handelt als rol" bepaalt en dan het recht; `holds()` telt rechten via
  een toewijzing niet mee (delegatieregels en aanvraagbare rechten worden tegen de beheerder
  getoetst, besluit 16), en de auditnaam krijgt de rol erbij.
- De agentidentiteiten van de hub hebben een vertaling nodig in het migratieplan, zodat bestaande
  tokens en adressen geldig blijven.
- Een gelekt entiteitstoken is beperkt tot één toewijzing en stopt door die te beëindigen, zonder de
  rol of zijn andere entiteiten te raken.
