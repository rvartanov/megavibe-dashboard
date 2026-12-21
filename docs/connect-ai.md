# Connecting an AI service

An AI service (a chat app, an agent platform) reaches MVD through the MCP server at `/mcp`.
It acts as a role: it can do exactly what that role may do (ADR 0003 decision 9).

## With your own sign-in (OAuth)

This is the normal way. Add MVD's address (`https://<mvd address>/mcp`) as a connector in the
AI service. The service sends you to MVD, where you sign in with your passkey and choose what
the connection gets:

- **An existing role**: the service fills that role.
- **Separate rights**: you tick the actions the service may do and how (freely, reported
  afterwards, or only after your approval each time). MVD makes a role for this connection
  alone, named after it, with exactly those rights, and the service fills it. You can change
  that role later under Roles. You can only give rights you hold yourself.

The service then gets an access key for 15 minutes at a time and renews it itself for the
number of days you chose. Ending the assignment under Roles ends the connection at once.

## A public entrance for agents, a private consent page

When MVD itself is private (for example only on a tailnet) but AI services on the internet
must reach `/mcp`, give MVD both addresses and say where people decide:

```
mvd serve --origin https://mvd.example.test --origin https://agents.example.test \
  --consent-origin https://mvd.example.test
```

On the public address the proxy opens only what a client needs:

- `/mcp`
- `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`
- `/.well-known/oauth-authorization-server`
- `/oauth/authorize`, `/oauth/token`, `/oauth/register`, `/oauth/revoke`

`/oauth/authorize` sends the browser on to the consent page on the `--consent-origin`
address, where your passkey works; the request keeps the public address as its issuer, so
the codes and tokens are valid there and only there.

## Without OAuth

A service that cannot do OAuth gets a role token or a secret MCP address, made on the Roles
page (shown once). Prefer OAuth: nothing long-lived has to be copied.
