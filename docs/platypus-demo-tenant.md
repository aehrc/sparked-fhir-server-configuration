# The Platypus demo tenant on `aucore`

Platypus Health is a patient-held personal health record app that connects to
this server as a SMART App Launch client. It uses two partitions on the `aucore`
node, for different reasons, and the split is easy to get wrong.

| Partition | What Platypus uses it for | Writable |
| --- | --- | --- |
| `DEFAULT` | The curated AU Core dataset it reads as a patient's clinical history, and the shared conformance resources (`Questionnaire`, `StructureDefinition`, `ValueSet`, `CodeSystem`) every tenant needs | No, by design (ADR 0001) |
| `PLATYPUS` (partition 1) | Anything the demo needs to WRITE: patient-contributed observations, form responses, seeded scenario data | Yes |

## What is seeded from this repository, and what is not

Seeded from here:

- `smile/module-config/platypus-clients.json`: the `platypus-health` SMART client.
- `smile/module-config/platypus-users.json`: the `platypus-demo-patient` user.

```bash
python scripts/register_smart_client.py --bulk \
  --clients-file smile/module-config/platypus-clients.json --node aucore
python scripts/manage_smart_users.py --bulk \
  --users-file smile/module-config/platypus-users.json --node aucore
```

Both are idempotent: run them against the live node and existing records are
skipped, not overwritten. That makes them safe as a verification step as well as
a seeding step.

**Not seeded from here:**

- **The `PLATYPUS` partition itself.** It is created through the admin JSON API,
  like every other partition on this server. Partition creation is not currently
  expressed in this repository for any tenant, so making an exception for one
  would be misleading.
- **Test data.** The tenant is deliberately empty of clinical resources at rest.
  What belongs in it depends on the scenario being demonstrated, so it is loaded
  as an operational act (see `aehrc/sparked-test-data-loader`), not held here.

## The expo logins

Two read-only accounts launch into the `PLATYPUS` partition alone, for the
Platypus demo at the SNOMED CT Expo (October 2026):

| Account | Launch patient | What it shows |
| --- | --- | --- |
| `platypus-expo-patient` | `platypus-banks-mia-leanne` (the tenant's one Mia Banks) | The app's import of a scenario: three allergies the demo vault disagrees with, a refuted hypertension the app hides, a resolved urinary tract infection, and a "No current problems or disability" statement the app retires because the records it brings contradict it |
| `platypus-expo-other` | `platypus-alford-alice` (Alice Alford, a second synthetic patient) | The app asking before it connects the demo vault to someone else's records |

They need no `DEFAULT` grant, because they write nothing. They do need
`FHIR_OP_PATIENT_SUMMARY`: `$summary` is an extended operation, which
`FHIR_ALL_READ` does not cover, so without it a Basic login's summary request is
answered "Access denied" (the read-only preset in `manage_smart_users.py` now
grants it; both accounts were updated through the admin API). With it, a token
from the SMART flow (`patient/*.rs`) fetches the summary too. A grant made
through the admin API took a few minutes to reach a live login, so a 403 in
that window is the old authorities, not a refusal.

The scenario is written onto the tenant's one Mia by
`scripts/seed-platypus-tenant.py --expo-only` in `aehrc/platypus` (also the last
step of its full run). There is deliberately one Mia: a second patient with her
name, birth date and IHI reads as the same person twice. That retires her
absence-only Allergies category; her "No known allergy" is now entered-in-error.

`platypus-demo-patient`'s password was reset on 19 October 2026: the stored copy
no longer authenticated (the account had also locked after five failed logins).
The new value is in `smilecdr-user-passwords`.

## Where the password lives

`PLATYPUS-DEMO-PATIENT`'s password is in AWS Secrets Manager under
`smilecdr-user-passwords`, key `smilecdr-platypus-demo-patient-password`, next to
the admin and devtester passwords:

```bash
aws secretsmanager get-secret-value --secret-id smilecdr-user-passwords \
  --query SecretString --output text \
  | jq -r '."smilecdr-platypus-demo-patient-password"'
```

It is stored rather than derivable. Smile CDR keeps it hashed, so it cannot be
read back off the server, and `manage_smart_users.py` is idempotent: it skips an
existing account rather than resetting it, and prints a generated password only
once at creation. Lose the stored copy and the only route is a reset, which
breaks whoever is currently using the account.

That happened. The password was reset on 2026-08-19 precisely because no copy
survived: it was in neither Secrets Manager nor `smilecdr-users-json` nor this
repo, and the value in a local shell env file no longer authenticated, while the
account's `lastConnected` showed a successful login eight days earlier. Keep the
Secrets Manager entry current if the password is ever changed again.

Note that this account authenticates over HTTP Basic as well as through SMART,
because `security.http.basic.enabled` is true on the `fhir_endpoint` module. A
Basic login carries no client and no scopes, so the client's read-only scope set
does not constrain it. What keeps it out of the curated dataset is the consent
service, verified against this exact account: a `DEFAULT` write returns 403.

## Why this user has a `DEFAULT` grant, when ADR 0001 says vendor tenants should not

`platypus-demo-patient` carries `FHIR_ACCESS_PARTITION_NAME PLATYPUS,DEFAULT`.
That is a deliberate exception to the tenant-scoping ADR 0001 describes, and it
exists because of one concrete failure.

In August 2026, on Smile CDR 2025.11, writing a `QuestionnaireResponse` to
`PLATYPUS` was rejected with *"User does not have access to Questionnaire
resources on the requested partition"*. Smile CDR authorises the write against
the referenced `Questionnaire` type, and conformance/definitional resources live
in the shared `DEFAULT` partition rather than in each tenant. Adding `DEFAULT`
to the user's partition list was recorded then as the fix.

**That is no longer what the grant does.** Measured read-only on live `aucore`
(Smile CDR 2026.05.R01) on 2026-11-30, as this user over HTTP Basic: `GET` of
`DEFAULT/SearchParameter`, `PLATYPUS/SearchParameter`, `DEFAULT/Questionnaire`,
`PLATYPUS/Questionnaire` and `DEFAULT/StructureDefinition` all answer `403 "User
does not have access to <Type> resources on the requested partition"`, while
`GET DEFAULT/Patient` answers `200`. On this build `DEFAULT` inside a list
(`PLATYPUS,DEFAULT`) reaches `DEFAULT`'s partitionable types only, never the
non-partitionable conformance types; a local 2026.05.R01 and 2026.11.R01 behave
the same (see [consent-service-rollout.md](consent-service-rollout.md#non-partitionable-types)).
Whether a `QuestionnaireResponse` write to `PLATYPUS` still needs `Questionnaire`
access on this build was not re-measured; the user's grants are unchanged.

What the `DEFAULT` entry still gives is the authenticated read of the curated
partitionable data, and it grants nothing new in practice: `DEFAULT` is already
anonymously readable, so the session can reach nothing it could not have
reached unauthenticated. It stays write-protected.

The cleaner fix would be for the server not to require local access to a
referenced `Questionnaire` — real `QuestionnaireResponse` resources routinely
reference a questionnaire hosted elsewhere. That is a design question for the
Sparked team rather than something to settle in a tenant's config.

## The scope set is read-only, and that may be wrong

The live `platypus-health` registration carries `patient/*.read` and no write
scope. The client files here record that, because seeding a scope set the server
does not have would be worse than recording the truth.

Platypus's own notes say a granular vitals write scope
(`patient/Observation.c?category=vital-signs`) was applied to this client through
the admin JSON API in July 2026, because `register_smart_client.py --scopes` did
not take effect under `--update-existing`. That scope is not on the server today.
Either it was reverted deliberately or it was lost, and **that should be
established before it is added back here** — the app's write demos target the
`ereq` node's `PLATYPUS` tenant, so a read-only `aucore` client may well be
correct.

If `--scopes` still does not apply on `--update-existing`, that is a bug in
`register_smart_client.py` worth its own issue: it makes the seed file a
statement of intent rather than a source of truth.

## Launch context

The user's default launch context is `Patient/banks-mia-leanne`, the AU Core
sample patient in `DEFAULT`. Because tenant identification is URL-based, the
partition the app connects to decides which copy of that patient it resolves:
connecting to `.../aucore/fhir/DEFAULT` reads the curated one, and connecting to
`.../aucore/fhir/PLATYPUS` reads whatever copy has been seeded there. Seeding a
scenario into `PLATYPUS` therefore means seeding a `Patient` with that id first,
or the launch context resolves to nothing.
