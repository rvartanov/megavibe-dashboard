# AI-diensten instellen

English: [ai-services.md](ai-services.md). Alle details: [Concierge](domains/concierge.md#the-ai-inside-mvd) (Engels).

De Concierge heeft een AI-dienst nodig die de antwoorden geeft. Jij kiest welke. Zolang je niets kiest staat
alles uit en gaat er niets naar een dienst.

## Welke kies ik?

| Dienst | Wat heb je nodig | Wat kost het | Waar gaan je gegevens heen |
| --- | --- | --- | --- |
| [Anthropic (Claude)](#anthropic-openai-google-en-xai) | een sleutel | per gebruik | Anthropic; bewaart het 30 dagen |
| [OpenAI](#anthropic-openai-google-en-xai) | een sleutel | per gebruik | OpenAI; kan het tot 30 dagen bewaren om misbruik op te sporen |
| [Google (Gemini)](#anthropic-openai-google-en-xai) | een sleutel, in een project waar je voor betaalt | per gebruik | Google; bewaart het 55 dagen om misbruik op te sporen |
| [xAI (Grok)](#anthropic-openai-google-en-xai) | een sleutel | per gebruik | xAI; bewaart het 30 dagen om misbruik op te sporen |
| [OpenRouter](#openrouter) | een sleutel | per gebruik; modellen op `:free` zijn gratis | OpenRouter, en de aanbieder van het model |
| [Eigen AI-server (zoals Ollama)](#een-eigen-ai-server-zoals-ollama) | een eigen programma, zoals Ollama | niets, of wat je daar betaalt | alleen dat adres |
| [GatewaySynergy](#gatewaysynergy) | een eigen GatewaySynergy | hangt af van het model | jouw gateway, en de dienst van het model |
| [Claude Code](#claude-code) | een Claude-abonnement, en iemand die het op de server installeert | je abonnement | Anthropic |
| [Muse](#muse) | een eigen server die al met Muse praat | niets in MVD | die server, en Meta |

**Weet je het niet?** Neem Anthropic, OpenAI, Google of xAI: een sleutel is genoeg. Wil je dat er niets naar buiten
gaat, neem dan een programma op je eigen machine.

**Wat er meegaat** is bij elke dienst hetzelfde: het gesprek, en wat de Concierge ervoor opzoekt, zoals pagina's,
taken, machines en logboeken. De waarde van een geheim uit de kluis gaat nooit mee. Ook wat de Concierge mag, is
bij elke dienst gelijk.

## Zo begin je

1. Ga naar **Instellingen > Concierge**.
2. Kies een dienst bij **AI die als Concierge antwoordt**. Er staat dan bij waar je gegevens heen gaan.
3. Vul in wat de dienst vraagt (zie hieronder) en druk op **Opslaan**.
4. Kies een **Model**. De lijst komt van de dienst zelf, dus die verschijnt pas als de sleutel of het adres klopt.
5. Open **Meer keuzes** en kijk naar de **Kostenlimiet per maand**. Die staat op 100 dollar; zet hem lager als dat te veel is.
   Druk weer op **Opslaan**.
6. Stel de Concierge een vraag. Onder het antwoord staat welke dienst en welk model het gaf.

Klopt er iets niet, dan zegt de kaart wat.

## Wat het kost

- Bij betalen per gebruik kost een langere vraag of een groter model meer. **Hoeveel het nadenkt** telt ook mee.
- MVD telt mee en stopt voordat de limiet van de maand is bereikt. Die limiet geldt voor alle diensten samen. Bij veel
  modellen komt er onder ongeveer twee dollar geen antwoord; bij OpenRouter en GatewaySynergy kan dat onder ongeveer vier dollar al zo zijn.
- Stel ook bij de dienst zelf een limiet in, als dat daar kan. Dat is je tweede rem.
- Een abonnement en een eigen machine kosten in MVD geen dollars. Daar remt alleen **Antwoorden per uur voor iedereen
  samen**.

## Per dienst

### Anthropic, OpenAI, Google en xAI

1. Maak een account bij de dienst en zorg dat er tegoed of een betaalmethode is. Een abonnement op de chat-app, zoals Claude,
   ChatGPT, Gemini of Grok, is iets anders en telt hier niet.
2. Maak daar een **aparte sleutel (API key) voor MVD**, het liefst in een eigen project met een limiet. Dan kun je hem los intrekken.
   - Anthropic: [platform.claude.com](https://platform.claude.com/)
   - OpenAI: [platform.openai.com](https://platform.openai.com/)
   - Google: [aistudio.google.com](https://aistudio.google.com/)
   - xAI: [console.x.ai](https://console.x.ai/)
3. Plak de sleutel in MVD, of kies hem uit de kluis, en druk op **Opslaan**.

Bij **Google**: neem een project waar je voor betaalt. Zonder betaling mag Google soms leren van wat je vraagt. Bij **xAI**: één heel
lang antwoord kan iets over de limiet van de maand gaan.

### OpenRouter

Eén sleutel voor modellen van veel aanbieders.

1. Maak een sleutel op [openrouter.ai](https://openrouter.ai/), met een limiet.
2. Plak hem in MVD en druk op **Opslaan**.

MVD vraagt alleen om aanbieders die volgens OpenRouter geen gegevens verzamelen. Is er voor een model geen, dan zegt MVD dat; kies
dan een ander. Bij gratis modellen (`:free`) gebeurt dat het snelst.

### Een eigen AI-server, zoals Ollama

1. Zorg dat het programma draait en een model heeft dat hulpmiddelen (tools) kan gebruiken.
2. Kies **Eigen AI-server (zoals Ollama)** in MVD en vul het adres in, bijvoorbeeld `http://127.0.0.1:11434/v1` als Ollama op dezelfde machine draait als MVD. Buiten je eigen netwerk moet
   het met `https`.
3. Vul de twee prijzen in: `0` als het niets kost. Een sleutel is alleen nodig als het adres erom vraagt.
4. Druk op **Opslaan**.

### GatewaySynergy

1. Maak in GatewaySynergy een eigen toepassing voor MVD, met alleen de modellen die het mag gebruiken en een limiet in dollars.
2. Vul in MVD het adres en de sleutel in en druk op **Opslaan**.

Muse kan een van die modellen zijn, als `sub-muse-…`. Kies dan eerst in GatewaySynergy een zijchat voor MVD. De vragen van iedereen die
de Concierge gebruikt gaan dan naar die Muse; wil je alleen je eigen vragen, kies dan [Muse](#muse) zelf.

### Claude Code

Hiermee gebruikt de Concierge een Claude-abonnement in plaats van een sleutel. **Een abonnement is alleen voor wie het heeft:** laat
anderen de Concierge er niet mee gebruiken.

Het programma moet eerst op de server worden geïnstalleerd en aangemeld; dat doet wie de server beheert
([hoe](domains/concierge.md#claude-code), Engels). Daarna kies je het in MVD en druk je op **Opslaan**. Zet betaald
extra gebruik uit in je account bij Anthropic: MVD kan dat zelf niet tegenhouden.

### Muse

1. Maak in Muse een nieuwe chat, alleen voor de Concierge. Neem niet je hoofdchat. Hij verschijnt niet vanzelf in MVD: vraag
   de beheerder van de server die met Muse praat om hem daar toe te voegen.
2. Kies Muse in MVD, vul het adres in van de server die met Muse praat en druk op **Opslaan**.
3. Druk op **Aanmelden bij Muse**. Meld je daar aan en sta alleen die ene chat toe.
4. Kies die chat bij **Zijchat bij Muse** en druk weer op **Opslaan**.

Alleen vragen van wie zich aanmeldde gaan naar Muse. Voor anderen, en voor wat de Concierge zelf begint, heb je een terugval
nodig. Muse onthoudt wat je vraagt en kan het in een andere chat gebruiken.

## Een terugval kiezen

Een terugval neemt het over als de eerste dienst niet kan antwoorden, bijvoorbeeld door een storing of omdat het tegoed op is.

1. Vul eerst de sleutel of het adres van de tweede dienst in en druk op **Opslaan**.
2. Open **Meer keuzes** en kies bij **Terugval, als de eerste keuze niet kan** de dienst en een model.
3. Kost de eerste keuze niets en de terugval wel? Dan werkt hij pas als je ja kiest bij de vraag of dat mag.
4. Druk op **Opslaan**.

Dezelfde gegevens gaan dan ook naar de tweede dienst. Wat al gedaan is, gebeurt niet nog eens. Onder het antwoord staat wie het gaf en
waarom er gewisseld is. Een bereikte maandlimiet is geen reden om te wisselen.

## Als het niet werkt

| Wat je ziet | Wat je doet |
| --- | --- |
| de sleutel wordt geweigerd | maak een nieuwe bij de dienst en plak die in MVD |
| geen tegoed of limiet bereikt bij de dienst | vul het tegoed aan of verhoog daar de limiet |
| de dienst is niet te bereiken | kijk het adres na, of probeer het later opnieuw |
| geen modellen in de lijst | sla eerst de sleutel of het adres op; kijk dan of dat klopt |
| de limiet van de maand is bereikt | verhoog hem in MVD, of wacht tot de volgende maand |
| er is te weinig over van de limiet | verhoog hem in MVD; wachten helpt niet als hij lager is dan één vraag kan kosten |
| Claude Code staat niet op deze machine | laat het installeren door wie de server beheert, of kies een andere dienst |
| de eerste keuze kon niet, en de terugval ook niet | kijk van allebei de sleutel, het adres en het tegoed na |
| de zijchat bij Muse is er niet meer | kies een andere; MVD stuurt tot dan niets |

## Uitzetten

Kies **Uit** bij **AI die als Concierge antwoordt** en druk op **Opslaan**. Direct stoppen kan met **Stop de AI nu** op de pagina van
de Concierge. Trek een sleutel die je niet meer gebruikt ook in bij de dienst zelf.
