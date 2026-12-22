# Instellingen

ADR: [0011](adr/0011-one-product.nl.md) besluiten 7, 8 en 10; ontwerp:
[product.md](design/product.md) deel 3. English: [settings.md](settings.md).

Serverinstellingen worden door core bijgehouden. Je eigen manieren van inloggen, mailadres en
meldingen staan op je eigen pagina's (Passkeys, Meldingen), nooit hier.

## Rechten

- `core.settings.read` (lezen): de instellingen en hun status zien, en het menu-item.
- `core.settings.manage` (riskant): ze wijzigen en de testmail sturen. Nooit voor te stellen
  en nooit onder een jokerteken: de eerste beheerder krijgt het bij naam (`mvd init`, of
  `mvd init --top-up` op een bestaande installatie). Een bearer-token wijzigt nooit een
  instelling. Het auditlog noemt de sleutel, nooit de waarde.
- Iets wijzigen vraagt om een verse inlog met een passkey (of een wachtwoord met een tweede
  stap), hooguit 15 minuten oud, in de browser.

## Hoe een waarde wordt bepaald

1. De omgeving (of een systemd-credential voor een geheim) wint en vergrendelt de instelling.
2. Anders de waarde die op de pagina is opgeslagen (tabel `setting`: sleutel, JSON-waarde,
   wie, wanneer).
3. Anders de standaard.

Een geheim is alleen te schrijven: het wordt nooit teruggetoond. Een geheim dat op de pagina
is ingesteld, staat in de kluismap `mvd/` (`mvd/mail-smtp-password`) via de
`SecretStore`-poort die een domein geeft (`Domain.secret_store`); de rij in `setting` legt
alleen vast wie het instelde en wanneer. Zonder die poort antwoordt het opslaan van een geheim
"heeft de kluis nodig, of een credential op de server". Instellingen die bij het installeren
worden gezet (programmapaden, poorten) laten alleen zien of ze er zijn, nooit een pad.

## De instellingen

Zie de tabel in [settings.md](settings.md#the-settings): dezelfde sleutels, omgevings-
variabelen en standaarden.

Mailinstellingen worden bij elke verzending gelezen, dus een wijziging werkt zonder herstart.
De testmail gaat naar het eigen bevestigde mailadres van wie hem vraagt.

## Achtergrondwerk

Elke taak schrijft een hartslag (taak, wanneer) als hij klaar is; een domein declareert zijn
taken in zijn domeincontract (`Domain.jobs`). Een taak die te laat is, maakt de kaart een
probleem; een verplichte taak die nooit draaide, maakt hem "niet ingesteld"; een optionele
niet. Welke taken en wanneer ze te laat zijn: zie de tabel in
[settings.md](settings.md#background-work).

## API

Onder `/api/core`: `GET /settings` (elke instelling met `source`: `default`, `saved` of
`environment`; een geheim of pad alleen met `present`), `PUT /settings/{key}` met
`{"value": ...}`, `DELETE /settings/{key}`, `POST /settings/mail/test`, `GET /settings/status`
(één statusregel per kaart; Achtergrondwerk met één regel per taak). Een instelling van de
soort `people` noemt ook de actieve mensen die te kiezen zijn (naam en of er een bevestigd
mailadres is, nooit het adres) en de standaard. Een domein declareert zijn instellingen in zijn domeincontract
(`Domain.settings`) en zijn statusregels in `Domain.setup`.
