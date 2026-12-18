# One sign-in for estate services

MVD is the identity provider for people ([ADR 0005](adr/0005-single-sign-on.md)): a web
service of the estate sends the browser to MVD, the person signs in once (passkey, as for
MVD itself), and the service gets an OpenID Connect ID token. This page covers the first
build step: the service registry, the grant and the OpenID Connect endpoints. Forward
sign-in for services without OpenID Connect and back-channel sign-out come later.

Sign-in for services works on the configured public origins (`mvd serve --origin`), as
passkeys do; without one the endpoints answer 404.

## Register a service

A service is registered by someone with `core.service.manage` (risky: only given by name);
it never registers itself.

```bash
curl -s -X POST https://mvd.example.test/api/core/services \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "svc", "redirect_uris": ["https://svc.example.test/callback"],
       "confidential": true, "logout_uri": "https://svc.example.test/logout"}'
```

- `name`: 1 to 48 lower-case letters, digits, `.`, `_` or `-`; it is the grant scope
  `service:<name>`.
- `redirect_uris`: 1 to 10 exact addresses (https, or http on this computer only); a request
  must name one of them exactly.
- `confidential` (default true): the answer holds `client_secret` once; MVD keeps only its
  SHA-256 digest. A public client (`false`) proves itself with PKCE only.
- `logout_uri`: kept for the back-channel sign-out of a later step.

The answer also holds the `client_id`. Other routes, all audited:

| Route | Action | What |
| --- | --- | --- |
| `GET /api/core/services` | `core.service.read` | list services (never a secret) |
| `POST /api/core/services` | `core.service.manage` | register |
| `POST /api/core/services/<name>/secret` | `core.service.manage` | new secret, shown once; the old one stops working |
| `POST /api/core/services/<name>/disable` | `core.service.manage` | turn off and end every sign-in it holds |

## Who may use a service

Give `core.service.use` with scope `service:<name>` to a person, a group or a role, like any
other right. Without it, MVD sends the service `error=access_denied` and nothing else. Every
sign-in to a service is in the audit log as `core.service.use`. There is no consent screen:
the grant is the consent.

## Endpoints

| Endpoint | What |
| --- | --- |
| `/.well-known/openid-configuration` | discovery |
| `/oidc/authorize` | authorization code with PKCE (`S256`), `scope` with `openid`, `state`, `nonce`, `max_age`, `prompt=none` or `login`; `request` and `request_uri` are refused |
| `/oidc/token` | `authorization_code` and `refresh_token`; `client_secret_basic` or `client_secret_post` for confidential clients, `client_id` only for public ones |
| `/oidc/jwks` | the public signing keys |
| `/oidc/userinfo` | `sub` and `name` for an access token |

- **Codes** work once, within 60 seconds, for the client, redirect address, PKCE verifier and
  nonce they were given with. A code used twice ends the sign-in it gave.
- **ID token**: a JWT signed with Ed25519 (`alg` `EdDSA`). Claims: `iss`, `aud` and `azp`
  (the client id), `sub`, `name`, `iat`, `exp` (one hour), `auth_time`, `nonce`, `amr`
  (`["hwk", "user"]` after a passkey sign-in, `["pwd"]` after a token or sign-in link) and
  `acr` (`mvd:passkey` or `mvd:secret`). No e-mail address.
- **Subject**: pairwise. `sub` is an HMAC of the person with a salt of the service, so it is
  stable for one service and differs between services; it is never the MVD principal id.
- **Access tokens** (for `userinfo`) last one hour. **Refresh tokens** rotate at every use; a
  refresh token used twice ends the sign-in. Renewing works only while the MVD session that
  started the sign-in lives, the service is enabled and the person still holds the grant.
  Renewing does not count as activity in MVD, so an idle MVD session still ends.
- **Not signed in, or a fresh sign-in asked**: the browser goes to the MVD page
  `/#/oidc?request=<id>`, which signs the person in and returns to the service. A browser
  coming from another site does not send MVD's session cookie (it is `SameSite=Strict`), so
  that page is always one step of the way; `prompt=none` therefore answers `login_required`
  when the browser comes straight from the service.
- **`max_age`**: when the passkey sign-in is older (or the session was not started with a
  passkey), MVD asks for the passkey, not the service. A passkey sign-in made after the
  request arrived always counts, so `max_age=0` works.

## Signing keys

The signing key is made on first use and replaced after a year; the key set publishes the
current and the previous key. The private key is stored in the database sealed with
AES-256-GCM under a 32-byte wrapping key in `oidc-wrap.key` next to the database (mode
0600, owner only; a looser file is refused). A database backup alone therefore holds no
usable private key. If the wrapping key file is lost, MVD makes a new signing key;
services pick it up from the key set.
