# ADR 0009: De Concierge bewaakt de estate en stelt de oplossing voor

- Status: aanvaard, 20-12-2026 (de beheerder ging akkoord; gebouwd in de volgorde hieronder)
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md) (rollen, modi, voorstellen),
  [ADR 0004](0004-concierge.nl.md) (gesprekken, de opdrachtroute, wekken),
  [ADR 0006](0006-central-routes-dns-certificates.nl.md) (routes per machine, DNS op verzoek),
  [ADR 0008](0008-focus.nl.md) (MVD is de estate zoals de Concierge die ziet en beheert)
- Gewijzigd door: [ADR 0023](0023-concierge-inside.nl.md) vanaf stap 3: welke wijzigingen op een goedkeuring wachten
- English: [0009-concierge-watches.md](0009-concierge-watches.md)

## Context

ADR 0008 maakt de Concierge het hart van MVD: hij bewaakt en beheert de estate, en het
dashboard laat zien wat hij bewaakt. Nu heeft de Concierge gesprekken en een wachtrij met
voorstellen (ADR 0004 stap 1 en 2). Wat hij moet bewaken bestaat al in andere domeinen:
bewaking opent en sluit storingen, een agent meldt zijn machine (en kan stil worden), het
toepassen van routes op een machine kan mislukken en die machine pauzeren, en een agent meldt
de certificaten van zijn Caddy. Niemand voegt dat samen tot "dit vraagt aandacht, dit stel ik
voor". ADR 0004 ontwierp ook de opdrachtroute (besluit 6) en het wekken (besluit 7); beide zijn
nog niet gebouwd.

## Besluiten

1. **Een signaal wordt een zaak.** Domeinen publiceren gebeurtenissen voor wat aandacht kan
   vragen; het Concierge-domein luistert en houdt per onderwerp en soort een **zaak** bij,
   bijvoorbeeld "controle `web-a` ligt plat", "machine `server-a` meldt zich al 15 minuten niet",
   "routes toepassen op `server-a` mislukt, wijzigingen gepauzeerd", "certificaat voor
   `app.example.test` verloopt over 10 dagen". Een zaak heeft een soort, een onderwerp, een
   openingstijd, een stand (open of dicht), zijn signalen op volgorde en notities. Eén open zaak
   per onderwerp en soort: een nieuw signaal komt erbij, geen nieuwe zaak. Een zaak gaat vanzelf
   dicht als het signaal verdwijnt (de controle herstelt, de machine meldt zich, het toepassen
   lukt, een nieuw certificaat is gezien), of als een persoon of de Concierge hem sluit met een
   notitie. Domeinen roepen de Concierge niet aan; ze publiceren alleen gebeurtenissen.
2. **Eerste signalen.** Storingen uit de bewaking (geopend, gesloten); een machine die langer dan
   drie van haar meldrondes stil is, en weer terug; mislukt toepassen van routes (machine
   gepauzeerd) en het hervatten; een certificaat op een machine dat binnen 14 dagen verloopt.
   Meer soorten komen met de domeinen die ze bezitten.
3. **Wat de Concierge met een zaak mag.** Hij leest wat zijn rol mag lezen (stand en geschiedenis
   van de bewaking, de melding en routes van een machine, het DNS-overzicht) via MCP-tools, en
   schrijft notities bij de zaak. Om iets te veranderen roept hij de geregistreerde actie aan,
   zoals "één wijziging terug" op de routes van een machine, "wijzigingen hervatten" of een
   DNS-wijziging. De rol `concierge` heeft deze estate-acties in modus `approve`: de aanroep
   wordt een goedkeuringsverzoek met de exacte actie, en die loopt pas als de beheerder hem met
   een passkey bevestigt. Zo kan de Concierge elke oplossing voorstellen en er geen enkele alleen
   uitvoeren. De beheerder kan later per soort actie een lagere modus geven (bijvoorbeeld
   `report` voor het hervatten van een machine) via de gewone rechten; niets hier gaat daaromheen.
4. **Op verzoek: de opdrachtroute.** ADR 0004 besluit 6 wordt gebouwd zoals ontworpen: een
   bericht dat de beheerder in een passkey-sessie schrijft, in het eigen gesprek van de beheerder met de
   Concierge, laat de Concierge voor alleen dat bericht acties uitvoeren met de rechten van de
   beheerder, elk in de audit als namens de beheerder met het bericht-id. Een risicovolle actie
   in modus `approve` vraagt nog steeds om de passkey. Zo vraag je "wijzig dit DNS-record" of
   "voeg deze route toe".
5. **Wekken.** Een nieuwe zaak, een nieuw signaal op een open zaak dat de Concierge nog niet zag,
   of een bericht in een gesprek wekt de entiteit die `concierge` invult, via haar wekopties
   (ADR 0004 besluit 7): een ondertekende webhook die alleen zegt "er wacht iets", een geplande
   ronde, of niets. Dezelfde wekopties gelden voor elke agent-entiteit, dus "wekken per agent"
   (ADR 0008) is dit ene mechanisme.
6. **Het dashboard toont de zaken.** De startpagina toont eerst de open zaken, met de laatste
   notitie van de Concierge en een goedkeuring die op de beheerder wacht; de Concierge-pagina
   toont alle zaken. Een zaak linkt naar de pagina van zijn onderwerp.
7. **Zonder AI.** Zaken gaan open en dicht zonder AI; de beheerder ziet ze, kan ze sluiten met een
   notitie en kan de oplossing doen vanaf de pagina van het onderwerp. Ook de meldingen van de
   bewaking werken zonder AI: met de agents eerst bepalen vaste tijden wanneer mensen het toch
   horen. Als geen AI de rol invult, toont een zaak dat nog niemand ernaar heeft
   gekeken, nooit een verzonnen analyse.
8. **Gegevens, geen opdrachten.** De tekst van een signaal is gegevens: samenvattingen van onze
   eigen controles, namen uit onze eigen opslag, en wat een agent meldt wordt getoond als niet
   vertrouwde tekst. Geen signaal en geen notitie geeft rechten. De Concierge ziet via een zaak
   nooit geheimen. Hoogstens 200 open zaken; daarboven worden de oudste soorten samengevoegd tot
   één zaak "te veel signalen".

## Wat deze ADR nog niet beslist

- Zonder goedkeuring handelen voor een soort oplossingen (bijvoorbeeld een dienst herstarten):
  later een recht per actie, door de beheerder besloten als de voorstellen zich bewezen hebben.
- De takenlijst (kanban): die kan later zaken als kaarten tonen; een eigen ontwerp.
- Nieuwe bewaking (nieuwe soorten controles, logs): hoort bij de bewaking en de agent.

## Gevolgen

- Het Concierge-domein krijgt tabellen voor zaken, luisteraars voor gebeurtenissen en MCP-tools
  voor zaken; het systeemdomein publiceert gebeurtenissen over machines en toepassen; de
  verloopdatum van certificaten uit de melding van de agent wordt gelezen voor signalen.
- Het rolsjabloon `concierge` krijgt de estate-leesacties in modus `free` en de estate-
  wijzigacties in modus `approve`.
- De opdrachtroute is de enige plek waar een AI handelt met de rechten van de beheerder; smal en
  volledig in de audit (Codex-review bij het bouwen).
- Eén wekmechanisme voor elke agent-entiteit.

## Bouwvolgorde

1. Zaken: opslag, de luisteraars voor bewaking en machines, de lijst op de startpagina en de
   Concierge-pagina; sluiten met een notitie (geen AI nodig).
2. MCP-tools voor zaken en de estate-leestools voor de Concierge; het rolsjabloon met de
   wijzigacties in modus `approve`.
3. De opdrachtroute (ADR 0004 besluit 6). Gevoelig: Codex-review.
4. Wekopties per entiteit: webhook en geplande ronde, eerst voor `concierge`, dan voor elke agent.
