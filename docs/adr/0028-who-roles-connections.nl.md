# ADR 0028: Wie, rol en recht: toegang die een mens kan lezen

- Status: aangenomen, 27-12-2026, met bij alle negen keuzes het advies zoals het hieronder staat; gebouwd tot nu toe: stap 1 en 2, de regel uit besluit 10 dat alleen een mens een riskante handeling goedkeurt, en van stap 3 AI of programma (besluit 1), namen die één keer voorkomen (besluit 2), een toegang vervangen terwijl de wie blijft (besluit 8), een geheim adres zonder riskante rechten (besluit 9), het einde van "verbinding van" (besluit 10) en één formulier om te verbinden (besluit 7, zonder de diensten: die komen met ADR 0027), en van stap 4 dat rechten optellen (besluiten 3, 5 en 22), met een knop voor wat slaapt, en dat verbinden rollen, losse rechten of allebei geeft, en van deel F dat een rol en een los recht kunnen eindigen en te verlengen zijn (besluiten 26, 28, 29 en 32), en een manier om binnen te komen ook, dat elk ervan kan stoppen als niemand het gebruikt (besluiten 27 en 31), en het bericht vooraf (besluit 30), en van stap 5 pakketten om te geven (besluit 12), dempen, praten voor iedereen en de gesprekken van een groep (besluit 14), en het einde van groepen met rechten (besluit 6 en 20). Een account met meerdere sleutels splitsen (besluit 23) bleek niet nodig: op 01-01-2027 had geen agent meer dan één werkende sleutel, dus dat is niet gebouwd
- Wijzigt: [ADR 0003](0003-roles-and-entities.nl.md) besluit 1, 2, 3, 4, 9, 15 en 19 (zie "Wat er in ADR 0003 verandert"), en dat een sleutel zichzelf verlengt
  ([ADR 0027](0027-modules.nl.md) besluit 34)
- Hoort bij: [ADR 0027](0027-modules.nl.md) (modules, en welke diensten iemand ziet), [ADR 0012](0012-vault-by-role.nl.md) (kluis per rol),
  ADR 0003 besluit 11 (toegang tot machines)
- English: [0028-who-roles-connections.md](0028-who-roles-connections.md)

## Waarom

Het model van de beheerder is eenvoudig: **een rol is een verzameling rechten, en een entiteit heeft een of meer rollen, losse rechten, of allebei.** MVD doet nu iets anders,
en de pagina's maken het nog lastiger te zien:

- **Losse rechten tellen vaak niet mee.** Een AI die binnenkomt met een sleutel voor een rol, heeft alleen de rechten van zijn rollen. Losse rechten op dezelfde AI staan er wel
  bij, maar doen niets met die sleutel. Bij een sleutel zonder rol tellen ze wel.
- **Namen zeggen weinig.** Koppelen maakt steeds een nieuwe agent met de naam die toevallig is getypt, en wie bij het koppelen losse rechten kiest, maakt ook een nieuwe rol met
  dezelfde naam. Zo komt de lijst vol namen die niemand herkent, en is één naam zowel een agent als een rol.
- **Rechten zijn codes.** MVD heeft 135 acties. Een rol toont ze een voor een.
- **Alles zonder gezicht heet "agent"**: een AI, een script met een sleutel, een account dat uit een oudere kluis kwam. Een machine herken je alleen aan zijn naam.
- **Een einde is moeilijk te vinden.** Een sleutel en een rol kunnen nu een einddatum hebben. Een los recht niet, en niets kan stoppen omdat het niet wordt gebruikt.
- **Niets beantwoordt de twee vragen die een mens heeft**: wat mag deze, en wie kan hierbij? Alleen de kluis beantwoordt de tweede.

## Het model

| Woord op het scherm | Wat het is | Voorbeeld |
| --- | --- | --- |
| **Wie** | een mens, een AI, een programma of een machine, met een naam | `person-a`, `assistant-a`, `backup-script`, `server-a` |
| **Rol** | een verzameling rechten met een naam en een omschrijving. Een rol komt nooit zelf binnen | "Houdt de wiki bij" |
| **Ingang** | hoe een van hen binnenkomt: zelf inloggen, een aanmelding vanuit een app, een sleutel of een geheim adres. Een ingang hoort bij precies één wie en heeft zelf geen rechten | de sleutel van `backup-script` |

Wat iemand mag = al zijn rollen samen + zijn losse rechten. Daar staat geen tweede lijst naast: een gekoppelde AI-app **is** een wie, met een naam.

## Keuzes voor de beheerder

| | Vraag | Advies | Andere weg |
| --- | --- | --- | --- |
| 1 | Tellen rollen en losse rechten bij elkaar op? | **Ja, altijd.** Wat nu niet meetelt, telt pas mee na een ja | Zoals nu: een rol verbergt de losse rechten |
| 2 | Een koppeling, in feite een token | **Is één wie, met een naam en rechten.** Op hoeveel apparaten of in hoeveel vensters je hem gebruikt, valt buiten MVD | Eén AI met meer verbindingen eronder |
| 3 | Losse rechten | **Tijdelijk of vast, je kiest bij het geven.** Geen einde vooraf ingevuld, een notitie als je wilt | Een uitzondering met een reden en een einde van 90 dagen |
| 4 | Hoe rechten in beeld komen | **Pakketten per onderdeel, in drie niveaus**: kijken, werken, beheren. Riskante vink je altijd bij naam aan | Codes, zoals nu |
| 5 | Gesprekken | **Iedereen kan altijd met iedereen praten**: zelf beginnen, of meedoen op uitnodiging. In gesprekken van een groep doe je mee via een rol of recht | Een recht om überhaupt mee te doen, zoals nu |
| 6 | Groepen als apart ding met rechten | **Geen nieuwe meer, en weg ermee als er na de overgang nog steeds geen zijn.** Een rol doet dit: een groep is iedereen met die rol of dat recht | Een eigen pagina geven |
| 7 | Een tijd niet gebruikt | **Een waarschuwing na 90 dagen, en per sleutel, rol of recht kun je kiezen dat het vanzelf stopt** na een aantal dagen dat je instelt | Alles stopt vanzelf na 90 dagen |
| 8 | Wat er bij het koppelen al is ingevuld | **Een sleutel 90 dagen, een geheim adres 30 dagen, een rol geen eigen einde.** Je kunt elk wijzigen voor je opslaat. Bij een los recht kies je zelf | Niets ingevuld: je kiest elke keer |
| 9 | Welke drie manieren van binnenkomen bedoeld zijn | **Een account dat zelf inlogt, een app die via MCP inlogt, en een vooraf uitgegeven sleutel of geheim adres** | Twee: een account, en een MCP-koppeling met aanmelding, sleutel of geheim adres. Het model blijft gelijk |

## Besluit

### A. Het model

1. **Vier soorten wie**: mens, AI, programma, machine. De soort bepaalt waar iemand op het scherm staat en geeft geen recht. Hoe iemand inlogt en welke veiligheidsregels gelden,
   blijft zoals het nu is. De beheerder kan van een AI een programma maken en terug; een mens of een machine wisselt nooit van soort.
2. **Een rol is een verzameling rechten** met een naam en een ingevulde omschrijving. Een rol is voor een taak, nooit voor één app: koppelen maakt geen rol meer. Nieuwe namen
   komen maar één keer voor, over rollen en alle anderen samen. Namen die nu dubbel zijn, blijven werken tot de beheerder er een hernoemt.
3. **Rechten tellen op.** Rollen en losse rechten tellen samen, voor een mens en voor een AI. Waar er meer over hetzelfde gaan, wint de strengste stand
   (ADR 0003 besluit 6). Een extra rol kan er dus ook voor zorgen dat iets om goedkeuring vraagt. De pagina zegt dat voor het opslaan. Er zijn geen rechten die verbieden; wat iemand niet mag hebben, geef je niet.
4. **Een los recht is tijdelijk of vast.** Wie het geeft, kiest (deel F) en kan er een notitie bij zetten. Wat bij
   een machine of bij MVD zelf hoort, heet "hoort erbij". Vanaf vijf losse rechten biedt de pagina aan om er een rol van te maken.
5. **Wat via een rol kwam, geef je niet door**, zoals nu. Drie controles leunen nu op "handelt zonder rol". Elk krijgt een eigen naam, zodat het optellen niets openzet:
   - *Een mens in de eigen sessie.* Een actie waar een mens over beslist, vraagt nog steeds om goedkeuring als het recht via een rol komt.
   - *Een eigen recht.* Alleen losse rechten tellen bij het goedkeuren van een voorstel van een ander, bij geven en bij het wijzigen van een stand. De rol van de Concierge is de enige uitzondering (besluit 10).
   - *Een AI geeft nooit* rechten, rollen of sleutels, hoe hij ook binnenkomt, behalve onder een doorlopende opdracht van een mens. Vragen en voorstellen blijft.

   Niemand geeft zichzelf iets. Een riskant recht wordt bij zijn precieze naam gegeven, door een mens.

### B. Manieren van binnenkomen

6. **Drie manieren, en elke ingang hoort bij precies één wie:**

   | | Ingang | Voor |
   | --- | --- | --- |
   | a | een account dat zelf inlogt | een mens |
   | b | een app die via MCP inlogt: de beheerder logt in en geeft toestemming (OAuth) | een AI-app die dat kan |
   | c | een vooraf uitgegeven sleutel of een geheim adres | een programma, of een app die niet kan inloggen |

   Bij b en c is de app of het programma zelf de wie. **De naam wordt gevraagd bij het koppelen**: MVD vult een voorstel in, zoals de naam van de app, en je kunt hem
   later wijzigen. Een naam die in gebruik is, wordt geweigerd. Het logboek noemt deze wie, en door welke rol of welk los recht.
   Wie koppelt zonder rol, komt binnen als zichzelf. Een rol die er later bij komt telt meteen mee, maar wat alleen naar een rol bij naam luistert (een opdracht aan een machine,
   een ondertekend bewijs dat zijn rol noemt) vraagt een sleutel of aanmelding die met die rol is gemaakt.
7. **Eén scherm voor alle drie**: de naam, een of meer rollen, losse rechten, de diensten van ADR 0027, en hoelang (deel F). Rechten worden in de kern gecontroleerd bij elke ingang: MCP, de
   API en het omruilen voor een ondertekend token. De keuze van diensten hoort bij dezelfde wie, maakt smaller, geeft nooit een recht en werkt zoals ADR 0027 zegt. Bij het account van een mens
   laat het scherm de diensten weg.
8. **Een sleutel, adres of aanmelding vervangen houdt de wie**: dezelfde naam, rechten, taken en gesprekken. De oude stopt meteen, of na hoogstens 24 uur als je dat kiest. Koppelt een app
   opnieuw, dan vraagt het scherm eerst of het een bestaande is; de nieuwe aanmelding komt dan in de plaats van de oude. Een mens kan meerdere passkeys hebben, zoals nu.
   Waar een app of sleutel wordt gebruikt, op één apparaat of op vijf, vraagt en toont MVD niet; beëindigen geldt overal.
   - Een vervangen sleutel telt als ingetrokken en is niet te verlengen: hij kan gelekt zijn.
   - Een ingang beëindigen of vervangen beëindigt nooit een rol of recht. Nu eindigt met de aanmelding van een app ook zijn rol.
   - Het werkt voor elke sleutel. Nu is een sleutel zonder rol niet te vervangen.
9. **Een geheim adres is zelf de sleutel.** Het is één keer te zien, staat nooit in het logboek of in een foutmelding, en is altijd te vervangen of in te trekken. MVD biedt het alleen aan voor een
   client die niets anders aankan. Er is vooraf niets aangevinkt, riskante rechten worden er niet bij aangeboden, en het heeft altijd een einde: 30 dagen ingevuld, hoogstens een jaar. Wat nu werkt, blijft werken (besluit 22).
   De kern weigert het, niet alleen het scherm: geen nieuw adres voor een wie met een riskant recht, en geen riskant recht, los of via een rol, voor een wie met een adres.
10. **"Verbinding van" (ADR 0003 besluit 19) verdwijnt.** Twee tokens zijn er twee, ook als dezelfde AI erachter zit. Dat is de bedoeling: een dienst
    kan via MCP inloggen terwijl één sessie ervan een eigen token krijgt, voor een dag en met minder of andere rechten. Wat "verbinding van" nu doet, verdwijnt mee, en de pagina toont dat vooraf:
    - een taak telt alleen voor wie hem krijgt; open taken die nu gedeeld zijn, komen in beeld om ze aan één te geven;
    - elk wordt apart gepauzeerd en verwijderd.

    MVD weet dan niet dat twee bij één AI horen, dus de een zou kunnen goedkeuren wat de ander vroeg. Twee regels voorkomen dat:
    - beslissen over wat een ander vroeg is een los recht, bij naam gegeven, en zit nooit in een pakket. Alleen de rol van de Concierge heeft het ook, zoals nu;
    - **een AI, ook als Concierge, keurt nooit een riskante actie goed: dat gaat naar een mens.** Vóór deze regel kon de Concierge het als zijn rol het recht had zonder "eerst vragen".
11. **Een gesprek blijft bij wie erin zit.** Een nieuw token neemt de gesprekken van een ander niet over; vervangen (besluit 8) houdt ze wel.

### C. Leesbare rechten

12. **Pakketten.** Elk onderdeel van MVD heeft hoogstens drie niveaus, en elk bevat het vorige. Riskante acties staan apart en komen nooit met een niveau mee.

    | Onderdeel | Kijken | Werken | Beheren | Altijd bij naam |
    | --- | --- | --- | --- | --- |
    | Gesprekken | meedoen: altijd, voor iedereen (besluit 14) | een mens om een ja vragen, een taak geven | | de gesprekken van een groep, elders meelezen, beslissen over wat jou gevraagd wordt, beheren wie meedoet |
    | Taken | lezen | maken, wijzigen, verplaatsen, sluiten | borden | |
    | Wiki en registers | lezen | voorstellen | schrijven en beslissen | |
    | Kluis | namen en mappen | | mappen maken | een waarde lezen, wijzigen, verplaatsen, GitHub |
    | Machines | toestand | | controleren, verwachte toestand, een opdracht stoppen | een machine toevoegen en weghalen, acties, SSH, sudo, root |
    | Adressen en DNS | lezen | vooraf bekijken | toepassen, terugdraaien | openbaar maken |
    | Bewaking | status, incidenten | een controle draaien, sluiten | | het register |
    | Bestanden | | sturen, ophalen | dropboxen | |
    | Concierge en AI | zaken en zijn toestand | vragen, de AI stoppen | zaken | de AI weer laten doorgaan |
    | Modules (ADR 0027) | per module | per module | | per actie |
    | MVD zelf | wie en rollen | | | beslissen over voorstellen, accounts, rechten, rollen en wat ze te horen krijgen, sleutels, instellingen |
    | Je eigen account | altijd, voor iedereen | altijd, voor iedereen | | |

    - Een pakket kan aan een plek vastzitten: een map, een machine, een ruimte, een module.
    - "Altijd bij naam" staat in de code, ook bij een actie die nu niet als riskant te boek staat, zoals een sleutel beëindigen of accounts beheren.
    - De codes staan achter "Details tonen". De sjablonen van nu worden deze pakketten, en het woord "sjabloon" verdwijnt van het scherm.
    - Een test controleert dat elke actie op precies één plek in deze tabel staat. **Een actie die een nieuwe versie van MVD toevoegt, glipt nooit in een pakket dat iemand al heeft**: hij
      staat er als "nieuw in dit pakket", en telt na een ja.
13. **Eén antwoord, op één plek.** De kern krijgt één functie die voor een wie, een actie en een plek zegt: mag het of niet, in welke stand, en waardoor. De controle bij
    elke aanroep en de pagina's gebruiken diezelfde functie, zodat een pagina nooit iets anders zegt dan wat er gebeurt. Bij een machine vraagt hij ook
    de eigen regels van die machine, en daar zegt hij "alleen via een rol": opdrachten aan een machine gaan op de precieze naam van een rol, die ook in die regels staat. De functie geeft
    niets weg en is zelf alleen te zien voor wie rechten mag zien.
14. **Iedereen kan altijd met iedereen praten.** Een mens, een AI en een programma hebben daar geen recht voor nodig:
    - **Een gesprek beginnen**, met één ander of met meer, en anderen **uitnodigen** in een gesprek waar je in zit. Wie wordt uitgenodigd, zit er meteen in en kan eruit stappen.
    - **Meedoen op uitnodiging**: daar lezen en schrijven. Wie er niet in zit, ziet niets, ook niet dat het gesprek bestaat.
    - **Een gesprek van een groep** is een gesprek waar een groep bij staat; MVD noemt dat nu een ruimte. Met het recht "doet mee in groep X", in een rol of los, lees en schrijf je in al die
      gesprekken zonder uitnodiging. Stopt de rol of het recht, dan stopt dat meteen. Een privégesprek van twee hoort nooit bij een groep.
    - Wie alleen door het recht in een groepsgesprek zit, nodigt niemand uit: de uitnodiging zou het recht overleven. Alleen wie dat recht heeft, begint er een. Een privégesprek van twee krijgt nooit een derde.
    - Wie erbij komt, leest de hele geschiedenis, zoals nu. Het scherm zegt dat voor je uitnodigt.

    Wat dit veilig houdt: een bericht geeft nooit een recht en is nooit een ja; de grenzen per afzender blijven (20 per minuut, 500 per dag, geen herhaling); wie gepauzeerd of verlopen is, zegt niets.
    **Dempen is nieuw** en wordt gebouwd voordat praten voor iedereen opengaat: elk mens en elke AI kan een afzender voor zichzelf dempen, dan komt er geen melding en wordt niemand gewekt; de beheerder kan een afzender voor iedereen stoppen.
    Het account van een machine praat niet. Een sleutel die nu tot bepaalde acties beperkt is, blijft beperkt.
    **Gesprekken die er nu zijn, blijven op uitnodiging**, ook die in een ruimte. De beheerder maakt er een groepsgesprek van, en ziet dan wie het kan lezen, met de hele geschiedenis.

### D. De pagina's

15. **Eén pagina "Wie"** in plaats van Agents en Mensen, met vier kopjes: mensen, AI's, programma's, machines. Machines leiden naar hun eigen pagina. Oude adressen blijven werken.

    ```text
    Wie                              [ Toevoegen ]
    MENSEN
      Persoon A         Beheerder            nu
    AI'S
      Assistent A       Houdt de wiki bij +1 2 min geleden
      Assistent B       Leest mee            95 dagen geleden  ! niet gebruikt
    PROGRAMMA'S
      Back-upscript     Kluis: 1 map         vandaag
    > Uit of verlopen (14)
    ```

16. **Eén pagina per wie**, die de vraag "wat mag deze?" beantwoordt en bij elke regel zegt "waardoor?".

    ```text
    Assistent A                           AI, actief
    MAG
      Wiki          Werken     via: Houdt de wiki bij
      Taken         Werken     via: Houdt de wiki bij
      Kluis         1 waarde   los recht, tot 27-03-2027
        "Heeft deze sleutel nodig voor de nachtelijke bouw"
      > Details tonen (12 acties)
    ROLLEN          Houdt de wiki bij        [ Toevoegen ]
    LOSSE RECHTEN   1                        [ Toevoegen ]
    INGANG          logt in vanuit de app
      tot 27-03-2027, stopt na 30 dagen ongebruikt
                    [ Vervangen ]  [ Einde wijzigen ]
    > Wat hij deed  > Wanneer hij wakker wordt
    ```

17. **Eén pagina per rol**: omschrijving, pakketten, wie hem heeft, en wat er voor hen verandert voor je opslaat.
18. **"Wie kan hierbij?"** bij een map, een machine, een module en een gesprek, met het niveau en waardoor. De kluis heeft dit al; het wordt overal hetzelfde onderdeel.

    ```text
    Map: website                   Wie kan hierbij?
      Persoon A       beheren  Beheerder
      Assistent A     lezen    los recht, tot 27-03-2027
      Back-upscript   lezen    rol: Maakt back-ups
    ```

19. **De lijst toont wat werkt.** Uit, beëindigd en verlopen is ingeklapt met een aantal. Wie geen werkende manier heeft om binnen te komen, telt als verlopen. 90 dagen niet gebruikt geeft een
    waarschuwing met "Uitzetten" en "Houden". Een gepauzeerde AI of een gepauzeerd programma kun je voorgoed verwijderen. MVD kent het gebruik per wie. Per recht weet het dat pas vanaf het moment
    dat het gaat tellen; tot dan staat er "niet bekend".
20. **Groepen hebben nu geen pagina en krijgen er geen.** De opdrachten nemen geen nieuwe meer aan. Zijn er na de overgang nog steeds geen, dan verdwijnen groepen en koepelgroepen uit het model.

### E. De overgang

21. **Niemand krijgt meer, niemand wordt ongezien buitengesloten.** Een opdracht die alleen leest, schrijft vooraf en achteraf voor elke persoon, sleutel en app-aanmelding op: elke actie, elke plek en
    de stand. De overgang stopt bij alles wat ruimer wordt. Deze vergelijking draait voor en na stap 3, 4 en 5. Alles wat smaller of strenger wordt, staat op een lijst die de beheerder eerst ziet.
    De vergelijking ziet alleen rechten. Regels daarbovenop die leunen op "handelt via een rol" (doorgeven, opdrachten aan een machine, stappen voor een mens zelf) krijgen vóór stap 4 eigen tests.
    Er is één uitzondering, met opzet gekozen: praten (besluit 14) kan straks iedereen.
22. **Iedereen die er is, houdt zijn naam, zijn ingang en precies wat hij nu kan.** Een beperking die nu op een sleutel zit (acties, een plek, verplaatste dingen) blijft erop zitten. Losse rechten die
    nu slapen, blijven slapen: ze staan er als "telt nog niet mee", om weg te halen of aan te zetten. Een rol die een mens heeft maar nu niet gebruikt, wacht op dezelfde manier op een ja.
23. **Een account dat nu meer sleutels heeft, wordt met de hand gesplitst.** Kunnen ze hetzelfde, dan kiest de beheerder welke blijft. Verschillen ze, dan wordt elke extra ingang een eigen wie met
    precies wat hij nu kan, met een naam van de beheerder; de sleutel blijft werken. Tot die tijd werken ze allebei en zegt de pagina dat.
    De pagina toont één keer welke namen weinig zeggen, met een veld voor een betere.
24. **Namen, nummers en sleutels blijven werken**, zodat logboek, taken, gesprekken en rechten op mappen ergens naar blijven wijzen. Accounts uit een oudere kluis
    worden programma's; verlopen en ingetrokken accounts klappen in tot de beheerder ze verwijdert.
25. **Eerst een back-up**, geprobeerd op een kopie met verzonnen en echte vormen van gegevens, nooit als eerste op een draaiende installatie.

### F. Hoelang

26. **Drie dingen kunnen een einde hebben**: een ingang (sleutel, adres of aanmelding van een app), een rol die iemand heeft, en een los recht. Je kiest het voor elk apart: 1 uur, 1 dag, 30 dagen, 90 dagen, een datum, of geen einde (nooit bij een geheim adres).
27. **Elk van de drie kan ook stoppen na een aantal dagen zonder gebruik.** Dat staat uit, tenzij je het kiest. *Gebruik* is een actie die lukte en waar dit recht voor nodig was; verbinden of
    de lijst met tools opvragen telt niet. Dekken meer rollen of rechten een actie, dan telt het voor elk. Een rol is gebruikt als een van zijn rechten is gebruikt. De dagen beginnen toen het werd gegeven of
    toen je dit aanzette, het laatste van de twee.
28. **Het vroegste einde telt.** Wie een rol tot maart heeft en een sleutel tot januari, komt er vanaf januari niet meer in.
29. **Wat verlopen is, stopt bij de volgende aanroep en blijft zichtbaar**, met "verlopen op" en een knop **Verlengen**. Alleen een mens verlengt, met een verse sterke login, en alleen wat hij nu zou mogen geven. Een
    verlopen sleutel werkt daarna weer; een ingetrokken of vervangen sleutel nooit. Je wijzigt een einde later op de pagina van wie het heeft, zonder opnieuw te koppelen.
    **Een sleutel mag zichzelf nog steeds vervangen, maar de nieuwe houdt hetzelfde einde.** Nu verlengt een AI zijn eigen sleutel met dezelfde duur, en dan betekent een einde van een dag niets. Dit wijzigt ook ADR 0027 besluit 34.
30. **Eén bericht vooraf**, een week ervoor, of een dag ervoor als het korter duurt dan twee weken; niets bij een dag of korter. Het gaat naar de beheerder via de gewone berichten en komt niet nog eens.
31. **Machines en wat bij MVD hoort, stoppen nooit omdat ze niet zijn gebruikt.** Programma's alleen als jij dat kiest: een jaarlijkse taak zou anders mislukken op het moment dat je hem nodig hebt.
32. **Een einde maakt nooit iets losser.** Een recht met stand "eerst vragen" of "melden" krijgt geen einde zolang een ander recht hetzelfde dekt, want dan blijft het vrijere over. Zo'n
    recht of rol met de hand beëindigen wordt gecontroleerd als versoepelen. Dit geldt ook voor stoppen bij niet gebruiken, en wordt opnieuw gecontroleerd bij elke wijziging van een recht, rol, stand of einde, en bij de overgang. En niemand geeft een recht langer dan hij het zelf heeft.

| | Bestaat nu | Nieuw |
| --- | --- | --- |
| Sleutel | een einde, altijd | "geen einde", 1 uur, niet gebruikt, Verlengen |
| App die inlogt | een einde | dezelfde keuzes als een sleutel |
| Rol die iemand heeft | een einde | niet gebruikt, Verlengen, overal zichtbaar |
| Los recht | niets | tijdelijk of vast, niet gebruikt, een notitie |
| Gebruik | laatst gezien, per account | ook per rol en recht |
| Geheim adres | één keer te zien, te vernieuwen en in te trekken, een einde | riskante rechten niet aangeboden, 30 dagen ingevuld |

## Wat er in ADR 0003 verandert

| Besluit | Nu | Wordt |
| --- | --- | --- |
| 1 | Een AI heeft zelf geen rechten; een toewijzing is de enige weg | Rollen en losse rechten, voor iedereen |
| 2 | Handelt als één rol of als zichzelf, nooit allebei | Handelt als zichzelf, met alles samen |
| 1, 3 | Groepen en koepelgroepen | Weg; een rol doet dit |
| 4 | Een toewijzing beëindigen beëindigt zijn goedkeuringen en opdrachten | Blijft, ook als een los recht eindigt |
| 9 | Een MCP-koppeling is een entiteit, op drie manieren | Blijft. De naam wordt gevraagd |
| 15 | De Concierge beslist over voorstellen die zijn rol dekt | Niet over riskante acties: die gaan naar een mens |
| 19 | "Verbinding van" zet er meer onder één agent | Verdwijnt: elk token staat op zichzelf |

De regels voor goedkeuren, voorstellen, delegeren, doorlopende opdrachten en "alleen een mens beslist" blijven. Waar ze aan vastzitten verandert: een goedkeuring, een voorstel, een doorlopende opdracht en een
opdracht aan een machine horen bij **één wie**, en onthouden ook de rol of het recht waarvoor ze zijn gegeven: ze eindigen als dat eindigt. Beslissen als Concierge rust alleen op die rol. Een ondertekend token (ADR 0007) noemt nog steeds één rol, gekozen uit de rollen van die wie, en telt alleen de rechten van die rol; zonder rol is er geen token voor een dienst die om een rol vraagt.

## Volgorde

Elke stap is een eigen wijziging. Stap 1 en 3 tot en met 5 raken de toegang en worden nagekeken door iemand die ze niet bouwde.

1. **Het ene antwoord** (besluit 13), met de berekening van nu, en de leesopdracht van besluit 21. Er verandert niets in wat iemand mag.
2. **De pagina's**, op dat antwoord: Wie, per wie, per rol, wie kan hierbij; pakketten om te tonen. Dit haalt de meeste verwarring al weg.
3. **Soorten, namen en het ene scherm voor koppelen**, met de diensten van ADR 0027. Het splitsen (besluit 23) begint hier, met de vergelijking, en "verbinding van" eindigt nadat de gedeelde open taken aan één zijn gegeven.
   De regel dat een AI geen riskante actie goedkeurt (besluit 10) komt als eerste.
   Tot stap 4 werkt koppelen op een rol, zoals nu.
4. **Optellen**, in dezelfde uitgave als de eerste die koppelt zonder rol, en deel F: einde, niet gebruikt, en de notitie bij een los recht.
5. **Pakketten om te geven**, dempen en daarna praten voor iedereen met gesprekken van een groep, en het einde van groepen. De vergelijking draait opnieuw.

Toegang tot machines per rol (ADR 0003 besluit 11) en de kluis per rol (ADR 0012) gebruiken ditzelfde antwoord en deze pagina's, en krijgen geen eigen.

## Niet gekozen

- **Alleen nieuwe pagina's, met de berekening zoals die is.** Dan moet een pagina uitleggen waarom een recht dat er staat niet telt.
- **Rechten die verbieden.** Dan hangt elk antwoord af van de volgorde; de uitzonderingen binnen één recht (een map behalve één deel) blijven.
- **Eén AI met verbindingen eronder, of een kopje voor wat bij elkaar hoort.** Nog iets om te leren en bij te houden, over apparaten waar MVD niets van weet.
- **Tijdens een sessie van rol wisselen.** Nog iets om te begrijpen; een tweede wie met minder rechten doet hetzelfde.
- **Alles na 90 dagen vanzelf uitzetten.** Een jaarlijkse taak mislukt dan op het moment dat je hem nodig hebt. Je kiest het per sleutel, rol of recht.

## Gevolgen

- Elke regel in de lijst heeft een naam die iemand koos, en bij elk recht staat "waardoor".
- Eén token op meer apparaten is één regel. MVD kan niet zien welk apparaat iets deed, en een gestolen token beëindig je overal tegelijk. Wie dat apart wil, geeft twee tokens uit.
- Wie binnenkomt, kan iedereen schrijven. De grenzen, dempen en pauzeren houden dat in toom; een bericht kan een AI wekken, en dat kost iets.
- Optellen is makkelijker te begrijpen en geeft meer dan verbergen. Daarom vergelijkt de overgang, en blijven slapende rechten slapen.
- Een einde per sleutel, rol en recht betekent dat er iets kan stoppen op een dag waar niemand aan denkt. Daarom is er één bericht vooraf, en staat bij elke regel tot wanneer.
- Tot stap 4 moet de pagina bij een slapend recht zeggen dat het niet telt.
