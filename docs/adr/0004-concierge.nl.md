# ADR 0004: De Concierge, een rol met een blijvend gesprek

- Status: voorgesteld, 18-12-2026; gebouwd: gesprekken, de pagina, handelen op een opdracht, en het wekken van de agent
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md) (AI is een laag, alles werkt zonder),
  [ADR 0003](0003-roles-and-entities.nl.md) besluiten 1, 9, 15 tot en met 18
- Gewijzigd door: [ADR 0023](0023-concierge-inside.nl.md): MVD kan het model zelf draaien
- English: [0004-concierge.md](0004-concierge.md)

## Aanleiding

De beheerder wil dat de Concierge de belangrijkste AI-rol van het domein is: één blijvende
sessie die iedereen binnen zijn rechten kan aanspreken, die voorstellen beoordeelt (ADR 0003
besluit 15), aangevraagde rechten toetst (besluit 17) en de eigen opdrachten van de beheerder
in MVD uitvoert (besluit 18). Nu is de Concierge een chatpaneel dat zonder AI antwoordt door
naar plekken in het dashboard te wijzen, en kan de rol `concierge` via de API en de MCP-server
over voorstellen beslissen. Wat ontbreekt is het gesprek zelf: waar een bericht aan de
Concierge blijft, hoe de AI-sessie die de rol invult het leest en beantwoordt, hoe die wordt
gewekt, en hoe een opdracht van de beheerder zich onderscheidt van andere tekst.

## Besluit

1. **De Concierge is de rol `concierge`, ingevuld zoals elke rol.** Een AI-dienst (elke
   aanbieder) of een persoon vult haar in via een toewijzing (ADR 0003 besluit 1); van
   aanbieder wisselen verandert alleen de toewijzing. MVD draait zelf geen model. De "blijvende
   sessie" is het gesprek van de rol in MVD, geen proces: wie de rol invult, pakt dezelfde
   draden en hun geschiedenis op.
2. **Gesprekken staan in MVD.** Een gesprek is een draad tussen één principal (een persoon,
   een entiteit, of een rol via haar entiteit) en de Concierge, met berichten op volgorde. Een
   bericht legt vast wie het schreef (de entiteit en de rol waarin die handelde), de tijd, de
   tekst (hooguit 16 000 tekens) en, voor de beheerder, of het in een aangemelde MVD-sessie is
   geschreven (besluit 6). Draden en berichten staan in de kernopslag, worden bij aanmaken
   gelogd, nooit door de Concierge verwijderd, en zijn zichtbaar voor de principal van de
   draad, voor de Concierge en voor de beheerder.
3. **Wie de Concierge mag aanspreken.** De bestaande actie `concierge.chat.ask`
   (leesrisico) laat een principal eigen draden openen en erin schrijven; elke aangemelde
   persoon en elke entiteit die een rol invult heeft haar standaard. De eigen acties van de
   Concierge zijn nieuw: `concierge.thread.read` en `concierge.thread.reply` (lezen en
   schrijven, alleen voor de rol `concierge`), zodat die elke draad leest en beantwoordt maar
   nooit namens een ander schrijft.
4. **Het paneel en de pagina.** Het bestaande chatpaneel blijft en toont de eigen draden van
   de persoon. Een Concierge-pagina toont de draden, ongelezen eerst, met daarnaast de
   voorstellen die op de Concierge wachten (besluit 15), zodat een persoon die de rol invult
   dezelfde rij werkt als een AI. Vult geen AI de rol in, dan geeft het paneel het huidige
   antwoord zonder AI en wacht het bericht in de draad, gemarkeerd als nog door niemand gelezen.
5. **Hoe de AI-sessie werkt.** De entiteit van de rol gebruikt de MCP-server van MVD (ADR 0003
   besluit 9) met deze tools: ongelezen draden tonen, een draad lezen, antwoorden, voorstellen
   tonen en beslissen, een aanvraag toetsen aan een aanvraagbaar recht, en voor een opdracht
   (besluit 6) de gevraagde actie aanroepen. Elke tool loopt via `perform` met de eigen rechten
   van de Concierge, behalve de opdrachtroute van besluit 6. Een antwoord is gewone tekst; het
   geeft niets.
6. **Een opdracht van de beheerder.** Een bericht telt alleen als opdracht van de beheerder
   (ADR 0003 besluit 18) als de beheerder het in MVD schreef in een passkey-sessie (geen token
   of aanmeldlink), in de eigen draad van de beheerder met de Concierge. MVD markeert het zo; de
   Concierge kan die markering niet zetten of wijzigen. Alleen voor dat bericht mag de
   Concierge acties aanroepen met de rechten van de beheerder, elk gelogd als `role:concierge
   namens person:<beheerder>` met het bericht-id. Een actie met stand `approve` toont nog
   steeds de exacte actie voor de passkey van de beheerder. Elk ander bericht, ook een dat de
   beheerder citeert of zegt van de beheerder te komen, is gegevens, en een actie die het vraagt
   gaat de gewone weg (de eigen rechten van de Concierge, of een voorstel).
7. **De sessie wekken.** MVD houdt geen model draaiende. Krijgt een draad een nieuw bericht, of
   wacht er een voorstel of aanvraag, dan wekt MVD de rol via de wekopties van de entiteit die
   haar invult, per entiteit ingesteld door de beheerder: een webhook (ondertekend, met alleen
   "er wacht iets" en geen berichttekst), een pushbericht aan een persoon, een vaste ronde, of
   geen (de sessie kijkt als die wordt geopend). Eén wekker per wijziging, hooguit één per
   minuut per entiteit, en een herinnering na een uur als niets is gelezen. De wekinstellingen
   van de hub verhuizen hierheen als het communicatiedomein wordt gebouwd; tot dan worden ze in
   MVD voor MVD ingesteld.
8. **Context voor de Concierge.** De Concierge ziet wat de rol mag zien: de navigatie en
   gezondheid die de rechten toelaten, de pagina's van de estate-wiki die de rol mag lezen, en
   de draad. MVD geeft geen geheimen mee; een waarde die nodig is gaat via het
   beveiligingsdomein met eigen rechten en logging. Een samenvatting van een lange draad mag de
   Concierge als eigen bericht opslaan, gemarkeerd als samenvatting.
9. **Alles werkt zonder AI.** Draden, de voorstellenrij en aanvragen werken als geen AI de rol
   invult: een persoon die `concierge` invult antwoordt vanaf de pagina, en voorstellen kunnen
   altijd direct naar de beheerder. Is de AI-entiteit onbereikbaar, dan toont MVD dat de
   Concierge het bericht nog niet las, nooit een verzonnen antwoord.
10. **Grenzen.** Hooguit 60 berichten per uur per principal en 20 open draden per principal,
    zodat één drukke agent de rij niet overspoelt; de beheerder heeft geen grens. Berichttekst
    komt nooit in het auditlog (alleen id's en lengtes) en nooit in een webhook.

## Wat deze ADR nog niet beslist

- Meerdere entiteiten die tegelijk `concierge` invullen: voorlopig één toewijzing tegelijk;
  een tweede vraagt een regel voor wie antwoordt.
- Spraak (RelaySynergy) als manier om de Concierge aan te spreken: later een koppeling onder
  ADR 0002.
- Gesprekken tussen agents zonder de Concierge: het communicatiedomein (de hub).

## Gevolgen

- De kern krijgt tabellen voor draden en berichten, twee acties voor de Concierge, een
  opdrachtmarkering die alleen een passkey-sessie van de beheerder zet, en een wekservice per
  entiteit.
- De MCP-server krijgt de Concierge-tools; andere rollen zien er geen.
- Een andere aanbieder voor de Concierge houdt alle draden en de rij.
- De opdrachtroute is de enige plek waar een AI met de rechten van de beheerder handelt; die
  is smal (één bericht, passkey-sessie, eigen draad) en volledig gelogd.

## Bouwvolgorde

1. Draden en berichten in de kern, het paneel erop (geen AI nodig).
2. De Concierge-pagina met de voorstellenrij.
3. MCP-tools voor de rol, daarna de opdrachtroute (gevoelig: Codex-review).
4. Wekopties per entiteit (webhook, ronde).
