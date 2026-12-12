# LED-ontwerp: één estate, één voordeur

**Luxor: Estate Dashboard for Humans and AI.** Een ontwerp van MegaVibe. Status: goedgekeurd op 5 december 2026 (fase 0). Er is nog niets gebouwd.

Dit is de Nederlandse samenvatting. Het volledige ontwerp staat in het Engels in [docs/design](design/README.md); de volledige Nederlandse vertaling volgt zodra het ontwerp is goedgekeurd.

## Wat er verandert

LED was één van vier losse hulpmiddelen. Vanaf nu is LED het ene product waar we op verder bouwen. Laddy (routes), Secrets Service (kluis) en de Hub (samenwerking tussen agents) worden onderdelen van LED. Hun eigen repo's blijven tot hun code is samengevoegd en LED zelfstandig hun functies heeft; daarna kunnen ze weg.

- Eén aanmelding voor alles, één API met tokens, één MCP-server.
- Een nieuw onderdeel, de **Conciërge**: een AI die het estate in de gaten houdt, uitlegt en helpt sturen, met een chatvenster in LED.
- Eén huisstijl, één navigatie, artwork dat bij elkaar hoort.

## Het product

LED is het huis waar je alles terugvindt, controleert en bestuurt: AI-aanbieders, modellen, agents, hardware, netwerk, diensten, software, domeinen, back-ups, geheimen en routes. Mensen gebruiken de webinterface. Agents gebruiken de API en MCP met een eigen token. De Conciërge kijkt mee. LED maakt samenwerking tussen al die onderdelen mogelijk, makkelijk en veilig.

## Domeinen

LED is ingedeeld in domeinen. Een domein beantwoordt één vraag van de eigenaar, en elk ding heeft precies één thuisdomein. Een internetdomein heet in LED altijd een **domeinnaam**, zodat "domein" maar één betekenis heeft.

| Domein | De vraag | Wat er staat |
|---|---|---|
| **Receptie** | Wat heeft mij nodig, en is er iets mis? | Geen domein maar de balie vóór alle domeinen: vragen, goedkeuringen, storingen, briefing, zoeken |
| **Infrastructuur** | Wat draait er, waar, en is het gezond? | Hardware, netwerk, routes met domeinnamen en certificaten, diensten en apps, back-ups |
| **AI** | Wie werkt er voor mij, waaraan, met welke modellen, tegen welke kosten? | Agents, taken en gesprekken, aanbieders en modellen, verbruik, de Conciërge |
| **Studio** | Wat maken we, en hoe ver is het? | Projecten, repo's en CI, releases, huisstijl en artwork, ideeën |
| **Beveiliging en privacy** | Wie kan waarbij, wat staat open, en wat verlaat mijn estate? | De kluis, toegang, wat van buiten bereikbaar is, privacy, wat verloopt |
| **Kennis en logboek** | Hoe werkt dit, waarom besloten we dat, en wat is er gebeurd? | Handboek, draaiboeken, besluiten, het logboek, logs |
| **Geheugen** | Wat is er over mij en mijn leven bekend, en waar staat het? | De persoonlijke database van de eigenaar of eigenaren: profielen, feiten, mensen en plaatsen, een tijdlijn, onderwerppagina's (een persoonlijke wiki) en de verzamelingen waar het uit komt. Gelezen uit het persoonlijke archief dat er al is |
| **Huis** | Wat doet mijn huis, en is het veilig, comfortabel en zuinig? | Domotica: kamers, apparaten en sensoren, automatiseringen en scènes, energie. Gelezen uit het domoticasysteem dat er al is; LED vervangt dat niet |
| **Lounge** | Wat lees, kijk en luister ik? | Nieuws, podcasts, leeslijst, en wat er later bij komt |

**Twee groepen.** De domeinen staan onder twee kopjes: **Estate** (wat ik beheer: Infrastructuur, AI, Studio, Beveiliging en privacy, Kennis en logboek) en **Privé** (mijn leven: Geheugen, Huis, Lounge). Alles onder Privé is dicht voor AI-aanbieders buiten het estate, tenzij jij het opent.

**Twee soorten domeinen.** In een **dingdomein** wonen dingen (Infrastructuur, AI, Studio, Geheugen, Huis, Lounge). Een **kijkdomein** kijkt met één vraag over alle dingen heen: Beveiliging en privacy ("wie kan erbij, wat verloopt er") en Kennis en logboek ("wat staat erover geschreven, wat is ermee gebeurd"). Een certificaat woont in Infrastructuur; Beveiliging toont hetzelfde certificaat onder "verloopt binnenkort". Geen kopie, maar een tweede manier van kijken. Bij een nieuw soort ding kies je dus alleen in welk dingdomein het woont.

Alles buiten een kleine kern is een **module** die aan of uit kan en in één domein thuishoort. Domeinen, tabs en volgorde zijn instellingen, geen code. De volledige uitwerking staat in [Domeinen en modules](design/11-domains.md).

**Geheugen in het kort.** Kennis en logboek gaat over het estate, Lounge over wat je leest en luistert, Geheugen over de mensen zelf. Elk feit heeft een bron en een datum; wat een AI voorstelt blijft "onbevestigd" tot jij het aanneemt. Standaard gaat hier niets naar een AI-aanbieder buiten het estate; een lokaal model mag wel. Agents stellen een vraag en krijgen de passages die antwoord geven, geen bestanden. Elke eigenaar heeft een eigen ruimte. "Vergeet dit" haalt iets echt overal weg en kan alleen een mens. Zonder AI is het een wiki met zoeken. De bestanden blijven staan waar ze staan; LED kopieert ze niet.

**Huis in het kort.** Netwerkapparatuur blijft bij Infrastructuur; lampen, sensoren, thermostaat, sloten en de energiemeter horen bij Huis. Gegevens over aanwezigheid gaan nooit naar een AI-aanbieder zonder jouw toestemming. Een lamp schakelen is een kleine handeling; een slot of alarm openen kan alleen een mens, met passkey, en de Conciërge nooit. Rook-, water- en alarmmeldingen gaan altijd door, ook in stille uren.

## Wat bestaat er al

LED als geheel hebben we niet gevonden: wel zeven families die elk een deel doen (startpagina's, monitoring, thuisserver-platforms, aanmelden en kluizen, catalogi, AI- en agentbeheer, domotica). Wat ze bieden, wat LED ervan leert en waar LED op aansluit in plaats van het na te bouwen staat in [Landschap](design/14-landscape.md).

## Objecten, beheerders en signalen

- **Elk ding heeft dezelfde pagina-opbouw**: wat het is, waar het staat, wie ervoor zorgt, de status, vaste gegevens, metingen met verloop, relaties, kennis (draaiboek, notities), signalen, toegang, acties en het logboek. De [inventaris](design/12-inventory.md) beschrijft per soort (computer, domeinnaam, certificaat, dienst, agent, model, project, geheim, document, podcast en nog ruim veertig andere) wat het toont en wat je eraan kunt veranderen.
- **Eigenaar, beheerder, volger.** Elk estate, domein en ding kan een eigenaar (beslist), beheerders (houden het draaiend; een mens of een agent) en volgers hebben. Zonder eigen beheerder erft een ding die van het domein. Een belangrijk ding zonder beheerder is zelf een signaal.
- **Signaal en melding zijn twee dingen.** Een signaal is alles wat aandacht vraagt en staat altijd in LED: een storing, een termijn, een vraag, een bevinding, een wijziging of een resultaat. Een melding is het bezorgen daarvan via een kanaal. Zo kun je meldingen stil, gebundeld of uit zetten zonder iets te missen.
- **Wie krijgt het:** eerst de beheerder van het ding, dan de volgers, en bij ernstige signalen zonder reactie stap voor stap omhoog naar de domeinbeheerder en de eigenaar. Is de beheerder een agent, dan wordt het signaal een taak met een tijdslimiet.
- **Hoe:** kanalen per persoon en per ernst, stille uren, een dagelijks overzicht, tijdelijk dempen, en één samenvattende melding als er veel tegelijk misgaat. Alles werkt op regels, zonder AI. De volledige uitwerking staat in [Signalen en meldingen](design/13-signals.md).

**LED zonder AI.** Als AI uitvalt is LED de basis waar alles staat: alles is te vinden met zoeken en in hooguit drie stappen, alles wat een agent kan doen kun je ook met de hand, en kennis staat in LED en niet alleen in het geheugen van een model.

## De belangrijkste keuzes

1. **Een voordeur met kleine werkers.** De webapplicatie heeft zelf geen kluissleutel en geen systeemrechten, en geheimen lopen er niet doorheen: de kluis heeft een eigen ingang. De kluis, de routes, de metingen, de systeemacties en het verkeer naar buiten draaien elk als een klein, apart onderdeel met alleen de rechten die het nodig heeft. Eén fout in de website, of één misleide AI, kan dan niet bij alle geheimen of een poort open zetten naar internet.
2. **Aanmelden met wachtwoord en passkey.** Voor elke gevoelige handeling (een geheim tonen, een route openbaar maken, toegang wijzigen) bevestig je met je passkey, één bevestiging per handeling. Het onderdeel dat de handeling uitvoert controleert die bevestiging zelf. Kwijtgeraakt toestel: herstel kan alleen met een herstelcode of op de machine zelf.
3. **Tokens met precieze rechten** voor agents, diensten en scripts, met een einddatum en intrekken in één keer. De kluis geeft zijn eigen tokens uit en controleert ze zelf.
4. **Een geheim gebruiken zonder het te zien.** Een agent kan LED vragen een geheim te gebruiken voor een vastgelegde taak, zonder de waarde zelf te krijgen.
5. **Onbekend is niet gezond, ontbrekend is geen nul.** Elk feit heeft een bron en een tijdstip. Oude gegevens worden als verouderd getoond. Een storing verdwijnt nooit uit beeld.
6. **Alles wat iets verandert is een vastgelegde actie**, met voorvertoning, risico-inschatting en waar mogelijk terugdraaien. Er is nergens een vrije opdrachtregel.
7. **De Conciërge werkt via dezelfde ingang als elke andere agent.** Wat hij mag, bepaal jij: uit, uitleggen, voorstellen (jij keurt goed), of een lijst kleine omkeerbare handelingen zelf doen en melden. Bij geheimen, toegang en openbaar maken kan hij nooit. Eén schakelaar zet hem direct stil.
8. **Elke AI-aanbieder, of geen.** Koppelen met een API-sleutel of, waar de aanbieder dat officieel biedt, met OAuth. Een lokaal model is een volwaardige keuze. Budgetten en een beleid voor welke gegevens naar welke aanbieder mogen.
9. **Eén huisstijl.** De navigatie uit VibeSynergy (vijf plekken, op de telefoon een balk onderaan), een nieuw LED-kleurpalet op de bestaande basis, en het hotel als verhaal: Luxor is het hotel, de figuren zijn het personeel.
10. **Kleine database eerst** (SQLite), zodat LED op een schone machine door één persoon te installeren is en een back-up uit een paar bestanden bestaat.

## Volgorde van bouwen

| Fase | Wat |
|---|---|
| 0 | Ontwerp goedgekeurd, beslissingen genomen |
| 1 | Fundament, alleen lezen: installeren, aanmelden, navigatie en huisstijl, het register met metingen, storingen, alleen-lezen API en MCP, een demo-estate, back-up en herstel, upgrade en terugdraaien. Eerste alpha |
| 2 | Estate compleet: alle metingen, meldingen, "heeft jou nodig", twee weken meedraaien naast het huidige dashboard |
| 3 | Kluis |
| 4 | Conciërge die leest en uitlegt, met chatvenster |
| 5 | Routes |
| 6 | Agents en Hub: taken en gesprekken tussen agents |
| 7 | Conciërge die voorstelt en stuurt |
| 8 | Eerste bèta, na installatie, upgrade en herstel op een tweede, onafhankelijk estate |

Een fase is klaar als de toets slaagt, niet als de code er staat.

**Bouw één keer.** De volgorde is op 5 december getoetst aan de regel "voorkom dubbel werk". Wat blijft: eerst alleen lezen, de vaste briefing, tokens vóór OAuth. Wat is veranderd omdat de eerste stap anders weggegooid zou worden:

- Geen voorbereiding op een andere database: SQLite, en verder niets.
- Geen importeur voor het oude dashboard. Er komt één vaste beschrijving van een estate; het demo-estate en jouw eigen estate gebruiken dezelfde vorm.
- Controles, storingen en signalen worden in fase 1 in één keer compleet gebouwd; fase 2 voegt alleen bronnen en bezorging toe.
- Het register krijgt meteen alle velden die latere domeinen nodig hebben.
- Huis komt niet eerst als eenvoudige weergave en later opnieuw, maar één keer, met een eigen afgeschermd onderdeel.
- Navigatie en onderdelen worden in de huisstijl gebouwd en van daaruit overgenomen, niet eerst in LED.
- De lijst van alle handelingen ([Handelingen](design/16-action-catalogue.md)) is één bestand waar straks ook de controles en tests uit komen.

**Het huidige dashboard blijft live** tot LED alles kan wat het nu doet. Dat wordt bewezen met een vergelijkingslijst met bewijs per onderdeel (zoeken in diensten, tegels, status ook bij verouderde of uitgevallen bronnen, de lijst van wat jou nodig heeft, behoud van gegevens, telefoon en desktop, privacy en terugdraaien). Dat is een harde eis voor fase 2.

Bewust eenmalig: de opdrachten waarmee een draaiende kluis en draaiende routes worden overgenomen en teruggezet. Die beschermen echte gegevens.

## Beslissingen

Zie de tabel met tien beslissingen in het [ontwerpoverzicht](design/README.md#decisions). Bij elke staat een advies. Alle tien zijn op 5 december 2026 besloten.

## Waarborgen na de tweede beoordeling

Astra beoordeelde op 5 december ook de domeinen, de inventaris, de signalen en het landschap: "nog niet klaar", vijftien bevindingen. Alle zijn verwerkt in [Waarborgen](design/15-safeguards.md). De belangrijkste:

- **Verantwoordelijk zijn geeft geen rechten.** Beheerder of volger van een ding zijn bepaalt alleen wie een signaal krijgt, niet wie iets mag zien of goedkeuren.
- **Een handeling telt naar wat ze veroorzaakt.** Een scène die een deur ontgrendelt is zwaar, hoe ze ook heet. Dichtdoen is lichter dan opendoen.
- **Geheugen krijgt een eigen bewaker**, zoals de kluis: jouw ruimte gaat alleen open met jouw passkey, en er is een leesbudget dat te klein is om het archief te kopiëren.
- **Het privacyniveau reist mee** met samenvattingen, chatberichten en notities. Verzamelingen met gegevens van anderen (mail, berichten, foto's) gaan nooit naar een aanbieder buiten het estate.
- **Vergeten is een vast verloop** met een lijst die voorkomt dat iets terugkomt na opnieuw inlezen of terugzetten.
- **Een signaal geeft geen opdracht.** Een agent handelt alleen zelf volgens een regel die jij hebt goedgekeurd.
- **Rook, water, gas en alarm** gaan altijd voor en blijven doormelden tot het veilig is.
- **Huis en Geheugen komen elk achter eigen toetsen**, los van de fasen 1 tot 8.

## Plan voor fase 1

Het [plan voor fase 1](plan/phase-1.md) deelt het werk op in twaalf stukken. Elk stuk krijgt een eigen pull request met tests en wordt nagekeken door een agent die het niet zelf bouwde. Eerst komen de basis met automatische tests op GitHub en de regels voor wie wat mag, daarna het register, de metingen, de signalen, het scherm, de meldingen, de API en MCP, en als laatste installeren, back-up en upgrade. Keuzes in het plan:

- Een schone machine voor de installatietest is een verse testmachine van GitHub. Op jouw machines wordt niets geïnstalleerd.
- Het eerste meldkanaal is Web Push: LED maakt zijn eigen sleutel en er is geen extern account of wachtwoord nodig.
- Kiezen wat je telefoon laat zien komt meteen mee met dat eerste kanaal, al in fase 1.
- Wat LED naar buiten stuurt (meldingen, het levensteken, de controlepunten van het logboek) gaat vanaf het begin via één klein afgeschermd onderdeel.
- Navigatie en statusweergave worden in de huisstijl gebouwd, die daarvoor zijn eerste vaste versie krijgt.

## Derde beoordeling

Astra beoordeelde daarna ook Waarborgen zelf en de indeling in groepen en soorten domeinen: opnieuw "nog niet klaar", vijftien bevindingen. Alle zijn verwerkt. De belangrijkste: de lijst van alle handelingen bestaat nu; wat uit Geheugen komt blijft bij de bewaker van Geheugen, ook in een chat of notitie; een privacylabel kan niet verwisseld worden; iets wat je vergeten bent komt niet ongevraagd terug, ook niet uit een oude back-up; veiligheidssignalen hebben vaste tijden. Geheugen en Huis krijgen elk nog een eigen uitgewerkt ontwerp met een eigen beoordeling voordat eraan gebouwd wordt.

## Twee voorwaarden bij het akkoord

- **Vergeten is te herstellen.** "Vergeet dit" haalt iets meteen overal uit beeld, maar het wordt pas na een hersteltermijn echt gewist (standaard 30 dagen, zelf in te stellen van 0 tot 90). Binnen die termijn zet je het met je passkey terug. Daarna is een back-up de weg terug: bij terugzetten zie je welke vergeten dingen erin zitten en kies jij wat terugkomt. Vanzelf komt niets terug.
- **Jij bepaalt wat je telefoon laat zien**, per domein en per kanaal: neutraal ("Huis: actie nodig"), welk ding ("Huis: voordeur, actie nodig") of volledig ("Huis: de voordeur is niet op slot"), en waar het kan apart voor het vergrendelscherm. Standaard is het neutraal voor Geheugen, Huis en andere persoonlijke dingen. Kies je opener, dan legt LED één keer uit wat dat betekent en vraagt bij persoonlijke domeinen je passkey. Veiligheidsalarmen zeggen altijd minstens dat het een alarm is.

## Onafhankelijke beoordeling

Het eerste concept is dezelfde dag beoordeeld door Codex (model Astra). Het oordeel was: nog niet klaar, de sterkste veiligheidsbeloftes gingen verder dan wat het ontwerp waarmaakte. Alle acht bevindingen zijn verwerkt; wat er met elk punt is gedaan staat in het [reviewverslag](design/10-review.md). Nieuw sindsdien: een [dreigingsmodel](design/08-threat-model.md) dat ook zegt wat LED níet belooft, en [gebruiksscenario's](design/09-journeys.md) waar elke versie aan moet voldoen.
