# ADR 0006: aucore restores the unversioned default after an older install

- **Status**: Accepted. Decided by Kyle Pettigrew on 12 Dec 2026, in #171.
- **Technical scope**: the `aucore` node, Smile CDR 2026.05.R01 (HAPI FHIR 8.10.0); `igs.yaml` (`unversioned_default`), `scripts/restore_unversioned_defaults.py`, `.github/workflows/restore-unversioned-defaults.yml`.

## Context

aucore hosts the latest Sparked IGs, and each IG package it serves declares its own dependencies. AU PS 1.0.0 declares AU Core 2.0.0, which in turn declares AU Base 6.0.0, and both are older than the versions aucore already holds (AU Core 3.0.0-preview1, AU Base 7.0.0-preview1).

**How an unversioned canonical resolves** (HAPI FHIR 8.10.0 source, 12 Dec 2026):

- From the repository, `JpaPersistedResourceValidationSupport` answers a URL without a version with the most recently updated resource (its class comment; the `_lastUpdated` DESC sort on the StructureDefinition search).
- A restart re-runs the startup installs, but an unchanged resource is not written again (HAPI suppresses a no-op update). On 12 Dec 2026 every AU Core, AU Base and AU PS profile on aucore DEFAULT was still at `versionId` 1 from its first install, after several rolls.
- From the package cache, `JpaPackageCache.loadPackageAssetByUrl` serves only the package version marked current, the highest stored, even for a versioned canonical. Storing an older version (`STORE_ONLY`) therefore never makes it resolvable.

So installing AU Core 2.0.0 on the live node makes 2.0.0 the answer to every unversioned AU Core request, and nothing puts 3.0.0-preview1 back. Reproduced on a local HAPI 8.10.0: after `au-core-patient` 3.0.0-preview1 then 2.0.0 were created, unversioned `$validate` used 2.0.0.

## Decision

aucore installs the IG packages a served IG declares, at their declared versions, including older versions of a package it also holds newer. After every roll, the apply re-saves the version `igs.yaml` marks `unversioned_default`, so it is the newest copy of each of its canonical URLs again.

- `scripts/restore_unversioned_defaults.py` lists the default package's canonical resources of the types aucore stores (StructureDefinition, Questionnaire, StructureMap; its whitelist leaves out ValueSet, CodeSystem and ConceptMap, which resolve from the package cache's highest version), finds each one whose newest copy is another version, and re-saves it without changing it: a JSON Patch that adds a marker tag (a tag change is a new version), then a JSON Patch that removes it with `X-Meta-Snapshot-Mode: TAG`, so the tag is dropped rather than kept. Each patch first tests the versionId it read, so a resource written in between is left for the next round. Verified on a local HAPI 8.10.0: an identical write alone is a no-op; the pair writes two versions, leaves the content equal to the package and keeps any other tag, and unversioned `$validate` switches back at once.
- The re-save is JSON Patch, not PUT (amended 12 Dec 2026, after the first run on aucore). aucore validates every FHIR request body (`request_validating.enabled`), and the validator sends these StructureDefinitions' obligation bindings to tx.dev.hl7.org.au, which cannot evaluate a `not-in` filter on the obligation CodeSystem. So a PUT of a resource the server already holds is rejected with 422: all 131 re-saves of the first run on 1158266 failed that way. A JSON Patch body is not a FHIR resource, so the request validator does not read it; the patch only adds or removes the marker tag.
- After any re-save the script clears the validator cache (amended 12 Dec 2026, after the second run). HAPI keeps StructureDefinitions in a cache that never expires and clears it only on a StructureDefinition PUT that changes something, on any package install, and on a restart; a JSON Patch reaches the update without that step. The #176 run re-saved all 131 and the repository was right, but `$validate` kept resolving the unversioned profiles to 2.0.0 and 6.0.0. The script therefore calls Smile's package install for the default package, STORE_ONLY with no dependencies: the package is already stored, so the install writes nothing but clears the cache. A manual run of the same call through reload-ig-config (run 48927774366) switched the resolution back at once.
- `.github/workflows/restore-unversioned-defaults.yml` runs it after every push to main that changes the seed or the catalogue (waiting for the roll), daily, and by hand.
- `python scripts/ig_catalogue.py --check` refuses a package with more than one installed version and no `unversioned_default`, and lists the default each one keeps newest. The tracking issue for an added installed version that is not the default says so.
- On a fresh node the seed lists older versions before newer ones, so the newest is installed last and nothing needs re-saving. "Older" is publication order: FHIR package version order, with a release's prereleases in the order HL7 AU publishes them, draft, then ballot, then preview (AU Core 2.0.0: draft 2025-06-16, ballot 2025-07-31, preview 2025-11-27), not alphabetical (amended 12 Dec 2026; `version_key` in `scripts/ig_catalogue.py`, which `scripts/smile_seed.py` shares).

## Consequences

- Between a roll that installs an older version and the restore run, unversioned requests answer with the older version. The push run waits for the install, then re-saves in rounds while it settles. If the run fails or does not run, the older version keeps answering, silently: a failed run is the only signal. The daily run repairs anything it missed.
- Each re-save adds two history versions to the resource. Nothing reads that history.
- The re-save writes to DEFAULT, which the read-only consent service allows only to curator principals; the workflow uses the `CSIRO_FHIR_AUTH_64` secret, the same credential the package reload workflow uses.
- Moving the default (a new release) is a one-line change of `unversioned_default` in `igs.yaml`; the next run makes that version newest.

## Rejected

- **Leave older dependencies off aucore** (served_by none): keeps the default without machinery, but AU PS 1.0.0's declared AU Core 2.0.0 is not served.
- **Store them only** (`STORE_ONLY`): the package cache serves only the highest version, so they would not resolve.
- **A manual re-save after each install**: the same writes, but a missed step leaves the wrong default with no signal.
