# Standing orders / Vaste opdrachten

A role that acts for you (for example an operations agent) normally needs your approval for
every change to roles and grants: those actions are decided by a person. A **standing order**
lets that role make such changes at once, for you, and lists each change for you afterwards.

## Give one

Approvals page (`#/approvals`), section *Standing orders*, in a fresh passkey session: pick the
role, what it may do for you (change roles and assignments, change grants) and for how many
days (at most 90). A new order to the same role replaces the earlier one. End it at any time.

You can only order what you may do yourself without approval, and never to a role you fill.

## How the agent uses it

The agent calls the normal API with its own role token and the header `MVD-For: <your name>`.
It then acts as you, for the ordered actions only:

- with your rights as they are now; if you lose one, the order stops working;
- each change in mode `report`: it runs at once and is listed under reports;
- never on itself: no role or grant for the acting agent, no role it fills, no group it is in;
- no new agents, tokens, proposals or decisions;
- only the role, assignment and grant routes (and the reads to find them): any other route with the header is refused, so none of your own shortcuts (your tokens, sessions, standing orders) are reachable.

Without an order, or for anything else, the header is refused with `403`
(`detail.code = no_standing_order`).

---

Een **vaste opdracht** laat een rol die voor je werkt wijzigingen in rollen en rechten meteen
voor je doen, zonder elke keer goedkeuring; je ziet achteraf elke wijziging. Je geeft hem op
de pagina Goedkeuringen in een verse passkey-sessie (rol, wat, hoeveel dagen, hoogstens 90) en
stopt hem wanneer je wilt. De agent stuurt `MVD-For: <jouw naam>` met het eigen roltoken. Hij
werkt dan met jouw huidige rechten, alleen voor de opgedragen acties, elke wijziging gemeld, en
nooit aan zichzelf, aan een rol die hij vervult of een groep waarin hij zit.
