# ADR 0007: Agents en rollen bewijzen wie ze zijn bij elke dienst van de estate

- Status: aangenomen, 19-12-2026 (akkoord van de beheerder; gebouwd in de volgorde hieronder)
- Bouwt op: [ADR 0003](0003-roles-and-entities.nl.md) (rollen, entiteiten, toewijzingen,
  besluiten 2, 4, 9, 10 en 13), [ADR 0005](0005-single-sign-on.nl.md) (MVD als
  identiteitsaanbieder voor mensen, de sleutels en het dienstenregister),
  [ADR 0002](0002-connections.nl.md) (koppelingen)
- Verandert: ADR 0005 besluit 7 ("agents blijven zoals ze zijn")
- English: [0007-agent-identity.md](0007-agent-identity.md)

## Aanleiding

De vraag van de beheerder: MVD (en de hub, tot die in MVD opgaat) moet ook gebruikt kunnen
worden om een agent of rol te identificeren en te authenticeren.

Nu bewijst een agent zich met een token dat elke dienst zelf uitgeeft: de hub heeft eigen
agenttokens, de trainingsapps eigen MCP-sleutels, MVD eigen roltokens. Een dienst die een
verzoek krijgt weet "dit token is hier geldig", niet "dit is de rol `director`, op dit moment
ingevuld door AI-dienst X". Een rol naar een andere aanbieder verhuizen betekent tokens
vervangen in elke dienst, en een toewijzing beëindigen in MVD stopt de tokens van die rol
elders niet (ADR 0003 besluit 13 noemt dat gat voor de hub). Agents die met elkaar praten, via
de hub of rechtstreeks, kunnen alleen vertrouwen op een naam in een bericht, en een bericht
geeft nooit bevoegdheid.

ADR 0005 maakte MVD de identiteitsaanbieder voor mensen en liet agents bewust buiten
beschouwing. Deze ADR dicht dat gat met dezelfde sleutels en hetzelfde register.

## Gedachtengang

De vraag heeft drie delen, elk apart beantwoord:

1. **Wie is het?** In ADR 0003 handelt een agent nooit alleen: een *entiteit* (een AI-dienst,
   een programma) handelt *als een rol* via een *toewijzing*. Een bruikbaar bewijs noemt dus
   allebei: de rol (wat mag er) en de entiteit (wie doet het echt, voor de audit en om een
   uitgelekt token in te trekken).
2. **Hoe controleert een dienst het?** Overwogen:
   - *Gedeelde of per-dienst tokens* (nu). Eenvoudig, maar elke dienst houdt een eigen lijst
     bij, intrekken betekent elke dienst langs, en een token zegt niets over de rol.
   - *Bij elk verzoek MVD vragen* (token-introspectie, RFC 7662). Altijd actueel, maar elk
     verzoek aan elke dienst hangt af van MVD, en elke dienst heeft een geheim nodig om te
     vragen.
   - *Kortlevende ondertekende tokens per dienst* (JWT-toegangstokens, RFC 9068, verkregen
     door tokenruil, RFC 8693). De dienst controleert de handtekening met de publieke sleutels
     van MVD, zonder MVD te vragen; het token noemt één ontvanger en werkt dus nergens anders;
     het verloopt binnen minuten, dus intrekken werkt snel zonder dat elke dienst steeds
     vraagt.
   - *Wederzijdse TLS of werklastidentiteit* (certificaten per programma, zoals SPIFFE).
     Sterk, maar zwaar om te beheren voor een estate van een paar machines, en gehoste
     AI-diensten kunnen zo'n certificaat niet houden.
   De derde geeft de beste balans, met introspectie erbij voor risicovolle stappen, waar een
   paar minuten vertraging bij intrekken te veel is.
3. **Wat als een token gestolen wordt?** Een gewoon token werkt voor wie het heeft. Het token
   koppelen aan een sleutel die alleen de agent heeft (DPoP, RFC 9449) maakt een gekopieerd
   token waardeloos. Gehoste AI-diensten kunnen dat meestal nog niet; daarom is het verplicht
   waar we de agent zelf draaien en elders optioneel, met een kortere looptijd als het
   ontbreekt.

Hetzelfde werkt in beide richtingen: een agent die zich bewijst bij een dienst, en een agent
die zich bewijst bij een andere agent (die andere agent is dan de ontvanger). De hub houdt
alleen eigen identiteiten tot hij verhuist; tot dan vertrouwt hij de bewijzen van MVD in plaats
van een tweede identiteitsopslag te worden, wat ADR 0003 besluit 13 uitsluit.

De standaarden op dit gebied bewegen nog (een IETF-concept voor een actorprofiel van de
`act`-claim, april 2026; ondertekende agentkaarten in het A2A-protocol). Dit ontwerp gebruikt
alleen vaste RFC's en houdt de formaten vervangbaar.

## Besluit

1. **MVD is ook de identiteitsaanbieder voor agents en rollen.** ADR 0005 besluit 7 vervalt:
   agents en AI-diensten krijgen hun bewijs van MVD, zoals mensen hun aanmelding. De hub is,
   tot hij in MVD opgaat, een vertrouwende partij die MVD-bewijzen accepteert naast de eigen
   tokens; hij wordt geen tweede identiteitsaanbieder.
2. **Een bewijs noemt rol en entiteit.** Elk agenttoken van MVD zegt wie handelt en als wat:
   het onderwerp is de rol (of de entiteit zelf als die als zichzelf handelt, ADR 0003 besluit
   2), de actor (`act`, RFC 8693) is de entiteit, plus het nummer van de toewijzing, de
   ontvanger en een vervaltijd. Een dienst ziet voor elk een vaste id per dienst (zoals in ADR
   0005 besluit 3), niet de interne id's van MVD. Een leesbare naam ("director, via
   service-a") staat erbij voor mensen die het resultaat lezen.
3. **Een agent krijgt een bewijs door te ruilen, per dienst.** De agent biedt zijn eigen
   MVD-sleutel (zijn roltoken of OAuth-toegangstoken uit ADR 0003 besluit 9) aan bij het
   tokenadres van MVD en vraagt om één ontvanger: `service:<naam>`, of `role:<naam>` voor een
   andere agent. MVD controleert live: de toewijzing is actief, de rol (of entiteit) heeft
   `core.service.use` op die ontvanger (ADR 0005 besluit 3), en de entiteit is niet
   uitgeschakeld. Het antwoord is een ondertekend toegangstoken (RFC 9068 `at+jwt`) voor alleen
   die ontvanger, 5 minuten geldig, met alleen de dienstrollen die de beheerder ervoor heeft
   ingesteld. Het uitgeven wordt gelogd (rol, entiteit, ontvanger); elk gebruik is aan de
   dienst zelf.
4. **Diensten controleren zelf; risicovolle stappen live.** Een dienst controleert het token
   met de gepubliceerde sleutels van MVD (de sleutelset van ADR 0005 besluit 10, hooguit 5
   minuten bewaard), de ontvanger,
   de vervaltijd en het type. Voor een actie die de dienst risicovol vindt vraagt hij ook MVD
   (introspectie, RFC 7662, met een eigen dienstsleutel), zodat een ingetrokken toewijzing
   meteen stopt. Een dienst die MVD niet bereikt weigert risicovolle stappen en accepteert de
   rest tot het token verloopt.
5. **Gekoppeld aan een sleutel waar het kan.** Agents die we zelf draaien (de agent per
   machine, agents op machines van de estate, de concierge) houden een privésleutel en gebruiken
   DPoP (RFC 9449): het token is aan die sleutel gekoppeld en een gekopieerd token wordt
   geweigerd. Gehoste AI-diensten die dat niet kunnen krijgen ongekoppelde tokens van hooguit 5
   minuten, en de rolpagina laat zien welke koppelingen gebonden zijn en welke niet.
6. **Agent tot agent.** Als een agent een andere agent iets vraagt (via de hub of
   rechtstreeks), stuurt hij een bewijs mee met de andere rol als ontvanger. De ontvanger weet
   dan zeker welke rol en entiteit het vraagt, en beslist met zijn eigen rechten wat hij doet.
   Tekst in een bericht geeft nog steeds nooit bevoegdheid (ADR 0001); een bewijs zegt alleen
   wie er spreekt. Een bewijs wordt niet doorgegeven: een agent die een derde aanroept vraagt
   MVD om een nieuw token voor die ontvanger, met zichzelf als actor; ketens zitten niet in
   deze eerste versie.
7. **Een rol heeft een identiteitskaart.** MVD publiceert per rol een ondertekende kaart: naam,
   omschrijving, hoe je hem bereikt (hubadres, MCP), welke bewijzen hij accepteert, en zijn
   publieke sleutel voor gekoppelde tokens. De kaart volgt de vorm van de A2A-agentkaart waar
   die vastligt. Kaarten zijn alleen zichtbaar voor aangemelde principals van de estate, niet
   publiek, en noemen de entiteit achter een rol niet, tenzij de beheerder dat aanzet.
8. **Mensen zien wie er sprak.** De hub en MVD tonen een afzender met een geldig bewijs als
   "rol (entiteit)" met een rustig geverifieerd-icoon; een afzender zonder bewijs is
   gemarkeerd als niet geverifieerd.
9. **Programma's zonder rol gebruiken dezelfde weg.** Een dienstprincipal zoals `mvd-agent`
   (ADR 0006) bewijst zich met een eigen sleutel (`private_key_jwt`) en krijgt tokens voor zijn
   eigen smalle rechten, nooit die van een rol.
10. **Intrekken is binnen minuten volledig.** Een toewijzing beëindigen, een rol of entiteit
    uitschakelen, of `core.service.use` weghalen stopt nieuwe tokens meteen, laat introspectie
    meteen falen, en laat hooguit de resterende looptijd (5 minuten) van al uitgegeven tokens
    over. In nood kan de beheerder de ondertekensleutel van MVD intrekken: anders dan bij een
    gewone vervanging (ADR 0005 besluit 10) verdwijnt de oude publieke sleutel meteen uit de
    sleutelset. Diensten bewaren de sleutelset hooguit 5 minuten, dus elk token met de
    ingetrokken sleutel faalt binnen die tijd, en risicovolle stappen falen meteen via
    introspectie.
11. **Verhuizen houdt de migratiebelofte.** Een dienst krijgt MVD-bewijzen naast zijn eigen
    tokens. Elk bestaand agenttoken wordt één keer aan zijn rol en entiteit gekoppeld (ADR 0003
    besluit 13); pas na akkoord van de beheerder gaat het oude token uit, dienst voor dienst.
12. **Sleutels en versleuteling.** Dezelfde sleutels en regels als ADR 0005 besluit 10: nu
    Ed25519, ML-DSA ernaast zodra JOSE daarover besloten heeft; agentsleutels voor DPoP worden
    op de machine gemaakt en verlaten die nooit.

## Wat deze ADR nog niet beslist

- Agents of diensten buiten de estate (agents van anderen, andere estates). Dat vraagt
  federatie en een eigen ontwerp.
- Ketens van delegatie langer dan één stap (agent A als rol X vraagt agent B, die C vraagt).
- Welke diensten eerst gaan; voorstel: de hub, omdat het verkeer tussen agents daar loopt.

## Gevolgen

- Een agent heeft één sleutel (zijn MVD-koppeling) in plaats van één per dienst; een rol naar
  een andere aanbieder verhuizen of beëindigen is één wijziging in MVD die elke dienst volgt.
- Diensten hebben een kleine controle nodig: de sleutelset van MVD ophalen, een token
  controleren, en voor risicovolle stappen introspectie. MVD levert daarvoor een korte
  bibliotheek en een recept.
- MVD wordt een afhankelijkheid voor de toegang van agents tot andere diensten. Bestaande
  tokens werken hooguit 5 minuten als MVD plat ligt; risicovolle stappen stoppen. De nooddeur
  van ADR 0005 besluit 9 is voor mensen, niet voor agents.
- Elk bewijs wordt bij uitgifte gelogd, zodat de audit laat zien welke entiteit, als welke rol,
  wanneer welke dienst wilde bereiken.

## Bouwvolgorde

1. `core`: tokenruil op het tokenadres, `at+jwt`-toegangstokens met rol, actor en ontvanger,
   rollen als ontvanger, audit. Codex-review (beveiliging).
2. `core`: introspectie voor geregistreerde diensten. Codex-review.
3. Een kleine controlebibliotheek en recept; de hub als eerste vertrouwende partij (in de
   hubrepository, naast de eigen tokens).
4. DPoP voor agents die we zelf draaien, te beginnen met `mvd-agent`.
5. Identiteitskaarten per rol en de geverifieerde afzender in de hub en MVD.
6. Bestaande agenttokens gekoppeld en uitgezet, dienst voor dienst, na akkoord van de
   beheerder.
