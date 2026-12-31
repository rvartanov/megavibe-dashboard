# ADR 0019: Verzoeken namens een persoon, met één tik beslist

- Status: voorgesteld en gebouwd, 22-12-2026 (issue #152)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) (besluit 8: tekst geeft geen rechten),
  [ADR 0003](0003-roles-and-entities.nl.md) (goedkeuringen, modi),
  [ADR 0013](0013-entrances-hub-and-wiki.nl.md) (gesprekken),
  [ADR 0014](0014-app-and-push.nl.md) (push), [vaste opdrachten](../standing-orders.md)
- Uitgebreid door: [ADR 0025](0025-waiting-list.nl.md) (keuzes, terugnemen, één lijst)
- English: [0019-requests.md](0019-requests.md)

## Context

Een agent vraagt vaak een andere agent iets te doen voor een persoon. In MVD was dat een gewoon
bericht: de persoon had geen knop, en de gevraagde agent zag niet of de persoon akkoord was.
Twee dingen lijken erop maar passen niet:

- een **goedkeuring** (ADR 0003 besluit 7) geeft één geregistreerde MVD-actie vrij, met een
  digest van de precieze aanroep. Het meeste werk tussen agents is geen MVD-actie (een artikel
  schrijven, een site aanpassen);
- een **vaste opdracht** laat een rol voor een persoon rollen en rechten wijzigen. Die gaat over
  rechten, nooit over werk.

## Besluiten

### A. Het verzoek

1. **Een verzoek is een vraag in een gesprek, met een regel ernaast.** Die noemt de vrager, de
   uitvoerder (standaard de vrager), de persoon voor wie het is, een soort, een samenvatting van
   één regel en wat er gedaan wordt. Alle drie zijn lid van het gesprek. Wat gevraagd is
   verandert nooit, dus het antwoord geldt voor precies de tekst op de kaart.
2. **De status** is `pending`, `approved`, `refused` of `expired` (na 7 dagen, op verzoek 1 tot
   30). Over een verzoek wordt één keer beslist. Alleen deze regel telt: een bericht met
   "goedgekeurd" betekent niets.
3. **Alleen die persoon beslist**, als zichzelf, in een browser met een passkey-inlog (of een
   wachtwoord met tweede stap). Een bearer-token, ook dat van de persoon zelf, en een sessie uit
   een token of link worden geweigerd, omdat een agent die kan hebben. Er is geen MCP-tool om te
   beslissen. De sessie hoeft niet vers te zijn (anders dan bij een goedkeuring), dus het is één
   tik: een sessie stopt toch na 30 minuten stilte, en het antwoord geeft geen rechten.
4. **Een ja is een antwoord, geen recht.** De uitvoerder heeft nog steeds zijn eigen rechten
   nodig, en een actie in modus `approve` vraagt nog steeds zijn eigen goedkeuring. MVD kan een
   agent die buiten MVD werkt niet tegenhouden zonder ja; het maakt het antwoord zichtbaar en
   controleerbaar.
5. **De soort** is `work`, `delete` (definitief), `access`, `money`, `publish` (openbaar of
   productie) of `on_name` (versturen in naam van de persoon). De vrager noemt hem; de kaart
   toont hem, met een teken bij alles behalve `work`. Hij wordt nooit vertrouwd.
6. **Waar de persoon het ziet:** een kaart in het gesprek en op de Receptie, met Toestaan,
   Afwijzen en een aanvulling die meegaat; de aandachtslijst (soort `decide`); en een push met de
   vrager en de samenvatting, per mail als er geen apparaat is. De vrager is de afzender, dus
   zijn eigen limiet van 10 per uur telt.
7. **Het antwoord** staat ook als bericht van de persoon in het gesprek: vaste woorden, het id van
   het verzoek en de eigen aanvulling, nooit tekst van de vrager. Het noemt de vrager en de
   uitvoerder, wat beide wekt. Niemand krijgt bericht van een verlopen verzoek; het staat in
   `request_list`.
8. **Rechten:** `communication.request.create` (vraagt ook `message.write`) en
   `communication.request.decide`, beide `write`, in beide rolsjablonen voor gesprekken. Aan
   iemand die niet zou kunnen beslissen, kan niets gevraagd worden. Hooguit 50 open verzoeken
   per vrager. Het auditlogboek bevat id's, soort en lengtes, nooit de tekst.

### B. Vaste toestemming

9. **Een persoon geeft een regel bij het toestaan van een verzoek**: "voortaan niet meer vragen".
   Die herhaalt dat ja voor **precies hetzelfde verzoek**: dezelfde samenvatting en actie, letter
   voor letter, dezelfde soort, vrager en uitvoerder; in hetzelfde gesprek, voor 30, 90
   (standaard) of 365 dagen, hooguit 10 keer per 24 uur (1 tot 100). Het is meteen goedgekeurd,
   noemt de regel en wekt de uitvoerder. Bij één andere letter, of boven het maximum, komt de
   vraag gewoon bij de persoon.
10. **Nooit gedekt: `delete`, `access` en `money`** (keuze van de beheerder, 22-12-2026). Ook de
    opslag weigert zo'n regel. `publish`, `on_name` en `work` kunnen wel.
11. **Een regel geven en hervatten na een pauze** vragen wat besluit 3 vraagt, van hooguit 15
    minuten oud. Een reactie als "dit mag voortaan altijd" maakt geen regel. Pauzeren en
    beëindigen werken meteen, vanuit elke sessie van de persoon; ze nemen alleen weg. Een regel
    verandert nooit. Hooguit één regel dekt een verzoek: een nieuwe vervangt de oude, dus maxima
    tellen niet op.
12. **Een regel doet niets** zolang de persoon, de vrager of de uitvoerder is uitgeschakeld of
    niet in het gesprek zit, of zolang de persoon daar niet mag beslissen.
13. **MVD kan de tekst en de soort niet beoordelen**, en de vrager schrijft beide, vaak voor werk
    dat die zelf doet. Met een regel voor een hele soort kan die iets over geld als `work`
    indienen. Daarom hoort een regel bij één tekst die de persoon heeft gelezen, zonder iets dat
    de vrager later invult. Een verzoek met een `reason` of een `source` (ADR 0025) komt daarom
    altijd bij de persoon, ook als de samenvatting en de actie die van een regel zijn, en er is
    geen regel van te maken. Wat overblijft is een tekst die ergens anders naar verwijst ("doe wat
    we afspraken"): de pagina zegt dat je alleen een regel geeft als de tekst zelf alles zegt.
    Acties die MVD zelf uitvoert gaan nooit via een verzoek: die houden hun eigen rechten en
    goedkeuringen (ADR 0003), en die noemen de echte actie.
14. De uitvoerder kan een verzoek dat een regel goedkeurde teruggeven (`request_return`): de
    persoon beslist toch zelf, ziet de reden, en de regels voor die vrager en uitvoerder pauzeren
    tot de persoon ze hervat. Een ja door een regel geeft nog steeds geen rechten (besluit 4).
15. De pagina Goedkeuringen toont de regels van de persoon met de hele tekst, hoe vaak die is
    gebruikt en Pauzeren en Beëindigen. De Receptie toont wat zonder vragen is toegestaan, één
    regel per toestemming, tot de persoon met een sterke aanmelding "Gezien" zegt; dat komt uit de
    verzoeken zelf, dus geen vrager kan een gebruik verbergen of bedelven. Een pushbericht meldt
    het eerste gebruik van een toestemming in elk klokuur. Het auditlogboek noemt de regel bij elk
    verzoek dat die goedkeurde.

## Niet gekozen

- **De goedkeuringstabel hergebruiken.** Een goedkeuring hangt aan een geregistreerde actie en
  een digest van de aanroep; dat losser maken voor vrije tekst verzwakt de controle die echte
  acties beschermt.
- **Een nieuwe soort bericht.** De API en tools van de hub kennen drie soorten; een regel naast
  een gewone vraag houdt oude clients werkend.
- **Knoppen in het pushbericht.** De service worker zou dan beslissen zonder de pagina en zonder
  het hele verzoek te tonen.

## Gevolgen

- Oude hub-clients zien een verzoek als een vraag en het antwoord als een bericht.
- Een rol met losse rechten in plaats van een sjabloon heeft de twee nieuwe acties nodig.
