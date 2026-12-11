# ADR 0005: One IG catalogue; this repo declares, each system applies, sparked-status observes

- **Status**: Accepted. Decided by Kyle Pettigrew on 12 Dec 2026, after the December 2026 connectathon's IG loads were done by hand.
- **Technical scope**: this repository (to be renamed `aehrc/sparked-services`), `aehrc/sparked-status`, `aehrc/fhir-ig-feeder`, `aehrc/sparked-argo`; the `hl7au` test kit and Inferno platform repositories by proposal only.

## Context

For the December 2026 connectathon, AU Base 7.0.0-preview1, AU Core 3.0.0-preview1 and AU PS 1.1.0-draft reached Smile `aucore` (#148, #158), tx.dev (the `fhir-ig-feeder` Publish package workflow, then a rolling restart of Ontoserver), the test kits and Inferno, each by hand, following [docs/runbooks/ig-release.md](../runbooks/ig-release.md). No IG Release Tracking issue (template 07) was opened for any of the three.

The fact "Sparked serves IG X at version Y" is written down separately in:

- the Smile seed: `startup_installation_specs` in `module-config/simplified-multinode.yaml`, `module-config/packages/*.json`, the mappedFiles in `module-config/values-common.yaml` and the rendered `deploy/smilecdr/mapped-files.yaml`;
- the `hl7au-dev` Atomio feed that tx.dev syndicates from;
- each kit's `config.<version>.json`, and the Inferno platform's Gemfiles, warmer list and kit pages;
- the event manifest's `servers[].igs` (`events/2026-12-melbourne.yaml`);
- `data/ig-releases.toml` and `data/expected-suites.toml` in `aehrc/sparked-status`;
- the runbook's scope table.

Nothing joins them except the runbook. The generated Smile PR needed hand repair: in #148, `scripts/apply_ig_release.py` swapped out AU Base 6.1.1-draft instead of adding beside it, and wrote a Terraform edit that does not parse.

This repository was meant as the front door where people ask the Sparked team for changes. It has since become two more things: the deploy source for Smile (the Argo CD Application `smilecdr` in `aehrc/sparked-argo` reads `module-config/` and `deploy/smilecdr/` from `main`, since #127 and #128), and the home of the event manifests and participant guides. It also still carries `terminology-servers/` and the TX Content Change form (04), whose tx.dev path edits a file nothing has deployed since `aehrc/sparked-argo` #285. So a repository named for the FHIR server looks as if it controls the terminology servers.

The front door has to stay public. Of the 24 IG Release requests since October 2025, 16 were filed by someone other than the release lead, and SMART client requests come from app developers (most recently #168).

## Decision

### Three jobs, three homes

1. **Declare: this repository, renamed `aehrc/sparked-services`, public.** It holds the IG catalogue (below), the event manifests, the participant guides, the request forms, the rendered Confluence and Zulip text, and Smile's own configuration, moved under `smile/` (today's `module-config/`, `deploy/smilecdr/`, `terraform/` and `tfvars/`). It declares which versions tx.dev and Inferno should carry, but holds no credential for either and changes neither.
2. **Apply: each system's own home.** Smile is applied from this repository by Argo CD, as today. tx.dev feed entries are written by `aehrc/fhir-ig-feeder`'s Publish package workflow, and Ontoserver's configuration stays in `aehrc/sparked-argo`. The kits and the Inferno platform stay in their `hl7au` repositories.
3. **Observe: `aehrc/sparked-status`.** It reads the catalogue from this public repository without a credential, compares it with what each target serves (its `ig-versions` check already reads every target), and its IG table becomes the release tracker. Its `data/ig-releases.toml` and `data/expected-suites.toml` are derived from the catalogue or removed. It gains no write credential for any service.

### The catalogue

One file, `igs.yaml`, one entry per package version, with at least:

- `package` and `version`;
- `source`: `registry` (packages.fhir.org, the default) or the URL of a package outside it (a staging build or a branch build);
- `targets`: any of `smile`, `tx-dev`, `inferno`;
- `unversioned_default`: whether an unversioned `$validate` on Smile resolves to it;
- `retired`: set when the version should leave its targets;
- the planned-release fields `ig-releases.toml` has today (expected date, announcement source, date confirmed, event), while the version is not yet published.

The file states what is wanted, never whether it has happened: whether a target serves the version is sparked-status's reading, not a field. The event manifest's `servers[].igs` refers to catalogue entries instead of restating them. The exact schema lands with the Phase 1 PR, with a JSON Schema checked in CI as the event manifests are.

### How a version gets in

- **Watcher.** A scheduled workflow polls packages.fhir.org for each package id in the catalogue and opens a PR adding any new version, with the targets of the previous version as the default.
- **Slim request form.** The IG Release request form (01) stays, cut down, for versions the watcher cannot see: a staging package (AU PS 1.1.0-draft came from `staging.hl7.org.au`, #157) or a branch build (the AU eRequesting R1 branch, #56). It asks for the package id, version, package URL and targets, and its automation opens the same catalogue PR.
- **Merging the catalogue PR is the one human decision.** Everything after it follows from the file.

### How each target follows

- **Smile.** A generator renders the seed specs, package JSONs and mapped files from the catalogue entries that target `smile`, replacing `apply_ig_release.py`'s edits. CI resolves each package's declared dependencies from its `package.json` and fails when a declared version is missing from the catalogue, or when it breaks the `hl7.fhir.uv.extensions.r4` cap in [ADR 0004](0004-uv-extensions-5.3.0-on-aucore.md). The merge is the deploy, as today (runbook step 2.4).
- **tx.dev.** A merge that adds a `tx-dev` entry dispatches `fhir-ig-feeder`'s Publish package workflow, dry run first, then apply. tx.dev loads the entry at its nightly preload (15:00 UTC); nothing restarts it automatically. The feeder's OIDC role trusts only its own `main`, so the write runs in that repository; that a dispatch from this repository can start it with the existing GitHub App is **unverified**.
- **Inferno (proposal to the `hl7au` kit maintainers).** A dispatch carrying the version to each kit's generate workflow, with the PR opened by an App token so CI runs on it, and an automatic kit gem bump in `au-fhir-inferno` backed by a platform CI assertion (runbook section 10, items 3, 6 and 7). These repositories are not Sparked's to change unilaterally; if the maintainers decline, the kits stay manual and the status page still tracks them.
- **Event freezes.** Every automated step reads the event manifest's `freeze` window and holds inside it (runbook constraint 9).

### Confluence and Zulip

The renderer that already turns the event manifest into the participant guide also renders, from the catalogue and the manifest, the Sparked section for the HL7 Confluence track pages and the Zulip announcements ("AU Core X is on the Sparked server, tx.dev and Inferno", freeze start and end, known issues). A person applies and sends them. Nothing in CI writes to `confluence.hl7.org`: its AWS WAF challenges non-browser clients, and getting past that from a runner would mean a personal access token behind a browser identity on HL7's system. Two proposals follow:

- **To HL7 AU, who own the track pages:** keep the version facts on one Sparked-owned Confluence page that the track pages include through the Excerpt Include macro, so one page changes per release instead of five.
- **For Zulip:** after the templates have held for a couple of cycles, a Zulip bot account for the Sparked team posts them from a workflow. Whether chat.fhir.org lets members create bots is **unverified**.

### Forms

- **Retire 04 (TX Content Change).** Its tx.dev path is dead since `aehrc/sparked-argo` #285, and `scripts/update_tx_helm_values.py` and `terminology-servers/` go with it.
- **Retire 07 (IG Release Tracking).** sparked-status's per-stage IG table replaces it.
- **Slim 01 (IG Release request)** as above.
- **Keep 02, 03, 05 and 06** (configuration change, operational request, SMART app registration, general request): these are real requests to the team, and 05's automation works.

### Rename

The repository becomes `aehrc/sparked-services`. GitHub redirects the old URLs (**unverified** for this repository until done). The Argo CD sources that name it (`apps/smilecdr.yaml`, and the parked `apps/fhir-ig-feeders.yaml`) in `aehrc/sparked-argo`, the participant guide and its Confluence links, and this repository's own docs are updated in the same change.

## Consequences

- **The move to `smile/` is one paired change.** The workflows and scripts that read `module-config/` (`validate-config.yml`, `register-smart-clients.yml`, `pr-merged.yml`, `issue-labeled.yml`, `scripts/sync_packages.py`, `scripts/render_smile_mapped_files.py` and others) change with it, and the `valueFiles` in `aehrc/sparked-argo` `apps/smilecdr.yaml` change in a PR merged at the same time, outside an event freeze. Open PRs touching `module-config/` (#150) land or rebase first.
- **The runbook shrinks.** Phase 0, step 1.1 and steps 2.1 to 2.2 become reviewing one catalogue PR; the gotchas that become CI checks (dependency versions, the 5.4.1 cap) leave the table.
- **sparked-status's security design is unchanged.** It still reads public endpoints and a public file, and holds only its own workflow token.
- **Smile's configuration stays public**, so requesters can still read and propose changes to it.
- **One file to keep right instead of about six**, with sparked-status showing any difference between it and the targets.

## Rejected

- **sparked-status as the hub.** Its security design (`docs/security-assessment/design.md` in that repository) rests on the checks holding only their own workflow token and no service credential; a hub that triggers deploys, feed writes or posts breaks that premise. It is also private until DTR approval, so requesters could not see or propose changes, and a monitor that declares its own target marks its own homework. Hosting only the file there removes the first objection, not the other two.
- **Moving Smile's configuration into `aehrc/sparked-argo`.** It would break the workflows that read `module-config/`, hide the configuration from the people who request changes to it, and fix nothing about tx.dev.
- **A new repository just for the catalogue.** An extra repository that splits the event manifests from the catalogue they refer to.
- **Keeping the separate lists and documenting them better.** That is today's runbook.
- **An orchestrator** (Argo Workflows, a custom controller). About two release requests a month, in bursts before events, do not justify one: generated PRs and a drift view are enough.
- **Auto-merging or auto-deploying to Smile.** A bad seed aborts startup (#148, #149) and a large package replacement starts a long expunge (#92); a person merges.
- **Restarting tx.dev automatically.** A rolling restart produces bursts of 503s while replicas rejoin (observed 2 Dec 2026), and the nightly preload is fast enough against a release that takes days.
- **Renovate for IG versions.** Renovate replaces a version; Sparked serves new versions beside the old ones.

## Order

1. **Phase 1:** the catalogue and its schema, sparked-status reading it, the Smile generator with its dependency checks, the rename and the move to `smile/`.
2. **Phase 2:** the tx.dev dispatch, the watcher and the slim 01 form.
3. **Phase 3:** the kit dispatch and gem bump with the `hl7au` maintainers, and the Confluence and Zulip renderers.

## What would reopen it

- sparked-status gaining a write credential for another reason, which removes the main objection to hosting the catalogue there.
- HL7 AU giving Sparked a Confluence service account that its WAF admits, which makes a CI sync of the Sparked page reasonable.
- The `hl7au` maintainers declining the kit dispatch, which leaves Phase 3's kit part manual.
- Release volume rising well beyond a few a month, which would justify more than PR generation.
