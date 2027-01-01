# ADR 0022: Spraak in MVD: wat er overkomt van RelaySynergy

- Status: aanvaard door de beheerder, 22-12-2026. Stap 1 tot en met 3, 5 en 6 zijn gebouwd ([ai](../domains/ai.md)).
  Stap 4, eigen spraakmodellen (`mvd-speech`, besluit 4), wordt niet gebouwd: spraak naar tekst
  blijft bij de dienst van buiten (beheerder, 01-01-2027)
- Issue: #53
- Bouwt voort op: [ADR 0002](0002-connections.nl.md), [ADR 0004](0004-concierge.nl.md),
  [ADR 0008](0008-focus.nl.md), [ADR 0011](0011-one-product.nl.md)
- Wijzigt: [ADR 0001](0001-mvd-monorepo.nl.md) besluit 1 en 10 (`mvd-agent` is het enige
  onderdeel dat apart wordt geïnstalleerd); ADR 0002, die verwachtte dat de hele spraakapp naar
  MVD verhuist
- English: [0022-voice.md](0022-voice.md)

## Aanleiding

RelaySynergy is een spraakstudio voor één persoon: praten, een AI-agent laten antwoorden en het
antwoord horen. Het heeft een eigen aanmelding, sleutelopslag, voorkeuren, logboek, lijst met
agents en MCP-server. Dat heeft MVD allemaal al. Wat MVD mist is de spraak zelf: gesproken woorden
omzetten in tekst en een antwoord voorlezen. ADR 0008 houdt spraak buiten de kern en laat het
later toe, met lage prioriteit, als de stem van MVD en de Concierge.

De Concierge is geen model dat MVD draait. Een bericht wacht in een gesprek tot de agent die de
rol vervult het leest, en dat kan minuten duren (ADR 0004). Een soort telefoongesprek past daar
niet bij.

**Wat dit voor de beheerder verandert:** issue #53 vraagt om het spraakscherm van RelaySynergy als
pagina in MVD. Dit ontwerp neemt de spraak over, maar niet het scherm en niet het rechtstreeks
praten met een gekozen AI-model. De beheerder koos hier op 22-12-2026 voor.

## Besluit

1. **Spraak is een andere manier van typen en lezen.** Naast het tekstveld komt een microfoonknop,
   eerst in het paneel en op de pagina van de Concierge, later bij Gesprekken. Wat je zegt komt
   als tekst in dat veld; een antwoord kan worden voorgelezen. Er komen geen aparte
   spraakgesprekken, geen lijst met agents voor spraak en geen manier om daarmee de API van een
   model aan te roepen. Wie antwoordt, bepalen de rollen, net als nu.
2. **Het domein `ai` doet alleen spraak.** Het zet geluid om in tekst en tekst in geluid, en weet
   niets van gesprekken. De pagina zet de tekst in het bestaande veld en verstuurt die langs de
   bestaande weg. De rechten, grenzen en logregels van een bericht blijven dus gelijk, en geen
   domein importeert een ander.
3. **Je ziet de tekst voordat je die verstuurt.** Een stilte stopt de opname, maar verstuurt nooit
   iets. Een gesproken bericht is dus gelijk aan een getypt bericht en kan een opdracht zijn (ADR
   0004 besluit 6): je hebt de woorden gelezen en op Verstuur getikt. Goedkeuren gaat op het
   scherm, nooit met de stem.
4. **De spraakmodellen draaien in een apart proces, `mvd-speech`.** Het komt uit deze repository
   en is niet verplicht. Het draait faster-whisper (spraak naar tekst) en Piper (tekst naar
   spraak) onder een eigen systeemgebruiker, zonder toegang tot de database en kluis van MVD of
   tot internet. Alleen MVD kan erbij, via een Unix-socket op dezelfde machine die alleen voor de
   groep van MVD open staat. Het bewaart geen geluid en geen tekst. Zo blijven grote pakketten en
   geheugengebruik buiten MVD, en stopt MVD niet als een model crasht. Piper heeft een
   GPL-licentie en wordt als los programma gestart. Wie de server beheert, haalt modellen op met
   een opdracht die een controlegetal nakijkt; de draaiende dienst doet dat nooit.
5. **Aanbieders van buiten staan standaard uit.** OpenAI (beide richtingen) en ElevenLabs
   (voorlezen) kunnen aan in Instellingen. Hun sleutels zijn instellingen die je alleen kunt
   invullen, in de kluis (ADR 0011 besluit 8), los van de sleutels die het verbruik lezen. MVD
   doet het verzoek zelf, naar een vast adres, zodat de browser en `mvd-speech` nooit een sleutel
   zien. MVD wijkt nooit stilletjes uit naar een aanbieder.
6. **Geluid of tekst naar buiten sturen kiest ieder zelf.** In een antwoord van de Concierge kan
   iets persoonlijks staan, en die tekst gaat anders niet van MVD naar een aanbieder van spraak.
   Vóór het eerste gebruik van een aanbieder op een apparaat noemt de pagina die aanbieder en zegt
   wat erheen gaat; zonder ja gaat er niets weg. Het verzoek noemt de bron die je koos, en MVD
   gebruikt geen andere. Voorlezen begint met een stem op het apparaat; daarvan biedt de pagina
   alleen stemmen aan die volgens de browser lokaal zijn. Bij Gesprekken is de tekst door anderen
   geschreven. Voorlezen via een aanbieder staat daar uit, tot een instelling voor de hele
   installatie het toestaat. De spraakherkenning van de browser zelf gebruiken we niet, omdat die
   geluid naar de maker van de browser kan sturen zonder dat MVD het weet.
7. **Eén recht, `ai.voice.use`, alleen voor mensen.** Risico `write`, niet als voorstel in te
   dienen, en alleen te gebruiken vanuit de eigen browsersessie van een persoon: niet met een
   token en niet via MCP; de route dwingt dat af, ook als een ruim recht dit recht omvat. MVD
   controleert eerst het recht, telt de beurt en noteert het begin, doet het verzoek buiten de
   databasetransactie en noteert de uitkomst als tweede regel. Een trage aanbieder houdt zo nooit
   ander werk op. In het logboek staan de persoon, de aanbieder, de lengte en de uitkomst, nooit
   geluid of tekst.
8. **Grenzen.** Een beurt duurt hooguit 45 seconden, één tegelijk per persoon. In Instellingen
   staan een grens per persoon per uur, een grens voor de hele installatie per dag en de langste
   tekst om voor te lezen, omdat aanbieders geld vragen voor gebruik. Geluid heeft één vaste vorm
   en een grootste omvang in bytes, die de server controleert, en staat alleen tijdens het verzoek
   in het geheugen.
9. **Opnemen en afspelen blijven binnen de huidige regels van de pagina.** Geluid wordt opgenomen
   en afgespeeld met Web Audio en een script van MVD zelf, dus het beveiligingsbeleid voor inhoud
   (CSP) verandert niet. Een beurt is één gewoon verzoek, geen open verbinding. Opnemen en
   voorlezen beginnen met een tik, want een antwoord dat minuten later komt, mag niet vanzelf
   afspelen. Bij het afspelen staat een stopknop. Het opnemen laat zien dat het aan staat en stopt
   als de pagina uit beeld is. Alles wat je hoort staat ook als tekst op het scherm, en typen kan
   altijd.
10. **Alleen via een besloten ingang.** Op een besloten ingang wordt `Permissions-Policy`
    `microphone=(self)` zolang spraak aan staat; dat geldt voor het hele portaal, want dat is één
    document. Anders blijft het `microphone=()`. Een openbare ingang weigert de adressen voor
    spraak, net als bestanden, tot er over gebruik daar besloten is; een stem op het apparaat kan
    daar wel voorlezen.
11. **Keuzes blijven in de browser.** Invoer, stem, taal en voorlezen verschillen per apparaat en
    worden daar bewaard, net als de stand van het paneel.

## Migratiepoort (ADR 0001)

De beheerder heeft geen draaiende installatie van RelaySynergy, dus er valt niets om te zetten.

| Punt van de poort | Wat er gebeurt |
| --- | --- |
| Toegang, wachtwoorden, sessies | Er komt niets over. De aanmelding en rollen van MVD gelden |
| Passkeys | Gaan niet mee: ze horen bij het eigen adres van RelaySynergy |
| Sleutels voor spraak (OpenAI, ElevenLabs) | Opnieuw invullen in Instellingen, als twee instellingen die je alleen kunt invullen. De oude sleutelopslag wordt niet ingelezen |
| Sleutels voor modellen (Claude, GPT, Hermes) | Gaan niet mee: MVD roept geen model aan dat antwoordt |
| Muse (MCP-geheim, koppeling) en andere uitgaande MCP-tools | Gaan niet mee. Muse doet mee als agent met een eigen rol |
| Uitgaande OAuth-registraties en hun terugkeeradres | Gaan niet mee; de registraties worden ingetrokken |
| Aanmeldsleutel en geheim van de tweede stap | Gaan niet mee; ze worden met de map verwijderd |
| Voorkeuren | Opnieuw kiezen; het zijn er maar een paar |
| Inkomende MCP | MVD bedient het oude adres en token niet. Agents gebruiken de MCP van MVD |
| Adressen en bezorging | Niets om te behouden |
| Gegevens en terugdraaien | Er verhuizen geen gegevens. Terugdraaien is spraak uitzetten |

Sleutels die alleen RelaySynergy gebruikte, worden bij de aanbieder ingetrokken. Daarna wordt een
oude kopie van de map met gegevens verwijderd, als de beheerder dat zegt. De repository van
RelaySynergy blijft een los product dat alleen nog reparaties krijgt, voor wie het gebruikt, want
de live gesprekken en de keuze uit agents komen niet over.

## Bouwvolgorde

Elke stap is een eigen kleine pull request die veilig gemerged kan worden zonder de volgende.

1. In de kern: een openbare ingang weigert de adressen voor spraak.
2. In `ai`: de instellingen, het recht met zijn grenzen, spraak naar tekst met OpenAI, en de
   microfoonheader die de instelling volgt. Onafhankelijke controle: dit gebruikt een sleutel en
   er gaat geluid de server uit.
3. In de pagina: de microfoonknop bij de Concierge en voorlezen met een stem op het apparaat.
4. Wordt niet gebouwd, zie de status hierboven: `mvd-speech` met faster-whisper, de systemd-unit en een regel in de lijst voor het inrichten;
   daarna Piper. Meet eerst welk formaat model de server aankan. Bij een kleine server kan de
   uitkomst zijn dat lokale spraak ergens anders draait; dat vraagt een eigen besluit.
5. Voorlezen met ElevenLabs. Onafhankelijke controle: er gaat persoonlijke tekst de server uit.
   Niet met OpenAI, dat besluit 5 nog noemt: het adres en de modellen daarvoor stoppen op
   06-01-2027, en wat ervoor in de plaats komt is een live verbinding, die dit ADR niet gebruikt.
6. De knop bij Gesprekken.

Stap 4 kan vóór de aanbieder uit stap 2 komen als er geen geluid naar buiten mag.

## Niet gekozen

- **RelaySynergy overnemen zoals het is**: een tweede aanmelding, sleutelopslag, logboek en
  MCP-server.
- **De directe lijn naar AI-modellen**: MVD draait geen model dat antwoordt en roept er ook geen
  aan (ADR 0004). Een agent doet mee door een rol te vervullen of aan een gesprek deel te nemen.
- **Live gesprekken (OpenAI Realtime, Muse Live)**: de Concierge antwoordt niet binnen seconden,
  en een model ertussen kan woorden veranderen. Bekijk dit opnieuw als een agent met een rol zo
  snel kan antwoorden.
- **Handsfree gebruik, waarbij een stilte de tekst verstuurt**: niemand heeft de woorden gelezen,
  en misschien kwamen ze van een radio. Het past ook beter bij live gesprekken dan bij wachtende
  berichten.
- **Eigen of compatibele adressen voor spraak**: met een vast adres per aanbieder gaat een sleutel
  nooit naar de verkeerde plek. `mvd-speech` is de lokale keuze.
- **Spraakmodellen in het proces van MVD**: zwaar, en een fout daar zou alles stilleggen.
- **Een eigen pagina voor spraak**: die zou dezelfde gesprekken nog een keer tonen.

## Gevolgen

- Zonder bron voor spraak naar tekst (`mvd-speech` of OpenAI) is er geen microfoonknop. Voorlezen
  met een lokale stem werkt dan nog wel.
- `mvd-speech` is een tweede onderdeel dat apart wordt geïnstalleerd, met eigen updates om te
  volgen.
- De gedeelde lijst met AI-aanbieders (relaysynergy#49) is hiervoor niet nodig: MVD heeft twee
  sleutels nodig, alleen voor spraak.
