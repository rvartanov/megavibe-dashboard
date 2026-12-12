# 09 Journeys and acceptance

[Back to the design index](README.md)

The design is right only if these journeys work for a real person on a phone. Each one is a test: scripted in the browser tests where it can be, walked by hand before each release where it cannot. All are run in English and Dutch, at 320 pixels wide and on a desktop, in light and dark.

## First run

1. Install with one command on a clean machine. The installer says what it will create (users, units, the private front) and asks before it does.
2. The machine prints a one-time setup code and the private address.
3. Open the address. The Hotel Luxor sign-in page asks for the setup code, then a name, a password and a passkey. It offers to add a second passkey and shows the recovery codes once.
4. LED opens on Reception with the first-run guide: three steps, each skippable. **See your machine** (the host and systemd collectors are on by default and already reporting), **Add what matters** (pick services from what was found, or add one by hand), **Get told** (a notification channel and the outside heartbeat).
5. Within ten minutes of the install command the owner sees real facts about their own machine, with times, and knows how to add more.

Pass: a person who has never seen LED completes it from the guide alone, in under 15 minutes.

## Lost phone, lost passkey

1. The owner cannot sign in. The sign-in page says, in one line, what to do: use a recovery code, or run `led recover` on the machine.
2. With a recovery code or the local command, the owner signs in once, must register a new passkey at once, and sees which sessions were ended.
3. Every notification channel reports that recovery was used.
4. The vault keeps refusing confirmations until the new passkey is enrolled with it, which the owner does from the same screen.

Pass: recovery works without touching the database by hand, and cannot be done from the network alone.

## Daily use

| # | Scenario | Passes when |
|---|---|---|
| 1 | **Morning glance.** Open LED on the phone | Within one screen and without scrolling the owner knows: does anything need me, is anything wrong, when was this last checked. With nothing open, it says so in one line |
| 2 | **Something is wrong.** A service fails | A notification arrives once. Tapping it opens the incident page: what is wrong in plain words, since when, what depends on it, what to do, the runbook link. Two taps from notification to the action or the runbook |
| 3 | **An agent asks.** An agent needs a decision | The bell shows it. The item says who asks, what, and what happens on go or drop. Answering takes one tap and an optional comment. The agent reads the answer through the API |
| 4 | **Find a thing.** "Where does this app run and is it healthy?" | Search finds it by name in either language. Its one page shows status, freshness, host, routes, certificate, backups and owner, with links |
| 5 | **Ask.** "Why was the backup late?" in the chat | The answer starts with the reason, links to the observations with their times, and says what it does not know. With the Concierge off, the same facts are on the resource page |

Later phases add scenarios, each with the same kind of pass line:

| Phase | Scenario |
|---|---|
| Vault | Give an agent a secret for one job: create a grant for one folder for 24 hours in under a minute, see it used, see it end |
| Vault | Show one stored secret on the phone: passkey, value, countdown, gone |
| Routes | Put a local app on the private network: pick it from discovery, preview, apply, open it. Undo it |
| Routes | A certificate will expire: LED says which services it carries and what to do |
| Agents | Hand a task to an agent and get the result back in the same place, with every step visible |
| Agents | An agent misbehaves: disable it in two taps; nothing it holds works a minute later |
| Concierge | Approve a proposal from the chat, see it run, see the outcome in the conversation and in Activity |
| Concierge | Pause everything with one switch |

## Measures

- Time from install command to first real fact on screen.
- Taps from a notification to the action or runbook.
- Share of cards on Reception that carry a time and a source (must be all of them).
- Number of places in the interface where the same object shows different details (must be none).
- Automated accessibility findings on the main pages (must be none).
