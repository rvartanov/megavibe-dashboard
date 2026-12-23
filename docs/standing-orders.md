# Standing orders / Vaste opdrachten

A role that acts for you (for example an operations agent) normally needs your approval for
every change to roles and grants: those actions are decided by a person. A **standing order**
lets that role make such changes at once, for you, and lists each change for you afterwards.

## Give one

Approvals page (`#/approvals`), section *Standing orders*, button *Give a standing order*, in a fresh session from a passkey (or password with a second step) sign-in: pick the
agent (in its role), what it may do for you (change roles and assignments, change grants) and for how many
days (at most 90). A new order to the same agent replaces the earlier one. End it at any time.

You can only order what you may do yourself without approval, and never to a role you fill.
You can only order an agent you connected yourself, and while your order is live only you renew its credential.
The order is pinned to the agent you pick: another agent in the same role, connected before or after, never acts on it.

## How the agent uses it

The agent calls the normal API with its own role token and the header `MVD-For: <your name>`.
It then acts as you, for the ordered actions only:

- with your rights as they are now; if you lose one, the order stops working;
- each change in mode `report`: it runs at once and is listed under reports;
- never on itself: no role or grant for the acting agent, no role it fills, no group it is in, and nothing for a principal it created;
- never on you: your own grants stay as they are;
- never what you may only do after an approval;
- no new agents, tokens, proposals or decisions;
- only the role, assignment and grant routes (and the reads to find them): any other route with the header is refused, so none of your own shortcuts (your tokens, sessions, standing orders) are reachable.

What it may change is what you could change yourself: the roles and rights of others,
other agents you connected included (that is the point: "give agent-a the web editor role").
Each such change is reported to you. An order rests on your current state: while you, the
role or your right are switched off it does not work, and it works again when they are back,
within its days. End the order to stop it for good. Someone with access to the server who
renewed the agent's credential before you gave the order also holds that credential: give
orders only to agents whose credential only you hold.

Without an order, or for anything else, the header is refused with `403`
(`detail.code = no_standing_order`). The MCP endpoint does not read the header: there the
agent only acts as itself.

---

Een **vaste opdracht** laat een rol die voor je werkt wijzigingen in rollen en rechten meteen
voor je doen, zonder elke keer goedkeuring; je ziet achteraf elke wijziging. Je geeft hem op
de pagina Goedkeuringen met de knop *Vaste opdracht geven*, in een verse sessie na aanmelden met passkey (of wachtwoord met tweede stap) (agent in zijn rol, wat, hoeveel dagen, hoogstens 90) en
stopt hem wanneer je wilt. De agent stuurt `MVD-For: <jouw naam>` met het eigen roltoken. Hij
werkt dan met jouw huidige rechten, alleen voor de opgedragen acties, elke wijziging gemeld, en
nooit aan zichzelf, aan een rol die hij vervult, een groep waarin hij zit of iets dat hij zelf maakte, en nooit aan jouw eigen rechten. Alleen een agent die je zelf koppelde kan een opdracht krijgen, zolang die loopt vernieuw alleen jij zijn sleutel, en alleen de agent die je kiest werkt ermee, nooit een andere in dezelfde rol.
