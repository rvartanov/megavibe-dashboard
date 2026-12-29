# Let an app sign people in through MVD

For whoever builds or runs an app of the family. MVD is an **option** on the sign-in page of the
app, next to the app's own sign-in; the app always keeps another way in. How MVD works underneath
is in [One sign-in for estate services](sso.md).

An app without sign-in code of its own fits [forward sign-in](sso.md#forward-sign-in-services-without-sign-in-code)
at the proxy better. Its other way in is the tunnel of the [emergency door](emergency-door.md).

## What you need from MVD

Somebody with `core.service.manage` adds the app on the **Services** page and picks "Yes, the
service supports OpenID Connect". Under Details stand the values for the app:

| Value | Where it goes |
| --- | --- |
| Address of MVD | the issuer; the app finds every other address there (`/.well-known/openid-configuration`) |
| Client ID | the setting of the app |
| Secret | the place where the app keeps secrets, never the code. Shown once. An app in the browser or on a phone cannot keep one: register it as such |
| Return address | the app's own callback, exactly the same on both sides |

Then somebody gives `core.service.use` on `service:<name>` to who may use it. Without that MVD
answers `access_denied`, and the app offers its own sign-in.

## In the app

Use a maintained OpenID Connect library; do not write the checks yourself. It has to know:

- code flow with PKCE (`S256`), scope `openid profile`, and a new `state` and `nonce` each time;
- ID tokens signed with **EdDSA** (Ed25519). A library that only knows RS256 cannot check them;
- `iss`, `aud` and `exp` are checked, always; `nonce` at the sign-in itself. A renewed ID token has
  no `nonce`: there `iss`, `sub` and `aud` must be those of the first one;
- `state`, `nonce` and the PKCE verifier belong to the browser session that started the sign-in.

**The sign-in page.** The app's own sign-in stays as it is. Below it comes one button:

```text
 Name      [                ]
 Password  [                ]
 [ Sign in ]
 ------------- or -------------
 [ Sign in with MVD ]
```

**When MVD does not answer**, only the button fails: say so and point at the app's own sign-in.
The page never waits for MVD; read the discovery document when the button is used, with a short
time limit.

## Tie an account to the person

`iss` and `sub` together say who it is, and nothing else does. `sub` stays the same for one person
at one app, and is different at every app. The name can change and may belong to two people.

- **An existing account**: the person signs in at the app the way they always did, and chooses
  "Connect MVD" there. The app asks for its own sign-in again, and starts one at MVD with
  `prompt=login`: on a shared computer somebody else may still be signed in to MVD, and would
  otherwise get into this account from then on. It checks that `auth_time` is of this moment and
  that the answer comes back in the same session, shows the name from MVD, and stores `iss` and
  `sub` with the account only after a yes.
- **Never by a name or a mail address.** Whoever can pick that name would take over the account.
- **An unknown `sub`**: do not make an account by itself, unless the app is meant for everybody
  who may use it. Say that the account is not connected yet, and how to do that.
- One pair of `iss` and `sub` belongs to one account; let the database guard that. Disconnecting asks for the app's own sign-in, so nobody locks
  themselves out.

What somebody may do in the app is decided by the app. MVD only says who it is and that they may
come in.

## Sign-out

**A session that came through MVD ends by itself**: at most an hour, the life of the ID token. The
app makes it longer only with a refresh that MVD answered with a yes. That is what really ends it:
the message below may never arrive, and an MVD session that runs out sends none.

With a sign-out address MVD tells the app when a sign-in ended
([how to check that message](sso.md#sign-out-at-the-services)). The app then ends the sessions
with that `sid`; without a `sid`, all that came through MVD for that `sub`. A session from the
app's own sign-in goes on. MVD may send the same message again, with the same `jti`. The app
remembers the `jti` once the sessions have ended; when it comes back, the app ends nothing and
answers 200. If ending the sessions failed, it answers 503 and MVD tries again.

**Taking away `core.service.use` closes the way through MVD, not the app's own sign-in.** To keep
somebody out, block the account in the app as well.

## Before it goes live

- [ ] Signing in through MVD works, and so does the app's own sign-in, also with MVD stopped.
- [ ] An account can be connected and disconnected by its own person only.
- [ ] Somebody without `core.service.use` gets a clear message and no account.
- [ ] A wrong `state`, `nonce` or signature is refused.
- [ ] Signing out of MVD ends the session at the app within about 20 seconds, and within the hour
      when that message does not arrive.
- [ ] Connecting an account while somebody else is signed in to MVD in that browser asks who it is.
- [ ] The secret stands in no log, repository or error message.
