# Installeren zonder waarschuwing

MVD opent een zaak als er iets nieuws op een machine draait: een dienst, een timer, een container
of een open poort ([zo werkt dat](domains/system.md#what-runs-on-a-machine)). Installeer je het
zelf, meld het dan eerst. English: [machine-ahead.md](machine-ahead.md).

Je hebt het recht `system.inventory.expect` op die machine nodig, net als voor "Dit hoort hier".

1. Meld wat er komt, met de tool `machine_expect` of via HTTP
   (`POST /api/system/machines/server-a/expected`, zonder `machine`):

   ```json
   {
     "machine": "server-a",
     "ahead": true,
     "items": [
       {"kind": "service", "name": "example.service"},
       {"kind": "timer", "name": "example.timer"},
       {"kind": "container", "name": "example-db"},
       {"kind": "port", "name": "8080"}
     ]
   }
   ```

2. Installeer het binnen een dag. Wat in die tijd komt geeft geen zaak en hoort er vanaf dan bij.
3. Wat je niet hebt genoemd geeft nog steeds een zaak. Kijk ernaar: misschien vergat je een naam,
   of er kwam iets mee dat je niet wilde.

Goed om te weten:

- Alleen precieze namen, hoogstens 10 per machine tegelijk. Een dienst eindigt op `.service`, een
  timer op `.timer`. Een poort die een programma toevallig kiest (32768 en hoger) telt per
  programma: `example (32768+)`.
- Niet binnen een dag gekomen? Dan vervalt de melding, en geeft de naam een zaak als hij komt.
  Opnieuw melden geeft weer een dag.
- Een nieuwe soort fout in de logs kun je niet vooraf melden.
- `waiting` in het antwoord is hoeveel namen nog moeten komen. De machinepagina en
  `machine_details` (`ahead`) tonen ze; het auditlog bewaart de namen en wie ze meldde.
