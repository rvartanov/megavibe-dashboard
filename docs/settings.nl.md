# Instellingen

ADR: [0011](adr/0011-one-product.nl.md) besluiten 7, 8 en 10; ontwerp:
[product.md](design/product.md) deel 3. English: [settings.md](settings.md).

**Instellingen** in het menu gaat alleen over de server. Je eigen manieren van inloggen,
mailadres en meldingen staan op je eigen pagina's (Passkeys, Meldingen), nooit hier.

## Voor een persoon

- De pagina heeft één kaart per onderwerp: Algemeen, Mail, Waarschuwingen van bewaking, DNS,
  GitHub, Kluis, Deze server,
  Achtergrondwerk, Over. Dicht is een kaart één regel: de naam, een icoon en een woord (Werkt,
  Niet ingesteld, Probleem, Niet in gebruik), en wat er ontbreekt. Tik op de regel om de kaart
  te openen; een kaart met een probleem staat al open.
- Een kaart heeft één **Opslaan**. Die stuurt alleen wat je wijzigde, in één keer: past één
  waarde niet, dan wordt er niets opgeslagen en staat de reden bij dat veld. Een wachtwoord
  gaat met dezelfde Opslaan mee: het wordt na de andere waarden opgeslagen, en lukt dat niet,
  dan zegt de pagina wat wel en wat niet is opgeslagen. **Terug naar standaard**, of een veld leegmaken, haalt een opgeslagen
  waarde weg. Een leeg veld noemt zijn standaard. Wat je typte en nog niet opsloeg, blijft
  staan als iets anders wordt opgeslagen. Tijden
  zijn in 24 uur, `UU:MM`.
- Een waarde die op de server staat, is alleen te lezen: "Ingesteld op de server" ("oudere
  instelling" voor een variabele die van vroeger nog werkt). Haal hem op de server weg om hem
  hier te wijzigen. Een waarde op de server die niet past, toont "De waarde op de server is
  niet geldig" naast het veld (nooit de waarde zelf), en de kaart noemt hem onder "Niet geldig".
- Een geheim (het SMTP-wachtwoord, de DNS-sleutel, de sleutel van de GitHub App) is alleen te schrijven: typ een nieuwe en kies
  **Opslaan**, of kies **Weghalen**; een leeg veld houdt wat er staat. Het wordt nooit teruggetoond. Zonder kluis is het veld grijs: "Heeft de kluis
  nodig, of een credential op de server".
- Mail heeft **Stuur mij een testmail**: die gaat naar je eigen bevestigde mailadres.
- Waarschuwingen van bewaking heeft **Wie krijgt waarschuwingen**: een vinkje per persoon, met één Opslaan. Iemand
  zonder bevestigd mailadres staat grijs met die reden. Niemand gekozen: de beheerder (de
  eerste beheerder). Is niemand van wie gekozen is nog bereikbaar (vertrokken, of geen
  bevestigd mailadres), dan gaan de waarschuwingen ook naar de beheerder en toont de kaart een
  probleem tot de lijst is hersteld. Een ouder adres op de server toont alleen "Ingesteld op
  de server", nooit het adres. Bewaking stuurt zijn waarschuwingen via Mail, één mail per persoon.
- DNS heeft de login bij de provider, de zones en de sleutel (alleen te schrijven, plak de
  PEM-sleutel), en **Lees de zones nu**: dat leest elke zone opnieuw en zegt hoeveel zones en
  records het las, of wat er misging. MVD wijzigt nooit een record vanaf een pagina; deze
  instellingen voeden alleen het DNS-overzicht dat alleen leest. Een DNS-waarde op de server
  die niet past (bijvoorbeeld een zonelijst zonder geldige zone) is een probleem op de kaart:
  MVD leest en wijzigt dan helemaal geen DNS, zodat een ongeldige zonelijst nooit uitgroeit
  tot elke zone van het account.
- GitHub heeft het App ID en de privésleutel van de GitHub App (alleen te schrijven, plak het hele
  .pem-bestand), en **Controleer de App**: die vraagt GitHub of ze bij elkaar horen en zegt op
  welke accounts de App geïnstalleerd is. Wie een token krijgt, bepalen de rechten van een rol
  ([security.md](domains/security.md#github-tokens-per-role)). Zonder App toont de kaart "Niet in
  gebruik".
- AI-diensten heeft per aanbieder een sleutel waarmee bewaking het verbruik of tegoed leest
  (alleen te schrijven, [monitoring.md](domains/monitoring.md#ai-services)). MVD geeft deze
  sleutels nooit uit en gebruikt ze nergens anders voor. Zonder sleutels toont de kaart "Niet
  in gebruik".
- Achtergrondwerk toont elke taak (bewakingsronde, machines, certificaten en registerdatums in de gaten houden, agents wekken,
  de dagelijkse exports) met de status, de laatste keer, en, als hij te laat is of nooit
  draaide, het commando dat de timer op de server moet draaien, in de volgorde van de tabel
  onder Achtergrondwerk. Een optionele taak die nooit draaide, toont "Niet in gebruik", geen
  waarschuwing. Elk item heeft `required` (`true` of `false`) in `GET /settings/status`.
- Iets wijzigen vraagt om een verse inlog met een passkey (of een wachtwoord met een tweede
  stap), hooguit 15 minuten oud, in de browser. De pagina vraagt erom op het moment dat je opslaat.

## Rechten

- `core.settings.read` (lezen): de instellingen en hun status zien, en het menu-item.
- `core.settings.manage` (riskant): ze wijzigen en de testmail sturen. Nooit voor te stellen
  en nooit onder een jokerteken: de eerste beheerder krijgt het bij naam (`mvd init`, of
  `mvd init --top-up` op een bestaande installatie). Een bearer-token wijzigt nooit een
  instelling. Het auditlog noemt de sleutel, nooit de waarde.

## Hoe een waarde wordt bepaald

1. De omgeving (of een systemd-credential voor een geheim) wint en vergrendelt de instelling.
   Een waarde daar gaat door dezelfde controle als een waarde die op de pagina is opgeslagen;
   een waarde die niet past, wordt niet gebruikt en de kaart toont een probleem (nooit de
   waarde). Voor mail betekent dit: een onvolledige of ongeldige mailinstelling in de
   omgeving houdt de server niet tegen; MVD stuurt dan geen mail en de kaart Mail zegt waarom.
2. Anders de waarde die op de pagina is opgeslagen (tabel `setting`: sleutel, JSON-waarde,
   wie, wanneer).
3. Anders de standaard.

Een geheim dat op de pagina is ingesteld, staat in de kluismap `mvd/`
(`mvd/mail-smtp-password`, `mvd/dns-transip-key`); de rij in `setting` legt alleen vast wie het
instelde en wanneer. De Kluis-pagina toont die map met "Gebruikt door MVD zelf": alleen de
namen, daar nooit te lezen, te wijzigen of aan te vullen ([security.md](domains/security.md)).
Zonder de kluis antwoordt het opslaan of wissen van een geheim "heeft de kluis nodig, of een
credential op de server".
Programmapaden, poorten, de kluismap en de sleutel ervan worden bij het installeren ingesteld:
de pagina laat zien of ze er zijn, nooit een pad of een waarde.

**Bij het bijwerken.** Vanaf deze versie is de kluismap `mvd/` (en elke map daaronder)
gereserveerd voor MVD. Een kluis die daar al items van eerder heeft, houdt ze, maar ze zijn
niet meer te lezen, te wijzigen of te vinden via de kluispagina's, de API of de
compatibiliteits-API (geweigerd, zoals elk gereserveerd item). MVD verbergt dat niet: bij het
starten schrijft het een waarschuwing in het logboek met het aantal van zulke items en hun
mappen (nooit een naam of een waarde), en de Kluis-kaart in Instellingen toont een probleem
tot ze verplaatst zijn. Verplaats ze met de kluishulpmiddelen op de server naar een andere map.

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
- Op de pagina tonen deze velden vooraf, zolang er een wachtwoord is opgeslagen: "Als je dit
  wijzigt, wordt het opgeslagen wachtwoord verwijderd"; na zo'n wijziging zegt de pagina dat
  het wachtwoord opnieuw moet worden ingevuld. Een veld dat vastzit omdat het wachtwoord op de
  server staat, toont "Ingesteld op de server, omdat het wachtwoord ervoor daar staat"; het
  antwoord geeft de reden in `locked` (`environment` of `deploy-time`) en elk geheim noemt zijn
  instellingen onder `tied`.

## De instellingen

Zie de tabel in [settings.md](settings.md#the-settings): dezelfde sleutels, omgevings-
variabelen en standaarden. `core.general.address` heeft geen omgevingsvariabele.

De tijdzone en stille uren van de server gebruikt monitoring voor zijn waarschuwingen. Mail- en
DNS-instellingen worden bij elk gebruik gelezen, dus een wijziging werkt zonder herstart.

De waarschuwingen van bewaking gaan via Mail (in de servertaal, met een link naar de pagina
Bewaking op het adres van deze MVD). De eigen, oudere mailinstellingen van bewaking
(`MVD_MONITORING_SMTP_*`, `MVD_MONITORING_MAIL_SENDER`, `MVD_MONITORING_SMTP_PASSWORD_FILE`,
`MVD_MONITORING_MAIL_FILE`) winnen nog als ze gezet zijn, zodat een draaiende installatie
blijft sturen zoals voorheen; de kaart Waarschuwingen van bewaking zegt dat dan. Haal ze op de server weg om
Mail en de lijst te gebruiken. `MVD_MONITORING_MAIL_RECIPIENT` werkt nog als ontvanger en
vergrendelt de lijst.

Op de kaart Kluis staan ook `security.vault.reads_per_minute` (standaard 60: hoeveel waarden
een agent per minuut mag lezen) en `security.vault.items_per_day` (standaard 40: vanaf hoeveel
verschillende geheimen per dag je een waarschuwing kunt krijgen), en `security.vault.bin_days`
(standaard 30: hoeveel dagen een verwijderd geheim terug te zetten is). Zie
[security](domains/security.md).

Op de kaart Spraak kies je waar een gesproken beurt tekst wordt (`ai.voice.listen`, standaard uit)
en hoe vaak dat mag (`ai.voice.turns_per_hour` 60 per persoon, `ai.voice.turns_per_day` 300 voor
iedereen samen). De sleutel is `ai.voice.openai_key` (`MVD_AI_VOICE_OPENAI_KEY_FILE`). Antwoorden
voorlezen kan met ElevenLabs (`ai.voice.aloud`, standaard uit), met een eigen sleutel
`ai.voice.elevenlabs_key` (`MVD_AI_VOICE_ELEVENLABS_KEY_FILE`), het ID van een stem
(`ai.voice.elevenlabs_voice`) en een langste tekst (`ai.voice.aloud_characters`, 2000). Zie
[ai](domains/ai.md).

Op de kaart Concierge kies je wie het model draait (`concierge.ai.provider`, standaard uit):
Anthropic (`concierge.ai.anthropic_key`, `MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE`), OpenAI
(`ai.openai.key`, `MVD_AI_OPENAI_KEY_FILE`) of een eigen adres met de OpenAI-API
(`ai.compatible.address`; op de server `MVD_AI_COMPATIBLE_ADDRESS`, nodig als de sleutel daar staat), met zijn prijs per miljoen tokens in dollarcenten
(`ai.compatible.cents_in` en `ai.compatible.cents_out`) en zo nodig een sleutel (`ai.compatible.key`,
`MVD_AI_COMPATIBLE_KEY_FILE`; een ander adres wist die). Het model (`concierge.ai.model`) komt uit de
lijst van de dienst zelf, en `concierge.ai.level` zegt hoeveel het nadenkt. Met `concierge.ai.fallback_provider` (standaard uit),
`.fallback_model` en `.fallback_level` kies je wie het overneemt als de eerste keuze niet kan;
`.fallback_paid` zegt of dat geld mag kosten als de eerste keuze dat niet doet (standaard nee).
GatewaySynergy vraagt een adres (`ai.gateway.address`, `MVD_AI_GATEWAY_ADDRESS`) en een sleutel
(`ai.gateway.key`, `MVD_AI_GATEWAY_KEY_FILE`), OpenRouter alleen een sleutel
(`ai.openrouter.key`, `MVD_AI_OPENROUTER_KEY_FILE`), net als Google (`ai.google.key`,
`MVD_AI_GOOGLE_KEY_FILE`) en xAI (`ai.xai.key`, `MVD_AI_XAI_KEY_FILE`). Muse vraagt het adres van
de server die met Muse praat (`ai.muse.address`), een aanmelding vanaf de kaart (`ai.muse.sign_in`, in de kluis) en één
zijchat (`concierge.ai.side_chat`). Claude Code vraagt het pad van de socket
(`MVD_AI_CLAUDE_CODE_SOCKET`), dat je alleen op de server instelt. Zie
[concierge](domains/concierge.md).

## Achtergrondwerk

Elke taak schrijft een hartslag (taak, wanneer) als hij klaar is; een domein declareert zijn
taken in zijn domeincontract (`Domain.jobs`). Een taak die te laat is, maakt de kaart een
probleem; een verplichte taak die nooit draaide, maakt hem "niet ingesteld"; de dagelijkse
exports zijn optioneel. Welke taken en wanneer ze te laat zijn: zie de tabel in
[settings.md](settings.md#background-work).

## API

Onder `/api/core`: `GET /settings` (elke instelling met `source`: `default`, `saved` of
`environment`; een geheim, een pad, een instelling van de installatie of een oudere lijst
mensen op de server alleen met `present`, nooit de waarde; `editable` en `locked`; `invalid` voor
een waarde op de server die niet past), `PUT /settings/{key}` met
`{"value": ...}`, `PATCH /settings` met `{"changes": {sleutel: waarde}}` (meer tegelijk, alles of
niets; `null` is terug naar de standaard; nooit een geheim), `DELETE /settings/{key}`, `POST /settings/mail/test`, `GET /settings/status`
(één statusregel per kaart; Achtergrondwerk met één regel per taak). Een instelling van de
soort `people` noemt ook de actieve mensen die te kiezen zijn (naam en of er een bevestigd
mailadres is, nooit het adres) en de standaard. Een domein declareert zijn instellingen in zijn domeincontract
(`Domain.settings`) en zijn statusregels in `Domain.setup`.
