# ADR 0025: Eén lijst van wat op iemand wacht, met vragen die keuzes hebben

- Status: aanvaard en gebouwd, 23-12-2026; besluit 16 toegevoegd 01-01-2027 (#52)
- Bouwt op: [ADR 0019](0019-requests.nl.md) (verzoeken), [ADR 0014](0014-app-and-push.nl.md)
  (push), [ADR 0009](0009-concierge-watches.nl.md) (wekken)
- English: [0025-waiting-list.md](0025-waiting-list.md)

## Context

Agents vragen mensen dingen op veel plekken: in MVD, in hun eigen chat, in een mail. De persoon
moet dan overal kijken, en een vraag die op de ene plek is beantwoord blijft op de andere open
staan. Een verzoek (ADR 0019) kende alleen ja of nee, terwijl de meeste vragen een keuze zijn. De
Receptie liet zien wat er wachtte toen de pagina openging, en veranderde daarna niet meer.

## Besluiten

### A. Een vraag

1. **Een verzoek kan twee tot vier keuzes hebben**, elk met wat er dan gebeurt, en ook een reden,
   de keuze die de vrager zou maken en het https-adres waar het ook gevraagd is. Het blijft één
   regel met één kaart. Alles staat vast vanaf het vragen, en wordt geweigerd als er tekens in
   zitten die de persoon niet zou zien.
2. **Het antwoord is een keuze, of eigen woorden van de persoon.** De status is `answered`, nooit
   `approved`, want een keuze kan ook een nee zijn: een programma dat een ja zoekt vindt er geen.
   Wie mag antwoorden, en met welke aanmelding, staat in ADR 0019 besluit 3. Het bericht in het
   gesprek noemt het nummer van de keuze, nooit tekst van de vrager onder de naam van de persoon.
3. **Een vaste toestemming dekt nooit een vraag**, en is er niet bij te geven. Dat geldt ook voor
   een ja of nee met een reden of een bron (ADR 0019 besluit 13).
4. **Beantwoord waar het gevraagd is** (`answer_at_source`): sommige chats nemen een ja alleen
   daar van de persoon aan. De kaart toont dan de vraag en een link, en de opslag weigert een
   antwoord.
5. **Terugnemen** (`request_close`): alleen de vrager, alleen het eigen open verzoek, als
   `elsewhere` (de persoon antwoordde ergens anders) of `withdrawn`, met een toelichting. Dat is
   nooit een ja. De persoon ziet het onder "Net afgehandeld" en kan het terugzetten.
6. **Een antwoord in MVD wint** van een antwoord elders: een beantwoord verzoek is niet terug te
   nemen, dus de vrager merkt het.

### B. De lijst

7. **Eén regel per ding**, waar het ook vandaan komt: verzoeken, goedkeuringen, voorstellen,
   wijzigingen in de wiki, rechten die op de server op naam van de persoon zijn gegeven, eigen taken, zaken, ongelezen vermeldingen en antwoorden van de
   Concierge. Beslissingen eerst, daarna het oudste. Een verzoek is niet ook nog een ongelezen
   vermelding.
8. **"Loopt al"** bevat de zaken die iemand heeft opgepakt: ingeklapt, want de persoon hoeft niets
   te doen. Een zaak komt terug in de lijst als er een half uur na het openen niemand iets bij
   schreef, of een dag na de laatste notitie.
9. **"Net afgehandeld"** bevat de verzoeken aan de persoon die in de laatste 24 uur eindigden, en
   hoe. Er staat bij als nog niemand het antwoord heeft gelezen.
10. **Een keuze gaat met één tik, met vijf seconden om hem ongedaan te maken.** Wie de pagina
    verlaat verstuurt hem; gaat dat mis, dan staat de vraag er daarna nog.
11. **De pagina volgt vanzelf.** Elke drie seconden vraagt ze om één merkteken, dat na een
    wijziging anders is (niet na "is gezien" en "heeft gedraaid"); alleen dan leest ze de lijsten. Een kaart die niet veranderde, of
    waar de persoon mee bezig is, wordt niet opnieuw getekend, dus getypte tekst blijft staan. De pagina zegt wanneer ze voor het laatst
    bij was, en wanneer niet.
12. **Vanzelf lezen is geen gebruik van de sessie.** De pagina merkt deze leesvragen
    (`MVD-Background`), dus een sessie eindigt nog steeds als de persoon niets doet. De header kan
    een sessie alleen eerder laten eindigen, nooit later.

### C. Zuinig met de agents

13. **Geen agent vraagt steeds de stand op.** Het antwoord wekt de vrager en de uitvoerder, en in een
    besloten gesprek ook de andere leden, zoals elk bericht daar. `request_answers` geeft elk van hen in één aanroep wat die nog niet las, elk één keer en met alleen wat nodig is om verder te gaan. Antwoorden kort na
    elkaar gaan in één wek.
14. **Een Claude-taak wordt twee minuten na de vorige aanroep gestart als er een antwoord van een
    persoon wacht**, in plaats van vijf. Dat zijn de 30 aanroepen per uur die een taak aankan; al
    het andere houdt zijn vijf minuten, want elke aanroep kost een sessie.
15. **Niemand wordt gewekt voor wat voorbij is.** Een wek bewaart zijn redenen, en vlak voor de
    aanroep kijkt MVD of er nog één geldt (een zaak die open is en sinds het signaal geen notitie
    kreeg, een ongelezen bericht, een antwoord dat niet is opgehaald). Een zaak wacht eerst vijf
    minuten, behalve bij ernst 1. Dit wijzigt ADR 0009: een opgeloste zaak wekt de kijkers niet meer.

### D. Iets opzij zetten

16. **Een persoon kan één ding opzij zetten, tot morgen of een week.** Het komt vanzelf terug om
    08:00 in de tijdzone van de server, of meteen als het verandert (niet
    door een opmerking bij een taak, een dag minder tot een einddatum, of wat anderen in hetzelfde
    gesprek tegen elkaar zeggen). Het gaat uit de
    lijst en uit het getal in het menu en staat onder "Opzij gezet", waar het af te handelen of
    terug te zetten is. Een week na de eerste keer kan het niet nog eens opzij, en bij iets dat
    eindigt of af moet zijn voordat het terug zou komen staat de keuze er niet. Het is voor
    jezelf: aan het ding zelf verandert niets, niemand krijgt bericht en er is geen recht voor
    nodig. MVD bewaart de sleutel van het ding en een controlegetal dat zegt of het veranderde,
    nooit de tekst. `GET` en `POST /api/core/later` en `POST /api/core/later/back` nemen
    alleen een persoon in de eigen browsersessie aan; een agent houdt zijn eigen werk bij.

## Niet gekozen

- **Een live-stroom voor de lijst.** De pagina zou per tabblad een verbinding openhouden en
  alsnog de lijsten nodig hebben; één kleine leesvraag per drie seconden is eenvoudiger en komt
  na een weggevallen verbinding vanzelf terug.
- **Antwoorden uit chats overnemen.** MVD ziet geen chat buiten zichzelf. De vrager zegt dat een
  vraag daar beantwoord is, en de persoon kan dat terugdraaien.
- **Het antwoord in de wekaanroep.** Een wek bevat alleen soorten en aantallen ("answer 1"), dus een
  uitgelekt adres of sleutel vertelt bijna niets.

## Gevolgen

- Een vrager die niet terugneemt wat elders beantwoord is, laat het in de lijst staan tot het
  verloopt.
- Terugnemen meldt niemand iets: de uitvoerder wachtte op een ja en heeft dat niet.
- In de opslag is een beantwoorde vraag `approved` met keuzes ernaast; alleen MVD zelf leest dat, als
  `answered`. Een query op de tabel moet ook naar de keuzes kijken.
- Een pushbericht dat al op een telefoon staat is niet weg te halen; geopend toont het hoe de
  vraag eindigde.
