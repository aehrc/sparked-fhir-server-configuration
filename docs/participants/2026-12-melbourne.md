# HL7 Australia Work Group Meeting and FHIR Melbourne Connectathon: Sparked participant guide

<!-- Generated from events/2026-12-melbourne.yaml by scripts/render_event.py. Do not edit by hand: change the manifest or events/templates/, then re-render. -->

_Facts in this guide were last checked on Wed 9 Dec 2026._

This guide covers the services the Sparked program runs for the event: the Sparked FHIR server, the hosted Inferno test kits and the terminology servers. For the agenda, tracks and venue, see the [event page](https://confluence.hl7.org/pages/viewpage.action?pageId=494872196).

Everything here holds **synthetic test data only**. Never send real patient or personal data to any of these services.

## At a glance

| | |
|---|---|
| Event | HL7 Australia Work Group Meeting and FHIR Melbourne Connectathon (Melbourne FHIR Connectathon #28) |
| Dates | Tue 8 to Thu 10 Dec 2026 |
| Venue | Melbourne Connect, 700 Swanston Street, Carlton VIC 3053 |
| Sparked FHIR server | `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT` |
| HL7 AU reference server | `https://fhir.hl7.org.au/aucore/fhir/DEFAULT` |
| Inferno | https://inferno.hl7.org.au |
| Sandboxes | Not offered at this event; see [Sandboxes](#sandboxes) |
| Change freeze | Fri 4 Dec 2026, 17:00 AEDT to Fri 11 Dec 2026, 17:00 AEDT |
| Help | [Sparked FHIR Server topic on Zulip](https://chat.fhir.org/#narrow/channel/179173-australia/topic/Sparked.20FHIR.20Server) |

Programme:

- Tue 8 Dec 2026: HL7 Australia Work Group Meeting
- Wed 9 Dec 2026: FHIR Connectathon, day 1
- Thu 10 Dec 2026: FHIR Connectathon, day 2

## Endpoints

| | Sparked FHIR Server (aucore) | HL7 AU reference FHIR server |
|---|---|---|
| Run by | CSIRO, for the Sparked program | HL7 Australia (not run by Sparked) |
| FHIR base | `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT` | `https://fhir.hl7.org.au/aucore/fhir/DEFAULT` |
| Access | Anonymous read and search, $validate and $summary on the shared DEFAULT partition, which is read-only for participants. The default target of the Inferno AU Core v3.0.0-preview1 and AU PS 1.1.0-draft suites. | Anonymous read and search. The default target of the Inferno AU Core v1.0.0 and v2.0.0 and AU PS 1.0.0 suites. It has no $summary operation and no AU PS Bundles. |
| Software | Smile CDR 2026.05.R01 | Smile CDR 2026.02.R02 |
| SMART configuration | `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration` |  |

**Two servers share the same path.** `smile.sparked-fhir.com/aucore/fhir/DEFAULT` (Sparked) and `fhir.hl7.org.au/aucore/fhir/DEFAULT` (HL7 AU reference server) look alike but are separate systems, run by different teams, holding different IG versions. Check the host before you report a problem, and report it in the right place (see [Help](#help)).

The Sparked server's `DEFAULT` partition is read-only for participants. Reads, searches, `$validate` and `$summary` need no login. Sandboxes are not offered at this event, so there is nowhere on the Sparked server for you to write (see [Sandboxes](#sandboxes)).

**Not on the Sparked server.** Some event tracks use IGs that Sparked does not serve:

- **AU eRequesting 1.0.0**: `https://fhir.hl7.org.au/ereq/fhir/DEFAULT` on the HL7 AU reference FHIR server (not run by Sparked), checked Sat 21 Nov 2026. Sparked's own eRequesting endpoint (`smile.sparked-fhir.com/ereq`) was retired in August 2026 and answers 404. Ask in the AU eRequesting track topic on Zulip (see [Help](#help)) which server the track uses.

## Version map

The Sparked FHIR server carries the latest AU pre-releases (AU Core 3.0.0-preview1, AU Base 7.0.0-preview1, AU PS 1.1.0-draft), which a version-less profile canonical resolves to, alongside the previous ballots and AU PS 1.0.0; the HL7 AU reference server carries the current trial-use releases (AU Core 2.0.0, AU PS 1.0.0). Neither changes for this event. Build to AU Core 2.0.0? Use fhir.hl7.org.au or a local validator. Trying the preview? Use Sparked, and pin a version with profile=<canonical>|<version> when it matters.

| IG | Sparked FHIR Server (aucore) | HL7 AU reference FHIR server |
|---|---|---|
| AU Core | **3.0.0-preview1** (preview, used when no version is given)<br>**3.0.0-ballot1** (ballot) Previous ballot, still loaded.<br>**2.1.0-draft** (draft) Older draft, still loaded.<br>not loaded: 2.0.0 | **2.0.0** (trial-use, used when no version is given)<br>not loaded: 3.0.0-ballot1 |
| AU Base | **7.0.0-preview1** (preview, used when no version is given)<br>**7.0.0-ballot1** (ballot) Previous ballot, still loaded.<br>**6.1.1-draft** (draft) Older draft, still loaded.<br>not loaded: 6.0.0 | not checked |
| AU Patient Summary | **1.1.0-draft** (draft, used when no version is given)<br>**1.0.0** (trial-use) Current trial-use release, still loaded; pin `\|1.0.0` to validate against it. | **1.0.0** (trial-use) |
| International Patient Summary | **2.0.1** (trial-use) | not checked |

Server holdings last checked: Sparked FHIR Server (aucore) Tue 8 Dec 2026; HL7 AU reference FHIR server Tue 8 Dec 2026.

### Validating against a specific version

Add the profile, with its version, to `$validate`. Without `profile` the Sparked server checks base FHIR only.

```bash
curl -s -X POST \
  -H 'Content-Type: application/fhir+json' \
  --data @my-patient.json \
  'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient/$validate?profile=http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient|3.0.0-preview1'
```

Profiles to use on each server for this event:

- Sparked FHIR Server (aucore):
  - AU Core 3.0.0-preview1: `http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient|3.0.0-preview1`
  - AU Core 3.0.0-ballot1: `http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient|3.0.0-ballot1`
  - AU Core 2.1.0-draft: `http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient|2.1.0-draft`
  - AU Base 7.0.0-preview1: `http://hl7.org.au/fhir/StructureDefinition/au-patient|7.0.0-preview1`
  - AU Base 7.0.0-ballot1: `http://hl7.org.au/fhir/StructureDefinition/au-patient|7.0.0-ballot1`
  - AU Base 6.1.1-draft: `http://hl7.org.au/fhir/StructureDefinition/au-patient|6.1.1-draft`
  - AU Patient Summary 1.1.0-draft: `http://hl7.org.au/fhir/ps/StructureDefinition/au-ps-patient|1.1.0-draft`
  - AU Patient Summary 1.0.0: `http://hl7.org.au/fhir/ps/StructureDefinition/au-ps-patient|1.0.0`
  - International Patient Summary 2.0.1: `http://hl7.org/fhir/uv/ips/StructureDefinition/Patient-uv-ips|2.0.1`
- HL7 AU reference FHIR server:
  - AU Core 2.0.0: `http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient|2.0.0`
  - AU Patient Summary 1.0.0: `http://hl7.org.au/fhir/ps/StructureDefinition/au-ps-patient|1.0.0`

Each canonical above is one example profile from its IG; any other profile from the same IG takes the same `|version` suffix.

## Terminology

- **Sparked development terminology server**: `https://tx.dev.hl7.org.au/fhir`. Ontoserver with SNOMED CT-AU and the AU terminology content. No content has been published to it since 2 Dec 2026. Its nightly preload still runs at 02:00 AEDT and reloads the same content; it served no server errors (HTTP 5xx) during the nightly runs of 4 to 7 Dec.
- **HL7 AU reference terminology server**: `https://tx.hl7.org.au/fhir`. Ontoserver run for HL7 Australia; the stable counterpart.

## Test data and identifiers

The shared `DEFAULT` partition of the Sparked FHIR server holds the HL7 AU test data, loaded on Thu 3 Dec 2026:

- **AU Core**: [`aehrc/au-fhir-test-data` at `9ce2d89`](https://github.com/aehrc/au-fhir-test-data/tree/9ce2d89cc605ba89a7ed491e8fb6e1c53c23fc09/au-fhir-test-data-set/au-core) (`sparked-aucore-loadable-2026-12`). A Sparked branch of hl7au/au-fhir-test-data: upstream master at 74a470b (3 Dec 2026) plus commits that make the set loadable on this server.
- **AU Patient Summary**: [`hl7au/au-fhir-test-data` at `74a470b`](https://github.com/hl7au/au-fhir-test-data/tree/74a470b739f73847db22818873d6193e7a05d77a/au-fhir-test-data-set/au-patient-summary) (`master`). Seven of the ten bundles load. `aups-summarywithdiagrep` and the two `aups-referral-endoconsult-*` bundles fail request validation on this server; the referral bundles on DEFAULT are earlier copies loaded by hand. All seven Bundles on the [AU PS 1.1.0-draft examples page](https://hl7.org.au/fhir/ps/1.1.0-draft/en/examples.html) are on the server under their published ids (`aups-basicsummary`, `aups-gpvisit-retrieval`, `aups-noknownx`, `aups-patient-story`, `aups-referral-endoconsult-autogen`, `aups-referral-endoconsult-curated`, `aups-section-emptyreason`); `aups-summarywithdiagrep` is not.

No further reload is planned before the event; the data stays as loaded through the freeze. Since the August load, three AU Core ids were renamed upstream: `Condition/condition-masked` is now `Condition/masked`, `Condition/noknown` is now `Condition/noneknown` and `Observation/observation-masked` is now `Observation/masked`.

The upstream source is [hl7au/au-fhir-test-data](https://github.com/hl7au/au-fhir-test-data) (CC0). Load the same files into your own server with any FHIR client.

Look a resource up by id or by identifier, for example:

```bash
curl -s 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient/hennessy-billy'
curl -s 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient?identifier=http://ns.electronichealth.net.au/id/hi/ihi/1.0|8003608333660645'
curl -s 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Practitioner?identifier=http://ns.electronichealth.net.au/id/hi/hpii/1.0|8003611566719005'
```

About the identifiers in this data (from the [AU test data documentation](https://github.com/hl7au/au-fhir-test-data/blob/master/docs/README.md#synthetic-data-properties)):

- **IHI, HPI-I and HPI-O** numbers come from Services Australia and are reserved for testing in the HI Vendor Test Environment.
- **Medicare card numbers, Medicare provider numbers, PBS prescriber numbers and DVA numbers** come from Services Australia but are **not reserved for testing**. Some may coincide with numbers assigned to real people. Do not use them anywhere outside a test system, and never send them to a production system or an external integration.
- **Ahpra registration numbers** carry a profession prefix (`HAC`) that is not linked to a real profession.
- **ABNs** are deliberately invalid.
- Names are fictional. Addresses are built from real address parts and may match real places.

## Sandboxes

The sandbox service is **not offered** at this event: there are no self-serve sandboxes. To test writes, use your own FHIR server.

The shared `DEFAULT` partition stays available for reads, searches, `$validate` and `$summary` with no login.

## Auth recipes

The Sparked server's discovery documents ([SMART configuration](https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration), [OpenID configuration](https://smile.sparked-fhir.com/aucore/smartauth/.well-known/openid-configuration)) advertise grant types `authorization_code` and `client_credentials`, confidential clients with a shared secret (`client-confidential-symmetric`) and public clients with PKCE `S256`. They list only `openid` and `fhirUser` in `scopes_supported` and advertise neither `permission-v1` nor `permission-v2`.

| | URL |
|---|---|
| SMART configuration | `<FHIR base>/.well-known/smart-configuration`, for example `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration` |
| Issuer | `https://smile.sparked-fhir.com/aucore/smartauth` |
| Authorize | `https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize` |
| Token | `https://smile.sparked-fhir.com/aucore/smartauth/oauth/token` |
| Signing keys (JWKS) | `https://smile.sparked-fhir.com/aucore/smartauth/jwk` |

### No auth: read the shared data

```bash
curl -s 'https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/Patient?_count=5'
```

Sandboxes are not offered at this event, so there are no sandbox clients. Reading the shared data needs no login.

### Shared SMART App Launch client

For this event the Sparked FHIR Server (aucore) has one shared SMART App Launch client, "HL7 AU Connectathon Dec 2026 (shared, read-only)", that any participant's app may use. Checked Wed 9 Dec 2026.

- **Client id**: `connectathon-2026-12`, a public client: no secret, PKCE `S256` required.
- **SMART configuration**: `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration`
- **FHIR base** (the `aud` parameter): `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT`
- **Grant types**: `authorization_code`, `refresh_token`
- **Scopes registered**: `launch launch/patient openid fhirUser offline_access online_access patient/*.read user/*.read`
- **Scope to ask for** (standalone patient launch): `launch/patient openid fhirUser patient/*.read`
- **Redirect URIs** (exactly these): `https://smartforms.csiro.au/`, `https://stage.cvdrisk-i.org.au`, `https://stage.cvdrisk-i.org.au/`, `http://localhost:3000/`, `http://localhost:3000/callback`, `http://localhost:8080/`, `http://localhost:4200/`
- **Login user**: `connectathon-user`. The password is on the [SMART App Launch using Sparked Dev FHIR Server](https://confluence.hl7.org/spaces/HAFWG/pages/441123574/SMART+App+Launch+using+Sparked+Dev+FHIR+Server) page on HL7 Confluence (Login user row), and on the venue slides. The login is shared and read only, and the password changes after the event.
- **In the token**: `patient` is `baratz-toni` and `fhirUser` names `Practitioner/guthrie-aaron`.
- **Token lifetimes**: access token 1 hour, refresh token 24 hours.
- The first sign-in shows a consent screen; your approval is remembered after that.
- Read-only: the shared `DEFAULT` partition refuses writes with or without a token. CSIRO Smart Forms renders and pre-populates questionnaires with this client but cannot save a QuestionnaireResponse.
- With a token, reads of `StructureDefinition`, `SearchParameter` and `Questionnaire` answer 403, although the same reads work without a token. Fetch those without the token.

**Need another redirect URI, or a client of your own?** Ask in the Sparked FHIR Server topic on Zulip (see [Help](#help)), the fastest route during the event, or open a [SMART App Client Registration](https://github.com/aehrc/sparked-fhir-server-configuration/issues/new?template=05-smart-app-registration.yml) issue on this repository. The Sparked team registers clients by hand, so allow some time. The issue form registers a client only; ask on Zulip if you also need a login user.

### Testing your own server in Inferno: bearer token or custom header

The AU Core and AU PS test suites in Inferno take either an access token for your server (the **OAuth Credentials** input) or a custom header such as an API key (the **Header name** and **Header value** inputs). Use one or the other, and use a token or key issued for a test system holding synthetic data, because Inferno sessions are open to anyone with the link.

## Inferno

The AU test kits are hosted at [inferno.hl7.org.au](https://inferno.hl7.org.au).

The site runs release v1.4.2 and stays on it through the change freeze.

| Kit | Version | Suites |
|---|---|---|
| [AU Core Test Kit](https://inferno.hl7.org.au/test-kits/au-core/) | 1.5.0 | [AU Core v3.0.0-preview1](https://inferno.hl7.org.au/suites/au_core_v300_preview1), default server `smile.sparked-fhir.com`<br>[AU Core v2.0.0](https://inferno.hl7.org.au/suites/au_core_v200), default server `fhir.hl7.org.au`<br>[AU Core v1.0.0](https://inferno.hl7.org.au/suites/au_core_v100), default server `fhir.hl7.org.au` |
| [AU PS Test Kit](https://inferno.hl7.org.au/test-kits/au-ps/) | 1.1.0 | [AU PS 1.1.0-draft Test Suite](https://inferno.hl7.org.au/suites/au_ps_v110_draft), default server `smile.sparked-fhir.com`<br>[AU PS 1.0.0 Test Suite](https://inferno.hl7.org.au/suites/au_ps_v100), default server `fhir.hl7.org.au` |

- AU Core Test Kit: The AU Core v3.0.0-ballot1 and v2.1.0-draft suites are no longer offered.

Each suite's FHIR server input (**FHIR Endpoint** in AU Core, **FHIR Server Base Url** in AU PS) starts filled in with the default server shown; change it to your own server. See [Known issues](#known-issues) before a dry run against either default.

## Known issues

Each issue below was last checked on the date shown.

- **SMART discovery lives under the FHIR base, not under smartauth** (checked Wed 9 Dec 2026). `/aucore/smartauth/.well-known/smart-configuration` redirects to the sign-in page, and so does `/aucore/smartauth/authorize` (without `oauth/`). Older Sparked handouts gave those addresses.
  _What to do:_ Use `<FHIR base>/.well-known/smart-configuration`, for example `https://smile.sparked-fhir.com/aucore/fhir/DEFAULT/.well-known/smart-configuration`, and the endpoints it lists (authorize: `https://smile.sparked-fhir.com/aucore/smartauth/oauth/authorize`).
- **An unversioned profile resolves to the newest load** (checked Tue 8 Dec 2026). On Sparked, `$validate?profile=http://hl7.org.au/fhir/core/StructureDefinition/au-core-patient` uses the most recently loaded version, 3.0.0-preview1, and an unversioned AU PS canonical such as `http://hl7.org.au/fhir/ps/StructureDefinition/au-ps-patient` uses 1.1.0-draft. A resource's own unversioned `meta.profile` resolves the same way, even when the `profile` parameter is pinned.
  _What to do:_ Add the version to the canonical (`...au-core-patient|3.0.0-ballot1`, `...au-ps-patient|1.0.0`) when you want another loaded version.
- **$validate without a profile checks base FHIR only** (checked Sat 21 Nov 2026). The server does not apply AU Core profiles by default; a request without `profile` reports base FHIR R4 issues only.
  _What to do:_ Always add `?profile=<canonical>|<version>`.
- **AU Core 2.0.0 and AU Base 6.0.0 are not on Sparked** (checked Sat 21 Nov 2026). `$validate?profile=...|2.0.0` on Sparked returns "Invalid profile. Failed to retrieve profile".
  _What to do:_ Validate against AU Core 2.0.0 with the HL7 FHIR Validator (`-ig hl7.fhir.au.core#2.0.0`) or against the HL7 AU reference server.
- **$validate on fhir.hl7.org.au timed out** (checked Sat 21 Nov 2026). On 21 Nov 2026 every `$validate` request to fhir.hl7.org.au returned HTTP 504 after about a minute; reads and searches answered. That server is not run by Sparked.
  _What to do:_ Use the HL7 FHIR Validator locally with `-ig hl7.fhir.au.core#2.0.0`.
- **The first $validate after a quiet spell can time out** (checked Sat 21 Nov 2026). The first `$validate` on Sparked after an idle period has been seen to return HTTP 504 after about 15 seconds while the validator loads; the next request answers in well under a second.
  _What to do:_ Retry once.
- **$everything is not available anonymously** (checked Sat 21 Nov 2026). `GET Patient/<id>/$everything` on DEFAULT returns 403 "Access denied" without a token.
  _What to do:_ Use `Patient/<id>/$summary` (AU Patient Summary document) or searches with `patient=<id>`.
- **Resource counts are switched off** (checked Sat 21 Nov 2026). `_summary=count` and `_total=accurate` return HTTP 400 (HAPI-2038, HAPI-2037).
  _What to do:_ Page through the search results instead.
- **Binary is not served on DEFAULT** (checked Tue 8 Dec 2026). `Binary` is not an enabled resource type on the Sparked server, so `Binary/creatinine-clearance-pdf-report-1` and `Binary/rh-status-pdf-report-1` are not loaded, and the `presentedForm` URLs of DiagnosticReport `creatinine-clearance-report-1` and `rh-status-report-1` answer 404.
  _What to do:_ Use the files in hl7au/au-fhir-test-data directly.
- **Inferno suites start with two different servers** (checked Tue 8 Dec 2026). The AU Core v3.0.0-preview1 and AU PS 1.1.0-draft suites start with the Sparked server. The AU Core v1.0.0 and v2.0.0 suites and the AU PS 1.0.0 suite start with the HL7 AU reference server, `https://fhir.hl7.org.au/aucore/fhir/DEFAULT`, which Sparked does not run.
  _What to do:_ Set the FHIR server input to your own server. For a dry run against Sparked with an older AU Core suite, put the Sparked FHIR base in **FHIR Endpoint**.
- **AU PS suite inputs that trip up a first run** (checked Tue 8 Dec 2026). Pick a **Bundle Retrieval Method** first: with none, only the CapabilityStatement tests run. **Bundle ID** and **Patient ID** do not combine in one run: with both set, only the Bundle ID tests run. On Sparked, `GET Patient/$summary?identifier=...` answers 405, so a run with **Patient Identifier** fails at the first `$summary` test. The AU PS 1.0.0 suite's default server, fhir.hl7.org.au, has no `$summary` and no AU PS Bundles. The published example "Joyce 07 November 2024" (`aups-referral-endoconsult-autogen`) fails Bundle validation on defects in the example itself (an `example.com` identifier system and the IG Publisher signature), not on your system.
  _What to do:_ For `$summary` on Sparked, use **Patient ID** (for example `hennessy-billy`). For the AU PS 1.0.0 suite, switch the server to Sparked or use the **Bundle URL** method, for example `https://hl7.org.au/fhir/ps/1.1.0-draft/Bundle-aups-basicsummary.json`, which runs with no failures.
- **AU Core failures to expect in a dry run against Sparked** (checked Tue 8 Dec 2026). Runs against Sparked on 8 Dec 2026 failed these tests, all on the server's side or its test data: 1.1.02 in every AU Core suite (the CapabilityStatement lists format codes such as `html/json` that are not mime types); v2.0.0 1.23.08 and v1.0.0 1.20.08 (the Organization ABN identifier type code is unknown to the code system version these suites check against); v1.0.0 1.21.06 (the same for the Practitioner qualification code `AHPRA`); v3.0.0-preview1 SHOULD tests 1.14.11 and 1.17.13 (search by a DVA patient's identifier: no patient with a DVA number has a Composition or DocumentReference).
  _What to do:_ Expect these when you point a suite at Sparked; against your own server, the same tests report on your system.
- **Test data fixes merged on 7 Dec are not loaded this week** (checked Tue 8 Dec 2026). The terminology fixes merged to hl7au/au-fhir-test-data on 7 Dec 2026 ([pull request 251](https://github.com/hl7au/au-fhir-test-data/pull/251)) are not on the Sparked server: the change freeze holds the data as loaded on 3 Dec.
  _What to do:_ They load after the freeze ends on Fri 11 Dec 2026. Until then, the files at the commits in [Test data and identifiers](#test-data-and-identifiers) match the server.
- **Inferno sessions are open to anyone with the link** (checked Sat 21 Nov 2026). Session URLs need no login, results stay for about nine weeks, and resources the tests fetch from your server are kept with the session.
  _What to do:_ Point Inferno only at servers holding synthetic data, and share session links only with people you want to see the results.

## Status

There is no public status page yet. Service announcements go to the Sparked FHIR Server topic on Zulip.

## Change freeze

From Fri 4 Dec 2026, 17:00 AEDT to Fri 11 Dec 2026, 17:00 AEDT, the following stay as described here, except for a fix to an outage:

- Sparked FHIR server: no configuration changes, IG loads or test data reloads
- Inferno (inferno.hl7.org.au): no new release; the test kits stay at the versions in the Inferno section of the participant guide
- Sparked development terminology server (tx.dev.hl7.org.au): no new content is published; the nightly preload still runs at 02:00 AEDT and reloads the same content

## Help

- [Zulip: #australia > Sparked FHIR Server](https://chat.fhir.org/#narrow/channel/179173-australia/topic/Sparked.20FHIR.20Server): The Sparked FHIR server and the test data on it
- [Zulip: #australia > AU Core Track - Melbourne FHIR Connectathon #28](https://chat.fhir.org/#narrow/channel/179173-australia/topic/AU.20Core.20Track.20-.20Melbourne.20FHIR.20Connectathon.20.2328): AU Core track questions
- [Zulip: #australia > AU eRequesting Track - Melbourne FHIR Connectathon #28](https://chat.fhir.org/#narrow/channel/179173-australia/topic/AU.20eRequesting.20Track.20-.20Melbourne.20FHIR.20Connectathon.20.2328): AU eRequesting track questions, including which server the track uses
- [Zulip: #australia > AU Patient Summary Track - Melbourne FHIR Connectathon #28](https://chat.fhir.org/#narrow/channel/179173-australia/topic/AU.20Patient.20Summary.20Track.20-.20Melbourne.20FHIR.20Connectathon.20.2328): AU Patient Summary track questions
- [Zulip: #australia > SMART App Launch Track - Melbourne FHIR Connectathon #28](https://chat.fhir.org/#narrow/channel/179173-australia/topic/SMART.20App.20Launch.20Track.20-.20Melbourne.20FHIR.20Connectathon.20.2328): SMART App Launch track questions
- [Zulip: #australia > Inferno Test Kit feedback and queries](https://chat.fhir.org/#narrow/channel/179173-australia/topic/Inferno.20Test.20Kit.20feedback.20and.20queries): Inferno and the AU test kits
- [Event page (HL7 AU Confluence)](https://confluence.hl7.org/pages/viewpage.action?pageId=494872196): Agenda, tracks, venue and registration
- [Issues on this repository](https://github.com/aehrc/sparked-fhir-server-configuration/issues): A bug in the Sparked FHIR server configuration
