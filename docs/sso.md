# One sign-in for estate services

MVD is the identity provider for people ([ADR 0005](adr/0005-single-sign-on.md)): a web
service of the estate sends the browser to MVD, the person signs in once (passkey, as for
MVD itself), and the service gets an OpenID Connect ID token. This page covers what is
built: the service registry, the grant, the OpenID Connect endpoints, sign-out at the services
and forward sign-in for services without OpenID Connect.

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
- `logout_uri` (optional): an https address where MVD tells the service that a sign-in ended;
  see [Sign-out at the services](#sign-out-at-the-services). It is set at registration.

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
  (the client id), `sub`, `name`, `iat`, `exp` (one hour), `auth_time`, `nonce`, `sid`
  (the session, for sign-out; opaque and different at every service), `amr` and `acr` (see [How the person signed in](#how-the-person-signed-in)). No e-mail address.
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

## Sign-out at the services

When a sign-in ends in MVD, MVD tells every service it was used for that has a `logout_uri`
([OpenID Connect Back-Channel Logout 1.0](https://openid.net/specs/openid-connect-backchannel-1_0.html);
discovery says `backchannel_logout_supported` and `backchannel_logout_session_supported`):

```http
POST /logout
content-type: application/x-www-form-urlencoded

logout_token=<JWT>
```

The logout token is signed with the same keys as the ID token, with `typ` `logout+jwt` and the
claims `iss`, `aud` (the client id), `sub`, `sid`, `iat`, `exp` (two minutes), `jti` and
`events` (`{"http://schemas.openid.net/event/backchannel-logout": {}}`), never a `nonce`.

**What the service does**: check the token as an ID token (signature, `iss`, `aud`, `exp`),
check `events`, refuse one with a `nonce`, end the sessions with that `sid`, and answer 200
(400 for a bad token). Match on `sid`: with only `sub` a person who has just signed in again
would be signed out too. Without a `sid` in the token, end all sessions of `sub`; that happens
for a sign-in from before MVD gave a `sid`, and for a forward service (it gets no ID token).

**When**: within about 20 seconds after

- the person signs out of MVD, or signs in again in the same browser (the new session
  replaces the old one);
- the session is ended elsewhere: a changed or removed password, authenticator or mail address
  ends the other password sessions, removing a passkey ends its sessions, and so does revoking
  the token a session was started with;
- the person is disabled, or no longer holds `core.service.use` on the service;
- the service is disabled, or MVD ends the sign-in because a code or refresh token was used
  twice. That ends every sign-in of the same MVD session at that service, because they share
  one `sid`.

An MVD session that only goes idle (30 minutes) or runs out (12 hours) sends nothing: it is
not a sign-out. The service then cannot renew, so its own session ends within the hour when
it follows the lifetime of the ID token; asking MVD in the meantime (a refresh, `userinfo` or
a forward request) is refused and sends nothing either. MVD still tells the service when one of the events
above happens within a day after the session ran out.

**After an upgrade** from a version without these messages, sign-ins that had already ended are
not announced. Those that still stand keep working and are announced when they end.

**Delivery**: signing out never waits for a service. A background task of the server posts each
message, with at most 5 seconds for the whole exchange, and follows no redirects. A round
starts no new posts after 30 seconds; the rest follows in the next one, 20 seconds later. When the service cannot be reached, is too slow or answers
408, 425, 429 or 5xx, MVD tries again after 1, 2, 4, 8 and 16 minutes, each time with a new
token, and then gives up; any other answer than 2xx is final. The audit log has one
`core.service.sign_out` line per message, `ok` or `failed` with the reason, without the token
or the address. The address may be a private one of the estate; its certificate must be one the
MVD machine trusts (for an own authority, set `SSL_CERT_FILE` for the server). The server must
run: `mvd wake send` does not send these.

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
  out of MVD, losing the grant or disabling the service ends access at the next request. A
  `logout_uri` is therefore only useful when the service keeps a session of its own.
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
