# ADR 0024: Hoe de kluis opengaat na een herstart

- Status: voorgesteld, 23-12-2026. Er is niets gebouwd. De beheerder kiest of een installatie thuis
  de standaard gebruikt (A) of op slot start (B); B wordt pas na de verhuizing naar de thuisserver
  gebouwd (#98)
- Issue: #171
- Bouwt op: [ADR 0011](0011-one-product.nl.md) besluit 8 (MVD's eigen geheimen in de kluis), [de
  verhuizing naar de thuisserver](../migration/home-server.nl.md) besluit 4 (de kluissleutel)
- English: [0024-vault-after-restart.md](0024-vault-after-restart.md)

## Aanleiding

De kluis is versleuteld en de sleutel ligt er niet naast. Na een herstart geeft de machine MVD die
sleutel vanzelf, dus de machine moet iets bewaren dat naar de sleutel leidt. Hoe veilig dat is,
hangt af van waar de machine het bewaart:

| Wie heeft wat | Een sleutelbestand van de machine (nu) | A: de TPM van de machine | B: start op slot |
| --- | --- | --- | --- |
| De backup, of één schijf (verkocht, omgeruild onder garantie) | **open**, als het hele systeem erop staat | dicht | dicht |
| De hele machine, gestolen | **open** | **open**, met enige kennis | dicht |
| Root op de draaiende machine | open | open | open zolang de kluis open is |

- Op de tweede rij houdt A geen stand: een dief start de machine vanaf een USB-stick, en de TPM
  geeft de sleutel aan een systeem dat de dief in handen heeft. De sleutel aan een gemeten start
  binden (PCR's) lost dat niet op zolang de schijf niet versleuteld is: het systeem erop is te
  veranderen.
- B beschermt alleen de kluis. De database met de wiki en de sleutels waarmee MVD mensen aanmeldt,
  staan leesbaar op dezelfde schijf. Dat geldt ook voor de geheimen die als credential op de server
  staan, zoals de sleutel van de bestanden (`files-master`).
- Niets hiervan helpt tegen iemand die de draaiende machine overneemt.

**Hoe vaak het gebeurt.** Elke update herstart MVD. In een drukke bouwweek is dat zo'n zes keer per
dag, terwijl de machine zelf één of twee keer per maand herstart: een nieuwe kernel of stroomuitval.
Als alleen het geheugen van het MVD-proces de sleutel had, zou iemand de kluis na elke update moeten
openen. De bewakingsronde is ook een eigen proces, elke minuut, en heeft de kluis ook nodig. De
sleutel moet dus een herstart van MVD overleven, en een herstart van de machine niet.

## Besluit

1. **Standaard: A, de kluis gaat vanzelf open, met de sleutel verzegeld door de TPM** als de machine
   er een heeft. Een herstart vraagt niets van niemand. Net als nu opent een kleine unit bij de
   start de versleutelde credential en zet de sleutel in een map in het geheugen die alleen de
   gebruiker van MVD kan lezen. Twee dingen veranderen. Die map wordt een eigen mount zonder swap
   (`tmpfs` met `noswap`, Linux 6.4 of nieuwer), want `/run` zelf kan naar het wisselbestand gaan,
   en dan staat de sleutel toch op de schijf. En MVD start ook zonder de sleutel (`Wants=` in plaats
   van `Requires=`): weigert de TPM, dan is de kluis dicht, staat dat er ook, en werkt de rest.
2. **B, op slot starten, is een keuze per installatie**, voor wie de kluis ook dicht wil als de hele
   machine gestolen is. Besluiten 3 tot en met 10 zeggen hoe dat dan werkt. Zonder die keuze
   verandert er niets.
3. **De sleutel blijft in het geheugen tot de machine herstart**, in dezelfde map als bij A; alleen
   zet nu een persoon hem daar neer. Een update of een crash van MVD sluit de kluis niet, en de
   bewakingsronde en de opdrachten op de server vinden de sleutel zoals nu. MVD kijkt eerst of de
   map privé is en geen swap heeft, en weigert anders; het schrijft de sleutel in één stap, nadat
   het heeft gecontroleerd dat hij de kluis opent. De units krijgen `MemorySwapMax=0` en
   `LimitCORE=0`.
4. **Openen kost één tik.** Na een herstart van de machine krijgt iedereen die de kluis mag openen
   een dringende push met een link, ook 's nachts, en na een uur nog één keer; een herstart van MVD
   stuurt er geen. Push heeft de kluis niet nodig. De push en de pagina zeggen welke machine
   herstartte en wanneer, en de pagina vraagt om alleen te openen na een herstart die je kunt
   verklaren: een gestolen machine die wordt aangezet, vraagt hetzelfde. De link opent de pagina
   Kluis; de persoon bevestigt met de passkey en de kluis is open. Er zijn drie manieren:
   - **Met een passkey.** De passkey geeft een eigen geheim (de PRF-uitbreiding van WebAuthn) dat
     een kopie van de kluissleutel opent, versleuteld met AES-256-GCM. Die kopie staat in de
     database van MVD, dus ook in de backup, en is zonder de passkey niets waard. Niet elke passkey
     kan dit; de pagina probeert het bij het instellen.
   - **Met de sleutel zelf**, geplakt uit de wachtwoordbeheerder, na een sterke aanmelding. Dit
     werkt ook als de passkey weg is.
   - **Op de server**: `mvd vault open` vraagt om de sleutel zonder hem te tonen, voor als niemand
     zich kan aanmelden.
5. **Wie.** `security.vault.open`: riskant, een persoon beslist, nooit als voorstel, nooit voor een
   agent of in opdracht. Alleen op de privé-ingang, in de eigen browser van de persoon, met een
   passkey die voor precies deze opening is bevestigd; met de sleutel zelf: een sterke aanmelding
   van hooguit vijf minuten geleden. De sleutel en het geheim van de passkey komen nooit in een log,
   en elke poging staat in het auditlog. Met hetzelfde recht sluit je de kluis meteen (**Nu op
   slot**), bijvoorbeeld als er iets mis is.
6. **Op slot is niet kapot, en dat staat er ook.** De API antwoordt 503 met de code `vault_locked`
   en `Retry-After`; de MCP-tools zeggen in woorden dat een persoon de kluis moet openen en dat
   eerder opnieuw proberen niet helpt. De oude API van de Secrets Service houdt zijn antwoord (503
   `unavailable`). Instellingen toont een bewaard geheim als "bewaard, de kluis is op slot", niet
   als ontbrekend, en laat het niet vervangen. De pagina Kluis en de startpagina tonen het bovenaan,
   met de knop voor wie hem mag openen.
7. **Er gaat niets verloren zolang hij op slot is.** Wat de kluis nodig heeft, wacht, telt niet als
   mislukte poging en gaat eruit zodra de kluis opengaat. Nu zou dat misgaan: een mail vervalt na
   acht pogingen, ongeveer drie uur. Een wekker blijft bewaard, maar kan tot een uur na het openen
   komen.
8. **Eén melding.** De bewaking meldt één probleem: "de kluis is op slot". Controles die daardoor
   niet kunnen, zijn `unknown` met die reden en sturen geen eigen melding.
9. **Wat door moet gaan terwijl de kluis op slot is, staat op de server**, als credential. Dat werkt
   al voor het mailwachtwoord en de GitHub App. Voor mail is dat het advies: daarlangs gaan de
   meldingen, de push die niet aankwam en de codes om je aan te melden. Voor een sleutel die veel
   kan, zoals de GitHub App, is het dat niet: wie de machine steelt, heeft die dan. Instellingen >
   Kluis noemt wat er stilstaat zolang de kluis op slot is.
10. **Aanzetten mag niemand buitensluiten.** De kaart Kluis in Instellingen vraagt drie dingen
    terwijl de kluis nog open is: open hem één keer met de passkey, één keer met de sleutel uit de
    wachtwoordbeheerder, en heb een tweede manier om je aan te melden die zonder de kluis werkt (een
    wachtwoord met een authenticator). Pas dan staat er dat de installatie er klaar voor is. De
    operator haalt de bewaarde sleutel van de server en zet het starten op slot aan, in één stap.
    Terug is ook één stap: bewaar de sleutel weer; de kopieën voor passkeys worden dan gewist.

## Wat een herstart van de machine betekent

| | A | B |
| --- | --- | --- |
| Wat iemand moet doen | niets | één push, één tik, gezicht of vinger |
| Hoe vaak | nooit | ongeveer één of twee keer per maand: een nieuwe kernel, stroomuitval |
| Een update van MVD | niets | niets |
| Stroomuitval 's nachts | alles draait vanzelf weer | de kluis is dicht tot iemand hem opent |

Wat er bij B tot dat moment gebeurt:

| Gaat door | Wacht of staat stil |
| --- | --- |
| Aanmelden, ook bij andere diensten (codes per mail alleen als het mailwachtwoord op de server staat) | Geheimen lezen en wijzigen, voor mensen en agents |
| Taken, gesprekken, wiki, zaken, bestanden | De Concierge-AI en spraak (hun sleutels liggen in de kluis) |
| Bewaking van sites, machines en backups, met de meldingen | Controles die een geheim nodig hebben: AI-verbruik; GitHub als die sleutel in de kluis ligt |
| Push, en mail als het wachtwoord op de server staat | Agents wekken die met een sleutel worden gestart; andere wekkers gaan door |
| Agents, met de geheimen die ze al hebben | DNS wijzigen; GitHub-tokens als die sleutel in de kluis ligt |
| Backups, die de gesloten kluis kopiëren | Controles van netwerkapparaten via SNMP, na een uur: dan moet de agent de aanmelding opnieuw lezen |

Twee regels houden dit bruikbaar. Een geplande herstart doe je als iemand die de kluis mag openen
erbij is, en wie herstart, zegt dat vooraf. Een programma dat vanzelf moet starten, heeft een eigen
credential en wacht niet op de kluis.

## Niet gekozen

- **De sleutel alleen in het geheugen van het MVD-proces**, zoals het issue vraagt: ongeveer zes
  keer per dag openen, en de bewakingsronde zou geen sleutel hebben.
- **Een wachtwoord voor de kluis**, waar de sleutel uit gemaakt wordt: zwakker dan de sleutel, en
  nog iets om te onthouden.
- **Een andere machine die de sleutel geeft bij de start** (via het netwerk, zoals Tang): niemand
  hoeft iets te doen, en een gestolen machine buiten het huis krijgt niets. Maar de kluis wacht dan
  op die machine, en een dief die hem op het privénetwerk start, krijgt de sleutel toch. Het kan
  later als vierde manier om te openen, zonder de rest te veranderen.
- **De hele schijf versleutelen.** Dat beschermt alles op de machine en niet alleen de kluis, en is
  het betere antwoord op diefstal. Met een wachtwoord bij de start wacht alles op de machine, ook
  wat niets met MVD te maken heeft, en het kan niet vanaf een telefoon. Het is een keuze voor de
  machine, buiten MVD.
- **B als standaard**: bij elke stroomuitval staan de agents stil tot iemand wakker wordt.

## Gevolgen

- **A** vraagt geen code in MVD, alleen inrichting: de bibliotheken van de TPM (`systemd-analyze
  has-tpm2` moet `yes` zeggen, `partial` is niet genoeg), de credential opnieuw verzegeld, de mount
  zonder swap en de gewijzigde unit. Een nieuw moederbord, of de TPM leegmaken (hoort soms bij een
  firmware-update), maakt de credential onbruikbaar: dan komt de sleutel uit de wachtwoordbeheerder
  en wordt hij opnieuw verzegeld.
- Is bij A de hele machine gestolen, behandel dan elk geheim in de kluis als gelekt: neem de toegang
  van de machine tot het privénetwerk weg en vervang de geheimen, de machtigste eerst.
- Bij diefstal met B: neem die toegang ook weg, en open de kluis niet als die machine erom vraagt.
- **B** is ongeveer vier kleine pull requests: de staat "op slot" met de antwoorden; wachten in
  plaats van mislukken; openen met de sleutel en `mvd vault open`; openen met een passkey en het
  instellen in Instellingen. Het raakt de kluissleutel, dus elk deel krijgt een beveiligingsreview
  door iemand die het niet bouwde. De manier met de passkey wordt eerst op echte apparaten
  geprobeerd.
- De kopie van de sleutel voor een passkey verandert twee beloften: "de sleutel zit in geen enkele
  backup" (besluit 4 van de verhuizing) en "nooit in de eigen database van MVD"
  ([security](../domains/security.md)). Bij B staat in allebei een kopie die alleen die passkey
  opent. De passkey verwijderen haalt de kopie weg, maar niet uit oudere backups. MVD kan de kluis
  nog geen andere sleutel geven, dus wie de passkey en zo'n backup heeft, kan de geheimen lezen die
  erin stonden: vervang die als een passkey in andere handen komt.
