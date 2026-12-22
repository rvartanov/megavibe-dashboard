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

Do it on the machine as a named person, as the service user:

```bash
mvd operator service --data <dir> --admin <name> --name svc \
  --redirect-uri https://svc.example.test/callback --secret-file /path/to/new-secret
```

The API behind it is `POST /api/core/services`. A person uses it, and `/secret`, in a fresh
browser session after a [strong sign-in](sign-in.md); their own bearer token gets 403
`strong_sign_in`. An agent or role with the grant may use its token. The body:

```json
{"name": "svc", "redirect_uris": ["https://svc.example.test/callback"],
 "confidential": true, "logout_uri": "https://svc.example.test/logout"}
```

- `name`: 1 to 48 lower-case letters, digits, `.`, `_` or `-`; it is the grant scope
  `service:<name>`.
- `label` and `url` (both optional): the name and the address the Services page shows.
- `redirect_uris`: 0 to 10 exact addresses (https, or http on this computer only); a request
  must name one of them exactly. Without any, the service is only a link on the Services
  page: nobody signs in to it through MVD and it has no secret.
- `confidential` (default true): the answer holds `client_secret` once; MVD keeps only its
  SHA-256 digest. A public client (`false`) proves itself with PKCE only.
- `logout_uri`: kept for the back-channel sign-out of a later step.

The answer also holds the `client_id`. Other routes, all audited:

| Route | Action | What |
| --- | --- | --- |
| `GET /api/core/services` | `core.service.read` | list services (never a secret) |
| `POST /api/core/services` | `core.service.manage` | register |
| `PUT /api/core/services/<name>` | `core.service.manage` | change `label`, `url`, `redirect_uris`, `logout_uri` or `forward`; a field left out stays. A service that gets its first redirect addresses also gets a new `client_secret`, shown once, unless `confidential` is `false` |
| `POST /api/core/services/<name>/secret` | `core.service.manage` | new secret, shown once; the old one stops working. Also while the service is off |
| `POST /api/core/services/<name>/disable` | `core.service.manage` | turn off and end every sign-in it holds |
| `POST /api/core/services/<name>/enable` | `core.service.manage` | turn on again; the old secret works again, ended sign-ins stay ended |

The same is on the **Services** page (`#/services`). What a change ends:

- a redirect address taken away: open sign-in requests and unused codes for that address;
- the last redirect address taken away: every sign-in, and the secret;
- a forward service moved to another host: every sign-in;
- `forward` can only change while the service has no redirect addresses.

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
  (`["pop", "user"]` after a passkey sign-in, `["pwd"]` after a token or sign-in link) and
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

## Forward sign-in (services without sign-in code)

A web interface that cannot speak OpenID Connect sits behind the estate proxy, which asks
MVD before every request (`/api/core/forward-auth`). Register it with `"forward": true` and
exactly one redirect address, `https://<host>/_mvd/callback`, where `<host>` is the address
people open. A forward service has no secret and cannot use `/oidc/token`; MVD takes its
code itself. Who may use it is the same grant: `core.service.use` on `service:<name>`.

```bash
mvd operator service --data <dir> --admin <name> --name svc --forward \
  --redirect-uri https://svc.example.test/_mvd/callback
```

What MVD answers the proxy, from `X-Forwarded-Host`, `X-Forwarded-Proto` (must be `https`),
`X-Forwarded-Uri` and `X-Forwarded-Method`:

| Situation | Answer |
| --- | --- |
| a valid service cookie, the MVD session alive, the grant held | 200 with `X-MVD-User` (pairwise subject, as `sub` in an ID token), `X-MVD-Name` (percent-encoded UTF-8), `X-MVD-Auth-Time` (Unix seconds) and `X-MVD-AMR` (`pop user` or `pwd`) |
| no (valid) cookie, a page (`GET`/`HEAD` accepting `text/html`) | 302 to the MVD sign-in, with a short-lived `__Host-mvd-fa-browser` cookie that binds the start to this browser |
| no (valid) cookie, anything else | 401 (a script cannot follow a sign-in; reloading the page signs in) |
| the callback `/_mvd/callback` | 303 back to the page first asked for, with the service's own cookie `__Host-mvd-fa` (Secure, HttpOnly, SameSite=Lax, one hour) |
| an unknown host, not https, a repeated header | 403 |

`svc.example.test:443` is the same host as `svc.example.test`; any other port is another host.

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
		# A browser may never set such a header itself: drop them all before asking MVD.
		request_header -X-MVD-*
		# MVD itself on this machine (the port of `mvd serve`), not its https address.
		forward_auth 127.0.0.1:8470 {
			uri /api/core/forward-auth
			# MVD answers only for its own address: the host exactly as in `--origin`.
			header_up Host mvd.example.test
			# The site and scheme of this request, never what a client claims.
			header_up X-Forwarded-Host {hostport}
			header_up X-Forwarded-Proto {scheme}
			copy_headers X-MVD-User X-MVD-Name X-MVD-Auth-Time X-MVD-AMR
		}
		reverse_proxy 127.0.0.1:8080
	}
}
```

- Use Caddy 2.11.9 or newer: CI tests this recipe with that version, with spoofed headers in
  both spellings (`X-MVD-User` and `X_MVD_User`).
- Use `route` so the header removal runs before `forward_auth` (outside a `route` block
  Caddy orders `request_header` after `forward_auth`).
- Keep both `X-Forwarded-*` lines. Caddy passes the values of a client it trusts
  (`trusted_proxies`) on unchanged; without these lines someone on that client could use the
  cookie of one service to pass the check for another.
- The upstream must accept `X-MVD-*` only from the proxy: let it listen on a loopback
  address or a private socket, never on an address others reach.
- **MVD on another machine.** Use `forward_auth https://mvd.example.test`, with the same
  `header_up Host mvd.example.test` (`{upstream_hostport}` adds `:443`, which MVD answers with
  404). The Caddy in front of MVD replaces the `X-Forwarded-*` headers of a client it does not
  trust, and MVD then answers 403. Let it trust the service's Caddy in its global options:

  ```caddyfile
  {
  	servers {
  		trusted_proxies static 192.0.2.10/32
  	}
  }
  ```

  `trusted_proxies` is global: it covers **every** site of that Caddy, not only MVD's. Name
  only the exact addresses of the machines that run such a service, never a range. Any program
  or person on a trusted machine can tell that Caddy which site and scheme a request was for,
  so every forward service of that Caddy itself needs the recipe above, with both
  `X-Forwarded-*` lines.

- `forward_auth` passes MVD's non-2xx answers (the redirect, the callback's cookie, 401,
  403) to the browser unchanged.
