# ADR 0029: Eén AI-laag, met keuze van dienst en een terugval

- Status: voorgesteld, 29-12-2026. De beheerder vroeg om de diensten, het inloggen met een abonnement, het gebruik door de Concierge en de
  terugval; de uitwerking hieronder is een voorstel. Alles staat uit tot de beheerder het zelf verbindt
- Wijzigt: [ADR 0023](0023-concierge-inside.nl.md) besluit 9 (de limiet), besluit 11 (één dienst) en het alternatief dat daar afviel
  (inloggen met een abonnement)
- Hoort bij: [ADR 0011](0011-one-product.nl.md) besluit 7 (instellingen), [ADR 0022](0022-voice.nl.md) (spraak houdt voorlopig een eigen keuze)
- English: [0029-ai-layer.md](0029-ai-layer.md)

## Aanleiding

De Concierge werkt met één dienst en twee modellen die in de code staan. Ligt die dienst eruit of is het tegoed op, dan antwoordt niemand.
Wie elders een abonnement heeft of een eigen model draait, kan dat niet gebruiken. Een volgende functie met AI zou dit allemaal opnieuw nodig hebben.

## Besluit

### Eén laag

1. **Eén plek vraagt een model.** Het domein `ai` heeft de diensten, hun lijsten met modellen, de limiet en de terugval. Een functie (de
   Concierge als eerste) komt erbij langs een poort in core, zoals taken dat doen (`mvd/core/aiport.py`), en noemt zelf geen dienst. De lus
   blijft bij de functie: die voert de tools uit, met de rechten en goedkeuringen van ADR 0023. De laag maakt van een gesprek een antwoord, meer niet.
2. **Eén vorm voor een gesprek.** Tekst, een aanroep van een tool en de uitkomst hebben in MVD één vorm. Elke dienst heeft een adapter die
   vertaalt. Wat alleen het model dat het schreef kan teruglezen (ondertekend denkwerk) blijft ernaast staan en gaat alleen naar diezelfde dienst en dat model.
3. **Wat een model niet kan, blijft weg** uit de vraag (denken, cache, een lijst met niveaus); er wordt niet omheen gewerkt.

### Diensten

4. **De lijst,** overal in dezelfde volgorde:

   | Dienst | Hoe verbinden | Wat het kost | Gebouwd in stap |
   | --- | --- | --- | --- |
   | Anthropic | sleutel | per gebruik | 1 |
   | OpenAI | sleutel | per gebruik | 2 |
   | ChatGPT-abonnement | inloggen (besluit 7) | het abonnement | 3 |
   | Google, xAI | sleutel | per gebruik | 6 |
   | OpenRouter | sleutel | per gebruik | 6 |
   | GatewaySynergy | adres en sleutel | wat die gateway zegt, anders onbekend | 5 |
   | Een ander adres met de OpenAI-API (ook Ollama) | adres, en een sleutel als het erom vraagt | wat de beheerder invult | 2 |
   | Claude Code op de machine | de eigen login daar | het abonnement | 5 |
   | Muse | de eigen koppeling | het account daar | 5 |

5. **Modellen komen van de dienst,** op het moment dat de pagina erom vraagt, en de denkniveaus ook als de dienst die noemt. Nooit een lijst in de
   code. Een bewaard model dat van de lijst verdween, blijft gekozen, met een woord erbij. Alleen als er geen lijst is, is er een invulveld, met de
   reden. De lijst van OpenAI noemt alleen modellen, niet wat ze kunnen: daar staat "het eigen niveau van de dienst" bovenaan, en een niveau dat
   het model weigert blijft weg, met een woord erbij. Prijzen staan in geen lijst behalve die van OpenRouter: MVD bewaart de bekende prijzen met
   de datum waarop ze zijn nagekeken, en rekent een onbekend model tegen de hoogste bekende prijs van die dienst, getoond als schatting.
6. **Het adres van een genoemde dienst staat in de code.** Alleen de beheerder vult een eigen adres in. Dat is https, of over http deze machine of
   het eigen netwerk. Een bewaarde sleutel gaat alleen naar het adres waarvoor die is ingevuld: een ander adres haalt de sleutel weg (zo werkt het
   mailwachtwoord al). Doorverwijzingen worden niet gevolgd, en er komt geen proxy of sleutel uit de omgeving.
7. **Inloggen met een ChatGPT-abonnement.** Er zijn twee manieren, gelezen op 29-12-2026:
   - *De code van Codex:* MVD toont een korte code en de beheerder typt die op een willekeurig apparaat in bij OpenAI. Dat werkt goed voor een
     server, maar is gemaakt voor het eigen programma van OpenAI: MVD zou bij OpenAI de naam van dat programma gebruiken. Een tekst die dat
     toestaat is niet gevonden, en het kan stoppen.
   - *Sign in with ChatGPT:* de eigen weg van OpenAI voor open-source gereedschap, met een naam voor MVD zelf. Die eindigt op een adres van de
     eigen computer van de beheerder. Staat MVD op een server, dan kopieert de beheerder dat adres uit de browser naar MVD. Er wordt alleen
     gevraagd om modellen te mogen gebruiken.

   **De beheerder kiest** vóór stap 3; het advies is de tweede, waarbij de pagina het kopiëren zo licht mogelijk maakt. In beide gevallen staat het
   token in de kluis, in de eigen map van MVD, en vernieuwt MVD het zelf. Een abonnement is voor eigen gebruik van de beheerder, nooit om anderen
   te bedienen, en dat staat op de pagina. Alleen een persoon met een verse sterke aanmelding kan het beginnen of beëindigen.
8. **Claude Code en Muse zijn programma's met eigen gereedschap en een eigen geheugen,** dus krijgen ze standaard minder:
   - *Claude Code* draait zonder eigen tools, instellingen, geheugen en bestanden. Elke vraag is één keer draaien en eindigt na één antwoord; de
     aanroepen van tools komen terug bij MVD, dat ze uitvoert. Rechten en goedkeuringen blijven dus zoals ze zijn. Het programma staat op de
     machine waar MVD draait, met een vaste versie, onder een eigen systeemgebruiker: per vraag gestart door systemd, in een afgesloten omgeving,
     zonder toegang tot de gegevens van MVD en met een netwerk dat alleen bij de dienst komt. Het wordt één keer ingelogd met een token voor die
     gebruiker. Het abonnement is alleen voor de beheerder. Installeren is een stap op de machine die de beheerder apart goedkeurt.
   - *Muse* is te kiezen voor de Concierge en andere functies, ook als terugval. Het neemt geen functies van MVD aan: tools horen daar bij een
     gekoppeld apparaat en niet bij een chat. MVD zet de tools die het aanbiedt daarom in de vraag, en Muse antwoordt in één vaste vorm welke het
     wil. MVD controleert die vorm streng, voert de tool zelf uit met precies de rechten en goedkeuringen van de Concierge, en stuurt de uitkomst
     terug. Wat niet exact past, wordt niet uitgevoerd. De vorm is één JSON-object: één tool met de gegevens
     erbij, of het antwoord. Een kleine proef op 29-12-2026 met twee verzonnen tools hield zich er 15 van de 15 keer aan. Veel tools en lange
     gesprekken zijn niet beproefd. De goedkeuringen zijn die van de Concierge, gelijk aan elke andere dienst. Eén keer meldde Muse eigen werk waar niemand om had gevraagd; daarom krijgen de tools namen die duidelijk van MVD zijn (`mvd_...`).
     *De weg erheen* is een MCP-server van de beheerder zelf die al met Muse praat, dus MVD heeft geen koppeling en geen sleutel van Muse nodig. MVD
     meldt zich daar aan met OAuth, als eigen programma dat de beheerder één keer toestaat en daar kan beëindigen. Het adres is een instelling
     (https, of het eigen netwerk); de tokens staan in de kluis en horen bij dat adres. MVD gebruikt er maar vier tools: de lijst met chats, of een
     chat bestaat, vragen, en de geschiedenis van de gekozen chat. Het leest nooit die van een andere, en geeft geen van die tools aan een model.
     Elke vernieuwing geeft een nieuw paar tokens en beëindigt het oude: één proces tegelijk vernieuwt, het nieuwe paar staat in de kluis voor het
     gebruikt wordt, en MVD vernieuwt ook zonder gebruik af en toe. Gaat een paar verloren, dan vraagt de kaart de beheerder opnieuw aan te
     melden. De aanmelding daar mag alleen bij de gekozen chat kunnen; tot die server dat kan begrenzen, wordt MVD niet gekoppeld. Wat anderen
     in die chat schrijven kan MVD niet tegenhouden, dus de pagina raadt een chat aan die alleen MVD gebruikt.
     *De zijchat* is een instelling die de beheerder kiest uit de namen in de lijst van die server; MVD toont alleen namen. De keuze verandert nooit
     vanzelf, ook niet na een herstart, een update of een fout. Zonder zijchat is Muse niet te gebruiken, en MVD maakt er niet stil een. MVD vraagt
     eerst of de chat nog bestaat: alleen een duidelijk "nee" betekent dat hij weg is, en dan gaat er niets heen en kiest de beheerder een andere;
     geen duidelijk antwoord is een gewone storing. Nooit de hoofdchat.
     *Een antwoord kan langer duren dan die server wacht.* Dan zoekt MVD een paar minuten in de geschiedenis van die chat naar het antwoord na
     het eigen bericht, en stuurt de vraag nooit opnieuw.
     *Eén vraag tegelijk* gaat naar een zijchat, want een antwoord zegt niet bij welke vraag het hoort. Een bericht waarvan niemand weet of het
     aankwam, gaat niet nog eens naar Muse. Een ander model mag de vraag overnemen zolang MVD er nog niets voor heeft gedaan.
     *Tekst van buiten*, zoals een melding of een mail die de Concierge vond, gaat naar Muse zoals naar elke dienst (keuze van de beheerder), en
     staat in de vraag gemarkeerd als gegevens, niet als opdracht.
     *Wat de pagina bij de keuze zegt:* vragen en wat de Concierge vond gaan naar Meta en blijven in de zijchat staan; Muse kan in het ene gesprek
     nog weten wat in een ander is gezegd; het verbruik is onbekend en Muse kiest zelf het model. MVD vraagt het om eigen gereedschap niet te
     gebruiken, maar kan dat niet afdwingen, en tekst van buiten in wat gevonden is kan het verleiden dat op het gekoppelde apparaat toch te doen.
     "Niet meer wachten" stopt het werk daar niet.
     De voorwaarden staan persoonlijk, niet-commercieel gebruik toe.

### Kiezen

9. **Per functie: dienst, model en niveau,** en dezelfde drie nog eens voor de terugval. Het zijn gewone instellingen van MVD, met wie ze wanneer
   wijzigde. De sleutels en de limiet staan samen op de kaart "AI".
10. **Bij de keuze staat wat erheen gaat,** ook bij de terugval: wat de functie stuurt (ADR 0023 besluit 7), naar wie, en wat bekend is over hoe
    lang het daar bewaard wordt. Een terugval kiezen is akkoord gaan dat dezelfde gegevens daarheen gaan.
11. **De rechten zijn bij elke dienst gelijk.** De tools, de goedkeuringen en wat nooit bij een model komt (ADR 0023 besluiten 3 tot 6) hangen er
    niet van af. Tekst van een model is data en geeft niets.

### Terugval

12. **Staat uit tot die gekozen is,** en neemt het over als de eerste keuze niet te bereiken is, overbelast is, de sleutel of login weigert, of geen
    tegoed of ruimte in het abonnement meer heeft. Is die alleen even druk, dan wordt het eerst nog één keer gevraagd, als dat niets kost.
13. **Neemt het niet over** bij een vraag die fout of te lang is, een model dat weigert, de noodstop of de maandlimiet.
14. **Nooit ongemerkt van een abonnement naar betaald gebruik.** Is de eerste keuze een abonnement en de terugval per gebruik betaald, dan is die keuze
    alleen te bewaren met een apart ja daarop. Zonder dat ja is er geen terugval. Het ja is een eigen instelling (`concierge.ai.fallback_paid`): het geldt
    tot je het intrekt, ook voor een andere betaalde terugval.
15. **Niets gebeurt dubbel.** Tools lopen pas na een volledig antwoord, en wat ze deden staat in het gesprek dat de terugval krijgt. Een tool waarvan
    niemand het einde kent, wordt zo gemeld, net als nu. De terugval gaat dus verder en begint niet opnieuw.
16. **Eén stuk werk blijft bij het model waar het heen ging.** Het volgende begint weer bij de eerste keuze.
17. **Onder het antwoord staat** welke dienst en welk model het gaf, en na een wissel waarom, in vaste woorden van MVD. Zo ook in het logboek.

### Limiet en geheimen

18. **Eén limiet per maand voor alles samen,** in dollars, terugval inbegrepen: de limiet van ADR 0023. De Concierge is nu de enige functie, dus zijn
    kasboek is het kasboek; een tweede functie verhuist het naar de laag. Eerst wordt opzijgezet wat een vraag hooguit kan kosten. Van twee diensten
    in één antwoord tellen beide mee. Een abonnement kost geen dollars en staat er zo; de vragen tellen wel. Een adres zonder prijs telt als
    onbekend, staat er als onbekend en nooit als nul, en heeft in plaats daarvan een grens op het aantal antwoorden nodig.
19. **Sleutels en logins staan in de kluis,** nooit in een log, fout of antwoord. Een fout is een vast woord van MVD, nooit tekst van een dienst.
20. **Geen nieuw recht.** Kiezen is `core.settings.manage`, en de lijst met modellen van een dienst bekijken ook. Het bestaat al.

## Wat blijft zoals het is

Een MVD die al met Anthropic antwoordt, gaat door met dezelfde sleutel, hetzelfde model, dezelfde limiet en geschiedenis, zonder dat iemand iets
hoeft te doen. De instellingen houden hun naam. Spraak (ADR 0022) houdt eigen keuzes en sleutels en verhuist later of helemaal niet.

## Stappen

Elk is een eigen wijziging, met nagemaakte diensten in de tests; geen test bereikt een echte.

1. De poort en de ene vorm, met Anthropic erachter. Voor de gebruiker verandert er niets.
2. OpenAI met een sleutel en een eigen adres, en de echte lijst met modellen en niveaus op de pagina.
3. Inloggen met een ChatGPT-abonnement, na de keuze van besluit 7.
4. De terugval, en wat er onder het antwoord staat.
5. GatewaySynergy, Claude Code, Muse.
6. Google, xAI en OpenRouter.

Dezelfde gevallen lopen langs elke adapter: een antwoord, een tool, verbruik, onbekend verbruik, elke soort fout, een antwoord dat afbreekt, en
halverwege stoppen. Voor de terugval is getest dat die het overneemt als het moet, niet als het niet mag, en dat niets dubbel gebeurt.

## Bronnen

Zie de [Engelse versie](0029-ai-layer.md#sources).

## Alternatieven

- **Alles langs een gateway.** Minder code hier, maar dan heeft MVD een ander product nodig om te kunnen antwoorden. Het blijft een van de keuzes.
- **Een bibliotheek die met alle diensten praat.** Veel afhankelijkheden vlak bij sleutels en tools, en ze verbergt wat een vraag kost.
- **Een terugval per dienst in plaats van per functie.** Korter, maar dan is waar gegevens heen gaan geen keuze voor die functie meer.

## Gevolgen

- Meer plekken waar iets over de omgeving kan staan: alleen die de beheerder koos, en genoemd bij de keuze.
- Prijzen moeten af en toe worden nagekeken; een model zonder bekende prijs telt hoog, dus de limiet houdt.
- Terug: kies Uit, of de oude dienst. In de database hoeft niets te veranderen.
