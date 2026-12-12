# 06 Interface and house style

[Back to the design index](README.md)

LED uses the MegaVibe design system and follows the interface decisions made in VibeSynergy in November and December 2026. Where LED needs something the design system does not have yet, it is added there, not in LED.

## The shell

One shell for the whole product. The separate shells of Laddy and Secrets Service go.

- **Domains, not fixed homes.** LED is organised in domains: Reception in front, then Infrastructure, AI, Studio, Security and privacy, Knowledge and records, Memory, House, and Lounge. The division, the words and the tabs per domain are in [11 Domains and modules](11-domains.md). On a wide screen the domains are the top bar. On a phone the bottom bar holds Reception, three pinned domains and "All", with icon and name, as in VibeSynergy. No hamburger for the main destinations.
- Each domain has at most five tabs in one row.

- **Header**: the LED mark, search, the bell ("Waiting for you", with a count), the Concierge button, and More. On a phone the header is one row with the mark, search (as an icon that opens the search field), the bell, the Concierge button and More.
- **Fit is tested, not assumed.** Domain names in the bar are one short word in both languages (Receptie, Infra, AI, Studio, Beveiliging, Kennis, Geheugen, Huis, Lounge). Tab labels are at most 14 characters in either language. The tab row is checked at 320 pixels wide in Dutch and English in the browser tests; if a row cannot fit, it scrolls sideways with the active tab in view and a visible cue that there is more, and never wraps to two rows.
- **One thing, one page.** Every resource, incident, agent, task, route, domain, certificate and secret entry has exactly one page with one address. Domains and tabs are views that link to those pages; they never hold a second copy with different details. A route's page links to its service and certificate; the Estate network tab lists routes and links to the same pages. There is **one Activity** (in Reception) with filters; "History" on a route or "Activity" on a vault folder is a link to that view with the filter set.
- **More**: Access (people, passkeys, tokens, the weekly review), Audit, Settings (Appearance, Language, Notifications, Concierge, Adapters, Backup and restore, About).
- Tabs are page links with `aria-current`, not a tab widget. Addresses are stable and can be shared and bookmarked. A domain opens on the tab used last, as in VibeSynergy; a link to a specific address always wins over the remembered tab, and Reception always opens on Now.
- Theme and language live in Settings → Appearance, not in the header.
- A module that is switched off does not show its pages. A module that is down shows them with a plain "not available" state.

## Page patterns

- **Reception → Now** answers three questions in this order: does anything need me, is anything wrong, what happened. When all is calm it says so in one line and shows the time of the last complete check.
- **Status is never colour alone.** Every status has a word, an icon and a colour. Cards carry the status on their edge. The vocabulary is fixed in both languages: Healthy / Gezond, Degraded / Verminderd, Failed / Storing, Unknown / Onbekend, Stale / Verouderd.
- **Unknown is neutral, with a one-line reason.** A card without data stays in place and says why.
- **Freshness is visible.** Each card shows "Updated 10:42". Each page has one "Updated · Refresh" control. Stale items say since when.
- **Long overviews are folded by default** into named groups, with counts on the closed groups. Problems are never inside a closed group without the group showing it. In lists that are read one item at a time, one group is open at a time, as in VibeSynergy. Where people compare (resources, routes, tokens), the view is a table with sorting and filters instead, and "open all" is offered.
- **One primary action per screen.** Dangerous actions are never the primary one.
- **Preview before change.** Every change shows what will happen in plain words, then the diff for those who want it, then Apply. After applying: what was done, and Undo where it exists.
- **Missing numbers are "—".** Never 0.
- **Tables** have a sticky header on wide screens and become stacked cards on a phone. Every chart has a data table behind it, direct labels, and gaps shown as gaps.
- **Errors** appear as a linked summary at the top and next to the field. An error says what happened and what to do next.
- **Empty states** explain what the page is for and offer the one useful next step. This is where a mascot may appear.
- **A new token** is shown once: a copy button, the plain statement "This is the only time you will see this token", and it is cleared from the page on leaving. **A stored secret** is different and worded differently: "Show" asks for a passkey confirmation, the value appears with a visible countdown, can be shown again later, and is cleared when the countdown ends or the page is left. The two are never styled alike.
- **Search** covers resources, incidents, tasks, threads, routes and settings, filtered by what the person may see. Keyboard: `/` focuses search; all functions work without a mouse.

## Wording

- Advice first, in plain language, with as few caveats as honesty allows. A safety warning is never shortened away. Numbers are turned into meaning ("disk is nearly full: 91 percent, about 12 days left at this rate").
- Evidence, raw values and logs sit in a closed section underneath.
- Words for users, not for builders: "route", not "reverse proxy handler"; "needs you", not "pending human-in-the-loop".
- English and Dutch ship together. Dutch is written as Dutch, not translated word for word. Dates as d-m-yyyy, 24-hour time.
- The product says "Concierge" and "agent". Model and provider names appear where they are the subject (Models and providers), not in running interface text.

## Themes

Today the family has three looks that do not meet: the interface tokens (a sage page with a teal action colour), VibeSynergy's brand (navy with a cyan-to-violet gradient, "dark first"), and the tools' artwork (phosphor green on near-black, one piece with orange).

Proposal:

- **Keep the house base** (type, spacing, radii, component shapes, semantic message colours) for every MegaVibe product. That is what makes them a family.
- **Add one palette, `led`**, to the design system:
  - dark: a deep green-black page, slightly lighter surfaces, soft off-white text, the phosphor green of the artwork as accent for icons, large text and focus, a calmer green for buttons so text on them passes contrast, and the orange of the hotel sign reserved for "needs attention";
  - light: a warm paper page, the same greens darkened to pass contrast, the same orange.
- **Follow the device** for light or dark, with a manual choice in Settings. Both are complete; neither is the lesser one.
- **Domain accents**: each domain has a small accent used only for its icon and the active tab marker. Status colours are separate and never reused as accents.
- The bright artwork green and VibeSynergy's gradient follow the same rule: for marks, icons and display text only. Never for status, body text or button backgrounds.
- All combinations pass WCAG 2.2 AA in the design system's contrast tests before they are used.

### Seen on screens

On 5 December 2026 the `led` palette of the design system's proposal was put on a sample Reception page with made-up data: light and dark, at 390 and 1440 pixels wide. The token contrast tests pass. The direction holds: calm, readable, one family. Five points to settle in the design system before LED vendors it:

1. **Dark buttons are too loud.** The bright accent green is also the button colour in dark. The rule above asks for a calmer green for buttons; the palette must follow it.
2. **"Needs attention" and "Degraded" are the same colour.** The palette needs an attention token of its own, apart from the status colour for warnings.
3. **The orange is brown in light.** To pass contrast it was darkened until it no longer reads as the hotel sign's orange. Use it as an edge and icon colour on a tinted ground, with dark text.
4. **Cards barely stand apart**, in both themes: the card border in light and the step between page and surface in dark need more difference.
5. **Unknown and Stale look alike** apart from word and icon. A dashed edge for Stale worked on the sample and becomes part of the status card.

Missing in the design system and therefore improvised on the sample, as already listed under the additions below: icons in the destination bar, the status card, the needs-you item, the metric tile, the phone layout of tables, the module accents and an LED mark.

## Artwork

The family story writes itself: **Luxor is a hotel, and the staff run it.**

| Figure | Role in the hotel | Module |
|---|---|---|
| Hotel Luxor | The building, at night, sign lit | LED itself: the mark, the sign-in page, the favicon (the sign) |
| The robot concierge | At the desk | Concierge and Reception |
| Laddy | The doorman with wrench and cable | Routes |
| The secret agent with the keys | Keeper of the safe | Vault, and the Security and privacy domain |
| The switchboard operator | Connects the calls | The Hub, and the AI domain |
| (new) the caretaker with a clipboard | Walks the rounds | Infrastructure |
| (new) the architect at a drawing table | Designs the next wing | Studio |
| (new) the archivist | Keeps the books | Knowledge and records |
| (new) the archivist at a card index | Keeps what is known | Memory |
| (new) the housekeeper with a ring of keys | Keeps the rooms | House |
| (new) the guest in the lounge | Reads the paper | Lounge |

Rules, to be added to the design system as "Phosphor pixel":

- One style: outline pixel figures in phosphor green on near-black, scanlines and corner brackets, one spot colour (orange) at most. The hotel is redrawn in this outline style so it sits with the others; the current filled version can stay as README art.
- Each figure exists as: full figure, head icon, and a small mark that still reads at 16 pixels. Light-theme versions are drawn, not inverted.
- Delivered as SVG or optimised images in fixed sizes, plus favicon, app icons and a maskable icon made by one script. No megabyte images in the interface.
- Where figures appear: sign-in, first-run, empty states, error pages, the About page, the module's header mark. Never inside data views, never to carry a status, never animated in a way that distracts.
- Every figure has alternative text in both languages, and a note of its origin and rights.

## Accessibility

WCAG 2.2 AA as a tested requirement, not a wish: 44-pixel controls (24 in dense tables), a 3-pixel focus ring, a skip link, route changes announced, content not hidden under sticky bars, reduced-motion respected, the whole product usable by keyboard and at 320 pixels wide. Each release runs an automated accessibility pass in a real browser on the main pages in both themes and both languages, plus a manual keyboard round.

## Additions to the design system

Proposed in the design-system repository as a companion to this design:

1. **Releases**: version tags, release notes, a script that vendors a release into a product and records the version, and a check that fails when a vendored copy has drifted.
2. **The `led` palette** and the module-accent tokens, with contrast tests.
3. **The compact shell with the five-destination bottom bar** as VibeSynergy built it, moved into the design system so every product gets it.
4. **Dashboard components**: status card with edge and freshness, incident row, needs-you item, approval card, metric tile with trend, resource table with phone layout, dependency list, empty state with figure slot.
5. **Conversation components**: chat panel, message, source link chip, action card, streaming and stopped states.
6. **Secret and token pattern**: shown-once field, reveal with countdown, copy and clear.
7. **Shared words**: the status vocabulary and common actions in both languages, as part of the string catalogue.
8. **Artwork guide**: the "Phosphor pixel" rules above.
9. A browser-based accessibility test for the example page.

The design system's own notes and the estate handbook currently disagree on the default palette's name and on how palettes are selected; that is corrected in the same change.
