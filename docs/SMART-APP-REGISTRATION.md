# SMART App Registration Guide

Complete guide to registering SMART on FHIR / OIDC clients on the Sparked FHIR Server (SmileCDR).

> **Coming to the HL7 Australia WGM and Melbourne FHIR Connectathon (8 to 10 December 2026)?** Read the [participant guide](participants/2026-12-melbourne.md) first. Sandboxes are not offered at this event, and the shared `DEFAULT` partition is read-only for participants. For SMART App Launch, use the shared event client `connectathon-2026-12` with the login user `connectathon-user`: the guide's [Shared SMART App Launch client](participants/2026-12-melbourne.md#shared-smart-app-launch-client) section has the redirect URIs, the scopes and where to get the password. If your app needs another redirect URI, ask in the Sparked FHIR Server topic on Zulip or see [Connectathon Quick Start](#connectathon-quick-start).

## Key Endpoints

| Node | FHIR Base | Well-Known | Authorize | Token |
|------|-----------|------------|-----------|-------|
| aucore | `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT` | `https://smile.sparked-fhir.com/aucore/smartauth/.well-known/openid-configuration` | `https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize` | `https://smile.sparked-fhir.com/aucore/smartauth/oauth/token` |

| Endpoint | URL |
|----------|-----|
| SMART configuration | `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration` |
| Login Page (aucore) | `https://smile.sparked-fhir.com/aucore/smartauth/signin` |
| Admin Console | `https://smile.sparked-fhir.com/aucore/console` |

The admin console and the admin JSON API (`/aucore/admin-json`) answer only from allowlisted client addresses (the CSIRO VPN; being on a CSIRO site without the VPN is not enough); the gateway refuses everyone else. The registration workflows do not go through the gateway: they call the admin JSON API in-cluster from the `arc-runner-smile-admin` runners.

> **Note**: `aucore` is the only node; `ereq` and `hl7au` were decommissioned on 2026-08-03. Clients are registered on its `smart_auth` module and users on its `local_security` module. The registration scripts target `aucore` by default.

## Client Types

### SMART App Launch (Public Client)

For interactive, user-facing applications (browser apps, mobile apps, EHR launch).

- **Grant Types**: Authorization Code + Refresh Token
- **Secret**: Not required (uses PKCE for security)
- **User Interaction**: Yes - user logs in and approves scopes
- **Typical Scopes**: `launch/patient patient/*.read openid fhirUser offline_access`
- **Token Lifetime**: Access token 1 hour, refresh token 24 hours

### Backend Service (Confidential Client)

For server-to-server integration with no user interaction.

- **Grant Types**: Client Credentials
- **Secret**: Required (auto-generated, 32 characters)
- **User Interaction**: None
- **Typical Scopes**: `system/*.read` or `system/*.*`
- **Token Lifetime**: Access token 1 hour

### Comparison

| Feature | SMART App Launch | Backend Service |
|---------|-----------------|-----------------|
| Grant Type | AUTHORIZATION_CODE + REFRESH_TOKEN | CLIENT_CREDENTIALS |
| Secret Required | No (PKCE) | Yes |
| User Interaction | Yes (login + consent) | No |
| Redirect URIs | Required | Not needed |
| Access Token TTL | 3600s | 3600s |
| Refresh Token TTL | 86400s | N/A |
| Use Case | Patient/clinician-facing apps | Automated pipelines, bulk data |

## Registration Methods

### Method 1: Via GitHub Issue (Recommended)

Best for: Connectathon participants, external developers

1. Go to [Issues > New Issue](../../issues/new/choose)
2. Select **"SMART App Client Registration"**
3. Fill out the form:
   - **Client ID**: Unique identifier (e.g., `my-smart-app`)
   - **Client Name**: Human-readable name
   - **Client Type**: SMART App Launch or Backend Service
   - **Redirect URIs**: Your app's callback URLs (one per line): `https://`, or `http://` on `localhost`, `127.0.0.1` or `[::1]` only
   - **Scopes**: Space-separated SMART scopes: v1 or v2 resource scopes (`patient/`, `user/` or `system/`), plus `launch`, `launch/patient`, `launch/encounter`, `openid`, `fhirUser`, `profile`, `offline_access` and `online_access`
   - **Contact Email**: Your email
   - **Tenant (optional)**: blank for `DEFAULT`; any other tenant is registered automatically only for the GitHub accounts listed for it in [`.github/smart-client-tenants.json`](../.github/smart-client-tenants.json), and otherwise passed to a maintainer

   Field values are plain text. An issue whose body holds HTML (including `<!-- -->` comments) or a link reference definition (`[label]: ...`) is sent back for editing rather than registered.
4. Submit the issue
5. Wait for admin review and `ready-for-automation` label
6. Automation registers the client and posts details to your issue (~1 minute), including the client type, tenant, scopes and redirect URIs it registered

### Method 2: Via Script (CLI)

Best for: Admins, automated deployments, bulk registration

```bash
# Set credentials
export CSIRO_FHIR_AUTH_64="your_base64_credentials"

# Register a SMART App Launch client
python scripts/register_smart_client.py \
  --client-type smart-app-launch \
  --client-id my-app \
  --client-name "My SMART App" \
  --redirect-uris "https://app.example.com/callback,http://localhost:3000/callback" \
  --scopes "launch/patient patient/*.read openid fhirUser offline_access"

# Register a Backend Service client
python scripts/register_smart_client.py \
  --client-type backend-service \
  --client-id my-backend \
  --client-name "My Backend Service" \
  --scopes "system/*.*"

# Dry run (preview only): add --dry-run to any command above
```

Bulk mode (`--bulk --clients-file <file>`) exists, but never point it at `smile/module-config/connectathon-clients.json`; see [Connectathon Quick Start](#connectathon-quick-start).

### Method 3: Via Admin Console (Manual)

Best for: One-off registrations, troubleshooting

1. Go to the [SmileCDR Admin Console](https://smile.sparked-fhir.com/aucore/console)
2. Navigate to **Users & Authorization** > **OpenID Connect Clients**
3. Click **Add Client**
4. Fill out:
   - **Client ID**: Unique identifier
   - **Client Name**: Display name
   - **Authorization Grant Types**: Select `Authorization Code` + `Refresh Token` (for SMART apps) or `Client Credentials` (for backend services)
   - **Authorized Redirect URLs**: Your callback URLs
   - **SMART Scopes > Scopes**: Space-separated scope list
   - **Remember User Approved Scopes**: Yes
5. Click **Create Client**

## Connectathon Quick Start

There are no pre-registered per-participant clients. `connectathon-app-01` to `connectathon-app-08` and `connectathon-backend-*` from `smile/module-config/connectathon-clients.json`, and the users in `smile/module-config/connectathon-users.json`, were not re-seeded after the August 2026 rebuild, by decision ([sparkey-deploy-runbook.md](sparkey-deploy-runbook.md), "Do NOT seed"), and do not exist on aucore. **Never bulk-register either file**: their permissions have drifted from intent, and a bulk run would restore write access to the curated `DEFAULT` data. The `bulk-connectathon` mode of the Register SMART Clients workflow runs the same file, so do not use it either.

### The shared event client (December 2026)

For the December 2026 connectathon (Wed 9 and Thu 10 Dec), aucore has one shared public client and one shared login user, created on 9 Dec 2026 and described to participants in the [participant guide](participants/2026-12-melbourne.md#shared-smart-app-launch-client).

| | |
|---|---|
| Client id | `connectathon-2026-12`, "HL7 AU Connectathon Dec 2026 (shared, read-only)" |
| Client type | Public: grant types `authorization_code` and `refresh_token`, no secret, PKCE `S256` only |
| Scopes | `launch launch/patient openid fhirUser offline_access online_access patient/*.read user/*.read` |
| Partition | `DEFAULT` |
| Redirect URIs (exactly) | `https://smartforms.csiro.au/`, `https://stage.cvdrisk-i.org.au`, `https://stage.cvdrisk-i.org.au/`, `http://localhost:3000/`, `http://localhost:3000/callback`, `http://localhost:8080/`, `http://localhost:4200/` |
| Token lifetimes | Access token 1 hour, refresh token 24 hours |
| Consent | A consent screen on the first login, then approvals are remembered |
| Login user | `connectathon-user` (Smile stores it upper case; signing in with lower case works) |
| User authorities | Read-only: `ROLE_FHIR_CLIENT`, `FHIR_CAPABILITIES`, `FHIR_ALL_READ`, `FHIR_OP_PATIENT_SUMMARY`, `FHIR_ACCESS_PARTITION_NAME` `DEFAULT` |
| Launch contexts | practitioner `Practitioner/guthrie-aaron` (gives `fhirUser`), patient `baratz-toni` (a bare id) |

The password is not in git: participants get it from the venue slides or by Zulip direct message from the Sparked team.

Checked end to end with PKCE on 9 Dec 2026: sign-in, consent, code, then a token response (HTTP 200) with scope `launch/patient patient/*.read openid fhirUser`, `patient` `baratz-toni` and an `id_token`; `GET Patient/baratz-toni` answered 200 and `Observation?patient=baratz-toni` returned entries. `DEFAULT` stays read-only for participants with or without a token, so an app that writes (CSIRO Smart Forms saving a QuestionnaireResponse) cannot save there; rendering and pre-population work. A token user gets 403 on the non-partitionable types (`StructureDefinition`, `SearchParameter`, `Questionnaire`) that anonymous users can read ([smart-auth-config.md](smart-auth-config.md), measured 2026-11-30).

The patient context must be a bare id: Smile copies it verbatim into the token's `patient` claim, and an app builds `Patient/{patient}` from it. `scripts/manage_smart_users.py` stores `--patient-id` bare (a leading `Patient/` is removed) and keeps `Practitioner/<id>` for the practitioner context, which `smile/module-config/smart-post-authorize.js` turns into `fhirUser`.

### Registering another client during the event

Participants ask in the Sparked FHIR Server topic on Zulip (faster during the event) or through the **SMART App Client Registration** issue form ([Method 1](#method-1-via-github-issue-recommended)). The issue workflow registers the client only, never a login user, and does not keep a Backend Service client's secret: register a Backend Service client by hand, so the operator holds the secret and can send it by Zulip direct message.

An operator registers by hand from a workstation on the CSIRO VPN (the admin JSON API answers only allowlisted addresses), one client at a time, dry run first:

```bash
export CSIRO_FHIR_AUTH_64="your_base64_credentials"

# 1. Preview the client
python scripts/register_smart_client.py \
  --client-type smart-app-launch \
  --client-id <app-id> \
  --client-name "<App name> (HL7 AU Connectathon Dec 2026)" \
  --redirect-uris "https://app.example.org/callback,http://localhost:3000/callback" \
  --scopes "launch launch/patient openid fhirUser offline_access patient/*.read" \
  --dry-run

# 2. Register it: the same command without --dry-run

# 3. Only if the app needs a login user of its own: preview, then create
python scripts/manage_smart_users.py \
  --username <app-id>-user \
  --permissions read-only \
  --practitioner-id guthrie-aaron \
  --patient-id baratz-toni \
  --dry-run
```

During the event (the change freeze runs to Fri 11 Dec 2026, 17:00 AEDT) never run the bulk clients or users files, `--update-existing`, `--allow-default-write` or `scripts/sync_smart_auth.py`.

### Participant Handout

Share this with connectathon participants:

```
Sparked FHIR Server - SMART on FHIR Connection Details
=======================================================

FHIR Base URL:     https://smile.sparked-fhir.com/aucore/fhir/DEFAULT
SMART config:      https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration
Authorize URL:     https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize
Token URL:         https://smile.sparked-fhir.com/aucore/smartauth/oauth/token

Client ID:         connectathon-2026-12  (shared, read-only)
Client Secret:     Not needed (public client, PKCE S256)
Scopes:            launch/patient openid fhirUser patient/*.read
Redirect URIs:     https://smartforms.csiro.au/, https://stage.cvdrisk-i.org.au(/),
                   http://localhost:3000/, http://localhost:3000/callback,
                   http://localhost:8080/, http://localhost:4200/
Login user:        connectathon-user  (password on the venue slides)
Patient in token:  baratz-toni

Need another redirect URI? Ask in the Sparked FHIR Server topic on Zulip
(#australia), or open a SMART App Client Registration issue:
https://github.com/aehrc/sparked-server-configuration/issues/new/choose
```

## Important Notes

### Scopes AND Permissions

Registering a client with scopes is only half the equation. The client also needs matching **permissions** in SmileCDR. Without permissions, scope-based access will be denied (HTTP 403) even if scopes are granted during authorization.

> **API note:** The SmileCDR Admin JSON API uses the field name `permissions` (not `grantedAuthorities`) for OIDC client permission definitions.

**Backend Service clients**: The registration script **automatically maps scopes to permissions**. For example:
- `system/*.read` → `ROLE_FHIR_CLIENT` + `FHIR_ALL_READ` + `FHIR_CAPABILITIES` + partition access
- `system/*.*` → All of the above + `FHIR_ALL_WRITE` + `FHIR_TRANSACTION` + `FHIR_ALL_DELETE`, on a tenant only: write scopes against `DEFAULT` are refused (`--allow-default-write` is for a curator client only)

**SMART App Launch clients**: Permissions come from the **user** who logs in and authorizes the app (not the client definition). Users need appropriate roles:
- `ROLE_FHIR_CLIENT`: base role for FHIR access
- `FHIR_ALL_READ`: read access to FHIR resources
- `FHIR_ALL_WRITE`: write access (if needed)
- `FHIR_ACCESS_PARTITION_NAME` with argument `DEFAULT`: access to the DEFAULT partition

### OpenID Connect Security Must Be Enabled

The FHIR endpoint must have **OpenID Connect Security** enabled in its configuration:
- Configuration > fhir_endpoint > Auth: OpenID Connect > **OpenID Connect Security: Yes**
- The dependency must be set to: **smart_auth (SMART Outbound Security)**

If this is disabled, OAuth tokens will be silently ignored and requests will fall through to anonymous access.

### Correct Endpoint Paths

Common mistakes with endpoint URLs:

| Wrong | Correct |
|-------|---------|
| `/aucore/smartauth/authorize` | `/aucore/smartauth/oauth/authorize` |
| `/aucore/smartauth/.well-known/smart-configuration` | `/aucore/fhir/DEFAULT/.well-known/smart-configuration` (under the FHIR base) |
| `/aucore/smartauth/token` | `/aucore/smartauth/oauth/token` |
| `/aucore/oauth/token` | `/aucore/smartauth/oauth/token` |
| `/aucore/smart/token` | `/aucore/smartauth/oauth/token` |

The `/aucore/smartauth/signin` path is the **interactive login page**, not the API token endpoint.

### JWKS Configuration

The SMART auth module requires a properly configured JWKS (JSON Web Key Set) for signing tokens. The server uses:
- **Keystore ID**: `smilecdr-token-signing`
- **Algorithm**: RS256

If you see "Signing JSON Web KeySet (JWKS) is using the example keystore" in the admin console, the JWKS needs to be reconfigured before clients can be created.

## Troubleshooting

**HTTP 403 "Access denied" when using a valid token:**
- Check that OpenID Connect Security is enabled on the FHIR endpoint
- Check that the user/client has appropriate permissions (not just scopes)
- Ensure the token hasn't expired (`expires_in` field in token response)

**HTTP 403 "Forbidden" when requesting a token:**
- You may be hitting the wrong endpoint path (see correct paths above)
- Check that the client exists and is enabled

**Token request returns HTML instead of JSON:**
- You're hitting the login page, not the API endpoint
- Use `/aucore/smartauth/oauth/token` not `/aucore/smartauth/signin`

**Client creation fails in admin console:**
- Ensure the JWKS is properly configured (not using example keystore)
- Check the smart_auth module is running

**"No OpenID Connect modules configured":**
- The SMART Outbound Security module needs to be started on the aucore node
- Check Runtime > Modules in the admin console

## Admin Operations Cheat Sheet

All commands below require:

```bash
export CSIRO_FHIR_AUTH_64="your_base64_credentials"
```

### Connectathon Setup

Do not bulk-register `smile/module-config/connectathon-clients.json` or `smile/module-config/connectathon-users.json` (see [Connectathon Quick Start](#connectathon-quick-start)). Register an event's shared client and each further client one at a time, as below, dry run first.

### Register a Single Client

```bash
# SMART App Launch (public, no secret)
python scripts/register_smart_client.py \
  --client-type smart-app-launch \
  --client-id my-app \
  --client-name "My SMART App" \
  --redirect-uris "https://app.example.com/callback,http://localhost:3000/callback" \
  --scopes "launch/patient patient/*.read openid fhirUser offline_access"

# Backend Service (confidential, secret auto-generated)
python scripts/register_smart_client.py \
  --client-type backend-service \
  --client-id my-backend \
  --client-name "My Backend Service" \
  --scopes "system/*.*"
```

### Create a Single User

```bash
# Read-only user with practitioner launch context
python scripts/manage_smart_users.py \
  --username test-user \
  --given-name Test \
  --family-name User \
  --permissions read-only \
  --practitioner-id guthrie-aaron

# Read-write user
python scripts/manage_smart_users.py \
  --username test-writer \
  --given-name Test \
  --family-name Writer \
  --permissions read-write \
  --practitioner-id guthrie-aaron
```

> **Note:** Passwords are auto-generated and printed to the console. They cannot be retrieved after creation.

### Update Existing Client Permissions

Use `--update-existing` to patch permissions onto clients that were created before permission mapping was added (or created manually via the admin console). Never run it during an event freeze, and never with `smile/module-config/connectathon-clients.json` against the live server (see [Connectathon Quick Start](#connectathon-quick-start)); the commands below show the syntax only:

```bash
# Dry run first to preview changes
python scripts/register_smart_client.py \
  --bulk --clients-file smile/module-config/connectathon-clients.json \
  --update-existing --dry-run

# Apply updates
python scripts/register_smart_client.py \
  --bulk --clients-file smile/module-config/connectathon-clients.json \
  --update-existing
```

This will:
- **Backend Service clients**: Set `ROLE_FHIR_CLIENT`, `FHIR_CAPABILITIES`, `FHIR_ALL_READ`, partition access, and optionally `FHIR_ALL_WRITE` + `FHIR_TRANSACTION` (based on scopes)
- **SMART App Launch clients**: Set `FHIR_ACCESS_PARTITION_NAME: DEFAULT` (partition access)
- Existing permissions are preserved (merge, not replace)

### Check a Client's Permissions

```bash
# Check what permissions a client has
curl -s -H "Authorization: Basic $CSIRO_FHIR_AUTH_64" \
  -H "Content-Type: application/json" \
  "https://smile.sparked-fhir.com/aucore/admin-json/openid-connect-clients/aucore/smart_auth/CLIENT_ID" \
  | python3 -c "import sys,json; d=json.load(sys.stdin); print('Scopes:', d.get('scopes')); print('Permissions:', json.dumps(d.get('permissions',[]), indent=2))"
```

### Test the Token Endpoint

```bash
# Backend Service: get a token
curl -X POST https://smile.sparked-fhir.com/aucore/smartauth/oauth/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials&client_id=CLIENT_ID&client_secret=CLIENT_SECRET"

# Use the token
curl -H "Authorization: Bearer ACCESS_TOKEN" \
  https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient?_count=1
```

### Check That SMART Auth Is Working

```bash
# Check well-known endpoint
curl -s https://smile.sparked-fhir.com/aucore/smartauth/.well-known/openid-configuration | python3 -m json.tool

# Check SMART configuration (served under the FHIR base, per the SMART App Launch spec)
curl -s https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration | python3 -m json.tool
```

---

## How SMART Auth Works

### Architecture

The aucore node has two key modules for SMART auth:

| Module | Type | Role |
|--------|------|------|
| `smart_auth` | SMART Outbound Security | Issues OAuth2/OIDC tokens, handles authorization flows |
| `security_in_smart` | Security Inbound SMART | Validates tokens on incoming FHIR requests, manages users |

### Token Flow: SMART App Launch (Public Client)

```
User's App                SmileCDR smart_auth              SmileCDR FHIR
    │                          │                               │
    │──GET /authorize──────────▶                               │
    │◀─────Login page──────────│                               │
    │──POST credentials────────▶                               │
    │◀─────Scope approval──────│                               │
    │──Approve scopes──────────▶                               │
    │◀─────302 redirect + code─│                               │
    │──POST /oauth/token───────▶                               │
    │  (authorization_code)    │                               │
    │◀─────access_token────────│                               │
    │──GET /fhir/Patient───────┼───(validates token)───────────▶
    │◀─────FHIR response───────┼───────────────────────────────│
```

**Permissions come from the user** who logs in. The client definition only needs scopes and redirect URIs.

### Token Flow: Backend Service (Confidential Client)

```
Server App                 SmileCDR smart_auth              SmileCDR FHIR
    │                          │                               │
    │──POST /oauth/token───────▶                               │
    │  (client_credentials +   │                               │
    │   client_id + secret)    │                               │
    │◀─────access_token────────│                               │
    │──GET /fhir/Patient───────┼───(validates token)───────────▶
    │◀─────FHIR response───────┼───────────────────────────────│
```

**Permissions come from the client definition** (`permissions` field). There is no user involved.

### Permission Mapping

The registration script automatically maps scopes to permissions for backend service clients:

| Scopes | Permissions Set |
|--------|----------------|
| `system/*.read` | `ROLE_FHIR_CLIENT`, `FHIR_CAPABILITIES`, `FHIR_ACCESS_PARTITION_NAME: DEFAULT`, `FHIR_ALL_READ` |
| `system/*.*` | All of the above + `FHIR_ALL_WRITE`, `FHIR_TRANSACTION`, `FHIR_ALL_DELETE` (tenant only; refused on `DEFAULT`) |

For SMART App Launch clients, the script sets `FHIR_ACCESS_PARTITION_NAME: DEFAULT` on the client. All other permissions come from the user account.

### SmileCDR Module Configuration

| Setting | Value |
|---------|-------|
| Issuer URL | `https://smile.sparked-fhir.com/aucore/smartauth` |
| Context Path | `/aucore/smartauth/` |
| CORS Enabled | Yes |
| PKCE Required | No (recommended but not enforced) |
| PKCE challenge methods advertised | `S256` only (`code_challenge_methods_supported` in SMART discovery) |
| Signing Algorithm | RS256 |
| Auth Request Whitelist | `aud,grant_type,scope,launch` |

### Admin Console: Adding a User Manually

If you need to create a user via the admin console instead of the script:

1. Go to **Users & Authorization** > **User Management**
2. Select the module for the aucore node (`security_in_smart`)
3. Click **Add User**
4. Enter **Username**, **Password**, **Given Name**, **Family Name**
5. Under **Default Launch Contexts**, add **Practitioner** with the ID of an existing Practitioner resource (e.g., `guthrie-aaron`)
6. Under **Roles and Permissions**:
   - Set **FHIR Client** to Yes
   - Enable: **FHIR Read (All)**, **FHIR Access Server Capability Statement**
   - Add **Access data in Partition** with argument `DEFAULT`
   - Optionally enable: **FHIR Write (All)**, **FHIR Transaction** (for write access)
7. Click **Create User**

---

## Reference

- [SmileCDR SMART on FHIR Documentation](https://smilecdr.com/docs/smart/)
- [SmileCDR Client Definitions](https://smilecdr.com/docs/smart/client_management.html)
- [SmileCDR OpenID Connect Clients API](https://smilecdr.com/docs/json_admin_endpoints/openid_connect_clients_endpoint.html)
- [SMART App Launch Specification](https://build.fhir.org/ig/HL7/smart-app-launch/app-launch.html)
- [Sparked SMART App Client Configuration (Confluence)](https://confluence.hl7.org/spaces/HAFWG/pages/256515294/Sparked+SMART+App+Client+Configuration)
