# Groepen met rechten eruit halen

[English](groups.md)

MVD kent geen groepen met rechten meer: een rol doet dit
([ADR 0028](../adr/0028-who-roles-connections.nl.md) besluit 6 en 20). Geen pagina en geen opdracht
maakte er ooit een, dus bijna elke installatie heeft er geen en werkt gewoon bij. Heeft een
database er toch een, dan zegt de nieuwe versie dat, verandert niets en start niet. De versie ervoor
opent die database nog steeds. Een gesprek van een groep is iets anders en blijft.

MVD kiest niet wie wat krijgt: een recht dat verdwijnt of bij meer mensen terechtkomt, is erger dan
een update die wacht. Haal de groepen er dus uit met de versie ervoor:

1. Ga terug naar de versie ervoor, en bewaar een lijst van alle rechten en het plan:
   `mvd rights list --data DIR --out before.json` en `mvd rights plan --data DIR --out plan.md`. Het
   plan noemt elke groep met haar leden, rollen en rechten.
2. Geef elk lid onder Wie wat de groep gaf: dezelfde rol, of hetzelfde recht met dezelfde plek
   en stand. Een recht van de groep dat eerst vraagt of alleen meldt,
   houdt de leden ook tegen: geef het ook, anders worden ze vrijer. Bij meer leden is een rol het makkelijkst. **Wie een sleutel, app of open aanvraag
   heeft die werkt via een rol van de groep, heeft die rol zelf nodig**, met een einde dat niet later is dan dat van de
   groep. Wat al niet meer werkte, heeft niets nodig: stap 5 sluit het voorgoed.
3. Geef open taken van een groep een andere eigenaar, en afgeefbakken die een groep melden andere ontvangers. Wat je
   laat staan, heeft daarna geen eigenaar of ontvanger.
4. Stop MVD en maak een [back-up](../backup.nl.md).
5. Bewaar dit als `groups.sql` en draai het als de gebruiker van MVD:
   `sqlite3 -bail DATA/mvd.db < groups.sql`

   ```sql
   PRAGMA foreign_keys = ON;
   BEGIN IMMEDIATE;
   CREATE TEMP TABLE of_group AS SELECT id FROM assignment WHERE grp IS NOT NULL;
   CREATE TEMP TABLE member AS
     SELECT grp, principal AS who FROM group_member
     UNION SELECT u.umbrella, m.principal FROM umbrella_member u JOIN group_member m ON m.grp = u.grp;
   -- Every role that is not over, and who has it: directly, or through a group.
   CREATE TEMP TABLE lasts AS
     SELECT a.id, a.role, a.ends_at, a.created_at, a.grp IS NULL AS direct,
            COALESCE(a.principal, m.who) AS who
     FROM assignment a LEFT JOIN member m ON m.grp = a.grp
     WHERE a.ended_at IS NULL AND COALESCE(a.principal, m.who) IS NOT NULL
       AND (a.ends_at IS NULL OR ((a.ends_at GLOB '*Z' OR a.ends_at GLOB '*T*[-+][0-9][0-9]:[0-9][0-9]')
         AND julianday(a.ends_at) > julianday('now')));
   -- What still goes on: a key, an app, or a request that is open or approved and not used yet.
   CREATE TEMP TABLE used AS
     SELECT assignment AS old, principal AS who FROM token WHERE revoked_at IS NULL
     UNION SELECT assignment, principal FROM oauth_grant WHERE revoked_at IS NULL
     UNION SELECT assignment, principal FROM approval
       WHERE status IN ('pending', 'approved') AND julianday(expires_at) > julianday('now')
     UNION SELECT assignment, principal FROM proposal
       WHERE status IN ('pending', 'escalated', 'approved')
         AND julianday(expires_at) > julianday('now')
     UNION SELECT decider_assignment, decider FROM proposal
       WHERE status = 'approved' AND julianday(expires_at) > julianday('now');
   -- Where it goes on. An empty "new" stops everything here, and nothing is changed.
   CREATE TEMP TABLE moved (old TEXT, who TEXT, new TEXT NOT NULL, PRIMARY KEY (old, who));
   INSERT INTO moved SELECT g.id, g.who, (
       SELECT d.id FROM lasts d WHERE d.direct AND d.who = g.who AND d.role = g.role
         AND (g.ends_at IS NULL OR julianday(d.ends_at) <= julianday(g.ends_at))
       ORDER BY d.ends_at IS NOT NULL, julianday(d.ends_at) DESC, d.created_at LIMIT 1)
     FROM lasts g JOIN used ON used.old = g.id AND used.who = g.who WHERE NOT g.direct;
   -- What did not work any more never works again.
   UPDATE token SET revoked_at = strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now')
     WHERE revoked_at IS NULL AND assignment IN (SELECT id FROM of_group)
       AND NOT EXISTS (SELECT 1 FROM moved WHERE old = token.assignment AND who = token.principal);
   UPDATE oauth_grant SET revoked_at = strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'), refresh_hash = NULL
     WHERE revoked_at IS NULL AND assignment IN (SELECT id FROM of_group)
       AND NOT EXISTS (SELECT 1 FROM moved WHERE old = oauth_grant.assignment AND who = oauth_grant.principal);
   DELETE FROM oauth_access
     WHERE grant_id IN (SELECT id FROM oauth_grant WHERE revoked_at IS NOT NULL);
   DELETE FROM oauth_old_refresh
     WHERE grant_id IN (SELECT id FROM oauth_grant WHERE revoked_at IS NOT NULL);
   UPDATE approval SET status = 'rejected', decided_by = 'system:mvd', decider = NULL,
       decided_at = strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'), reason = 'withdrawn'
     WHERE status IN ('pending', 'approved') AND assignment IN (SELECT id FROM of_group)
       AND NOT EXISTS (SELECT 1 FROM moved WHERE old = approval.assignment AND who = approval.principal);
   UPDATE proposal SET status = 'rejected', decided_by = 'system:mvd', decider = NULL,
       decider_assignment = NULL, decided_at = strftime('%Y-%m-%dT%H:%M:%f000+00:00', 'now'),
       answer = 'withdrawn'
     WHERE (status IN ('pending', 'escalated', 'approved') AND assignment IN (SELECT id FROM of_group)
       AND NOT EXISTS (SELECT 1 FROM moved WHERE old = proposal.assignment AND who = proposal.principal))
       OR (status = 'approved' AND decider_assignment IN (SELECT id FROM of_group)
       AND NOT EXISTS (SELECT 1 FROM moved WHERE old = proposal.decider_assignment AND who = proposal.decider));
   -- The rest goes on in the role somebody has directly. What is over keeps no role.
   UPDATE token SET assignment = (SELECT new FROM moved WHERE old = token.assignment AND who = token.principal)
     WHERE assignment IN (SELECT id FROM of_group);
   UPDATE oauth_grant SET assignment = (SELECT new FROM moved WHERE old = oauth_grant.assignment AND who = oauth_grant.principal)
     WHERE EXISTS (SELECT new FROM moved WHERE old = oauth_grant.assignment AND who = oauth_grant.principal);
   UPDATE approval SET assignment = (SELECT new FROM moved WHERE old = approval.assignment AND who = approval.principal)
     WHERE assignment IN (SELECT id FROM of_group);
   UPDATE proposal SET assignment = (SELECT new FROM moved WHERE old = proposal.assignment AND who = proposal.principal)
     WHERE assignment IN (SELECT id FROM of_group);
   UPDATE proposal SET decider_assignment =
       (SELECT new FROM moved WHERE old = proposal.decider_assignment AND who = proposal.decider)
     WHERE decider_assignment IN (SELECT id FROM of_group);
   UPDATE task SET owner_kind = NULL, owner = NULL WHERE owner_kind = 'group';
   DELETE FROM dropbox_receiver WHERE kind = 'group';
   DELETE FROM holder_grant WHERE grp IS NOT NULL;
   DELETE FROM given WHERE subject IN (SELECT id FROM of_group);
   DELETE FROM assignment WHERE grp IS NOT NULL;
   DELETE FROM umbrella_member;
   DELETE FROM group_member;
   DELETE FROM principal_group;
   COMMIT;
   ```

   `NOT NULL constraint failed: moved.new` betekent dat iemand uit stap 2 de rol nog niet heeft, of langer dan de
   groep hem had. Er is dan niets veranderd: start MVD, geef de rol en begin opnieuw bij stap 4.

   Een sleutel of app waarvan de rol in de groep was geëindigd, of van iemand die de groep had verlaten, wordt ingetrokken, en
   zo'n aanvraag wordt gesloten. Opdrachten aan machines en sessies erop houden de rol waarmee ze zijn gevraagd, dus wat
   via een groep kwam, kan stoppen: vraag het opnieuw.

   Daarna, alleen als `sqlite3 DATA/mvd.db ".tables idle"` die tabel noemt (een nieuwere database heeft hem):

   ```sql
   DELETE FROM idle WHERE kind = 'role' AND subject NOT IN (SELECT id FROM assignment);
   ```

6. Start de versie ervoor nog één keer, maak een tweede lijst en vergelijk:
   `mvd rights list --data DIR --out after.json`, `mvd rights compare before.json after.json`. Bekijk elk verschil; zet de back-up terug als er een niet is
   wat je wilt.
7. Werk bij. De database verandert, dus houd de back-up.

De geëindigde rollen en de leden van de groepen verdwijnen hiermee uit de database. Het logboek bewaart wie er
wat mee deed, en het plan van stap 1 is de lijst van wat er was.
