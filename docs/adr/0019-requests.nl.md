# ADR 0019: Verzoeken namens een persoon, met één tik beslist

- Status: deel A voorgesteld en gebouwd, 22-12-2026 (issue #152); deel B is een voorstel, niet gebouwd
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) (besluit 8: tekst geeft geen rechten),
  [ADR 0003](0003-roles-and-entities.nl.md) (goedkeuringen, modi),
  [ADR 0013](0013-entrances-hub-and-wiki.nl.md) (gesprekken),
  [ADR 0014](0014-app-and-push.nl.md) (push), [vaste opdrachten](../standing-orders.md)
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
   een token of link worden geweigerd, omdat een agent die kan hebben. (Wie het volledige, onbeperkte
   token van een persoon heeft, kan daar nu nog een passkey mee toevoegen; dat dichten hoort bij
   het inloggen in core, dus een agent krijgt nooit zo'n token.) Er is geen MCP-tool om te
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
   iemand die niet zou kunnen beslissen, kan niets gevraagd worden. Hooguit 20 open verzoeken
   per vrager. Het auditlogboek bevat id's, soort en lengtes, nooit de tekst.

### B. Vaste toestemming (voorstel)

9. Een persoon geeft een regel: wie wie iets mag vragen, in welk gesprek, voor welke soorten,
   tot wanneer (standaard 90 dagen, hooguit een jaar), met eventueel een maximum per dag. Een
   passend verzoek is meteen goedgekeurd en noemt de regel.
10. Een regel wordt alleen gemaakt, gewijzigd en bevestigd op de manier van besluit 3. Een
    reactie als "dit mag voortaan altijd" geeft hooguit een concept.
11. Pauzeren of beëindigen werkt meteen; een regel stopt als de persoon, de vrager of de
    uitvoerder is uitgeschakeld.
12. De uitvoerder kan een verzoek dat door een regel is goedgekeurd teruggeven aan de persoon,
    bijvoorbeeld als de genoemde soort niet klopt. Dat is nodig omdat MVD de soort zelf niet kan
    beoordelen.
13. **Open, keuze van de beheerder:** welke soorten een regel nooit mag dekken. Het issue noemt
    `delete`, `access`, `money`, `publish` en `on_name`. Niets van deel B wordt gebouwd voor die
    keuze.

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
