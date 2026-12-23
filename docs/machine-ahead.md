# Install without a warning

MVD opens a case when something new runs on a machine: a service, a timer, a container or an
open port ([how that works](domains/system.md#what-runs-on-a-machine)). If you install it
yourself, say so first. Nederlands: [machine-ahead.nl.md](machine-ahead.nl.md).

You need the right `system.inventory.expect` on that machine, the same as for "This belongs here".

1. Say what will come, with the tool `machine_expect` or over HTTP
   (`POST /api/system/machines/server-a/expected`, without `machine`):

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

2. Install it within a day. What comes in that time gives no case and belongs there from then on.
3. Anything you did not name still gives a case. Look at it: you may have forgotten a name, or
   something came along that you did not want.

Good to know:

- Only exact names, at most 10 per machine at the same time. A service ends in `.service`, a
  timer in `.timer`. A port that a program picks by chance (32768 and up) counts per program:
  `example (32768+)`.
- Not there within a day? Then the announcement ends, and the name gives a case when it comes.
  Saying it again gives it another day.
- A new kind of error in the logs cannot be said ahead.
- `waiting` in the answer is how many names still have to come. The machine page and
  `machine_details` (`ahead`) list them; the audit log keeps the names and who said them.
