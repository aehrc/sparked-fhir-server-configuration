# ADR 0004: aucore stays on hl7.fhir.uv.extensions.r4 5.3.0

- **Status**: Accepted. Decided by Kyle Pettigrew on 2 Dec 2026, after #148 pinned 5.4.1 and #149 removed it again. **Amended 12 Dec 2026** (see [Amendment](#amendment-12-dec-2026)): aucore serves the 5.4.1 extension definitions; the rule against pinning any extensions pack stands.
- **Technical scope**: the `aucore` node's package registry, Smile CDR 2026.05.R01 (HAPI FHIR 8.10.0). Follow-up: #154.

## Context

AU Base 7.0.0-preview1 and AU Core 3.0.0-preview1 declare `hl7.fhir.uv.extensions.r4` 5.4.1, and #148 pinned it in `startup_installation_specs` so the dependency was present before the IGs. On the roll, the install failed and aborted startup:

```
HAPI-1286: Error installing IG hl7.fhir.uv.extensions.r4#5.4.1: HAPI-2875: Cannot change the status of built-in search parameter SearchParameter:topic (with URL http://hl7.org/fhir/SearchParameter/artifact-topic) because it is required for system operation.
```

The new pod's persistence and endpoint modules stayed off, so it never became Ready; the old pod kept serving. #149 removed the pin and aucore booted on 5.3.0.

**Why HAPI refuses it** (read in the HAPI FHIR source, 2 Dec 2026). HAPI PR hapifhir/hapi-fhir#7635 (merged 12 May 2026, in HAPI 8.10.0) made `SearchParamValidatingInterceptor` reject any SearchParameter whose status is not `active` when both hold:

- its URL starts with `http://hl7.org/fhir/SearchParameter/`, and
- one of its bases matches `NON_DISABLEABLE_SEARCH_PARAMS` in `SearchParamRegistryImpl`: `*:url`, `Subscription:*`, `SearchParameter:*` or `Basic:*`.

The intent is to stop a server disabling the search parameters it needs to run. 5.4.1 adds `SearchParameter/artifact-topic`: status `draft`, code `topic`, 23 bases including `SearchParameter`. It matches both tests, so HAPI reads installing it as disabling a built-in, although `artifact-topic` is not one of HAPI's built-in parameters. The list is hard-coded: no Smile or HAPI setting exempts a parameter, and the only bypass is an internal request flag (`SKIP_VALIDATION`) that Smile's own seeding uses. 5.3.0 has no such parameter.

**What 5.3.0 costs us** (diff of the two packages from packages.fhir.org, 2 Dec 2026). 5.4.1 adds 36 resources: 27 StructureDefinitions, 3 ValueSets, 3 CodeSystems and 3 SearchParameters (`artifact-topic`, `any-title`, `nutritionorder-serviceCategory`). AU Base 7.0.0-preview1, AU Core 3.0.0-preview1 and the AU PS 1.1.0-draft CI build reference none of them. Of the 34 extension-pack resources those IGs do reference, 6 differ between the versions, and only in `version-specific-use` annotations, definition text or contexts the IGs do not use (`bodySite`, `capabilitystatement-expectation`, `obligation`, `patient-interpreterRequired`, `procedure-targetBodyStructure`, `structuredefinition-standards-status`). Validation against those IGs is the same on 5.3.0.

## Decision

aucore keeps `hl7.fhir.uv.extensions.r4` 5.3.0. No IG release PR pins 5.4.1 or later, even when the IG declares it, until #154 has shown on a local Smile that 5.4.1 installs without its SearchParameters. The comment above `startup_installation_specs` in `module-config/simplified-multinode.yaml` says the same.

## Consequences

- **Every IG release that declares 5.4.1 or later** (AU PS 1.1.0-draft's CI build does) needs the check below before it ships, as part of runbook step 2.2. If the check finds nothing, the release ships on 5.3.0. If it finds something, the release waits for #154.
- The auto-generated IG release PR may add the 5.4.1 pin back from the IG's dependency list. Review removes it.
- Something new in a later extensions release could make 5.3.0 a real gap; the check catches that too.

The check: list the canonical URLs of every resource in each extensions package, take the ones new since 5.3.0, and search the IG package for them (as `"<url>"` or `"<url>|`). Then compare the `context` and `differential` of each extension the IG references between 5.3.0 and the new version. Any hit means the IG uses something 5.3.0 lacks.

## Rejected

- **Pinning 5.4.1 as it is**: aborts startup (#148, #149).
- **`STORE_ONLY` for 5.4.1**: boots, but stored-only conformance resources are not used for validation (#84, #86), so it gives nothing 5.3.0 does not.
- **Reporting it upstream first**: hapi-fhir has well over a thousand open issues and hundreds of open PRs, and nothing we serve needs 5.4.1 today. Smile support is the better channel if #154's workaround fails.

## What would reopen it

An IG we serve referencing a resource new in 5.4.1 or later (then #154), a Smile CDR upgrade whose HAPI version narrows the check to real built-ins, or #154 proving the install without SearchParameters on a local Smile.

## Amendment, 12 Dec 2026

Decided by Kyle Pettigrew on 12 Dec 2026, in #171, after the IG catalogue's dependency check (ADR 0005) read the live server: "the server exists to host the latest sparked IG's so it having 5.4.1 for 3.0.0 and 1.1.0 aucore and aups makes sense".

**What the server holds.** DEFAULT has no 5.3.0 extension StructureDefinitions, and nothing seeds 5.3.0. It has the 5.4.1 ones, `status: active`, `meta.source` `hl7.fhir.uv.extensions.r4|5.4.1`, written at 2026-12-01 23:05 UTC: the aborted #148 roll installed the StructureDefinitions before `artifact-topic` stopped startup (sampled 12 Dec 2026: `11179-objectClass`, `bodySite`, `data-absent-reason`, `individual-genderIdentity`, `patient-interpreterRequired`).

**What changes.**

- The 5.4.1 extension definitions on DEFAULT are intended, not drift. An IG that declares an older extensions pack (5.2.0, 5.3.0) is served by them, as the IG catalogue's `dependency_overrides` record. The 5.3.0-versus-5.4.1 content check in Consequences is no longer needed for 5.4.1; a release that declares a later extensions pack still gets the same check against 5.4.1.
- `hl7.fhir.uv.extensions.r4#5.4.1` is listed in the catalogue's `provided_by_smile`: present, wanted, and not seeded.

**What still holds.** No seed pins an extensions pack. Besides `artifact-topic`, 5.4.1 carries `SearchParameter/workflow-EpisodeOfCare`, `status: draft`, with `Basic` among its bases, and 5.3.0 carries the same parameter. By the HAPI check described in Context, both match (`Basic:*`), so a 5.3.0 pin would likely abort startup too. That is read from the packages and the rule, not observed on a Smile. So a fresh node has no extension definitions until #154 installs the package without its SearchParameters.
