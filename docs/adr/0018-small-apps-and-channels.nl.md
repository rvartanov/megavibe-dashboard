# ADR 0018: Kleine apps, podcasts en meldkanalen: wat MVD wel en niet opneemt

- Status: aanvaard, 22-12-2026 (de keuze van de beheerder; alleen ontwerp; issues #11, #12 en #15); besluit 4 tot en met 7
  gewijzigd op 27-12-2026 door [ADR 0027](0027-modules.nl.md)
- Bouwt op: [ADR 0002](0002-connections.nl.md), [ADR 0004](0004-concierge.nl.md) (besluit 6),
  [ADR 0005](0005-single-sign-on.nl.md), [ADR 0007](0007-agent-identity.nl.md),
  [ADR 0008](0008-focus.nl.md) (de toets in besluit 4),
  [ADR 0014](0014-app-and-push.nl.md) (push, met mail als terugval)
- English: [0018-small-apps-and-channels.md](0018-small-apps-and-channels.md)

## Aanleiding

Drie oudere wensen van 12-12-2026 zijn van voor de focus van MVD (ADR 0008, 19-12-2026): een
pagina voor podcasts (#11), "ruimtes", kleine privé-apps die agents bouwen en vullen (#12), en
WhatsApp of andere kanalen voor meldingen (#15). ADR 0008 besluit 4 vraagt bij alles wat nieuw
is: gaat het over de estate als geheel, over AI die erop handelt, of over wie wat mag? Herhaalt
het alleen een bestaand product, dan blijft het eruit.

| Wens | Toets | Uitkomst |
|---|---|---|
| Podcastpagina met speler | Nee. Een podcast-app doet dit al. De server erachter is wel een dienst van de estate. | Eruit; de dienst zelf staat in het overzicht |
| Ruimtes | Nee. Persoonlijke apps bouwen, draaien en van versies voorzien is een product op zich. Wie zo'n app mag gebruiken en of hij werkt, gaat wel over de estate. | Eruit; een app sluit aan als dienst |
| Iemand bereiken met een melding | Ja. | Erin, en er al: push, daarna mail |
| WhatsApp en andere kanalen van buiten | Alleen als push en mail iemand niet bereiken. | Nu niet; regels hieronder |

## Besluiten

### Podcasts

1. **MVD krijgt geen podcastpagina.** De feeds blijven statische bestanden, beheerd door wie ze
   maakt. Luisteren en abonneren gebeurt in een podcast-app.
2. **De podcastserver is een dienst als elke andere**: een regel met een link op Diensten en een
   controle in Bewaking.
3. **Een privéfeed delen via een geheim, intrekbaar adres per luisteraar** hoort bij de
   podcastserver. Is het gewenst, dan komt daar een eigen klein ontwerp met een
   beveiligingsreview.

### Ruimtes

4. **MVD draait geen apps van anderen.** Het bouwt ze niet, host ze niet, bewaart geen versies
   en krijgt geen opslag voor hun gegevens of media. Code die een agent maakt, mag nooit draaien
   op het adres waar mensen inloggen en waar de kluis en de goedkeuringen staan.
5. **Een kleine app is een dienst van de estate.** Hij heeft een eigen adres, een eigen
   systeemgebruiker en eigen gegevens met een eigen back-up. Van MVD gebruikt hij wat er al is:
   een regel op Diensten, inloggen via MVD (ADR 0005), een controle en een route.
6. **Een agent vult de app via de eigen API of MCP-server van die app** en bewijst wie hij is met
   een token van MVD (ADR 0007). MVD geeft de acties van de app niet door. Is dat ooit nodig,
   dan gaat het via het manifest en de rechten van ADR 0002, niet via een tweede weg.
7. **Pas opnieuw bekijken als er twee zulke apps zijn** die hetzelfde werk herhalen. Het eerste
   antwoord is dan een gedeeld sjabloon buiten MVD.

### Meldkanalen

8. **Push en mail zijn de enige twee manieren om iemand te bereiken.** Beide gaan via de
   kern, met de rechten, limieten, stille uren en audit daarvan; geen domein bouwt een eigen
   verzender.
9. **Een extra kanaal heeft een reden nodig**: een bepaald persoon die push en mail niet
   bereiken, of push die meetbaar faalt. De kosten en de aanbieder vragen een ja van de
   beheerder.
10. **Komt er een, dan verstuurt het alleen**, als extra uitgang van de pushwachtrij:
    - via de officiële koppeling van de aanbieder, nooit via een onofficiële brug naar een
      persoonlijk account: die is tegen de voorwaarden en kan elke chat van het account lezen;
    - per persoon, standaard uit, met een bevestigd nummer en een uitknop;
    - alleen een titel en een link naar MVD; de inloggegevens van het kanaal staan in de kluis.
11. **Een bericht van buiten is nooit een opdracht.** WhatsApp en dergelijke wekken geen agents
    en beantwoorden geen goedkeuring. De Concierge iets vragen gebeurt in MVD, waar het inloggen
    bewijst wie het vraagt (ADR 0004 besluit 6).

## Waarom nu geen WhatsApp

Nagekeken op 22-12-2026. Het geeft een tweede bericht op dezelfde telefoon die al push kan krijgen.

- Sinds 01-10-2026 rekent Meta kosten voor utility-sjablonen en, boven 1.000 per maand per
  nummer, voor serviceberichten ([prijzen](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing)).
- De voorwaarden verbieden AI-assistenten als hoofdfunctie, behalve in landen die Meta noemt
  ([voorwaarden, artikel 4.7](https://www.facebook.com/legal/Meta-Terms-for-WhatsApp-Business-Platform)).
  Een lijn naar de Concierge zou van die uitzondering afhangen.
- Met onofficiële apps kan het account geblokkeerd worden
  ([WhatsApp-hulp](https://faq.whatsapp.com/1217634902127718)).
- Het helpt niet als MVD zelf plat ligt: het bericht zou van MVD komen. Daarvoor is een bewaker
  buiten MVD nodig.

## Gevolgen

- Uit deze ADR wordt niets nieuws gebouwd. De pagina Diensten (product.md, stap 10) moet nog
  komen; tot dan staat een app of de podcastserver alleen in Bewaking.
- #11, #12 en #15 gaan dicht met een link hierheen. "Spaces" staat niet meer op de lijst "Parked" in
  [product.md](../design/product.md).
- Het woord "ruimte" houdt één betekenis in MVD: de ruimte van een gesprek.

## De keuze van de beheerder

Alle drie blijven buiten MVD (gekozen 22-12-2026). Niet gekozen: een apart product voor ruimtes
naast MVD, of toch een deel in MVD opnemen.
