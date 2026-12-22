# One sign-in for estate services

MVD is the identity provider for people ([ADR 0005](adr/0005-single-sign-on.md)): a web
service of the estate sends the browser to MVD, the person signs in once (passkey, as for
MVD itself), and the service gets an OpenID Connect ID token. This page covers the first
build steps: the service registry, the grant, the OpenID Connect endpoints and forward
sign-in for services without OpenID Connect. Back-channel sign-out comes later.

Sign-in for services works on the configured public origins (`mvd serve --origin`), as
passkeys do; without one the endpoints answer 404.

## Register a service

A service is registered by someone with `core.service.manage` (risky: only given by name);
it never registers itself. `mvd init` gives it to the first administrator. On a data
directory made before a version added a risky action, the operator gives the first
administrator the missing ones with `mvd init --data <dir> --admin <name> --top-up`
(by name, audited as `operator:cli`, no new token; running it again changes nothing).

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
  and `acr` (see [How the person signed in](#how-the-person-signed-in)). No e-mail address.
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
- **`max_age`**: when the sign-in is older, or was not a strong one (a passkey, or a password
  with a second step), MVD asks for the passkey, not the service. A strong sign-in made after
  the request arrived always counts, so `max_age=0` works. A password with a second step
  satisfies `max_age` too: a service that needs a passkey checks `acr` as well.

## How the person signed in

| Sign-in at MVD | `acr` | `amr` (RFC 8176) |
| --- | --- | --- |
| passkey | `mvd:passkey` | `["pop", "user"]` |
| password and a code from the authenticator app | `mvd:strong` | `["pwd", "otp", "mfa"]` |
| password and a code by mail | `mvd:strong` | `["pwd", "mca"]` |
| password and a second step from before MVD recorded which one | `mvd:strong` | `["pwd"]` |
| a pasted token or a one-time sign-in link | `mvd:secret` | `["pwd"]` |

- Inside MVD `mvd:passkey` and `mvd:strong` count the same ([ADR 0010](adr/0010-password-and-mail-recovery.md)
  decision 5). A service decides for itself: one that accepts any strong sign-in accepts both
  values; one that accepts only `mvd:passkey` refuses a person who signed in with a password.
  That is meant: until this was reported apart, such a service was told a passkey was used
  when it was not. The person signs out of MVD and in again with a passkey.
- A code by mail came over a second channel (`mca`). It proves no second device, so MVD does
  not call it `otp` or `mfa`.
- MVD does not check hardware attestation, so it never says `hwk`.
- Forward sign-in sends the same `amr` values, separated by spaces, in `X-MVD-AMR`. Compare
  the values one by one, not the header as a whole.

## Signing keys

The signing key is made on first use and replaced after a year; the key set publishes the
current and the previous key. The private key is stored in the database sealed with
AES-256-GCM under a 32-byte wrapping key in `oidc-wrap.key` next to the database (mode
0600, owner only; a looser file is refused). A database backup alone therefore holds no
usable private key. If the wrapping key file is lost, MVD makes a new signing key;
services pick it up from the key set.

## Forward sign-in (services without sign-in code)

A web interface that cannot speak OpenID Connect sits behind the estate proxy, which asks
MVD before every request (`/api/core/forward-auth`). Register it with `"forward": true` and
exactly one redirect address, `https://<host>/_mvd/callback`, where `<host>` is the address
people open. A forward service has no secret and cannot use `/oidc/token`; MVD takes its
code itself. Who may use it is the same grant: `core.service.use` on `service:<name>`.

```bash
curl -s -X POST https://mvd.example.test/api/core/services \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "svc", "forward": true,
       "redirect_uris": ["https://svc.example.test/_mvd/callback"]}'
```

What MVD answers the proxy, from `X-Forwarded-Host`, `X-Forwarded-Proto` (must be `https`),
`X-Forwarded-Uri` and `X-Forwarded-Method`:

| Situation | Answer |
| --- | --- |
| a valid service cookie, the MVD session alive, the grant held | 200 with `X-MVD-User` (pairwise subject, as `sub` in an ID token), `X-MVD-Name` (percent-encoded UTF-8), `X-MVD-Auth-Time` (Unix seconds) and `X-MVD-AMR` (the `amr` values separated by spaces, e.g. `pop user`) |
| no (valid) cookie, a page (`GET`/`HEAD` accepting `text/html`) | 302 to the MVD sign-in, with a short-lived `__Host-mvd-fa-browser` cookie that binds the start to this browser |
| no (valid) cookie, anything else | 401 (a script cannot follow a sign-in; reloading the page signs in) |
| the callback `/_mvd/callback` | 303 back to the page first asked for, with the service's own cookie `__Host-mvd-fa` (Secure, HttpOnly, SameSite=Lax, one hour) |
| an unknown host, not https, a repeated header | 403 |

- MVD's session cookie stays on MVD's host; the service's host gets only its own cookie,
  kept at MVD as a digest.
- The cookie is checked against the MVD session and the grant at every request: signing
  out of MVD, losing the grant or disabling the service ends access at the next request.
  After an hour the cookie expires and a page load signs in again without a question while
  the MVD session lives.
- The sign-in to the service is audited once as `core.service.use`; a callback that fails
  for another reason than a refusal is audited as a failed sign-in.

### Caddy recipe

```caddyfile
svc.example.test {
	route {
		# A browser may never set these itself: drop them before asking MVD.
		request_header -X-MVD-User
		request_header -X-MVD-Name
		request_header -X-MVD-Auth-Time
		request_header -X-MVD-AMR
		forward_auth https://mvd.example.test {
			uri /api/core/forward-auth
			# MVD answers only on its own configured address.
			header_up Host {upstream_hostport}
			copy_headers X-MVD-User X-MVD-Name X-MVD-Auth-Time X-MVD-AMR
		}
		reverse_proxy 127.0.0.1:8080
	}
}
```

- Use `route` so the header removal runs before `forward_auth` (outside a `route` block
  Caddy orders `request_header` after `forward_auth`).
- The upstream must accept `X-MVD-*` only from the proxy: let it listen on a loopback
  address or a private socket, never on an address others reach.
- `forward_auth` passes MVD's non-2xx answers (the redirect, the callback's cookie, 401,
  403) to the browser unchanged.
