# Plan: de productie-installatie

[English](production.md)

Status: voorstel. MVD draait nu als testinstallatie op een privémachine, alleen bereikbaar
over het privénetwerk. Dit plan zet MVD op de productieserver en maakt het bereikbaar vanaf
internet, zodat de diensten die van buiten bereikbaar moeten zijn kunnen verhuizen (bewaking
die niet vanaf een thuislijn mag meten, OAuth voor MCP-clients, webhooks, later de hub).
Namen zijn verzonnen: `test-host`, `prod-host`, `mvd.example.test`. De Engelse versie is
leidend bij verschil.

## Waarom nu

- Bewaking moet vanaf de productieserver meten, niet vanaf een thuisverbinding: valt de
  thuislijn weg, dan faalt elke controle en kan er geen melding meer uit. De Argos-overstap
  ([bewaking](../domains/monitoring.md#migrating-a-running-argos)) wacht op deze installatie.
- AI-diensten buiten het privénetwerk (MCP via OAuth, ADR 0003) kunnen de testinstallatie
  niet bereiken.

## Besluiten

1. **Waar.** Op `prod-host`, de productieserver, als eigen systeemgebruiker met een eigen
   datamap, achter de bestaande reverse proxy van die server. Eén installatie: één portaal,
   één inlog.
2. **Het adres blijft hetzelfde.** `mvd.example.test` gaat van het privéadres van `test-host`
   naar de publieke ingang van `prod-host`. Passkeys horen bij de hostnaam, dus elke passkey
   blijft werken; niemand hoeft opnieuw te registreren.
3. **De kluis.** Optie A (voorstel): de kluis gaat mee, nog steeds een eigen versleuteld
   bestand met een eigen hoofdsleutel; de sleutel komt binnen als versleutelde
   systemd-credential en staat nooit naast de data. Optie B: de kluis blijft op `test-host`
   als kleine losse installatie, alleen bereikbaar over het privénetwerk. B houdt geheimen
   van een machine die aan internet hangt, maar geeft een tweede installatie, een tweede
   inlogpad en een afhankelijkheid tussen twee machines. De beheerder kiest; tot dan verhuist
   er niets van de kluis.
4. **Publieke en private delen.** De inlogpagina, de OAuth- en OIDC-eindpunten, `/mcp` en het
   forward-auth-eindpunt zijn publiek (die hebben clients van buiten nodig). Al het andere
   vraagt nog steeds een sessie of een token, zoals nu. De beheerkant kan daarnaast per regio
   worden beperkt in de firewall van de server (de geo-blokkade van de estate, P2), nooit met
   een tweede inlog.
5. **Testinstallatie.** Na de overstap bedient de testinstallatie het oude adres niet meer en
   wordt ze weer de plek om upgrades te oefenen, alleen met verzonnen gegevens.

## Beveiligingsbasis (publieke laag)

- TLS aan de ingang met de post-quantum hybride sleuteluitwisseling (regel 3f), HSTS, de
  beveiligingskoppen die MVD al stuurt, geen maplijsten, grenzen aan de grootte van verzoeken.
- Alleen passkeys voor mensen; tokens voor diensten, zoals nu. Eenmalige inloglinks blijven
  alleen voor de beheerder (`mvd link` op de server).
- De dienst draait zonder rechten met systemd-afscherming (geen nieuwe rechten, eigen tmp,
  afgeschermde home en systeem, alleen schrijven in de eigen datamap).
- Snelheidsgrenzen op de publieke eindpunten in de proxy; mislukte inlogs en tokengebruik
  blijven in het auditlog.
- Een geheimenscan en de privacycontrole blijven groen; de installatiebestanden staan in de
  operations-repository, niet hier.

## Stappen

1. **`prod-host` klaarzetten.** Systeemgebruiker, datamap (0700), unitbestand met afscherming,
   proxysite voor `mvd.example.test` naar de loopbackpoort, nog niet in DNS. Installeer de
   release die de testinstallatie draait, vanaf een vastgepinde commit.
2. **Oefenen.** Kopieer de datamap van de testinstallatie (en bij optie A het kluisbestand)
   onder een tijdelijke naam naar `prod-host`; start die op een andere loopbackpoort; controleer
   met een token: `/api/core/me`, de rollen, de kluislijst (optie A), de auditketen
   (`mvd audit verify`). Kopieer haar op dezelfde manier terug (de terugvalroute) en meet beide.
   Verwijder de tijdelijke kopieën.
3. **Bevriezen en kopiëren.** Meld een kort venster. Stop de testinstallatie (schrijfstop),
   maak een consistente kopie (SQLite-back-up-API, geen bestandskopie van een draaiende
   database), zet die op `prod-host`, start productie.
4. **Adres omzetten.** Laat `mvd.example.test` naar de publieke ingang wijzen. Controleer
   inloggen met een passkey, het MCP-eindpunt vanaf een client buiten, en forward-auth voor
   elke dienst met eenmalige aanmelding (hun proxy's wijzen nu naar de nieuwe oorsprong; cookie
   en callback blijven gelijk omdat de hostnaam gelijk blijft).
5. **Clients.** Alles wat de testinstallatie over het privénetwerk aanriep (kluisclients van
   de compatibiliteits-API, feeds) krijgt het nieuwe adres. Bij optie B veranderen de
   kluisclients niet.
6. **Bewaking.** Daarna volgt de Argos-overstap op productie zoals in het bewakingsplan staat.

## Back-ups en bewaking

- Elke nacht een back-up van de datamap (en het kluisbestand, zonder sleutel) in de
  back-upketen van de estate; een hersteltest op de testinstallatie vóór de overstap.
- Het gezondheidseindpunt van MVD zelf wordt van buiten de server bewaakt, zodat een dode MVD
  opvalt, ook al doet MVD zelf de bewaking.

## Terugval

Terugvallen is de overstap andersom, zodat er geen gegevens uit het venster verloren gaan:
stop productie (schrijfstop), maak met de SQLite-back-up-API een consistente kopie van de
datamap (en bij optie A het kluisbestand), zet die op `test-host` met dezelfde release, start
die en laat het adres terugwijzen. Passkeys, tokens, rechten, kluisitems en storingen die in
productie zijn gemaakt gaan mee, omdat de hele database meegaat; het auditlog alleen kan ze
niet herstellen. De oefening in stap 2 draait deze kopie terug ook één keer en meet de tijd.

Alleen als de gegevens van productie helemaal niet te lezen zijn, start de testinstallatie
vanaf haar kopie van de schrijfstop; alles wat in productie tijdens het venster is gemaakt, is
dan weg en wordt voor de beheerder opgesomd uit de laatste nachtelijke back-up. Het venster is
14 dagen; daarna wordt de bevroren kopie op de testinstallatie verwijderd.
