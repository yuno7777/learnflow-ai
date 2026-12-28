# Directory-managed learners

This optional integration connects one existing organization to one OpenID Connect
issuer. Local sign-in remains available for administrators and existing accounts.
Directory users only receive the learner role. No account is linked by email.

## Configure the API

1. Back up the database and run `alembic upgrade head` through revision `0010`.
   Keep an independent local administrator account. Downgrading past `0009` is
   blocked while any directory bindings exist, including deleted accounts.
2. Set `DIRECTORY_ORG_ID` to the lowercase hyphenated organization UUID and
   `OIDC_ISSUER` to the exact HTTPS issuer. Use the same settings on all replicas.
3. Store a dedicated random bearer credential of at least 32 characters in
   `SCIM_TOKEN`. Configure the directory connector with that token and the base URL
   `https://api.example.com/api/v1/scim/v2`. Keep secrets out of browser settings.
4. Register a confidential authorization-code client with S256 PKCE,
   client_secret_basic and the `openid` scope. Set `OIDC_CLIENT_ID`,
   `OIDC_CLIENT_SECRET` and the exact registered `OIDC_REDIRECT_URI`, for example
   `https://app.example.com/auth/callback`. Use the same web origin learners visit.
   Set `OIDC_AUTHORIZATION_URL`, `OIDC_TOKEN_URL` and `OIDC_JWKS_URL` from trusted
   provider metadata. Use HTTPS URLs without query strings or fragments.
5. Require MFA at the provider. ID tokens must use RS256 with a signing key ID,
   the configured issuer, a single client ID audience, matching nonce, issuance
   and expiration times, and a stable subject. Map the exact client-specific
   subject to SCIM `externalId`. Providers that cannot supply that mapping are
   incompatible. Suppress callback query strings in proxy and analytics logs.

## SAML through Keycloak

For an organization using SAML 2.0, configure Keycloak as the SAML service
provider and use its realm as the LearnFlow OIDC issuer. Keycloak validates
the signed SAML response and assertion. LearnFlow validates the resulting
OIDC ID token. LearnFlow has no direct XML assertion endpoint.

1. Register the LearnFlow client in the broker realm as described above.
   In that realm, add a SAML identity provider with an alias such as `campus`.
   Import the upstream provider's trusted metadata and verify the exact issuer
   entity ID, HTTPS sign-in URL and signing certificate with its administrator.
2. Supply the broker's service provider metadata to the upstream administrator.
   Register the exact broker entity ID and HTTP POST assertion consumer URL,
   for example `https://id.example.com/realms/learnflow/broker/campus/endpoint`.
   The LearnFlow web callback is only for the OIDC client.
3. Require signature validation, signed assertions and a persistent NameID.
   Configure upstream MFA. Restrict the broker login flow to approved identities,
   disable automatic email linking and prevent local password fallback for
   federated learners. Pre-link the immutable upstream NameID to the intended
   broker user. Provision the broker's client-specific OIDC subject as SCIM
   `externalId`. The upstream NameID and broker subject can differ.
4. Choose single sign-on in LearnFlow and select the campus provider in Keycloak.
   Confirm the intended learner and organization and test suspension. Before
   certificate rollover, rehearse the change with the provider in a test realm.

Run `python -m pytest -q tests/saml_live.py --tb=short --show-capture=no`
with the prerequisites below. Two temporary realms exercise the provider
selection link, SAML redirect and POST bindings, pre-linked account, OIDC
callback and replay denial. The broker must reject an unexpected issuer and
an unrelated signing certificate before the valid login can pass.

## SCIM Users profile

Send `Authorization: Bearer <directory token>` and `Content-Type: application/scim+json`.
Read `GET /ServiceProviderConfig` for capabilities. Create with `POST /Users`.

```json
{
  "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
  "userName": "learner@example.com",
  "externalId": "provider-subject-123",
  "displayName": "Example Learner",
  "active": true
}
```

Use `GET /Users` with one-based `startIndex`, `count` up to 100 and optional
equality filters such as `userName eq "learner@example.com"`. Filters also
support `id` and `externalId`. Use the returned ID for `GET`, `PUT`, `PATCH` or
`DELETE` on `/Users/{id}`. A PUT requires the same subject and a username.
New users default to active. Omitting active on update preserves suspension.
PATCH supports up to 20 PatchOp add or replace operations on `active`,
`displayName` and `userName`. Groups, bulk operations and role mapping are unsupported.

## Verify and revoke

Provision a disposable learner. Open the login page and choose single sign-on.
Finish in the same tab within five minutes. Verify the learner portal opens and
the audit log records `auth.oidc_login`. Transactions are single-use. Start a
new sign-in after cancellation or exchange failure.

Set `active` to false to suspend access and invalidate existing sessions. Check
that prior tokens fail even after explicit reactivation. DELETE hides the
identity and retains its bindings and history. The email and subject remain
reserved. Use suspension for reversible changes. Monitor `scim.create`,
`scim.update` and `scim.delete` audit events and investigate conflicts before
retrying. Removing client credentials prevents new sign-ins but does not revoke
existing sessions. Suspend learners before retiring the integration.

## Local interoperability check

With Docker, OpenSSL 3 and the API development dependencies available, run
`python -m pytest -q tests/keycloak_live.py --tb=short --show-capture=no`
from `apps/api`. CI runs this separately from the unit suite. The first run
downloads a digest-pinned Keycloak image. The test creates a temporary realm
on a random loopback HTTPS port and trusts its short-lived certificate only
within the test process.

The test submits the provider login form, exchanges a real authorization code
through the API, and verifies learner access, callback replay rejection and
suspension during a second login. It also checks both existing session tokens.
It uses a temporary SQLite database and sends SCIM requests directly. Validate
the actual directory connector, subject mapping and provider MFA separately
before enabling access for learners.
