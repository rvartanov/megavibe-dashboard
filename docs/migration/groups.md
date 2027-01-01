# Taking out groups that hold rights

[Nederlands](groups.nl.md)

MVD has no groups that hold rights any more: a role does this
([ADR 0028](../adr/0028-who-roles-connections.md) decisions 6 and 20). No page and no command ever
made one, so nearly every installation has none and updates by itself. When a database does have
one, the new version says so, changes nothing and does not start. The version before still
opens that database. A conversation of a group is something else and stays.

MVD does not choose who gets what: a right that disappeared or was given to more people would be
worse than an update that waits. So take the groups out with the version before:

1. Go back to the version before, and keep a list of all rights and the plan:
   `mvd rights list --data DIR --out before.json` and `mvd rights plan --data DIR --out plan.md`. The
   plan names every group with its members, its roles and its rights.
2. Give each member under Who what the group gave: the same role, or the same right with the same place
   and mode. A right of the group that asks first or only reports holds its members back too: give
   it as well, or they become freer. For more than one member a role is easiest. **Whoever has a key, an app or an open
   request that works through a role of the group needs that role directly**, and with an end no later than the
   group has. What did not work any more needs nothing: step 5 closes it for good.
3. Give open tasks of a group another owner, and drop boxes that tell a group other receivers. What you
   leave is without an owner or receiver afterwards.
4. Stop MVD and make a [backup](../backup.md).
5. Save this as `groups.sql` and run it as the user MVD runs as:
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

   `NOT NULL constraint failed: moved.new` means that somebody of step 2 does not have the role yet, or for longer than the
   group had it. Nothing was changed then: start MVD, give the role and begin again at step 4.

   A key or app whose role in the group had ended, or of somebody who had left the group, is revoked, and a
   request like that is closed. Orders to machines and sessions on them keep the role they were asked with, so one that
   came through a group may stop: ask it again.

   Then, only when `sqlite3 DATA/mvd.db ".tables idle"` names that table (a newer database has it):

   ```sql
   DELETE FROM idle WHERE kind = 'role' AND subject NOT IN (SELECT id FROM assignment);
   ```

6. Start the version before once more, make a second list and compare them:
   `mvd rights list --data DIR --out after.json`, `mvd rights compare before.json after.json`. Look at every difference; put the backup back when one is not
   what you want.
7. Update. The database changes, so keep the backup.

The ended roles and the members of the groups leave the database with this. The audit log keeps who did
what with them, and the plan of step 1 is the list of what there was.
