# Confluence Content for Connectathon Pages

For the HL7 Australia WGM and Melbourne FHIR Connectathon (8 to 10 December 2026),
the participant guide is [`docs/participants/2026-12-melbourne.md`](participants/2026-12-melbourne.md).
On Confluence, link to it rather than copying it: it is rendered from
`events/2026-12-melbourne.yaml` and kept current for the event. The content below
is for the participant capability table row and a standing SMART page; where it
and the guide differ, the guide is right.

## 1. New Sparked Dev FHIR Server Table Entry

Add a **new row** in the participant capability table for the Sparked Dev FHIR Server (separate from the existing HL7 AU Reference Server at fhir.hl7.org.au):

**Organization/System:** Sparked Dev FHIR Server

**Contact Name:** Sparked Infrastructure Team <sparked@csiro.au>

**System Type:** Server - SMART App Host

**Server:** Yes

**Smart App Host:** Yes

**Registration required:** Not to read. Reads, searches, `$validate` and `$summary` on `DEFAULT` need no login. For SMART App Launch at the December 2026 event, use the shared read-only client `connectathon-2026-12` (see the participant guide); no registration is needed for the redirect URIs it already has.

**Connection Details:**

Endpoint: https://smile.sparked-fhir.com/aucore/fhir/DEFAULT

Anonymous access (no auth): Read and search AU Core test data only. No write capability.

SMART on FHIR (with authorization): Read on the shared `DEFAULT` partition, which is read-only for participants with or without a token. For the December 2026 event there is one shared, read-only SMART App Launch client, `connectathon-2026-12`, with the shared login user `connectathon-user` (password on the [SMART App Launch using Sparked Dev FHIR Server](https://confluence.hl7.org/spaces/HAFWG/pages/441123574/SMART+App+Launch+using+Sparked+Dev+FHIR+Server) page). Sandboxes are not offered at this event, so there is nowhere on the Sparked server to write.

Participant guide: https://github.com/aehrc/sparked-fhir-server-configuration/blob/main/docs/participants/2026-12-melbourne.md

SMART Endpoints:
- Authorize: https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize
- Token: https://smile.sparked-fhir.com/aucore/smartauth/oauth/token
- SMART configuration: https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration

Questions: the Sparked FHIR Server topic on Zulip, https://chat.fhir.org/#narrow/channel/179173-australia/topic/Sparked.20FHIR.20Server

**Additional comments:** For SMART App clients, refer to the guide: SMART App Launch using Sparked FHIR Server

---

## 2. "SMART App Launch using Sparked Dev FHIR Server" Page

Create a **new** Confluence page (separate from the existing fhir.hl7.org.au guide at https://confluence.hl7.org/spaces/HAAUCOREWG/pages/256515087).

Copy the content below into the new page:

---

# SMART App Launch using Sparked Dev FHIR Server

## Overview

The Sparked Dev FHIR Server (`smile.sparked-fhir.com`) supports SMART on FHIR for connecting third-party applications. This is a separate system from the HL7 AU Reference Server (`fhir.hl7.org.au`).

This page describes how to register your SMART App client and connect to the Sparked Dev FHIR Server. For the December 2026 Melbourne connectathon, start with the [participant guide](https://github.com/aehrc/sparked-fhir-server-configuration/blob/main/docs/participants/2026-12-melbourne.md): sandboxes are not offered, and the shared event client `connectathon-2026-12` (below) needs no registration.

## Key Endpoints

| Endpoint | URL |
|----------|-----|
| FHIR Base | https://smile.sparked-fhir.com/aucore/fhir/DEFAULT |
| SMART Configuration | https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration |
| OpenID Configuration | https://smile.sparked-fhir.com/aucore/smartauth/.well-known/openid-configuration |
| Authorize | https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize |
| Token | https://smile.sparked-fhir.com/aucore/smartauth/oauth/token |

**Note:** `fhir.hl7.org.au` is the HL7 AU official reference server (a separate system). The Sparked Dev FHIR Server uses `smile.sparked-fhir.com` for all endpoints.

## Access Modes

**Anonymous (no authentication):**
- Read and search AU Core test data
- No write capability
- No authorization required

**SMART on FHIR (with authentication):**
- Read on `DEFAULT`, which is read-only for participants with or without a token
- Write only in your own space: a tenant an admin sets up on request outside events (there are no sandboxes at the December 2026 event)
- Requires registered SMART client
- User login and scope approval required (for SMART App Launch)

## Supported Client Types

### SMART App Launch (Public Client)

For interactive, user-facing applications (browser apps, mobile apps, EHR launch).

| Setting | Value |
|---------|-------|
| Grant Types | Authorization Code, Refresh Token |
| Client Secret | Not required (uses PKCE) |
| User Interaction | Yes - user logs in and approves scopes |
| Typical Scopes | `launch/patient patient/*.read openid fhirUser offline_access` |
| Token Lifetime | Access: 1 hour, Refresh: 24 hours |

### Backend Service (Confidential Client)

For server-to-server integration with no user interaction.

| Setting | Value |
|---------|-------|
| Grant Types | Client Credentials |
| Client Secret | Required (auto-generated during registration) |
| User Interaction | None |
| Typical Scopes | `system/*.read` or `system/*.*` |
| Token Lifetime | Access: 1 hour |

## Scopes and Permissions

SmileCDR requires both **scopes** (what the app can request) and **permissions** (what is actually allowed). Without matching permissions, FHIR requests will return HTTP 403 even with valid scopes.

### Backend Service Clients

Permissions are **automatically configured** during registration based on the requested scopes:

| Scopes | Permissions Granted |
|--------|-------------------|
| `system/*.read` | `ROLE_FHIR_CLIENT`, `FHIR_CAPABILITIES`, `FHIR_ALL_READ`, partition access (`DEFAULT`, or your tenant) |
| `system/*.*` | All of the above + `FHIR_ALL_WRITE`, `FHIR_TRANSACTION`, `FHIR_ALL_DELETE`, on your own tenant only (write scopes against `DEFAULT` are refused) |

No additional setup is needed: backend service clients are ready to use immediately after registration.

### SMART App Launch Clients

Permissions come from the **user** who logs in and authorizes the app (not the client definition). Users must have:

- `ROLE_FHIR_CLIENT`: base role for FHIR access
- `FHIR_ALL_READ`: read access to FHIR resources
- `FHIR_CAPABILITIES`: access to the CapabilityStatement
- `FHIR_ACCESS_PARTITION_NAME: DEFAULT`: access to the DEFAULT partition

Participant users cannot write to `DEFAULT`. For the December 2026 event, sign in with the shared read-only login user `connectathon-user`; see the [participant guide](https://github.com/aehrc/sparked-fhir-server-configuration/blob/main/docs/participants/2026-12-melbourne.md#shared-smart-app-launch-client).

## SMART Capabilities

The server advertises the following SMART capabilities:

- `launch-ehr`
- `launch-standalone`
- `client-public`
- `client-confidential-symmetric`
- `context-ehr-patient`
- `context-ehr-encounter`
- `context-standalone-patient`
- `sso-openid-connect`
- `permission-patient`
- `permission-offline`

PKCE: the SMART configuration (`.well-known/smart-configuration`) advertises `S256` only; the OpenID configuration advertises `plain` and `S256`. Use `S256`.

## How to Register a SMART App Client

### Option 1: GitHub Issue (Recommended)

1. Go to [SMART App Client Registration](https://github.com/aehrc/sparked-fhir-server-configuration/issues/new?template=05-smart-app-registration.yml)
2. Fill out the form:
   - **Client ID**: Unique identifier (e.g., `my-smart-app`)
   - **Client Name**: Human-readable name for your app
   - **Client Type**: SMART App Launch or Backend Service
   - **Redirect URIs**: Your app's callback URL(s), one per line
   - **Scopes**: Space-separated list of requested scopes
   - **Contact Email**: Your email address
3. Submit the issue
4. A Sparked team member will review and approve your request
5. Your client will be automatically registered and the connection details posted to your issue

### Option 2: Contact the Team

Email **sparked@csiro.au** with the following details:

- Application name
- Client ID (requested)
- Client type (SMART App Launch or Backend Service)
- Redirect URI(s)
- Required scopes
- Contact email

### Option 3: Use the Shared Event Client (December 2026)

For the December 2026 connectathon (Wed 9 and Thu 10 Dec), any participant's app may use one shared, read-only SMART App Launch client. The `connectathon-app-01` to `connectathon-app-08` and `connectathon-backend-*` clients handed out at earlier events no longer exist.

| Setting | Value |
|---------|-------|
| Client ID | `connectathon-2026-12` ("HL7 AU Connectathon Dec 2026 (shared, read-only)") |
| Client type | Public: Authorization Code and Refresh Token, no secret, PKCE `S256` required |
| SMART configuration | https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration |
| Scopes registered | `launch launch/patient openid fhirUser offline_access online_access patient/*.read user/*.read` |
| Scope to ask for | `launch/patient openid fhirUser patient/*.read` |
| Redirect URIs (exactly) | `https://smartforms.csiro.au/`, `https://stage.cvdrisk-i.org.au`, `https://stage.cvdrisk-i.org.au/`, `http://localhost:3000/`, `http://localhost:3000/callback`, `http://localhost:8080/`, `http://localhost:4200/` |
| Login user | `connectathon-user`; the password is on the [SMART App Launch using Sparked Dev FHIR Server](https://confluence.hl7.org/spaces/HAFWG/pages/441123574/SMART+App+Launch+using+Sparked+Dev+FHIR+Server) page |
| In the token | `patient` is `baratz-toni`; `fhirUser` names `Practitioner/guthrie-aaron` |
| Token lifetimes | Access 1 hour, refresh 24 hours |

The first sign-in shows a consent screen; your approval is remembered after that. Writes to `DEFAULT` are refused, so CSIRO Smart Forms renders and pre-populates questionnaires with this client but cannot save a QuestionnaireResponse. With a token, `StructureDefinition`, `SearchParameter` and `Questionnaire` reads answer 403, although the same reads work without a token.

For another redirect URI, ask in the [Sparked FHIR Server topic on Zulip](https://chat.fhir.org/#narrow/channel/179173-australia/topic/Sparked.20FHIR.20Server) (faster during the event) or use Option 1. The issue form registers a client only, not a login user.

## Registered SMART App Clients

Clients registered for the December 2026 connectathon:

| Client ID | Application | Type | Scopes |
|-----------|-------------|------|--------|
| `connectathon-2026-12` | Shared event client (any participant's app) | SMART App Launch (read-only) | `launch launch/patient openid fhirUser offline_access online_access patient/*.read user/*.read` |

*(This table will be updated as new clients are registered)*

## What You'll Receive

When you register a client of your own, the Sparked team will provide:

**For SMART App Launch clients:**
- Client ID (e.g., `my-smart-app`)
- User credentials (username + password) for logging in during the authorization flow
- Endpoint URLs (or discover them via `.well-known/smart-configuration`)

**For Backend Service clients:**
- Client ID (e.g., `my-backend`)
- Client Secret
- Endpoint URLs

No additional setup is needed on the server side: your client and user account will be pre-configured with the appropriate permissions.

## Testing Your Connection

### SMART App Launch Flow

**Prerequisites:** Your Client ID and user credentials (provided by the Sparked team).

1. Configure your app with the Client ID and endpoint URLs
2. Make a PKCE code verifier and its S256 challenge (a public client must send both):

```bash
CODE_VERIFIER=$(openssl rand -base64 48 | tr -d '=+/\n' | cut -c1-64)
CODE_CHALLENGE=$(printf '%s' "$CODE_VERIFIER" | openssl dgst -sha256 -binary | openssl base64 | tr '+/' '-_' | tr -d '=\n')
```

3. Your app directs the user to the authorize endpoint:

```
https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize?
  response_type=code&
  client_id=YOUR_CLIENT_ID&
  redirect_uri=YOUR_REDIRECT_URI&
  scope=launch/patient%20patient/*.read%20openid%20fhirUser%20offline_access&
  state=RANDOM_STATE&
  aud=https://smile.sparked-fhir.com/aucore/fhir/DEFAULT&
  code_challenge=CODE_CHALLENGE&
  code_challenge_method=S256
```

4. Log in with the username and password provided by the Sparked team
5. Approve the requested scopes
6. Your app receives an authorization code and the `state` at the redirect URI; check that `state` matches
7. Exchange the code for an access token, sending the code verifier:

```bash
curl -X POST https://smile.sparked-fhir.com/aucore/smartauth/oauth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d grant_type=authorization_code \
  -d code=AUTH_CODE \
  -d redirect_uri=YOUR_REDIRECT_URI \
  -d client_id=YOUR_CLIENT_ID \
  -d code_verifier="$CODE_VERIFIER"
```

8. The token response carries `access_token`, `id_token` and `patient`, the bare id of the patient in context (`baratz-toni` for `connectathon-user`). Use the access token to read FHIR resources:

```bash
curl -H "Authorization: Bearer ACCESS_TOKEN" \
  https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient/PATIENT_ID
```

### Backend Service Flow

**Prerequisites:** Your Client ID and Client Secret (provided by the Sparked team).

1. Request a token using client credentials:

```bash
curl -X POST https://smile.sparked-fhir.com/aucore/smartauth/oauth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials&client_id=YOUR_CLIENT_ID&client_secret=YOUR_SECRET"
```

2. Use the access token:

```bash
curl -H "Authorization: Bearer ACCESS_TOKEN" \
  https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient
```

## Troubleshooting

| Problem | Solution |
|---------|----------|
| HTTP 403 "Access denied" with valid token | Check that your user account has the required permissions (see Scopes and Permissions above). For Backend Service clients, permissions are set automatically; contact the Sparked team if you still get 403. |
| Token request returns HTML instead of JSON | You're hitting the login page. Use `/aucore/smartauth/oauth/token` not `/aucore/smartauth/signin` or `/aucore/smartauth/token`. |
| Scopes granted but still 403 | For SMART App Launch clients, the logged-in user needs matching permissions. For Backend Service clients, permissions are automatic; contact the Sparked team if this persists. |
| POST or PUT to `DEFAULT` returns 403 | Expected behavior. `DEFAULT` is read-only for participants, with or without a token. Write in your own tenant, or on your own server (there are no sandboxes at the December 2026 event). |
| The token's `patient` reads `Patient/<id>` and reads answer 400 | The login user's patient launch context was stored with a `Patient/` prefix. Tell the Sparked team on Zulip; the context must be the bare id. |
| `/aucore/smartauth/.well-known/smart-configuration` or `/aucore/smartauth/authorize` redirects to a sign-in page | Wrong paths. SMART discovery is under the FHIR base: `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration`, and authorize is `/aucore/smartauth/oauth/authorize`. |
| Can't find the token endpoint | The correct path is `/aucore/smartauth/oauth/token` (note the `/oauth/` segment). Check the `.well-known/smart-configuration` endpoint for the canonical URLs. |

## Resources

- [SMART App Launch Specification (HL7)](https://build.fhir.org/ig/HL7/smart-app-launch/app-launch.html)
- [SmileCDR SMART on FHIR Documentation](https://smilecdr.com/docs/smart/)
- [Sparked FHIR Server Configuration (GitHub)](https://github.com/aehrc/sparked-fhir-server-configuration)
- [SMART App Registration Guide (GitHub)](https://github.com/aehrc/sparked-fhir-server-configuration/blob/main/docs/SMART-APP-REGISTRATION.md)
