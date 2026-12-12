# 17 Modules and the module contract (11 December 2026)

Status: decided by the maintainer on 11 December 2026. Nothing here is built yet. This page updates [03 Modules](03-modules.md) and [01 Architecture](01-architecture.md) where they differ.

## The decision

LED is built **modular from the start**, not as one large application. A light umbrella comes first. Every part plugs into it through one fixed contract, so that a new part fits without changes to the umbrella.

## The parts

| Part | Role | Notes |
|---|---|---|
| **Concierge** | the heart of LED | onboarding of new agents, handing out access, explaining and steering the estate |
| **Hub** | the nervous system | sign-in (passkeys), messages, events, tasks, the handbook. It takes over the **secure inbox** and gets **file sharing** |
| **Secrets Service** | the vault | secrets per folder and per agent |
| **Laddy** | the routes | proxy routes, and with them the list of which module lives where |
| **LED-agent** | one service per machine | modules: **Argos** (watching and checks; the former "estate peers" checks move in here) and **Aria** (the shell tunnel for agents, no interface; configuration may later live in LED) |
| **Sona** | later | profile and interests |
| **Umbrella** | the shell | one start page that reaches every part; the pixel style of LED; Concierge grows into it |

Because sign-in, messages, events and the handbook all go through the hub, the hub must be the most reliable part. It gets backups, monitoring and its own server.

## The module contract

Every part (module) offers the same four things:

1. **Manifest** at `/.well-known/led-module.json`:
   - name, icon and version;
   - where its screen is and its menu items;
   - its API base and an OpenAPI description;
   - its health endpoint;
   - the scopes it needs.

   The umbrella reads the manifests and builds its menu from them. A new module shows up by itself.
2. **Health** in one shared status format (`ok`, `warning` or `down`, with a short reason and a time), so that the umbrella and Argos read every module the same way.
3. **One sign-in**: a person signs in once with a passkey at the hub, later through Concierge. Every module accepts that sign-in and the tokens issued for it; no module has its own password.
4. **Events through the hub**: modules tell each other things through hub events, not through direct calls to each other's internals.

The registry of modules comes from Laddy's routes: a route marked as an LED module is looked up for its manifest.

## Rules for every module

- One subdomain per service, never a bare port.
- Every screen gets a sign-in before it is reachable from outside.
- A module keeps working on its own when the umbrella is down; the umbrella only connects.

## Order of work

These follow the current priorities: first the most urgent work on the other apps, then these, in this order:

1. Move the hub to its own server, with backups and monitoring.
2. Write the module contract as a schema with an example manifest, plus a test kit.
3. Build the light umbrella: a start page that reads manifests.
4. Give the existing parts (hub, Secrets Service, Laddy, Argos) a manifest and health.
5. Add the secure inbox and file sharing to the hub.
6. Move the estate-peers checks into the LED-agent.
7. Build Aria in the LED-agent.
8. Grow Concierge in the umbrella.
