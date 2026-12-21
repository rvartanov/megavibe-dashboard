# ADR 0011: MVD als één product: menu, schermen en instellingen

- Status: aangenomen, 21-12-2026 (de beheerder vroeg erom: MVD is een skelet met losse delen;
  het moet één geheel worden met alle schermen en instellingen erin)
- Bouwt op: [ADR 0001](0001-mvd-monorepo.nl.md), [ADR 0003](0003-roles-and-entities.nl.md),
  [ADR 0004](0004-concierge.nl.md), [ADR 0006](0006-central-routes-dns-certificates.nl.md),
  [ADR 0008](0008-focus.nl.md), [ADR 0009](0009-concierge-watches.nl.md)
- Wijzigt: ADR 0001 besluit 7 ("de Concierge is een vast chatpaneel"): het paneel gaat open op
  verzoek. Het registerbestand van monitoring (`docs/domains/monitoring.md`) gaat naar de
  database.
- Details: [docs/design/product.md](../design/product.md) (elk scherm, elke instelling,
  bouwplan; Engels)
- English: [0011-one-product.md](0011-one-product.md)

## Aanleiding

Een doorlichting van main op 21-12-2026 (elke pagina op telefoon- en desktopbreedte, elke
route, actie, opdracht en instelling) liet een werkende kern zien met losse delen eromheen:

- Drie menu-items (Communicatie, Documentatie, AI) openen een lege pagina die zegt dat het
  domein nog niet verhuisd is; de Receptie toont ze als tegels.
- Veel wat in de API bestaat heeft geen scherm: mensen en agents, hun tokens, diensten voor
  eenmalig inloggen, het logboek, rapporten, beslissingen over goedkeuringen.
- "Instellingen" is alleen de rollenpagina. Mail, meldingen, DNS, de monitoringcontroles, de
  kluis en de timers worden ingesteld met omgevingsvariabelen, credentials of een TOML-bestand;
  geen pagina laat zien wat er ingesteld is of wat ontbreekt.
- De systeempagina is één lange pagina met drie open formulieren op een lege installatie; het
  Concierge-paneel staat altijd open, ook als geen AI de rol vervult; passkeys en uitloggen
  zijn losse knoppen in de bovenbalk.

## Besluiten

1. **Drie groepen, naar de vragen van ADR 0008.** Het menu is Receptie, dan *Estate*
   (Monitoring, Machines, Domeinen en DNS, Diensten, Kluis), *AI* (Concierge, Agents),
   *Toegang* (Mensen, Rollen, Logboek), dan Instellingen. De telefoonbalk is Receptie,
   Monitoring, Machines, Concierge, Meer. Een domein noemt zijn groep in zijn menu-items
   (`NavItem.group`).
2. **Niets in beeld wat niet gebouwd is.** Een domein zonder werkende pagina geeft geen
   menu-item en geen tegel op de Receptie. Tot de hub en de wiki verhuizen (#52) zijn ze een
   regel met een link op de pagina Diensten (ADR 0008 besluit 3: linken, niet kopiëren).
3. **De Receptie is het overzicht.** In deze volgorde: wat op mij wacht (goedkeuringen,
   voorstellen, zaken, ongelezen antwoorden van de Concierge), de estate (controles,
   machines, certificaten: alleen de uitzonderingen), de agents (wie welke rol vervult, laatst
   gezien), recente wijzigingen. De browser zet het samen uit de eigen lijsten van de
   domeinen; het domein `ui` importeert geen domein. Op een lege installatie staat een
   startlijst bovenaan.
4. **De Concierge woont op zijn pagina; het paneel gaat open op verzoek.** Het paneel is
   standaard dicht, de browser onthoudt de stand, en op een telefoon is er geen paneel (daar
   is de Concierge een tab). Vervult niemand de rol, dan zeggen pagina en paneel dat in één
   regel en blijven ze bruikbaar (ADR 0004).
5. **Account is geen Instellingen.** Passkeys, wachtwoord en tweede stap, mailadres en taal
   staan onder Account, via het accountmenu. Instellingen gaat alleen over de server.
6. **Eén pagina per ding, één adres per ding.** Machines, agents, mensen, rollen, controles en
   zaken hebben elk een lijst en een detailpagina (`#/machines/server-a`). Een pagina toont eerst
   de stand; formulieren gaan open achter een knop.
7. **Instellingen staan in de database, de omgeving gaat voor.** De kern houdt een tabel
   `setting`; een domein noemt zijn instellingen (sleutel, type, standaard, label, controle)
   in zijn domeincontract. `core.settings.read` leest ze, `core.settings.manage` (riskant,
   verse sterke inlog, niet voor te stellen) wijzigt ze; het logboek noemt de sleutel, nooit
   een waarde. Een waarde uit de omgeving of een systemd-credential blijft werken, staat er als
   "ingesteld op de server" en is niet vanaf een pagina te wijzigen, zodat een draaiende
   installatie niets hoeft over te zetten.
8. **Geheimen alleen schrijven.** Een geheime instelling (SMTP-wachtwoord, sleutel van de
   DNS-provider) komt nooit terug in beeld. Hij staat in de kluis, in een map die voor MVD
   gereserveerd is, via een kleine poort in de kern die het beveiligingsdomein invult. De
   sleutel van de kluis zelf wordt nooit vanaf een pagina gezet.
9. **Monitoringcontroles naar de database.** Systemen en controles worden tabellen met
   dezelfde velden en controles als het registerbestand; monitortypes blijven code, nooit een
   vrije opdracht. Een eenmalige import met voorbeeld houdt de ids, zodat geschiedenis en open
   storingen eraan blijven hangen; daarna wordt het bestand genegeerd. Controles komen erbij
   op Monitoring › Controles met een formulier per type, "Nu testen" en "Pauzeren tot".
   `monitoring.registry.manage` is riskant. Monitoring verstuurt mail via de mailinstellingen
   van de kern.
10. **Wat buiten een pagina blijft.** Programmapaden en poorten van het serverproces, de map en
    sleutel van de kluis, de taal en het token van de CLI blijven bij de installatie;
    Instellingen toont hun stand en hoe je een ontbrekende oplost, nooit een waarde.

## Gevolgen

- Het bouwen is een rij kleine pull requests (docs/design/product.md sectie 6). Die aan
  toegang, geheimen of een migratie komen, krijgen een onafhankelijke review voor de merge.
- Na de schermen (PR's 2 tot en met 13) is MVD één geheel voor dagelijks gebruik; PR's 14 tot
  en met 21 halen elke instelling erin.
- Geparkeerd, met een plek in het menu gereserveerd: de hub als Gesprekken (#52), de wiki,
  taken (#20), machinetoegang per rol (#102), GitHub als koppeling (#103).
