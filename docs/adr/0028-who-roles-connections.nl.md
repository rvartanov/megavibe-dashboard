# ADR 0028: Wie, rol en verbinding: rechten die een mens kan lezen

- Status: voorstel, 27-12-2026; er is niets gebouwd. De keuzes hieronder wachten op de beheerder
- Wijzigt: [ADR 0003](0003-roles-and-entities.nl.md) besluit 1, 2, 3, 9 en 19 (zie "Wat er in ADR 0003 verandert") en één zin van [ADR 0027](0027-modules.nl.md)
  besluit 34
- Hoort bij: ADR 0027 (modules, en wat een verbinding ziet), [ADR 0012](0012-vault-by-role.nl.md) (kluis per rol),
  ADR 0003 besluit 11 (toegang tot machines)
- English: [0028-who-roles-connections.md](0028-who-roles-connections.md)

## Waarom

Het model van de beheerder is eenvoudig: **een rol is een verzameling rechten, en een entiteit heeft een of meer rollen, losse rechten, of allebei.** MVD doet nu iets anders,
en de pagina's maken het nog lastiger te zien:

- **Losse rechten tellen vaak niet mee.** Een AI die binnenkomt met een sleutel voor een rol, heeft alleen de rechten van zijn rollen. Losse rechten op dezelfde AI staan er wel
  bij, maar doen niets met die sleutel. Bij een sleutel zonder rol tellen ze wel.
- **Elke verbinding is een account.** Koppelen maakt steeds een nieuwe agent, en wie bij het koppelen losse rechten kiest, maakt ook een nieuwe rol met
  dezelfde naam. Zo staat één AI meerdere keren in de lijst, en is één naam zowel een agent als een rol.
- **Rechten zijn codes.** MVD heeft 135 acties. Een rol toont ze een voor een.
- **Alles zonder gezicht heet "agent"**: een AI, een script met een sleutel, een account dat uit een oudere kluis kwam. Een machine herken je alleen aan zijn naam.
- **Een einde is moeilijk te vinden.** Een sleutel en een rol kunnen nu een einddatum hebben. Een los recht niet, en niets kan stoppen omdat het niet wordt gebruikt.
- **Niets beantwoordt de twee vragen die een mens heeft**: wat mag deze, en wie kan hierbij? Alleen de kluis beantwoordt de tweede.

## Het model

| Woord op het scherm | Wat het is | Voorbeeld |
| --- | --- | --- |
| **Wie** | een mens, een AI, een programma of een machine | `person-a`, `assistant-a`, `backup-script`, `server-a` |
| **Rol** | een verzameling rechten met een naam en een omschrijving. Een rol komt nooit zelf binnen | "Houdt de wiki bij" |
| **Verbinding** | een manier waarop een van hen binnenkomt: een aanmelding van een app, een sleutel, een adres. Altijd onder zijn eigenaar | "Assistent A op de telefoon" |

Wat iemand mag = al zijn rollen samen + zijn losse rechten. Wat een verbinding mag = dat, of minder.

## Keuzes voor de beheerder

| | Vraag | Advies | Andere weg |
| --- | --- | --- | --- |
| 1 | Tellen rollen en losse rechten bij elkaar op? | **Ja, altijd.** Wat nu niet meetelt, telt pas mee na een ja | Zoals nu: een rol verbergt de losse rechten |
| 2 | Eén AI, meerdere verbindingen | **Eén regel in de lijst, met de verbindingen eronder.** Een verbinding kan minder mogen, nooit meer | Elke verbinding een account, zoals nu |
| 3 | Losse rechten | **Een uitzondering met een reden, met 90 dagen vooraf ingevuld als einde**; "geen einde" kies je zelf | Er wordt niet naar een einde gevraagd |
| 4 | Hoe rechten in beeld komen | **Pakketten per onderdeel, in drie niveaus**: kijken, werken, beheren. Riskante vink je altijd bij naam aan | Codes, zoals nu |
| 5 | Gesprekken | **Eén recht om mee te doen; lidmaatschap bepaalt waar.** Geen rechten per gesprek | Een recht per gesprek, zoals nu |
| 6 | Groepen | **Geen nieuwe meer, en weg ermee als er na de overgang nog steeds geen zijn** | Een eigen pagina geven |
| 7 | Een tijd niet gebruikt | **Een waarschuwing na 90 dagen, en per sleutel, rol of recht kun je kiezen dat het vanzelf stopt** na een aantal dagen dat je instelt | Alles stopt vanzelf na 90 dagen |
| 8 | Wat er bij het koppelen al is ingevuld | **De sleutel 90 dagen, een rol geen eigen einde, een los recht 90 dagen.** Je kunt elk wijzigen voor je opslaat | Niets ingevuld: je kiest elke keer |

## Besluit

### A. Het model

1. **Vier soorten wie**: mens, AI, programma, machine. De soort bepaalt waar iemand op het scherm staat en geeft geen recht. Hoe iemand inlogt en welke veiligheidsregels gelden,
   blijft zoals het nu is. De beheerder kan van een AI een programma maken en terug; een mens of een machine wisselt nooit van soort.
2. **Een rol is een verzameling rechten** met een naam en een ingevulde omschrijving. Een rol is voor een taak, nooit voor één verbinding: koppelen maakt geen rol meer. Nieuwe namen
   komen maar één keer voor, over rollen en alle anderen samen. Namen die nu dubbel zijn, blijven werken tot de beheerder er een hernoemt.
3. **Rechten tellen op.** Rollen en losse rechten tellen samen, voor een mens en voor een AI. Waar er meer over hetzelfde gaan, wint de strengste stand
   (ADR 0003 besluit 6). Een extra rol kan er dus ook voor zorgen dat iets om goedkeuring vraagt. De pagina zegt dat voor het opslaan. Er zijn geen rechten die verbieden; wat iemand niet mag hebben, geef je niet.
4. **Een los recht is een uitzondering.** Het heeft een reden, en een einde, tenzij de beheerder kiest voor geen einde (deel F). Wat bij
   een machine of bij MVD zelf hoort, is geen uitzondering en heet "hoort erbij". Vanaf vijf losse rechten biedt de pagina aan om er een rol van te maken.
5. **Wat via een rol kwam, geef je niet door**, zoals nu. Drie controles leunen nu op "handelt zonder rol". Elk krijgt een eigen naam, zodat het optellen niets openzet:
   - *Een mens in de eigen sessie.* Een actie waar een mens over beslist, vraagt nog steeds om goedkeuring als het recht via een rol komt.
   - *Een eigen recht.* Alleen losse rechten tellen bij het goedkeuren van een voorstel van een ander, bij geven en bij het wijzigen van een stand.
   - *Een AI geeft nooit* rechten, rollen of sleutels, via geen enkele verbinding. Vragen en voorstellen blijft.

   Niemand geeft zichzelf iets. Een riskant recht wordt bij zijn precieze naam gegeven, door een mens.

### B. Verbindingen

6. **Een verbinding hoort bij één eigenaar en heeft zelf geen rechten.** Hij heeft een naam, een manier van binnenkomen, een einde, het laatste gebruik en één keuze: alles wat zijn eigenaar
   mag, of alleen de aangevinkte rollen, pakketten en losse rechten. De controle bij elke aanroep is: de eigenaar mag het, en de keuze dekt het.
   De stand is de strengste van alle rechten van de eigenaar die het dekken, ook van wat niet is aangevinkt. Een verbinding is dus nooit ruimer of losser dan zijn eigenaar.

   **De eigenaar en al zijn verbindingen zijn één partij** overal waar een regel zegt "niet jezelf", "niet wat je zelf maakte" of "niet een rol die je hebt": de ene verbinding keurt nooit goed
   wat de andere vroeg. MVD vergelijkt daar nu losse accounts. Deze controle komt eerst, voordat er accounts worden samengevoegd. Een goedkeuring, voorstel of opdracht gebruiken, intrekken of teruglezen
   blijft bij de ene verbinding die erom vroeg.
7. **Eén pagina, twee delen**, samen met deel G van ADR 0027. De aangevinkte **rechten** worden in de kern gecontroleerd bij elke ingang: MCP, de API en het omruilen voor een ondertekend token.
   De aangevinkte **modules en tools** maken alleen korter wat MCP laat zien. ADR 0027 besluit 34 zegt dat een vaste sleutel ook op de API werkt, buiten elke keuze om; voor de
   rechten geldt dat dan niet meer.
8. **Koppelen vraagt drie dingen**, op hetzelfde scherm voor een app die inlogt en voor een sleutel die je uitgeeft: wie is dit (een bestaande of een nieuwe), wat krijgt deze verbinding
   (een of meer rollen, losse rechten, en de diensten van ADR 0027), en hoelang (deel F). Is er iets nodig dat de eigenaar niet heeft, dan geeft hetzelfde
   scherm de eigenaar eerst een rol of uitzondering, volgens besluit 3 tot en met 5.
9. **Een nieuwe rol of een nieuw recht bereikt een verbinding met een keuze niet vanzelf.** Het formulier waarmee je het geeft, toont de verbindingen met elk een vinkje. Een verbinding op "alles" krijgt het meteen.
   Hetzelfde geldt voor een rol of pakket dat al is aangevinkt en later een nieuw recht krijgt: de verbinding houdt wat er was aangevinkt, tot een ja.
10. **Het logboek houdt beide namen**: wie, via welke verbinding, en door welke rol of uitzondering. Een verbinding beëindigen laat de andere met rust.
11. **Gesprekken blijven bij de verbinding die ze heeft.** Verbindingen onder één AI zetten laat de ene niet zien wat de andere leest. Samenvoegen is een eigen stap, voor de beheerder.
    Taken van één AI tellen nu al voor al zijn verbindingen, elk voor zover die het bord mag lezen; dat blijft.

### C. Leesbare rechten

12. **Pakketten.** Elk onderdeel van MVD heeft hoogstens drie niveaus, en elk bevat het vorige. Riskante acties staan apart en komen nooit met een niveau mee.

    | Onderdeel | Kijken | Werken | Beheren | Altijd bij naam |
    | --- | --- | --- | --- | --- |
    | Gesprekken | lezen | schrijven, starten, vragen | leden, toewijzen | meelezen waar je geen lid bent |
    | Taken | lezen | maken, wijzigen, verplaatsen, sluiten | borden | |
    | Wiki en registers | lezen | voorstellen | schrijven en beslissen | |
    | Kluis | namen en mappen | | mappen maken | een waarde lezen, wijzigen, verplaatsen, GitHub |
    | Machines | toestand | | controleren, verwachte toestand, een opdracht stoppen | een machine toevoegen en weghalen, acties, SSH, sudo, root |
    | Adressen en DNS | lezen | vooraf bekijken | toepassen, terugdraaien | openbaar maken |
    | Bewaking | status, incidenten | een controle draaien, sluiten | | het register |
    | Bestanden | | sturen, ophalen | dropboxen | |
    | Concierge en AI | zaken en zijn toestand | vragen, de AI stoppen | zaken | de AI weer laten doorgaan |
    | Modules (ADR 0027) | per module | per module | | per actie |
    | MVD zelf | wie en rollen | | vragen en voorstellen | accounts, rechten, rollen en wat ze te horen krijgen, sleutels, instellingen |
    | Je eigen account | altijd, voor iedereen | altijd, voor iedereen | | |

    - Een pakket kan aan een plek vastzitten: een map, een machine, een ruimte, een module.
    - "Altijd bij naam" staat in de code, ook bij een actie die nu niet als riskant te boek staat, zoals een sleutel beëindigen of accounts beheren.
    - De codes staan achter "Details tonen". De sjablonen van nu worden deze pakketten, en het woord "sjabloon" verdwijnt van het scherm.
    - Een test controleert dat elke actie op precies één plek in deze tabel staat. **Een actie die een nieuwe versie van MVD toevoegt, glipt nooit in een pakket dat iemand al heeft**: hij
      staat er als "nieuw in dit pakket", en telt na een ja.
13. **Eén antwoord, op één plek.** De kern krijgt één functie die voor een persoon of verbinding, een actie en een plek zegt: mag het of niet, in welke stand, en waardoor. De controle bij
    elke aanroep en de pagina's gebruiken diezelfde functie, zodat een pagina nooit iets anders zegt dan wat er gebeurt. Bij een machine vraagt hij ook
    de eigen regels van die machine, en daar zegt hij "alleen via een rol": opdrachten aan een machine gaan op de precieze naam van een rol, die ook in die regels staat. De functie geeft
    niets weg en is zelf alleen te zien voor wie rechten mag zien.
14. **Meedoen aan een gesprek** is één recht op de ruimte, en lidmaatschap bepaalt welke gesprekken. MVD vraagt nu al allebei. Meelezen waar je geen lid
    bent en leden beheren houden een eigen plek. **Een oud recht op één gesprek wordt nooit vanzelf een recht op de ruimte**: dat zou het starten van
    gesprekken toevoegen en slapende lidmaatschappen wakker maken. Het blijft, zichtbaar bij het gesprek, tot de beheerder het vervangt of weghaalt.

### D. De pagina's

15. **Eén pagina "Wie"** in plaats van Agents en Mensen, met vier kopjes: mensen, AI's, programma's, machines. Machines leiden naar hun eigen pagina. Oude adressen blijven werken.

    ```text
    Wie                              [ Toevoegen ]
    MENSEN
      Persoon A         Beheerder            nu
    AI'S
      Assistent A       Houdt de wiki bij +1 2 min geleden
        3 verbindingen                         >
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
      Kluis         1 waarde   uitzondering, tot 27-03-2027
        "Heeft deze sleutel nodig voor de nachtelijke bouw"
      > Details tonen (12 acties)
    ROLLEN          Houdt de wiki bij        [ Toevoegen ]
    UITZONDERINGEN  1                        [ Toevoegen ]
    VERBINDINGEN
      Telefoon      alles            2 min geleden  tot 27-03-2027
      Laptop        alleen: Wiki     3 dagen geleden  stopt na 30 dagen ongebruikt
      Oude sleutel  verlopen op 01-12-2026   [ Verlengen ] [ Verwijderen ]
    > Wat hij deed  > Wanneer hij wakker wordt
    ```

17. **Eén pagina per rol**: omschrijving, pakketten, wie hem heeft, en wat er voor hen verandert voor je opslaat.
18. **"Wie kan hierbij?"** bij een map, een machine, een module en een gesprek, met het niveau en waardoor. De kluis heeft dit al; het wordt overal hetzelfde onderdeel.

    ```text
    Map: website                   Wie kan hierbij?
      Persoon A       beheren  Beheerder
      Assistent A     lezen    uitzondering, tot 27-03-2027
      Back-upscript   lezen    rol: Maakt back-ups
    ```

19. **De lijst toont wat werkt.** Uit, beëindigd en verlopen is ingeklapt met een aantal. Wie geen werkende manier heeft om binnen te komen, telt als verlopen. 90 dagen niet gebruikt geeft een
    waarschuwing met "Uitzetten" en "Houden". Een gepauzeerde AI of een gepauzeerd programma kun je voorgoed verwijderen. MVD kent het gebruik per verbinding. Per recht weet het dat pas vanaf het moment
    dat het gaat tellen; tot dan staat er "niet bekend".
20. **Groepen hebben nu geen pagina en krijgen er geen.** De opdrachten nemen geen nieuwe meer aan. Zijn er na de overgang nog steeds geen, dan verdwijnen groepen en koepelgroepen uit het model.

### E. De overgang

21. **Niemand krijgt meer, niemand wordt ongezien buitengesloten.** Een opdracht die alleen leest, schrijft vooraf en achteraf voor elke persoon, sleutel en app-aanmelding op: elke actie, elke plek en
    de stand. De overgang stopt bij alles wat ruimer wordt. Deze vergelijking draait voor en na stap 3, 4 en 5. Alles wat smaller of strenger wordt, staat op een lijst die de beheerder eerst ziet.
22. **Elke bestaande sleutel en app-aanmelding wordt een verbinding met als keuze precies wat hij nu kan.** Een beperking die nu op een sleutel zit (acties, een plek, verplaatste
    dingen) blijft zoals hij is, boven op de keuze. Losse rechten die nu slapen, blijven dus slapen: ze staan er als "geen verbinding gebruikt
    dit", om weg te halen of aan te vinken. Een rol die een mens heeft maar nu niet gebruikt, wacht op dezelfde manier op een ja.
23. **Accounts samenvoegen gaat met de hand en per AI.** De AI heeft dan wat zijn verbindingen samen hadden; elke verbinding houdt zijn eigen keuze. Een nieuwe verbinding begint zonder vinkjes. Waar standen
    verschillen, telt vanaf dan de strengste, en de lijst van besluit 21 toont dat.
24. **Namen, nummers en sleutels blijven werken.** Het gegeven van een verbinding blijft bestaan, zodat logboek, taken, gesprekken en rechten op mappen ergens naar blijven wijzen. Accounts uit een oudere kluis
    worden programma's; verlopen en ingetrokken accounts klappen in en worden niet gewist.
25. **Eerst een back-up**, geprobeerd op een kopie met verzonnen en echte vormen van gegevens, nooit als eerste op een draaiende installatie.

### F. Hoelang

26. **Drie dingen kunnen een einde hebben**: een verbinding of sleutel, een rol die iemand heeft, en een los recht. Je kiest het voor elk apart: 1 uur, 1 dag, 30 dagen, 90 dagen, een datum, of geen einde.
    Bij het koppelen kun je een aangevinkte rol of een aangevinkt recht ook een einde geven voor alleen deze verbinding.
27. **Elk van de drie kan ook stoppen na een aantal dagen zonder gebruik.** Dat staat uit, tenzij je het kiest. *Gebruik* is een actie die lukte en waar dit recht voor nodig was; verbinden of
    de lijst met tools opvragen telt niet. Dekken meer rollen of rechten een actie, dan telt het voor elk. Een rol is gebruikt als een van zijn rechten is gebruikt. De dagen beginnen toen het werd gegeven of
    toen je dit aanzette, het laatste van de twee.
28. **Het vroegste einde telt.** Een rol tot maart op een sleutel tot januari stopt op die sleutel in januari.
29. **Wat verlopen is, stopt bij de volgende aanroep en blijft zichtbaar**, met "verlopen op" en een knop **Verlengen**. Alleen een mens verlengt, met een verse sterke login, en alleen wat hij nu zou mogen geven. Een
    verlopen sleutel werkt daarna weer; een ingetrokken sleutel nooit. Je wijzigt een einde later op de pagina van wie het heeft, zonder opnieuw te koppelen.
30. **Eén bericht vooraf**, een week ervoor, of een dag ervoor als het korter duurt dan twee weken; niets bij een dag of korter. Het gaat naar de beheerder via de gewone berichten en komt niet nog eens.
31. **Machines en wat bij MVD hoort, stoppen nooit omdat ze niet zijn gebruikt.** Programma's alleen als jij dat kiest: een jaarlijkse taak zou anders mislukken op het moment dat je hem nodig hebt.
32. **Een einde maakt nooit iets losser.** Een recht met stand "eerst vragen" of "melden" krijgt geen einde zolang een ander recht hetzelfde dekt, want dan blijft het vrijere over. Zo'n
    recht of rol met de hand beëindigen wordt gecontroleerd als versoepelen. En niemand geeft een recht langer dan hij het zelf heeft.

| | Bestaat nu | Nieuw |
| --- | --- | --- |
| Sleutel | een einde, altijd | "geen einde", 1 uur, niet gebruikt, Verlengen |
| App die inlogt | een einde | dezelfde keuzes als een sleutel |
| Rol die iemand heeft | een einde | niet gebruikt, Verlengen, overal zichtbaar |
| Los recht | niets | einde, niet gebruikt, reden |
| Gebruik | laatst gezien, per account | per verbinding, rol en recht |

## Wat er in ADR 0003 verandert

| Besluit | Nu | Wordt |
| --- | --- | --- |
| 1 | Een AI heeft zelf geen rechten; een toewijzing is de enige weg | Rollen en uitzonderingen, voor iedereen |
| 2 | Handelt als één rol of als zichzelf, nooit allebei | Handelt als zichzelf, met alles samen; een verbinding kan minder mogen |
| 1, 3 | Groepen en koepelgroepen | Geen nieuwe meer, later weg |
| 9 | Een verbinding is een entiteit | Een verbinding hoort bij een entiteit |
| 19 | "Verbinding van" gaat alleen over namen | Het is het model |

De regels voor goedkeuren, voorstellen, delegeren, doorlopende opdrachten en "alleen een mens beslist" blijven. Waar ze aan vastzitten verandert: een goedkeuring, een voorstel, een doorlopende opdracht en een
opdracht aan een machine horen bij **één verbinding**, niet bij een rol die iemand heeft. Beslissen als Concierge rust alleen op die rol. Een ondertekend token (ADR 0007) noemt nog steeds één rol, gekozen uit wat de verbinding
heeft aangevinkt, en telt alleen de rechten van die rol; zonder rol is er geen token voor een dienst die om een rol vraagt.

## Volgorde

Elke stap is een eigen wijziging. Stap 1 en 3 tot en met 5 raken de toegang en worden nagekeken door iemand die ze niet bouwde.

1. **Het ene antwoord** (besluit 13), met de berekening van nu, en de leesopdracht van besluit 21. Er verandert niets in wat iemand mag.
2. **De pagina's**, op dat antwoord: Wie, per wie, per rol, wie kan hierbij; pakketten om te tonen. Dit haalt de meeste verwarring al weg.
3. **Eén partij** (besluit 6), en dan **soorten, verbindingen en de keuze per verbinding**. Eerst wordt elke sleutel en app-aanmelding een verbinding met precies zijn eigen keuze
   (besluit 22), met de vergelijking. Tot stap 4 werkt koppelen zoals nu. Samen met de keuze van ADR 0027.
4. **Optellen**, in dezelfde uitgave als de eerste verbinding zonder rol, en deel F: einde, niet gebruikt, en de reden bij een los recht.
5. **Pakketten om te geven**, gesprekken zonder rechten per gesprek, en het einde van groepen. De vergelijking draait opnieuw.

Toegang tot machines per rol (ADR 0003 besluit 11) en de kluis per rol (ADR 0012) gebruiken ditzelfde antwoord en deze pagina's, en krijgen geen eigen.

## Niet gekozen

- **Alleen nieuwe pagina's, met de berekening zoals die is.** Dan moet een pagina uitleggen waarom een recht dat er staat niet telt.
- **Rechten die verbieden.** Dan hangt elk antwoord af van de volgorde; de uitzonderingen binnen één recht (een map behalve één deel) blijven.
- **Tijdens een sessie van rol wisselen.** Nog iets om te begrijpen; een verbinding met een kleinere keuze doet hetzelfde.
- **Alles na 90 dagen vanzelf uitzetten.** Een jaarlijkse taak mislukt dan op het moment dat je hem nodig hebt. Je kiest het per sleutel, rol of recht.

## Gevolgen

- Eén AI is één regel, en bij elk recht staat "waardoor".
- Een AI met meer verbindingen heeft in totaal meer dan elke verbinding. Een gestolen sleutel komt nog steeds alleen bij de keuze van die verbinding.
- Optellen is makkelijker te begrijpen en geeft meer dan verbergen. Daarom vergelijkt de overgang, en blijven slapende rechten slapen.
- Een einde per sleutel, rol en recht betekent dat er iets kan stoppen op een dag waar niemand aan denkt. Daarom is er één bericht vooraf, en staat bij elke regel tot wanneer.
- Tot stap 4 moet de pagina bij een slapend recht zeggen dat het niet telt.
