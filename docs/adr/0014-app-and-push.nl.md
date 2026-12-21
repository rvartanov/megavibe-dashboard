# ADR 0014: MVD als app op de telefoon, met pushmeldingen

- Status: voorgesteld, 21-12-2026
- Bouwt op: [ADR 0003](0003-roles-and-entities.md), [ADR 0009](0009-concierge-watches.md),
  [ADR 0011](0011-one-product.md), [ADR 0013](0013-entrances-hub-and-wiki.md)
- English: [0014-app-and-push.md](0014-app-and-push.md)

## Context

De beheerder wil MVD als app op zijn telefoon, en wil dat een AI (ONE of een andere) hem via
MVD bereikt met een @vermelding. De ping moet op de telefoon aankomen, ook als er op een andere
computer een chatapp openstaat die zijn meldingen nu op die computer houdt. Alleen mail is geen
ping.

Twee manieren zijn afgewogen voor een iPhone:

- **ntfy** (eigen server plus de ntfy-app). Voor directe aflevering op iOS moet een eigen
  server elk bericht doorsturen naar de openbare relay ntfy.sh, en moet de telefoon de eigen
  server kunnen bereiken om de tekst op te halen. Een tweede server, een tweede app, een derde
  partij, en eigen accounts en topics naast de rollen van MVD.
- **Web Push vanuit MVD zelf.** MVD op het beginscherm is een geïnstalleerde webapp; iOS en
  iPadOS (16.4 en later, declaratieve push vanaf 18.4) en elke desktopbrowser krijgen push via
  de pushdienst van het platform (Apple, Google, Mozilla). MVD stuurt uitgaand naar die dienst,
  ondertekend met een eigen sleutel (VAPID); er wordt niets nieuws bereikbaar vanaf internet.

## Besluit

1. **Web Push vanuit MVD, geen ntfy.** Minder onderdelen, geen derde partij behalve de
   pushdienst van het platform, en dezelfde inlog, rollen en audit als de rest van MVD. Het
   bericht is versleuteld tot op het apparaat (RFC 8291); de pushdienst ziet alleen dat er een
   bericht naar een abonnement gaat.
2. **MVD is installeerbaar.** Een webappmanifest, iconen en een service worker die alleen
   pushes toont en hun link opent (geen offline kopie van gegevens). Installeren en aanmelden
   gebeuren op een privé-ingang (telefoon op het tailnet); aflevering heeft het tailnet niet
   nodig, de link openen wel (of een openbare ingang als die er is, ADR 0013).
3. **Apparaten per persoon.** Een ingelogde persoon zet push aan per apparaat op de eigen pagina
   ("Dit apparaat": aan, uit, test). Een apparaat is een abonnement met een naam en het moment
   waarop het laatst bereikt is; de persoon ziet en verwijdert zijn apparaten. Een abonnement
   dat de pushdienst weg meldt (404/410) wordt verwijderd.
4. **Wat pingt.** Een bericht aan een persoon komt van:
   - een **@vermelding** van die persoon door een agent of een persoon (actie `core.push.send`,
     MCP-hulpmiddel `notify_person`, CLI `mvd push send`); later stuurt de pagina Gesprekken
     (ADR 0013 B) er een bij elke @vermelding en taak;
   - een goedkeuring die op hem wacht (planstap 0a, ADR 0011; push naast de mail);
   - een zaak of monitoringprobleem dat hij volgt (ADR 0009), bij de hoogste ernst altijd.
   De tekst is kort: wie, wat, een link in MVD. Details pas na het inloggen.
5. **Rechten en grenzen.** `core.push.send` is een geregistreerde actie, risico `low`, toe te
   kennen aan een rol (het Concierge-sjabloon heeft hem); hij stuurt alleen naar mensen, nooit
   naar agents, en alleen naar mensen die push aanzetten. Hoogstens 10 per afzender per persoon
   per uur; daarna één bericht "er wacht meer" per uur. Elke verzending staat in de audit
   (afzender, persoon, uitkomst; geen tekst).
6. **Stille uren.** Per persoon, standaard 23:00 tot 08:00 in zijn tijdzone: een bericht wacht
   tot het einde, tenzij de afzender het `urgent` markeert (recht `core.push.urgent`, risico
   `medium`) of het de hoogste monitoringernst is.
7. **Mail blijft de terugval.** Heeft een persoon geen apparaat, of faalde elk apparaat, dan
   gaat de ping per mail als hij een bevestigd adres heeft.

## Gevolgen

- Eén nieuw soort uitgaande verbinding (naar de pushdiensten van de platforms); niets inkomends
  verandert.
- Een VAPID-sleutelpaar wordt één keer gemaakt bij de eerste start en bewaard zoals de andere
  serversleutels (systemd-credential of de datamap, 0600); de publieke helft gaat naar browsers.
- Eén nieuwe afhankelijkheid voor versleutelen en ondertekenen (`pywebpush` of eigen code op
  `cryptography`, gekozen bij het bouwen met een Codex-review).
- De ntfy-route van de hub gaat niet mee; wekroutes van de hub gaan naar core wake (ADR 0013).

## Bouwvolgorde

1. Core: VAPID-sleutel, tabel apparaten (migratie), API voor aanmelden/afmelden/test, verzenden
   met stille uren, grenzen en terugval; `core.push.send` + MCP-hulpmiddel + CLI. Codex-review.
2. UI: manifest, iconen, service worker, "Dit apparaat" op de pagina van de persoon.
3. Afzenders: goedkeuringen en zaken/monitoring pushen naast de mail.
4. Gesprekken (ADR 0013 B): elke @vermelding en taak pusht.
