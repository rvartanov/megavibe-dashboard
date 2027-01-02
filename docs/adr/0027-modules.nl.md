# ADR 0027: Losse tools als module van MVD

- Status: aangenomen, 27-12-2026, met bij alle veertien keuzes het advies. Stap 1 is gebouwd ([modules.md](../modules.md)); de keuze per koppeling is er voor modules en voor de eigen delen en tools van MVD ([uitleg](../connect-ai.md#what-a-connection-sees)).
  Deel G (besluit 32 tot en met 43) en keuze 10 tot en met 14 kwamen er later die dag bij en wijzigen keuze 2 en 3
- Bouwt op: [ADR 0002](0002-connections.nl.md) (manifest, sleutels), [ADR 0005](0005-single-sign-on.nl.md) (inloggen),
  [ADR 0007](0007-agent-identity.nl.md) (korte tokens), [ADR 0012](0012-vault-by-role.nl.md) (kluis per rol),
  [ADR 0020](0020-files.nl.md) (bestanden), [ADR 0024](0024-vault-after-restart.nl.md) (een dichte kluis)
- Wijzigt: ADR 0002, 0007, 0008, 0013 en 0018, zie [Wat er in eerdere besluiten verandert](#wat-er-in-eerdere-besluiten-verandert)
- Gewijzigd door: [ADR 0028](0028-who-roles-connections.nl.md), besluit 34: een sleutel die zichzelf vernieuwt houdt zijn einde;
  [ADR 0030](0030-module-keys-and-notices.nl.md): hoe lang een module een geheim houdt (besluit 22), en voorlopig geen verzegelde kopie (keuze 5, besluit 23)
- English: [0027-modules.md](0027-modules.md)

## Aanleiding

Naast MVD draaien er losse tools. Elke tool heeft zijn eigen login, een eigen plek voor sleutels en een eigen adres voor agents.
De beheerder wil dat elke tool een module van MVD kan worden. Drie dingen staan vast: een module gebruikt de login van MVD, de kluis
van MVD, en is voor agents bereikbaar via het ene MCP-adres van MVD. Een module kan ook een eigen workspace
voor documenten krijgen, en toegang tot de wiki.

Veel hiervan is er al: de lijst met diensten, inloggen voor mensen, korte tokens voor agents, geheimen per rol en controles.
Wat ontbreekt is een beschrijving van wat een tool kan, en MVD die een opdracht doorgeeft.

"Module" is hier een programma buiten MVD. De onderdelen van MVD zelf blijven "domeinen" heten (ADR 0001 besluit 2).

## De keuzes

De eerste mogelijkheid is steeds het advies.

| | Vraag | Advies | Andere mogelijkheid |
| --- | --- | --- | --- |
| 1 | Wat is een module? | **Een eigen programma**, met eigen adres, systeemgebruiker, data en back-up | Code binnen MVD, of de pagina van de tool in een kader. Een fout of lek in één tool raakt dan ook de login en de kluis |
| 2 | Hoe komen agents erbij? | **MVD geeft de opdracht door**: één adres, één plek voor rechten en goedkeuringen | MVD geeft alleen een token en de agent gaat zelf naar de module. Minder hangt aan MVD, maar elke AI heeft dan per tool een koppeling nodig |
| 3 | Wat ziet een agent? | **Een knop per actie**, alleen wat hij mag; sinds deel G op het adres van de module, en via zoeken op het algemene adres | Eén algemene knop "roep een module aan". Kortere lijst, maar een AI-app ziet dan het verschil niet tussen kijken en wijzigen |
| 4 | Wat loopt er via MVD? | **Alleen beheren en korte opvragingen**, zoals gebruik en status. Het eigen verkeer van de module gaat er rechtstreeks heen | Alles. MVD wordt dan een flessenhals, en alle tools staan met MVD stil |
| 5 | Een module herstart terwijl de kluis onbereikbaar is | **Hij wacht**, met een verzegelde kopie voor de geheimen die de beheerder aanwijst; voor een gateway is dat verstandig | Van alles een verzegelde kopie: altijd in de lucht, maar meer geheimen buiten de kluis |
| 6 | De beschrijving van een module verandert | **Elke wijziging behalve het versienummer wacht op een ja** | Alleen als hij meer vraagt. Een veranderde tekst kan dan ongemerkt een AI misleiden |
| 7 | Wiki | **Later**, zodra lezen tot een deel te beperken is | Nu: een module leest dan de hele wiki |
| 8 | Workspace | **Later**, met de eerste module die hem nodig heeft | Nu, zonder gebruiker om het op te proberen |
| 9 | Eerste stap | **Eén module, alleen kijken** | Meteen ook wijzigen |
| 10 | Eén MCP-adres of meer? | **Allebei**: het algemene, en een per module of toolset, met één motor erachter | Alleen het algemene. Eenvoudiger, maar een AI in de cloud krijgt dan een adres met alles |
| 11 | Diensten kiezen bij het koppelen | **Vinkjes op het toestemmingsscherm**, bewaard in MVD en daar aan te passen | Alleen via aparte adressen |
| 12 | Veel tools op het algemene adres | **De eigen tools van MVD in de lijst; modules zoek je eerst**, met kijken en wijzigen apart en riskante nooit zo | Alles in de lijst. Niets te zoeken, maar elk gesprek van een AI wordt zwaarder met elke module |
| 13 | Een module die al MCP spreekt | **MVD neemt zijn lijst met tools over na goedkeuring**; geen tool wordt aangeboden voordat de beheerder hem een risico heeft gegeven | Hij bouwt zijn acties opnieuw via HTTP |
| 14 | Vragen aan een model via MVD | **Nee, rechtstreeks** (besluit 43) | Als stroom via MVD |

## Besluit

### A. Wat een module is

1. **Een module is een aangemelde dienst (ADR 0005) met een manifest.** Er komt geen tweede lijst. Hij houdt zijn eigen adres, systeemgebruiker,
   data, back-up en updates. MVD draait er geen code van, bouwt en host niets, en toont geen pagina ervan in een kader. Zijn adres is
   nooit het adres van MVD zelf.
2. **Hij draait ook zonder MVD.** Twee instellingen van de module bepalen waar de login en de geheimen vandaan komen: `mvd` of `local`. Bij
   `local` zet de operator de geheimen klaar als systemd-credential en gebruikt de module zijn eigen login. Meedoen met MVD is een andere
   instelling, geen andere versie.
3. **Het contract heeft een nummer, `mvd: 1`, en is klein.** Voor contract 1 biedt een module:

   | Wat | Hoe |
   | --- | --- |
   | Manifest | `GET /.well-known/mvd-module.json`, zonder geheimen |
   | Gezondheid | een adres dat antwoordt in de ene statusvorm van MVD: `status`, `reason`, `time` |
   | Acties | `POST /mvd/v1/actions/<actie>`, JSON erin en JSON eruit; of het eigen MCP-adres (besluit 37) |
   | Inloggen | OpenID Connect, of inloggen via de proxy; zoals het al werkt |
   | Geheimen | lezen met de bestaande kluis-API van MVD; zoals het al werkt |

   Er mogen velden bij in contract 1; een onbekend veld wordt getoond en doet niets. Wat een module stukmaakt krijgt een
   nieuw nummer, en MVD ondersteunt dan een tijd beide. Tussen MVD en de module is gewoon HTTP gekozen en geen MCP: het is makkelijker te bouwen
   en te testen, en een nieuwe MCP-versie raakt alleen MVD. Een module die al MCP heeft mag dat gebruiken (besluit 37).

### B. Het manifest

4. **Het vraagt en geeft nooit een recht.** Een voorbeeld:

   ```json
   {
     "mvd": 1,
     "name": "modulea",
     "version": "1.4.0",
     "label": {"en": "Module A", "nl": "Module A"},
     "open": "/",
     "health": "/healthz",
     "actions": [
       {"name": "usage_read", "risk": "read", "label": "trusted", "text": "Usage per day and per key.",
        "input": {"type": "object", "properties": {"days": {"type": "integer"}}, "additionalProperties": false}}
     ],
     "secrets": [
       {"name": "provider-x", "why": "To call provider X", "without_mvd": "wait"}
     ],
     "search": [
       {"kind": "reports", "label": "own", "text": "Monthly reports, by title and text."}
     ],
     "workspace": false,
     "wiki": []
   }
   ```

   MVD neemt hooguit 256 kB, 250 acties en de velden hierboven aan. Alle tekst wordt als gewone tekst getoond. Het menu is één link, onder "Modules",
   voor wie de module mag gebruiken; de rest van het menu zit in de module zelf.
   De naam van een module is 2 tot 16 kleine letters en cijfers; de naam van een actie mag ook `_` hebben en is hooguit 32 lang.
5. **Een mens meldt hem aan.** Die typt het adres; MVD haalt het manifest op en toont wat het vraagt. `modules.module.manage`
   is riskant, vraagt een verse sterke login, wordt nooit voorgesteld en is nooit voor een agent. De ja geldt voor precies die tekst, bewaard met
   de SHA-256. Wat het manifest vraagt wordt aangeboden als gewone rechten, die de mens elk kan weglaten.
   - Alles van de module staat op het ene goedgekeurde adres: manifest, gezondheid en acties zijn paden daarop. MVD gebruikt alleen https,
     volgt geen doorverwijzing, en heeft een maximale grootte en één tijdslimiet. Het is nooit het adres van MVD zelf.
6. **Een wijziging wacht.** MVD kijkt opnieuw als een mens daarom vraagt. Een versienummer mag vanzelf veranderen. Bij elke andere wijziging
   blijft MVD de goedgekeurde tekst gebruiken, toont het verschil en vraagt een ja. Dat geldt ook voor beschrijvingen, want
   een AI leest die en handelt ernaar.
7. **Een naam wordt één keer gebruikt.** Een module uitzetten stopt meteen het inloggen, de acties en het lezen uit de kluis door zijn rol, en is
   terug te draaien. Daarvoor bewaart MVD bij de module welke rol van hem is. Verwijderen beëindigt ook elk recht erop en houdt de naam bezet,
   zodat een oud recht nooit bij een ander programma terechtkomt.

### C. Eén MCP-adres

8. **MVD biedt de acties aan als tools**, met de naam `<module>_<actie>`, de goedgekeurde tekst en de vermelding kijken of
   wijzigen. Een lijst toont alleen de acties die de vrager mag doen. Een voorvoegsel hoort bij één module; MVD weigert er een die een tool van
   MVD zelf gebruikt, en ook een invoerveld dat met `mvd_` begint.
9. **De rechten zijn de gewone, met één strengere regel.** Er zijn drie vaste acties, `modules.action.read`, `.write` en `.risky`,
   op het bereik `module:<naam>/<actie>`. Eén recht dekt een hele module of één actie.
   - **Alleen een recht dat een module noemt telt hier.** Een recht zonder bereik, een jokerteken of de sjablonen kijker en beheerder
     geven niets. Anders had iedereen met een ruim kijkrecht elke nieuwe module meteen. Wie
     `modules.module.manage` heeft, geeft deze rechten, ook zonder ze zelf te hebben; wie er alleen een heeft, geeft het niet door.
     Dat houdt beheren en gebruiken uit elkaar in de lijst, maar het is geen muur: een beheerder kan een agent een recht geven en die agent verbinden.
   - Het manifest noemt het risico; de beheerder kan het verhogen, nooit verlagen. Gaat het risico omhoog, dan dekt een oud recht voor het
     lagere de actie niet meer.
   - De standen vrij, melden en goedkeuren werken bij wijzigen. Kijken is in MVD altijd vrij, dus een actie die iets privés toont, zoals
     de tekst van vragen aan een AI, staat op `write`.
   - Een agent kan deze acties in contract 1 niet voorstellen.
10. **MVD controleert en geeft door met een eigen token.** Het token van de vrager gaat nooit naar de module. MVD tekent een token
    van een eigen soort, `mvd-call+jwt`, dat elke bestaande controle van een inlogtoken weigert. Erin staan de module als ontvanger,
    de rol en wie er handelt, en:
    `mvd_action` (de ene actie waarvoor het is), `mvd_call` (het nummer van deze opdracht) en een hash van de inhoud. Het duurt 60 seconden. De module
    controleert dat allemaal en doet een nummer één keer, ook na een herstart. De adressen van besluit 3 accepteren geen ander token. De module
    hoeft MVD voor een riskante stap niet nog eens te vragen: MVD keek een moment eerder.
11. **De handelende agent wordt altijd genoemd**, ook als hij een opdracht van een mens uitvoert. Een mens die zelf MCP gebruikt,
    kan modules vanaf stap 2 gebruiken; ADR 0007 heeft nog geen tokens voor mensen.
12. **Een goedkeuring is voor één opdracht**: de module, de actie, de invoer en de hash van het goedgekeurde manifest. MVD legt eerst vast dat
    de goedkeuring is gebruikt en schrijft "gevraagd", geeft dan door, en schrijft daarna "gedaan". Een goedkeuring is dus ook op als de
    opdracht mislukt. Gewoonlijk gaan de actie en de logregel in één transactie; voor een opdracht naar buiten moet dit gebouwd worden, zoals bij GitHub (ADR 0002).
13. **Grenzen.** 64 kB erin, 256 kB eruit, 30 seconden, en een maximum per module voor opdrachten tegelijk, zodat een trage module MVD niet ophoudt.
    MVD herhaalt een opdracht die iets wijzigt nooit: zonder duidelijk antwoord zegt het dat de uitkomst onbekend is.
14. **Het antwoord is een gegeven, geen opdracht**, en wordt zo gemerkt. Een actie krijgt of geeft nooit een geheim. Een gateway geeft zijn sleutels
    voor programma's dus alleen op zijn eigen scherm uit. MVD kan dit niet controleren; het hoort bij de beoordeling van een module.
15. **Elke doorgegeven opdracht staat in het logboek**, ook kijken: de module, de actie, de vrager en de uitkomst, zonder invoer of
    antwoord. Een wijziging heeft twee regels, gevraagd en gedaan.
16. **Het eigen verkeer van de module loopt niet via MVD.** Bij een gateway zijn dat de AI-vragen van programma's: die gaan er
    rechtstreeks heen, met de eigen sleutels van de gateway voor programma's. Een vraag aan een model past vaak ook niet binnen de grenzen van besluit 13.
    - Dit verkeer mag ook via MCP, op een adres van de module zelf, zodat een programma een vraag aan een model kan stellen. Dat adres
      biedt aan niemand dan MVD een actie uit het manifest aan, beheert niets en geeft geen geheim. Het is dus geen weg om de rechten per actie heen, en
      agents beheren alles nog steeds via MVD.
17. **Wat een mens op de eigen schermen van de module doet, controleert MVD niet per actie.** In contract 1 is wie `core.service.use`
    op een module heeft daar beheerder, dus geef dat op naam. De module accepteert elders geen rechtstreekse tokens van agents, of zegt dat op
    zijn pagina: anders is dat een weg om de rechten per actie heen.
18. **Eerst alleen op besloten ingangen.** Op een openbare ingang weigert MVD acties van modules, net als bestanden, totdat de beheerder
    ze voor één module aanzet.

### D. Geheimen

19. **De module heeft een eigen rol**, en zijn geheimen staan in `roles/<module>/` (ADR 0012). Een programma met een eigen MVD-token
    vult die rol en mag alleen de items lezen waar de beheerder ja op zei, één voor één, niet de map. Het token staat in een bestand dat alleen
    de gebruiker van de module kan lezen, en wordt vernieuwd door de bestaande timer. Later vervangt een sleutel die op die machine is gemaakt het (ADR 0007
    besluit 9, nog niet gebouwd).
20. **In deze volgorde:**
    1. MVD doet het verzoek zelf, waar dat past: weinig verzoeken, één vast adres.
    2. MVD geeft een korte sleutel, waar de aanbieder die kan maken.
    3. De module leest de waarde. Dat is nodig voor een gateway: veel verzoeken, en aanbieders met alleen langlopende sleutels.
21. **De waarde lezen is een export zoals ADR 0002 die bedoelt.** Het woord "uitlenen" belooft te veel: een programma dat een sleutel heeft
    gezien kan hem houden, en het recht intrekken verandert daar niets aan. Het verschil is hoe lang een eerlijke module hem heeft:

    | | Lezen bij de start (deze ADR) | Een sleutel meegeven (ADR 0002) |
    | --- | --- | --- |
    | Waar hij is | in het geheugen van de module, niet op schijf, in een logboek of in een back-up | waar de ontvanger hem neerzet |
    | Na vervangen in de kluis | de module heeft de nieuwe binnen een uur | iemand moet hem brengen |
    | Te zien in MVD | elke keer lezen, en welke modules hem hebben | alleen het meegeven |
    | Na een lek of verwijderen | vervangen bij de aanbieder | vervangen bij de aanbieder |

    Er is dus dezelfde ja voor nodig, per geheim op naam, en de pagina van de module noemt wat je moet vervangen als hij weggaat.
22. **Hoe lang** (gewijzigd door [ADR 0030](0030-module-keys-and-notices.nl.md): na een 401 houdt de module zijn waarden 24 uur, niet tot hij herstart). De module leest bij de start en daarna elk uur; vaker zou het eigen alarm van de kluis voor veel lezen laten afgaan.
    - Zegt MVD dat het recht weg is (403) of het item weg is (404), dan vergeet de module die waarde meteen.
    - Bij al het andere (token verlopen, te vaak gelezen, kluis dicht, geen antwoord) houdt hij wat in het geheugen staat tot hij herstart, en meldt zijn
      gezondheid `warning`. Een verlopen token mag een gateway niet stilzetten.
    - Contract 1 leest alleen. Een login waarvan de sleutel bij elk gebruik verandert kan zo nog niet in de kluis.
23. **Een verzegelde kopie, per geheim en standaard uit** (voorlopig niet, ook niet voor een gateway: [ADR 0030](0030-module-keys-and-notices.nl.md)). Met `"without_mvd": "sealed"` en de ja van de beheerder houdt de module een kopie,
    versleuteld met AES-256-GCM. De sleutel daarvan is een systemd-credential van die machine, verzegeld door de TPM waar die er is, en staat
    niet in de back-up. De kopie wordt alleen gebruikt als MVD onbereikbaar of de kluis dicht is, is hooguit 7 dagen oud en verdwijnt bij een 403 of 404.
    Hij beschermt bij een gestolen back-up, niet bij een gestolen machine (ADR 0024). **Voor een gateway is het advies een verzegelde kopie**: anders zet een
    herstart terwijl MVD uit ligt de AI van alle programma's stil.

### E. Als MVD uit ligt

| | MVD uit | MVD aan, kluis dicht |
| --- | --- | --- |
| Module die draait | gaat door met de geheimen in het geheugen | hetzelfde |
| Module die herstart | wacht en meldt dat in zijn gezondheid; gaat door met een verzegelde kopie | hetzelfde |
| Eigen verkeer (besluit 16) | gaat door | gaat door |
| Wie al is ingelogd | OpenID Connect: tot de sessie afloopt, hooguit een uur. Via de proxy: stopt | gaat door |
| Nieuw inloggen | alleen de nooddeur ([nooddeur](../emergency-door.nl.md)) | gaat door |
| Agents via MCP | stoppen | gaan door, tenzij de actie een geheim nodig heeft dat de module niet heeft |
| Controles en meldingen erover | stoppen; daarvoor is een wachter buiten MVD nodig | gaan door |

24. **Er is geen nooddeur voor agents.** Een tweede MCP-adres om te beheren, met eigen sleutels, zou de weg om alle rechten
    en goedkeuringen heen zijn. Een adres voor het eigen verkeer van de module (besluit 16) is iets anders en werkt door. Dringend werk doet een mens op de machine, met de eigen opdracht van de module.
25. **Voor geheimen is er wel een, bij een lange storing**: de operator zet het geheim klaar als systemd-credential, zet de bron van de module op
    `local` en herstart hem. De waarde komt uit de wachtwoordbeheerder, niet uit MVD. De kaart van de nooddeur krijgt hier een
    regel voor, en het wordt één keer geprobeerd voordat de oude manier weggaat.
26. **MVD heeft nooit een module nodig om te starten**, iemand in te loggen of de kluis te openen. Zo wachten een module die MVD nodig heeft en een
    Concierge die die module gebruikt niet op elkaar: alles werkt zonder AI (ADR 0001 besluit 8).

### F. Gegevens, wiki en workspace, later

27. **Gegevens blijven bij de module.** MVD bewaart hooguit een verwijzing: de module, de soort, het nummer van het item en het pad op het
    adres van de module. Geen titel en geen tekst, want die kunnen privé zijn en verouderen; wie de verwijzing opent krijgt ze van de module,
    met de rechten van de module. Een module die uit ligt geeft geen antwoord, en MVD zegt dat, in plaats van een oude kopie te tonen.
28. **Het manifest zegt wat doorzoekbaar is.** `search` heeft hooguit 10 soorten, elk met een naam, een regel tekst en een label. Het veld zit
    nu al in contract 1, omdat je later elke module opnieuw zou moeten vragen. MVD toont het en doet er nog niets mee: hoe een vraag
    wordt doorgegeven, en het recht daarvoor, krijgen een eigen ontwerp. Een soort wordt nooit doorzocht omdat het manifest hem noemt; daar is een recht voor nodig.
29. **Een label zegt waar gegevens heen mogen**, op een soort en ook op een actie, want een actie kan dezelfde gegevens geven:

    | Label | De gegevens mogen naar |
    | --- | --- |
    | `own` | alleen AI op de eigen hardware van de beheerder |
    | `trusted` | ook aanbieders die de beheerder vertrouwt |
    | `free` | elke aanbieder |

    Geen label of een onbekend label telt als `own`. De beheerder kan een label in MVD strenger maken, nooit ruimer. **Zolang MVD labels niet
    afdwingt beschermen ze niets**, en de pagina van de module zegt dat: tot dan telt wie het recht heeft.
30. **Wiki.** Voorstellen kan al per pagina: een module krijgt `docs.page.propose` op `page:modules/<naam>`, en een mens beslist.
    Lezen geldt nu voor de hele wiki, en daarin staat meer dan een module hoeft te weten. Een module krijgt dus geen leesrecht
    totdat `docs.page.read` tot een deel te beperken is, ook in zoeken en geschiedenis.
31. **Workspace.** Een plek voor documenten die mensen en de module delen, niet de database van de module: die blijft bij de module.
    Het is een derde soort plek op ADR 0020: een bestand verandert nooit, een nieuwe versie is een nieuw bestand, en alles gaat eruit als download.
    - Hij staat op zichzelf, met een eigen nummer, en de module is eraan gekoppeld. Zo kan hij later deel worden van een ruimte per onderwerp,
      met meer modules of geen enkele, zonder bestanden of rechten te verhuizen. Die ruimte wordt hier niet uitgewerkt.
    - Rechten: `modules.file.read` en `modules.file.write` op `workspace:<nummer>`, niet op de module. De module krijgt ze alleen voor zijn eigen workspace.
    - Ruimte: 1 GB per module en 5 GB voor alle modules, apart geteld van berichten en taken.
    - Back-up: samen met de database en `files/` van MVD. Daarom is de ruimte klein.
    - Gaat de module weg, dan is de workspace alleen nog te lezen en blijft hij staan tot de beheerder hem downloadt of wist. Niets verdwijnt vanzelf.

### G. Eén motor, meer adressen

**Waarom.** De beheerder wil dat MVD de tools van elke aangesloten dienst doorgeeft, dat er een eigen MCP-adres per dienst of set tools
kan zijn, dat je bij het koppelen diensten kiest, en dat het zuinig blijft. De stand nu, nog zonder modules: alle 136 tools van MVD kosten ongeveer 120.000
tekens in de lijst. Daarvan zijn er 45.000 steeds dezelfde vijf `mvd_`-velden, herhaald bij 70 tools. Een rol met 80 tools krijgt ongeveer 73.000 tekens. Een AI-app
leest die lijst in elk gesprek.

32. **Er is één begrip: de keuze.** Een keuze is een lijst van wat een koppeling ziet: hele modules, delen van MVD, of losse tools.
    - Een **toolset** is een keuze met een naam, gemaakt door de beheerder, uit een of meer modules en MVD zelf.
    - Elke module is vanzelf een toolset, onder zijn eigen naam.
    - `/mcp` blijft het algemene adres. `/mcp/<naam>` toont één toolset. Alle adressen delen één motor: inloggen, rechten, goedkeuringen en logboek.
    - Namen van modules en toolsets komen uit één lijst: 2 tot 16 kleine letters en cijfers. Zo blijft `/mcp/u/<geheim>` werken, en `mvd`, `mcp`, `all` en
      `new` zijn gereserveerd. Ook hier wordt een naam één keer gebruikt (besluit 7).
33. **Een keuze maakt smaller en geeft nooit een recht.** Een koppeling kan gebruiken wat haar rol mag (of, bij een opdracht van een mens, wat die mens
    mag), binnen de toolset van het adres, binnen de keuze van de koppeling. MVD controleert dat bij elke aanroep en niet alleen voor de lijst; een tool daarbuiten is een onbekende tool.
    - Het geldt ook binnen tools die over meer delen gaan: `mvd_search` zoekt alleen in de gekozen delen, `mvd_my_requests` toont alleen verzoeken van deze
      koppeling voor gekozen tools, en `mvd_whoami` noemt alleen wat de keuze toelaat. Die laatste twee zijn er altijd.
34. **Kiezen bij het koppelen.** Het toestemmingsscherm vraagt net als nu de rol, en daarna welke modules of toolset deze koppeling krijgt. Het toont alleen wat de rol mag gebruiken.
    - MVD bewaart de keuze bij de koppeling en niet in het token. De beheerder past haar aan op de pagina van de agent, zonder opnieuw te koppelen. Weghalen
      werkt bij de volgende aanroep, ook voor een token dat in gebruik is. Toevoegen vraagt een sterke login, want een gestolen token kan er meer mee. Een agent past haar nooit aan.
    - Een nieuwe module staat uit voor elke bestaande koppeling. Bestaande koppelingen houden alle eigen tools van MVD, zoals nu, en krijgen vanzelf geen module.
    - Een koppeling met een vaste sleutel of een geheim adres krijgt dezelfde keuze op haar pagina. **Een vaste sleutel werkt ook op de API van MVD, om elke
      keuze heen.** Daarom werkt een sleutel met een keuze alleen nog via MCP, en kan hij daarbuiten alleen zijn einddatum lezen, zichzelf vernieuwen en zichzelf intrekken. MVD zegt dat als je
      de keuze maakt. De keuze blijft bij een vernieuwde sleutel. Sleutels zonder keuze blijven werken zoals ze doen.
    - De tokenwissel (ADR 0013) zou een andere weg eromheen zijn. Een koppeling met een keuze, met sleutel of met login, krijgt daar geen token voor een dienst of
      rol, tenzij die ook is aangevinkt; bij het controleren van zo'n token kijkt MVD daar opnieuw naar.
35. **Elk adres is voor het inloggen een eigen dienst.** De regels van MCP vragen dat: elk adres heeft eigen metadata, op
    `/.well-known/oauth-protected-resource/mcp/<naam>`, en een token voor het ene adres wordt op het andere geweigerd. Bestaande koppelingen zijn gemaakt voor `/mcp` en blijven
    daar geldig. Een vaste sleutel is niet voor één adres gemaakt; die kun je eraan vastzetten.
    - Voor het inloggen antwoordt MVD hetzelfde bij elke naam met een goede vorm, ook als die niet bestaat of dicht is: in de metadata, de weigering en het begin van
      het inloggen. Alleen het toestemmingsscherm zegt dat een naam onbekend is, zodat de adressen niet verraden welke diensten er zijn.
    - Een client die geen adres noemt vraagt om `/mcp`, zoals nu. Het kale adres van MVD is hetzelfde als `/mcp`, en nooit het adres van een module. Het toestemmingsscherm toont daarom het hele adres. Bij het inwisselen van de code, bij elke vernieuwing en bij
      elke aanroep moet het adres dat zijn waarvoor de koppeling gemaakt is.
36. **Wat direct in de lijst staat, en wat je zoekt.** Elk adres kan tools in de lijst hebben en tools die je eerst zoekt. Drie tools van MVD doen dat zoeken:

    | Tool | Wat hij doet |
    | --- | --- |
    | `mvd_find` | zoekt in wat deze koppeling mag gebruiken; geeft hooguit 5 tools met hun beschrijving en invoer |
    | `mvd_look` | voert een gevonden tool uit die alleen kijkt; weigert elke andere |
    | `mvd_change` | voert een gevonden tool uit met risico `write` |

    - Op `/mcp` blijven de eigen tools van MVD in de lijst staan en zoek je de modules. De beheerder kan per koppeling hooguit 10 tools van modules vastzetten.
    - Op `/mcp/<naam>` staan de tools in de lijst, tot de maat van besluit 39; de rest zoek je. Riskante tools krijgen eerst hun plek. Past er een niet, dan
      is die daar niet aan te roepen, en de pagina zegt dat voordat de beheerder goedkeurt.
    - Zo blijft een AI-app kijken en wijzigen uit elkaar houden. Het verschil tussen de ene en de andere wijziging ziet de app niet meer: wie `mvd_change` in de app voorgoed toestaat,
      staat elke `write` binnen de keuze toe. Daarom **loopt een tool met risico `risky` nooit via `mvd_change`**: die moet in de lijst staan, vastgezet of op het adres van zijn module.
    - `mvd_look` en `mvd_change` krijgen de naam van de tool en zijn invoer, met de `mvd_`-velden ernaast; binnen de invoer worden die geweigerd. MVD controleert eerst de
      keuze, het adres en de ingang van de koppeling die inlogde, dan een opdracht van een mens, dan de rechten.
    - Rechten, logboek en de hash van een goedkeuring of voorstel gaan allemaal over de binnenste tool en zijn invoer. De goedkeuring toont dus die naam, en de goedgekeurde aanroep kan
      rechtstreeks of via `mvd_change` opnieuw. Risico en keuze worden bij elke aanroep opnieuw gelezen, ook met een goedkeuring.
    - De drie staan in de lijst zodra er een module is om te doorzoeken, ook als deze koppeling er nog geen heeft. Een module die je later aanvinkt werkt dan meteen.
37. **Een module die al MCP spreekt bouwt zijn tools niet opnieuw.** In het manifest staat dan `"mcp": "/mcp"` in plaats van `actions`. MVD leest de lijst met tools als een
    mens daarom vraagt, en die lijst wordt de acties van besluit 4.
    - **Er komt geen tweede weg voor rechten**: vanaf daar is alles gelijk, en alleen de laatste stap verschilt, een MCP-aanroep in plaats van een
      HTTP-aanroep. Het adres is alleen voor MVD en neemt niets anders aan dan `mvd-call+jwt`; het eigen verkeer van de module (besluit 16) gebruikt een
      ander pad met andere sleutels. De hash gaat over de inhoud zoals die verstuurd is, en de tool die daarin staat moet de `mvd_action` van het token zijn. Om de lijst te lezen
      tekent MVD een token voor alleen `tools/list`, dat niets kan aanroepen.
    - Een server zegt zelf welke tools alleen kijken. Dat is een aanwijzing, geen feit: MVD toont het, en biedt een tool pas aan als de beheerder hem een
      risico heeft gegeven. Dat kan voor veel tools tegelijk. Daarna geldt besluit 9: omhoog, nooit omlaag.
    - Elke tool heeft een eigen hash, over alles wat MVD doorgeeft, met zijn risico en label; een goedkeuring van een aanroep hangt aan die hash. Een tool die veranderd of nieuw is
      wacht dus, en de andere blijven met hun goedkeuringen werken. Velden buiten de hash vallen weg.
    - MVD bewaart de precieze naam van de server naast een actienaam die past bij besluit 4. Een naam die botst of niet past wacht op de beheerder.
    - Het moet MCP zonder sessies zijn (versie 2026-07-28), en een server die het token van MVD kan controleren. Een server van een ander, met alleen een
      eigen sleutel, past niet: MVD zou dan voor iedereen met één sleutel aanroepen, en de server ziet niet wie er vraagt. Dat vraagt een eigen ontwerp.
38. **Grenzen per module.** Hooguit 250 acties en 256 kB manifest, in plaats van 20 en 64 kB. Niet het aantal houdt de lijsten kort, maar de maat hieronder.
39. **Een maat, bewaakt door een test.** Geteld wordt de lijst zoals die over de lijn gaat, voor een koppeling die alles heeft wat het adres biedt.

    | Wat | Nu | Hooguit |
    | --- | --- | --- |
    | Alle modules samen op `/mcp`, zonder vastgezette tools | nog geen | 3.000 tekens, hoeveel het er ook zijn |
    | De vastgezette tools van een koppeling samen | nog geen | 15.000 |
    | Eén tool van een module | nog geen | 4.000, anders geweigerd bij de goedkeuring |
    | De lijst op `/mcp/<naam>` | nog geen | 40.000 |
    | De 136 eigen tools van MVD op `/mcp` | 120.000 | 90.000 na de kortere velden, 85.000 als ook de beschrijvingen korter zijn; geen groei zonder reden in de wijziging |
    | Een antwoord van `mvd_find` | nog geen | 6.000: hele tools, minstens 1 en hooguit 5, en hoeveel er over zijn |

    De test gebruikt een verzonnen module met 120 acties, en faalt als een getal wordt overschreden. Vier tekens zijn ongeveer één token, dus 40.000 is ongeveer 10.000 tokens.
40. **Korter zonder iets te verliezen.**
    - De vijf `mvd_`-velden blijven bij elke tool, want agents gebruiken ze, maar de uitleg staat er nog maar één keer: in de tekst die een client bij het
      verbinden krijgt en in `mvd_whoami`. Dat scheelt ongeveer 30.000 van de 120.000 tekens, en kan al vóór de eerste module gebouwd worden.
    - Een beschrijving zegt in een of twee zinnen waar de tool voor is; details staan bij de velden.
    - Een antwoord is standaard kort: een lijst geeft hooguit 20 regels en een `next` om verder te vragen. Dit geldt voor nieuwe acties; tools van een bestaande MCP-server blijven zoals ze zijn.
41. **Een app kan een oude lijst vasthouden.** Volgens de regels van MCP mag een client de lijst een tijd bewaren die de server noemt. MVD noemt 5 minuten, en merkt de lijst als alleen voor deze vrager.
    Gebruikers melden apps die hem bewaren tot ze opnieuw verbinden. Weghalen werkt altijd meteen, door de controle bij elke aanroep. De pagina van de koppeling zegt
    bij een toegevoegde tool: "Nog niet te zien in je app? Ververs daar de tools of verbind opnieuw." Wat je zoekt heeft geen verversing nodig.
42. **Een openbare ingang gaat per adres open**, standaard dicht, voor adressen van modules en toolsets. Een dienst in de cloud krijgt dan alleen het ene adres dat hij
    nodig heeft. Op een openbaar `/mcp` blijven modules weg, tenzij die module ook openstaat; zoeken en een gevonden tool uitvoeren volgen dezelfde regel. De eigen tools van MVD blijven daar zoals ze zijn.
43. **Een lang antwoord wordt niet als stroom doorgegeven.** Het advies is vragen aan een model rechtstreeks te laten (besluit 16).

    | | Rechtstreeks | Een stroom via MVD |
    | --- | --- | --- |
    | Voor | gaat door als MVD uit ligt; MVD blijft klein | één login, ook voor een AI in de cloud |
    | Tegen | een eigen sleutel en een eigen adres | elke vraag houdt minutenlang een verbinding van MVD bezet; een update van MVD breekt hem af; de privétekst loopt door MVD |

    Wie het toch via MVD nodig heeft, kan zonder stroom: één actie start de vraag en geeft een nummer, een tweede haalt het antwoord op. Beide blijven binnen besluit 13.

## Wat er in eerdere besluiten verandert

| Besluit | Blijft | Verandert |
| --- | --- | --- |
| ADR 0008 (waar MVD voor is) | Bestaat er een goed product, dan sluit MVD daarop aan en maakt het niet na | MVD groeit van beheer van systemen naar systemen en de eigen gegevens van de beheerder (richting gekozen op 27-12-2026). Deze ADR laat er alleen ruimte voor; een eigen ADR volgt |
| ADR 0008 (focus) | De kern van MVD, de toets voor een nieuw domein of nieuwe pagina, en geen kopie van het scherm van een ander product | Een tool die de toets niet haalt kan als module meedoen: MVD geeft dan inloggen, geheimen, acties via MCP en een link |
| ADR 0018, 4 | MVD bouwt, host en beheert geen apps; geen vreemde code op zijn adres | "Geen opslag voor hun data of media": een module kan een kleine workspace krijgen |
| ADR 0018, 5 | Eigen adres, systeemgebruiker, data en back-up | Hij kan ook de kluis, MCP, de workspace en de wiki gebruiken |
| ADR 0018, 6 | Een token van MVD als bewijs | MVD geeft acties wel door, via het manifest en de rechten van ADR 0002, zoals daar al voorzien |
| ADR 0018, 7 | Een gedeeld sjabloon buiten MVD kan nog steeds komen | Het wachten op twee zulke apps vervalt |
| ADR 0018, overig | Podcasts en berichtkanalen | Niets |
| ADR 0002, 1 | Een manifest vraagt en geeft nooit | Het krijgt de vorm hierboven, en elke wijziging van tekst vraagt een ja |
| ADR 0002, 3 | In de kluis worden geheimen bewaard en vervangen | Een module mag een verzegelde kopie hebben (besluit 23) en eigen sleutels voor programma's (besluit 16) |
| ADR 0002, 4 | Een langlopende sleutel lezen is een export | Het mag bij de start volgens besluit 20 tot en met 23 |
| ADR 0007 | Alles voor rechtstreekse opdrachten | Een tweede soort token voor een doorgegeven opdracht, zonder opnieuw vragen voor een riskante stap |
| ADR 0003, 9 | Een koppeling is een entiteit met een rol; drie manieren om te koppelen | Zij heeft ook een keuze, en kan voor één adres gemaakt zijn (besluit 32 tot en met 35) |
| ADR 0013, A | De twee voordeuren van een openbare ingang | Acties van modules staan daar uit tot ze per module aangaan |

**RelaySynergy (#53).** De ontwerpnotitie en het verhuisplan die #53 vraagt staan in [ADR 0022](0022-voice.nl.md): spraak kwam naar
MVD, het spraakscherm niet, en RelaySynergy blijft een apart product. Dat blijft zo. Stap 4 daar,
`mvd-speech`, wordt niet gebouwd, dus #53 is dicht. Zijn live gesprekken later toch gewenst, dan kan RelaySynergy meedoen
als module, net als elke andere tool.

## Rechten: wat de eerste module nodig heeft

Voor januari staat een rechtenontwerp gepland. De eerste module wacht daar niet op. Nodig is wat er al is (rollen, rechten met een bereik, de drie
standen, uitzonderingen, goedkeuringen) en vier nieuwe acties: `modules.module.manage` en de drie van besluit 9. De ene nieuwe regel is dat een
recht de module moet noemen (besluit 9).
Een ja met een einddatum, een ja per pakket en een geheim gebruiken zonder het te zien kunnen later komen; ze werken dan ook voor modules,
want modules hebben geen eigen rechtensysteem.

**Let op bij uitrollen:** `mvd init --top-up` geeft de eerste beheerder elke nieuwe riskante actie, alles of niets. Voor
`modules.module.manage` is daarom de eigen ja van de beheerder nodig, genoemd in de uitrol. `modules.action.risky` zonder module geeft niets.

## Volgorde

Elke stap is klein en los samen te voegen. Stap 1 tot en met 3 krijgen een beveiligingscontrole door iemand die ze niet bouwde.

- **Vóór de eerste module, los daarvan:** de kortere `mvd_`-velden van besluit 40.

0. **Geen code.** De eerste tool, `modulea`, wordt een aangemelde dienst met de login van MVD, een rol die zijn eigen geheimen leest, een controle en
   een noodkaart. Zo zijn inloggen en kluis bewezen voordat er iets gebouwd is.
1. **Manifest en kijken.** Aanmelden, goedkeuren, uitzetten, een lijst met tools die kan veranderen terwijl MVD draait, en
   acties met risico `read` doorgeven, voor agents, op besloten ingangen. Daarbij de keuze per koppeling. De tools staan in de lijst, hooguit 10.
   Klaar als een agent via de MCP van MVD iets vraagt aan `modulea`, een agent zonder het recht de tool niet ziet, en
   `modulea` zijn eigen werk blijft doen terwijl MVD stilstaat.
2. **Wijzigen.** Acties met risico `write` en `risky`, goedkeuringen, de twee logregels; mensen die zelf MCP gebruiken.
3. **Een kleine bibliotheek en een recept** voor de kant van de module, naast `mvd-verify`: de opdracht controleren, geheimen lezen, de verzegelde kopie.
4. **Het menu** en een pagina per module: wat hij mag, welke geheimen hij heeft, wat er veranderde; de schakelaar voor een openbare ingang.
5. De tweede tool, met zijn bestaande MCP-server (besluit 37); zoeken, vastzetten en de test van besluit 39; en adressen per module en toolset, vanaf dezelfde wijziging dicht op een openbare ingang. Wat niet past verandert contract 1 dan, voordat er meer volgen.
6. Een deel van de wiki lezen; de workspace; zoeken in modules en labels afdwingen. Elk als het nodig is, de laatste twee na een eigen ontwerp.

## Niet gekozen

- **Elke actie van een module als actie van MVD zelf** (`modulea.usage.read`): de lijst met acties ligt vast als MVD start, en
  rechten zouden naar niets wijzen als een module uit staat.
- **Het token van de vrager doorgeven**: de module kan dan overal in MVD als de vrager handelen.
- **MVD als doorgeefluik voor al het verkeer van een module**: zie keuze 4.
- **Een module die zichzelf aanmeldt**: een programma bepaalt dan wat een AI te lezen krijgt.
- **Een winkel of installatieprogramma voor modules**: installeren blijft werk van de operator.

## Gevolgen

- Eén login, één kluis, één MCP-adres en één plek om te zien wie wat mag, ook voor tools buiten MVD.
- MVD wordt belangrijker: ligt het uit, dan kunnen agents geen module beheren. Deel E beperkt het tot beheren.
- Een module die is overgenomen kan de geheimen die hij heeft misbruiken en in zijn antwoorden liegen. Hij kan niet als een
  ander handelen in MVD, geen andere geheimen bereiken en niet veranderen wat een AI over hem leest.
- Een tool heeft wat werk nodig om mee te doen: het inloggen, een manifest, een adres per actie en geheimen lezen.
- Met meer tools in de lijst kiest een AI minder goed. Alleen tonen wat mag, de keuze per koppeling en modules eerst zoeken houden dat klein.
