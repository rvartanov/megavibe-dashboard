# Plan: de productie-installatie

[English](production.md)

Status: aangenomen en uitgevoerd op 19-12-2026. Een latere verhuizing naar de thuisserver
staat in [een eigen plan](home-server.nl.md). MVD draait nu als testinstallatie op een privémachine, alleen bereikbaar
over het privénetwerk. Dit plan zet MVD op de productieserver, nog steeds alleen bereikbaar
over het privénetwerk (keuze van de beheerder, 19-12-2026), zodat de bewaking vanaf de
productieserver meet en niet vanaf een thuislijn.
Namen zijn verzonnen: `test-host`, `prod-host`, `mvd.example.test`. De Engelse versie is
leidend bij verschil.

## Waarom nu

- Bewaking moet vanaf de productieserver meten, niet vanaf een thuisverbinding: valt de
  thuislijn weg, dan faalt elke controle en kan er geen melding meer uit. De Argos-overstap
  ([bewaking](argos.nl.md)) wacht op deze installatie.
- Wat nog een publieke ingang nodig heeft (AI-diensten buiten het privénetwerk via MCP met
  OAuth, webhooks, de hub) valt buiten dit plan en krijgt later een eigen besluit.

## Besluiten

1. **Waar.** Op `prod-host`, de productieserver, als eigen systeemgebruiker met een eigen
   datamap, achter de reverse proxy van die server, alleen op het privénetwerkadres. Eén installatie: één portaal,
   één inlog.
2. **Het adres blijft hetzelfde.** `mvd.example.test` gaat van het privéadres van `test-host`
   naar het privénetwerkadres van `prod-host`. Passkeys horen bij de hostnaam, dus elke passkey
   blijft werken; niemand hoeft opnieuw te registreren.
3. **De kluis gaat mee** (keuze van de beheerder, 19-12-2026). Ze blijft een eigen versleuteld
   bestand met een eigen hoofdsleutel; de sleutel komt binnen als versleutelde
   systemd-credential en staat nooit naast de data. Een losse kluisinstallatie op de
   privémachine is overwogen en afgevallen: een tweede installatie, een tweede inlogpad en een
   afhankelijkheid tussen twee machines.
4. **Geen publieke ingang** (keuze van de beheerder, 19-12-2026). De proxy bedient MVD alleen
   op de privénetwerk-interface van de server; de publieke interface antwoordt niet voor die
   naam, en de firewall houdt de loopbackpoort dicht. Elk verzoek vraagt nog steeds een sessie
   of een token, zoals nu. Later een publieke ingang openen is een apart besluit.
5. **Testinstallatie.** Na de overstap bedient de testinstallatie het oude adres niet meer en
   wordt ze weer de plek om upgrades te oefenen, alleen met verzonnen gegevens.

## Beveiligingsbasis (interne laag)

- TLS in de proxy met de post-quantum hybride sleuteluitwisseling (regel 3f), HSTS, de
  beveiligingskoppen die MVD al stuurt, geen maplijsten, grenzen aan de grootte van verzoeken.
- Mensen loggen in met een passkey, of een wachtwoord met tweede stap (ADR 0010); tokens voor
  diensten, zoals nu. Eenmalige inloglinks komen van `mvd link` op de server of, naar een
  bevestigd mailadres, van herstel (ADR 0010).
- De dienst draait zonder rechten met systemd-afscherming (geen nieuwe rechten, eigen tmp,
  afgeschermde home en systeem, alleen schrijven in de eigen datamap).
- Snelheidsgrenzen op inloggen, OAuth, `/mcp` en forward-auth in de proxy; mislukte inlogs en tokengebruik
  blijven in het auditlog.
- Een geheimenscan en de privacycontrole blijven groen; de installatiebestanden staan in de
  operations-repository, niet hier.

## Stappen

1. **`prod-host` klaarzetten.** Systeemgebruiker, datamap (0700), unitbestand met afscherming,
   proxysite voor `mvd.example.test` naar de loopbackpoort, nog niet in DNS. Installeer de
   release die de testinstallatie draait, vanaf een vastgepinde commit.
2. **Oefenen.** Kopieer de datamap van de testinstallatie (en het kluisbestand)
   onder een tijdelijke naam naar `prod-host`; start die op een andere loopbackpoort; controleer
   met een token: `/api/core/me`, de rollen, de kluislijst, de auditketen
   (`mvd audit verify`). Kopieer haar op dezelfde manier terug (de terugvalroute) en meet beide.
   Verwijder de tijdelijke kopieën.
3. **Bevriezen en kopiëren.** Meld een kort venster. Stop de testinstallatie (schrijfstop),
   maak een consistente kopie (SQLite-back-up-API, geen bestandskopie van een draaiende
   database), zet die op `prod-host`, start productie.
4. **Adres omzetten.** Laat `mvd.example.test` naar het privénetwerkadres van `prod-host`
   wijzen en controleer van buiten het privénetwerk dat het niet antwoordt. Controleer
   inloggen met een passkey, het MCP-eindpunt vanaf een client op het privénetwerk, en
   forward-auth voor
   elke dienst met eenmalige aanmelding (hun proxy's wijzen nu naar de nieuwe oorsprong; cookie
   en callback blijven gelijk omdat de hostnaam gelijk blijft).
5. **Clients.** Alles wat de testinstallatie over het privénetwerk aanriep (kluisclients van
   de compatibiliteits-API, feeds) krijgt het nieuwe adres.
6. **Bewaking.** Daarna volgt de Argos-overstap op productie zoals in [het plan](argos.nl.md) staat.

## Back-ups en bewaking

- Elke nacht een back-up van de datamap (en het kluisbestand, zonder sleutel) in de
  back-upketen van de estate; een hersteltest op de testinstallatie vóór de overstap.
- Het gezondheidseindpunt van MVD zelf wordt vanaf een andere machine op het privénetwerk bewaakt, zodat een dode MVD
  opvalt, ook al doet MVD zelf de bewaking.

## Terugval

Terugvallen is de overstap andersom, zodat er geen gegevens uit het venster verloren gaan:
stop productie (schrijfstop), maak met de SQLite-back-up-API een consistente kopie van de
datamap (en het kluisbestand), zet die op `test-host` met dezelfde release, start
die en laat het adres terugwijzen. Passkeys, tokens, rechten, kluisitems en storingen die in
productie zijn gemaakt gaan mee, omdat de hele database meegaat; het auditlog alleen kan ze
niet herstellen. De oefening in stap 2 draait deze kopie terug ook één keer en meet de tijd.

Alleen als de gegevens van productie helemaal niet te lezen zijn, start de testinstallatie
vanaf haar kopie van de schrijfstop; alles wat in productie tijdens het venster is gemaakt, is
dan weg en wordt voor de beheerder opgesomd uit de laatste nachtelijke back-up. Het venster is
14 dagen; daarna wordt de bevroren kopie op de testinstallatie verwijderd.
