# Sign-in for the hosted Scout MCP server

Status: design, 2026-12-22. Builds on one vault per account
(`2026-12-17-mcp-vault-per-account-design.md`), whose `GrantStore` is the seam this plugs into.

## Goal

An invited beta tester adds the server's plain URL (`https://<host>/mcp`) to Claude, is sent to a sign-in page, signs
in with GitHub, and reads only their own account's vault. No token to copy, nothing secret in a URL.

Decided by the owner: GitHub login through a hosted sign-in provider; free, invited testers, personal notes only; the
listing is called "Raven Scout". Still open: the domain and the publisher, so every address is configuration.

A server without the new configuration behaves exactly as before.

## Shape

The MCP server is an OAuth **resource server** and nothing else. The provider is the **authorization server**: it does
the GitHub login, client registration, PKCE, consent, and issues and refreshes tokens. Scout holds no password,
client secret, authorization code or refresh token.

1. Claude calls `POST /mcp` with no token. Scout answers `401` with
   `WWW-Authenticate: Bearer realm="scout", resource_metadata="https://<host>/.well-known/oauth-protected-resource/mcp"`.
2. Claude reads that document. It names this server (`resource`) and the provider (`authorization_servers`).
3. Claude registers with the provider and opens its sign-in page, asking for a token for `resource`. The person signs
   in with GitHub and consents. The provider gives Claude an access token.
4. Claude calls `POST /mcp` with `Authorization: Bearer <access token>`. Scout checks the token, looks the person up
   in the accounts file, and answers from that account's vault.
5. When the token expires Scout answers `401` and Claude refreshes it with the provider.

## What the primary documents say

Read on 2026-12-22.

| Fact | Source |
| --- | --- |
| A protected MCP server is an OAuth 2.1 resource server; the authorization server may be separate | MCP authorization, 2025-11-25 and 2026-07-28 |
| It must serve RFC 9728 metadata with at least one `authorization_servers` entry, by a `resource_metadata` pointer in the 401 or at `/.well-known/oauth-protected-resource<path>`, then at the root | same |
| It must check that a token was issued for it, and answer an invalid or expired one with 401; 403 is for insufficient permissions | same |
| It should not list `offline_access` in its metadata or its challenge | MCP authorization, 2026-07-28 |
| `resource` must be identical to the identifier the client used; it is an https URL with no fragment | RFC 9728 2, 3.3 |
| The authorization server should restrict a token to the requested `resource` | RFC 8707 2 |
| Claude needs a real `401`, uses only the first `authorization_servers` entry, and needs `resource` to equal the URL the person entered, path included | Claude connector docs, "Authentication" |
| Claude sends the canonical URL as `resource`: lower-case host, no trailing slash, no default port | Claude connector docs, "Troubleshooting" |
| A `403` without `error="insufficient_scope"` ends the attempt; Claude doesn't sign in again | Claude connector docs, "Lazy authentication" |
| Claude registers with a Client ID Metadata Document (CIMD), else dynamic registration (DCR) | Claude connector docs |
| Claude custom connectors can now send a fixed request header | Claude connector docs, "Add unlisted" |
| AuthKit is an authorization server for MCP: issuer `https://<authkit domain>`, keys at `/oauth2/jwks`, `sub` is the user's id, access tokens last five minutes by default | WorkOS, "MCP" |
| AuthKit puts the requested resource in `aud` only once a Resource Indicator is configured; otherwise `aud` is the environment's client id | WorkOS, "MCP" |
| AuthKit joins sign-in methods into one user by verified email address | WorkOS, "Identity linking" |
| An AuthKit invitation without an organization can be accepted with any email address; with sign-up off, only an invitation opens registration | WorkOS, "Invitations" |

Not confirmed, because no provider account exists yet:

- a real token from AuthKit: its signing algorithm (RS256 is assumed, and is configurable) and its `kid`;
- whether Claude shows a person the text of a 403. The linking steps below don't depend on it;
- the whole flow from Claude through GitHub to this server. Do it with a staging provider before inviting anyone.

## Configuration

All of it is in the accounts file, so `mcp check-accounts` checks it, one ownership rule protects it, and a change
applies without a restart. There is no flag or environment variable, and single-vault mode has no sign-in.

```yaml
schema_version: 1
sign_in:
  issuer: https://example-beta.authkit.app             # exactly the provider's `iss`
  resource: https://scout.example.com/mcp              # this server's public URL, exactly as people enter it
  jwks_uri: https://example-beta.authkit.app/oauth2/jwks
  algorithms: [RS256]                                  # optional; this is the default
  name: Raven Scout                                    # optional; shown by clients; default "Scout"
accounts:
  - id: alex
    vault: /srv/vaults/alex
    people:
      - issuer: https://example-beta.authkit.app
        subject: user_01EXAMPLE                        # the provider's stable id for this person
      - issuer: https://example-beta.authkit.app
        subject: user_01OTHER
        revoked: true
    tokens: []                                         # hashed tokens still work beside sign-in
```

The file is refused (exit 2 at startup, `503` for everything after a reload, as before) for:

- an unknown key; an `issuer`, `resource` or `jwks_uri` that isn't a plain https URL; a `resource` that isn't in the
  canonical form Claude sends or doesn't end in `/mcp`;
- an algorithm outside RS/PS/ES 256-512 and EdDSA. `none` and the HMAC family can't be configured;
- `people` without `sign_in`, or a person whose `issuer` isn't `sign_in`'s: moving to another provider must never let
  its ids match people of the old one;
- one person linked twice anywhere in the file: one person, one account;
- a server whose Python lacks the token library, or has one too old (see "The dependency").

A file that doesn't load answers `503` until it loads. The server tries it again when it changes, and every 10 seconds.

`resource` is also the only audience accepted. There is no separate audience setting: one that named the provider's
client id would accept tokens issued for other things.

`jwks_uri` is written out rather than discovered from the issuer: one outbound address, known before any request.

## Checking a token

A bearer token is first compared with the hashed tokens, as before. If it is none of them and `sign_in` is set, it is
checked as an access token. One whose `exp` has passed is refused before any key is looked for: that is read without
checking the signature, so it can only refuse, never let anyone in. Everything here must hold:

- at most 16 KB, a compact JWS with three parts, no `crit` header, and `typ` absent, `JWT` or `at+jwt`;
- `alg` is in the configured list and is the one algorithm the key is for; the key is found by `kid` among the
  provider's keys, and a token without a `kid` is refused. `jku`, `x5u` and `jwk` headers are never read;
- the signature verifies;
- `iss` equals the configured issuer, character for character;
- `aud` is, or lists, the configured resource, character for character;
- `exp` is a finite number and hasn't passed; `nbf`, when present, is a finite number and has. Both allow 30 seconds
  of clock difference;
- `sub` is 1 to 255 printable ASCII characters;
- it isn't a delegated token: no `act` claim, and `sub_profile` isn't `ai_agent` (AuthKit signs agent tokens with the
  same keys). A person signs in; nothing acts for them here.

The library verifies signatures. The claim checks are Scout's own, a few explicit comparisons, so they can be tested
at an exact time.

### The provider's keys

- Fetched when a token first needs them, then again when they are 15 minutes old or a token names a `kid` Scout
  doesn't hold (rotation).
- At most one request at a time and one per 30 seconds, whatever arrives. Junk tokens can't cause more.
- 5 seconds per connect and read; 10 seconds in all, from the name lookup to the last byte; 64 KB; no redirects, no
  proxy from the environment, https with certificate checks.
- Only public RSA (2048 bits or more), EC and Ed25519 signature keys are used, each bound to one algorithm.
- A token naming a key Scout doesn't hold gets `401` only when the provider was asked after that request began and
  doesn't publish it. When the answer came from an earlier fetch, or in the 30 seconds when the provider can't be asked
  again, it is `503`: the key may be a new one, and a `401` would send its owner to sign in again for nothing. This
  costs no request, and tells a sender of junk only how long ago the public keys were fetched. While junk keeps
  arriving, the holder of a token whose key is gone may see `503` until their token expires, then `401`, which tells
  their client to sign in again.
- A failed fetch leaves the held keys in use until they are one hour old. After that, or if none were ever fetched,
  access tokens get `503`. It never falls back to accepting. Hashed tokens keep working.
- An answer that is a key set replaces the held keys, whatever is in it. An empty set, or one with no usable key, means
  the provider has withdrawn them all, as it might in an emergency: nobody can sign in until it publishes one. Only an
  answer that isn't a key set counts as a failed fetch.

## Who the person is

A verified token gives `(issuer, subject)`, looked up in the accounts file on every request. Email address, name and
GitHub username are never read. A match gives the same `Grant` a hashed token of that account gives: the account's
vault, read as its mirror's delegate and never as more, its inbox clone if it has one, its own caches and audit log.

The lookup happens after the token is verified, on the file as it is at that moment, so a removed or revoked link
stops the next request although the token hasn't expired. If `sign_in` itself changed meanwhile, the answer is `401`.

An account may have several people. They share its view, and the audit log and the server's log tell them apart by
`person`: the first 12 hex digits of a SHA-256 of issuer and subject. It isn't the id itself, but whoever has a list of
ids can match them, as `mcp check-accounts` does when it prints whose each one is. A row for a token has no `person`. A
proposal in the inbox names the agent only; its audit row has the person.

### Linking an invited person

The provider's id exists only after the first sign-in, and an invitation can be accepted with another email address or
be forwarded. So a person can't claim an account, and nothing links by itself. The operator does it:

1. Clone the person's mirror and add the account, with no `people` yet.
2. Invite them in the provider, and ask them to add the connector and sign in.
3. They are refused. The server's log says once `sign-in refused: subject user_01… isn't linked to an account`, and the
   answer they get holds the same id.
4. Find that id among the provider's users. Then confirm with the person, over a channel you already use with them,
   the GitHub account it shows and when they signed in. **Never link an id because it appeared in the log at the right
   moment, or because a message from someone you can't place asks for it.**
5. Add `issuer` and `subject` to the account, run `scoutctl mcp check-accounts`, and replace the file. They connect
   again.

A one-time claim code was considered and rejected: whoever holds the code first would win the vault.

To remove someone, set `revoked: true` on their row rather than deleting it: `mcp check-accounts` then still says whose
tag in the logs is theirs. Then delete their authorization in the provider, so their client stops refreshing.

## Answers

| Request | Status | What it says |
| --- | --- | --- |
| no token | 401 | where the metadata is |
| any unusable token: junk, expired, another issuer or resource, unknown, revoked or expired hashed token | 401 | the same, with `error="invalid_token"`; one answer for all |
| signed in, not linked or link revoked | 403 | you are signed in but not invited to this server; your sign-in id; ask whoever runs it. The same for both, with no account named |
| the provider's keys can't be had | 503 | sign-ins can't be checked right now |
| the accounts file doesn't load; this account's vault is unsafe | 503 | as before |
| a token in the path | 404 | this server takes no token in its URL |

A 403 rather than a 401 for the uninvited: a 401 would send them round the sign-in again, for ever. It carries no
`WWW-Authenticate`, which Claude takes as final.

The log names why a token was refused with one of a fixed set of phrases, at most once per phrase every ten minutes,
so a wrong audience shows up during setup and a scanner can't fill the log. A refused person's id is logged once; a
linked one's never is. The
token, its claims and the request's path are never logged: the log names only the server's own routes.

## Two decisions

**Tokens in the URL are off when sign-in is on.** They existed for clients that could send neither a header nor OAuth.
Sign-in removes that need, custom connectors can now send a header, and a URL with a token in it ends up in browser
history, proxies and screenshots. A person who mixed the two would also get a confusing failure, since `resource` must
equal the URL entered. Tokens in the header stay, for Claude Code and scripts. Servers without `sign_in` keep the URL
form.

**No scopes.** Reading and proposing aren't separate scopes. The operator decides who may propose by giving the account
an inbox clone; a proposal changes nothing until the vault's owner accepts it; and each person reaches only their own
vault. Scopes would add a second place that says the same thing, and AuthKit offers clients that register themselves
only the standard OpenID scopes unless custom ones are set environment-wide. If a tool ever changes a vault directly,
it gets its own scope and the 403 step-up the specification describes.

## Threats

| Threat | Answer |
| --- | --- |
| A token for another resource of the same provider | exact `aud`; the operator must configure the Resource Indicator, or every token is refused |
| A forged token: `alg: none`, HMAC keyed with the public key, a swapped algorithm, an embedded key | configured asymmetric list; keys only from `jwks_uri`; one algorithm per key |
| A stranger signs up | sign-up off in the provider; and an unlinked person reads nothing |
| A stranger gets linked by mistake | the confirmation in step 4 |
| Someone else reaches a person's provider account | the provider joins methods by email, so leave only GitHub on |
| A stolen access token | short-lived; revoking the link stops it at the next request |
| Junk tokens used to flood the provider or stall the server | one key request per 30 s; size limits; a caller waits at most 10 s and one whose key is held doesn't wait |
| The provider is down or its keys answer is huge, slow or redirected | limits above; fails closed |
| One account reaching another's vault | unchanged: everything below the lookup takes the grant |
| Secrets in logs | fixed phrases; route names only |
| The provider withdraws its keys in an emergency | noticed at the next fetch: at most 15 minutes later while people are signed in, sooner if a token names an unknown key; at most an hour if the provider can't be reached. To act at once, change or remove `sign_in` |
| Another client gets a token for this server | the provider's consent page is the control. Any client it registers may ask for `resource`, and Scout doesn't check which one did (`azp`, `client_id`): the clients register themselves, so there is no list to check. Such a client reads what the person who consented may read |
| A token with a very long life, or issued long ago | not capped: `iat` isn't read, and `exp` is the provider's choice. Keep access tokens short there; revoking the link stops any of them |
| A sender-constrained token (`cnf`, as in DPoP or mTLS) | taken as an ordinary bearer token; the binding isn't checked. Don't turn it on at the provider and expect it to protect this server |
| Two people on one account | each reads everything that account may read, and may propose if it has an inbox. The logs tell them apart; nothing else does |
| The provider itself is compromised | it could sign in as anyone linked. Accepted, as for any hosted sign-in |

## The dependency

`PyJWT[crypto]` (which brings `cryptography`) verifies signatures. Hand-written signature checks aren't worth the risk.
It is an optional extra, `scout-engine[sign-in]`: an engine without it runs as before, and nothing imports it until an
accounts file has `sign_in`. Its version (2.15 or later) is checked when the file loads, not at someone's first sign-in.

## What the owner does by hand

1. Choose the domain. The connector's URL will be `https://<domain>/mcp`, and changing it later means everyone signs in
   again.
2. Create a WorkOS account and use its staging environment first. Read its terms and prices yourself.
3. Authentication: turn on GitHub only, and turn every other method off. For production, register a GitHub OAuth app and
   enter its id and secret in WorkOS yourself.
4. Turn sign-up off, so that only an invitation opens registration.
5. Connect > Configuration: turn on CIMD, and DCR for clients without it. Add `https://<domain>/mcp` as a Resource
   Indicator and make it the default.
6. Open `https://<authkit domain>/.well-known/oauth-authorization-server` and copy `issuer` and `jwks_uri` into
   `sign_in`. Open the `jwks_uri` and check that `alg` is in `algorithms`.
7. Install the engine with the `sign-in` extra. Put the server behind HTTPS at that domain, and let
   `/.well-known/oauth-protected-resource` and everything under it through.
8. Check that `curl -i -X POST https://<domain>/mcp` gives a 401 whose `resource_metadata` address answers.
9. Sign in from Claude yourself, link yourself, and read a note. Sign in with a second GitHub account and see it
   refused. Set `revoked: true` on your link and see the next call refused.
10. Repeat 3 to 9 in the production environment, then invite people one at a time.

Leave WorkOS's Cross App Access (Claude- or OpenAI-issued sign-in) off: it matches people by email.

## Out of scope

Getting a tester's notes to the server (vault upload), an accounts database, self-service sign-up, quotas, billing, the
deployment itself, the directory listing, and a sign-in for single-vault mode.

## Tests

An in-process fake issuer with keys made during the test; no network but a loopback server for the fetcher itself, and
time is always passed in.

- every rule under "Checking a token", each broken alone in an otherwise good token;
- keys: rotation, removal, one request for many junk tokens and for many threads, failures, ages, size, redirects;
- people: only their own vault; unlinked, revoked, removed, relinked to another account; the same subject at another
  issuer; email and username ignored;
- answers and headers as in the table, over a real socket; nothing secret in any log line or answer;
- the libraries aren't loaded without `sign_in`; the existing server, accounts and proposal tests pass unedited.
