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
   Een waarde daar gaat door dezelfde controle als een waarde die op de pagina is opgeslagen;
   een waarde die niet past, wordt niet gebruikt en de kaart toont een probleem (nooit de
   waarde). Voor mail betekent dit: een onvolledige of ongeldige mailinstelling in de
   omgeving houdt de server niet tegen; MVD stuurt dan geen mail en de kaart Mail zegt waarom.
2. Anders de waarde die op de pagina is opgeslagen (tabel `setting`: sleutel, JSON-waarde,
   wie, wanneer).
3. Anders de standaard.

Een geheim is alleen te schrijven: het wordt nooit teruggetoond. Een geheim dat op de pagina
is ingesteld, staat in de kluismap `mvd/` (`mvd/mail-smtp-password`) via de
`SecretStore`-poort die een domein geeft (`Domain.secret_store`); de rij in `setting` legt
alleen vast wie het instelde en wanneer. Zonder die poort antwoordt het opslaan of wissen van
een geheim "heeft de kluis nodig, of een credential op de server". Instellingen die bij het
installeren worden gezet (programmapaden, poorten) laten alleen zien of ze er zijn, nooit een
pad.

### Waar een geheim heen gaat

Een geheim kan de instellingen noemen die bepalen waar het heen wordt gestuurd
(`Setting.tied`); voor het SMTP-wachtwoord zijn dat de mailserver, poort, versleuteling en
gebruikersnaam. Zodat niemand met `core.settings.manage` een opgeslagen wachtwoord naar een
eigen server kan sturen en het met de testmail kan uitlezen:

- Zolang het wachtwoord op de server staat (bestand of credential), zijn deze instellingen ook
  vergrendeld (409 `locked_environment`), ook als ze zelf niet in de omgeving staan.
- Zolang het wachtwoord op de pagina is opgeslagen, haalt het wijzigen (of wissen) van een van
  deze instellingen het opgeslagen wachtwoord uit de kluis: vul het opnieuw in voor de nieuwe
  server. Het antwoord noemt het onder `cleared`. Dezelfde waarde nog eens opslaan verandert
  niets.

## De instellingen

Zie de tabel in [settings.md](settings.md#the-settings): dezelfde sleutels, omgevings-
variabelen en standaarden. `core.general.address` heeft geen omgevingsvariabele.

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
`environment`; een geheim of pad alleen met `present`; `editable` en `locked`; `invalid` voor
een waarde op de server die niet past), `PUT /settings/{key}` met
`{"value": ...}`, `DELETE /settings/{key}`, `POST /settings/mail/test`, `GET /settings/status`
(één statusregel per kaart; Achtergrondwerk met één regel per taak). Een instelling van de
soort `people` noemt ook de actieve mensen die te kiezen zijn (naam en of er een bevestigd
mailadres is, nooit het adres) en de standaard. Een domein declareert zijn instellingen in zijn domeincontract
(`Domain.settings`) en zijn statusregels in `Domain.setup`.
