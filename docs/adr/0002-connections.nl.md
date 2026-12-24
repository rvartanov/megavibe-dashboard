# ADR 0002: Eén manier om diensten te koppelen en hun inloggegevens te verlenen

- Status: aanvaard voor alleen de eerste koppeling, 22-12-2026: GitHub, zoals beschreven onder
  [Eerste koppeling: GitHub](#eerste-koppeling-github). De rest (manifesten, andere aanbieders,
  een register van toestemmingen) blijft voorgesteld, 13-12-2026: daar is nog niets van gebouwd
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

## Eerste koppeling: GitHub

Aanvaard 22-12-2026 (issue #103). Besluiten 3 tot en met 6 en 8 gelden ervoor in de vorm
hieronder; besluiten 1, 2 en 7 zijn er niet voor nodig.

1. **Eén GitHub App, als instellingen.** De koppeling is één GitHub App: het App ID en de
   privésleutel, op een kaart GitHub in Instellingen (ADR 0011 besluiten 7 en 8). De sleutel
   is alleen te schrijven en staat in de kluismap `mvd/`, die niemand via MVD kan lezen; op de
   server mag het ook een bestand of een systemd-credential zijn. Waar de App geïnstalleerd is
   vraagt MVD per verzoek aan GitHub en bewaart het niet. Er komt pas een tabel met
   koppelingen als een tweede aanbieder die nodig heeft.
2. **MVD geeft alleen installatietokens uit.** Het domein Beveiliging ondertekent met de sleutel
   een korte App-verklaring en vraagt GitHub om een installatietoken voor **één repository** en
   één **toegangsniveau**. GitHub dwingt zelf de scope af en beëindigt het token na een uur, dus
   besluit 4 staat uitgeven toe. De sleutel en de verklaring verlaten MVD nooit. MVD vergelijkt
   het antwoord van GitHub met wat gevraagd is (die repository, geen recht buiten het niveau,
   niet langer dan een uur) en trekt het token anders in en weigert. Een repository die een
   andere naam of eigenaar kreeg wordt geweigerd, nooit gevolgd.
3. **Drie niveaus, elk een eigen actie**, allemaal `risky`, dus geen jokerteken geeft ze ooit:

   | Actie | Rechten bij GitHub |
   | --- | --- |
   | `security.github.read` | lezen op `metadata`, `contents`, `issues`, `pull_requests`, `actions`, `checks`, `statuses` |
   | `security.github.write` | hetzelfde, met schrijven op `contents`, `issues` en `pull_requests` |
   | `security.github.workflows` | hetzelfde als write, met schrijven op `workflows` (de workflowbestanden van GitHub Actions) |

   Een niveau geeft nooit meer dan de App zelf bij GitHub heeft: wat de App mist valt weg en
   staat in het antwoord. Al het andere zit in geen enkel niveau (een repository beheren: besluit 8); een recht aan een niveau
   toevoegen is een wijziging van deze ADR. Elk niveau wordt apart gevraagd en verleend: een
   recht voor `write` dekt geen verzoek om `read`.

   **`write` is geen muur om de geheimen van een repository.** Wie code wijzigt kan een script
   wijzigen dat een bestaande workflow draait, en kan mergen waar GitHub dat toelaat. Bescherm
   bij een repository met geheimen of automatische deploys de branches bij GitHub, of geef het
   recht in modus `approve`.
   **De eigen bewaking van MVD** (issue #164). Om een repository te bewaken gebruikt MVD zelf
   een token met lezen op `metadata`, `actions`, `checks`, `pull_requests`,
   `vulnerability_alerts` en `secret_scanning_alerts`: geen code en niets schrijven. Het is
   geen niveau: niemand kan erom vragen, het wordt nooit uitgegeven en MVD trekt het na elke
   keer kijken in. De beheerder kiest de repositories in het bewakingsregister; de ronde staat
   in de audit, niet elk token.
   Met hetzelfde token leest MVD welke meldingen open staan als iemand met
   `monitoring.alert.read` op die controle een storing bekijkt; dat kijken staat in de audit en
   niemand krijgt het token.
4. **Het recht is de toestemming.** Er komt geen tweede weg voor rechten: een rol (of een persoon
   of agent) heeft een recht voor een niveau op de scope `github:<eigenaar>/<repository>`, of
   `github:<eigenaar>` voor elke repository van die eigenaar waar de App bij kan. GitHub maakt
   geen verschil tussen hoofd- en kleine letters, dus MVD controleert de naam in kleine letters,
   met procentcodering zoals elke scope (`github:acme/%2Egithub`); een recht of uitzondering
   schrijf je ook zo, en MVD weigert er een die anders geschreven is, zodat een uitzondering
   nooit stil haar repository mist. De toestemmingen van besluit 4 passen op wat er al is:
   - `standing` is een recht in modus `free` of `report`;
   - `temporary` is een toewijzing aan een rol met een einde;
   - `once` is modus `approve`: één goedkeuring geeft één token, dat daarna zijn uur werkt.

   De regels van core bepalen wie zo'n recht mag geven, dus een agent geeft het nooit aan
   zichzelf. Een token wordt nooit voorgesteld (ADR 0003 besluit 15): een rol zonder het recht
   vraagt om het recht. Ook met een instructie van een persoon (ADR 0004 besluit 6) krijgt een
   agent er geen.
5. **Audit.** Elk verzoek komt in de audit met het niveau, de repository en de uitkomst, nooit het
   token. Wat er met het token gebeurt staat in het eigen logboek van GitHub, onder de naam van
   de App; MVD ziet dat niet. Wie welk recht heeft staat op de pagina Rollen, en wanneer het
   gebruikt is in de audit; er komt geen aparte lijst.
6. **Beëindigen.** De toewijzing of het recht beëindigen stopt nieuwe tokens meteen. Een al
   uitgegeven token werkt tot zijn uur om is, een bewuste uitzondering op besluit 8: MVD bewaart
   geen kopie en kan het dus niet terugnemen. De houder kan het bij GitHub intrekken. In nood
   schort de beheerder de installatie van de App bij GitHub op, wat de toegang blokkeert, of
   verwijdert die, wat elk token beëindigt. Is de sleutel gelekt, dan komt dat eerst, want wie
   hem heeft kan tokens maken met alles wat de App mag; daarna maakt de beheerder bij GitHub een
   nieuwe sleutel, stelt die in MVD in en verwijdert de oude.
7. **Zonder GitHub of zonder de App** werkt MVD als voorheen; alleen een verzoek om een token
   mislukt, met een duidelijke reden.
8. **Een repository beheren doet MVD zelf, zonder token** (toegevoegd 23-12-2026). Runners,
   branchregels, geheimen, variabelen, omgevingen, instellingen, workflow-runs en meldingen
   hebben één actie, `security.github.manage` (`risky`, nooit via een jokerteken, nooit
   voorgesteld, nooit op een instructie), op dezelfde scopes. Het is geen niveau: het recht
   `administration` van GitHub omvat ook een repository verwijderen en openbaar maken, en GitHub
   kan dat niet splitsen. Daarom doet MVD het verzoek zelf (besluit 4 van deze ADR), uit een
   vaste tabel met handelingen met vaste paden en velden, met een token dat alleen bevat wat die
   handeling nodig heeft; MVD beëindigt het meteen daarna, en lukt dat niet dan doet GitHub het
   binnen het uur. Wat niet in de tabel staat kan niet
   gevraagd worden.
   - Niet in de tabel, en dus voor een persoon bij GitHub: een repository naar een andere
     eigenaar verhuizen, wat GitHub geen enkele App toestaat, en betalen: abonnementen, budgetten
     en betaalde functies. Workflows starten gebruikt wel de minuten van een privé-repository; het
     budget bij GitHub is de grens. De grote stappen zijn besluit 9.
   - Een geheim komt verzegeld binnen met de publieke sleutel van de repository: MVD ziet de
     waarde nooit, en GitHub toont er nooit een. Een code om een runner aan te melden verlaat MVD
     wel, werkt een uur en wordt nooit gegeven voor een openbare repository.
   - De App heeft alleen hiervoor nodig: schrijven op `administration`, `secrets`,
     `actions_variables`, `environments`, `actions`, `vulnerability_alerts` en
     `secret_scanning_alerts`, op `repository_hooks` voor webhooks, op `repository_creation` voor
     een nieuwe repository, en lezen op `contents`, `issues` en `pull_requests` voor een kopie. Wat ontbreekt wordt geweigerd en genoemd. De niveaus en de
     bewaking krijgen er niets bij.
   - Een runner ziet wat de taken erop krijgen: hun token en hun geheimen. Wie dit mag, kan daar
     dus bij door een eigen machine aan te melden. Geef de actie alleen aan een rol die ze mag
     hebben, of in modus `approve`. Het vaste token van workflows kan hier alleen beperkt
     worden, nooit verruimd.
   - De prijs: wie de sleutel van de App steelt kan nu ook repositories verwijderen. De sleutel
     blijft op de server en staat in geen enkel antwoord; besluit 6 zegt wat te doen als hij
     gelekt is. Is deze actie niet in gebruik, neem de App deze rechten dan weer af.
   - De audit noemt de handeling, het doel en de velden, gevraagd en gedaan, nooit een waarde.
   - Een repository maken (toegevoegd 24-12-2026) heeft een eigen actie, `security.github.create`, en
     vraagt uit zichzelf geen ja: hij is altijd privé en het is terug te draaien, dus het recht is de
     toestemming. GitHub kan dat token niet aan één repository binden; daarom bevat het alleen
     `repository_creation` (GitHub voegt metadata lezen toe) en beëindigt MVD het meteen. MVD weigert een naam die al in een recht
     staat: een recht gaat op naam en was gegeven voor een eerdere repository.
9. **De grote stappen vragen elke keer het ja van een persoon** (toegevoegd 23-12-2026). Een
   repository verwijderen, openbaar of privé maken, een andere naam geven en wijzigen wie erbij kan
   (mensen, deploy keys, webhooks; geven en weghalen) gaan via dezelfde tabel, elke soort met een
   eigen actie.
   - Het ja is een goedkeuring in MVD (ADR 0003 besluit 7) voor precies dat verzoek, op die
     repository, één keer; of een ja dat de persoon ergens anders gaf, getypt of gesproken, en dat
     de agent meestuurt met de woorden en de plek. Dat tweede kan alleen met een recht in modus
     `free` of `report`, telt altijd als `report` en staat in het auditlogboek.
   - Die tweede weg is een afspraak, geen controle: MVD kan niet zien dat de persoon het zei, dus een
     agent die zich vergist of misleid is, komt erdoor. De maintainer koos dit om het gemak. Het
     wijkt alleen in deze zin af van "tekst geeft geen rechten" (ADR 0001 besluit 8): het recht komt
     van het recht dat een persoon gaf; de tekst legt vast wanneer het gebruikt is. Modus `approve`
     sluit deze weg.
   - Verwijderen rust op een volledige kopie op de server die MVD zelf maakte en controleerde. Het
     verzoek noemt die kopie, dus een goedkeuring in MVD geldt voor de repository zoals die toen was; veranderde
     er daarna iets, dan weigert MVD, en een nieuwe kopie vraagt een nieuwe goedkeuring. Geen recht en geen
     ja gaat daaromheen.
   - De andere stappen noemen GitHubs eigen nummer van de repository, zodat een ja niet geldt voor een
     naam die later bij een andere repository kan horen. MVD vergelijkt het voor de vraag en vlak voor
     de stap.
   - Een goedkeuring is verbruikt voordat MVD GitHub aanroept, en blijft verbruikt als dat mislukt (toegevoegd
     24-12-2026). GitHub kan een stap gedaan hebben zonder duidelijk antwoord, en één goedkeuring mag
     nooit tot twee uitvoeringen leiden. Daarom controleert MVD eerst wat het kan, en vraagt een fout daarna
     een nieuwe goedkeuring. Een ja van elders kan MVD niet tellen; dat hoort bij de afspraak hierboven.
   - Een kopie verdwijnt na 90 dagen vanzelf (toegevoegd 24-12-2026), zo lang als GitHub een
     verwijderde repository kan terugzetten. De maintainer koos dit boven elke keer vragen en boven
     alles bewaren.
   - Wat de kopie niet kon bevatten of vinden, staat in het verzoek, zodat de persoon het leest.
   - Niet gekozen: goedkeuren met een bericht in een gesprek van MVD zelf (een tweede manier naast
     de knop), een wachttijd voor het verwijderen (de kopie en de 90 dagen van GitHub doen meer) en een
     GitHub-inlog per persoon alleen om een repository te verhuizen.

Hoort er niet bij: aan code werken binnen MVD (issues of pull requests als eigen acties),
tokens voor meer dan één repository, en een GitHub-inlog per persoon.

## Het verbruik van AI-diensten lezen

Toegevoegd 22-12-2026 (issue #167). Bewaking leest het verbruik of tegoed van OpenRouter,
ElevenLabs en DeepSeek met een sleutel per aanbieder. Dat zijn gewone instellingen met een
geheim dat alleen te schrijven is, zoals bij de eerste koppeling: MVD doet het ene verzoek zelf
(besluit 4: de aanroeper krijgt nooit een langlevende sleutel), stuurt de sleutel alleen naar
het eigen adres van die aanbieder en biedt geen actie om hem te gebruiken of te lezen. Er is
nog steeds geen tabel met koppelingen. Een aanbieder die voor kosten een sleutel van de hele
organisatie vraagt, wordt niet bevraagd; een agent of script kan het dan zelf melden.

## Wat deze ADR nog niet beslist

- Het precieze manifestschema en de API-paden. Die volgen in een ontwerppagina en de eerste
  implementatie-pull request, die een beveiligingsreview krijgt.
- Welke aanbieders na GitHub komen. De volgende gebruikers zijn naar verwachting de spraakrelay-app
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
