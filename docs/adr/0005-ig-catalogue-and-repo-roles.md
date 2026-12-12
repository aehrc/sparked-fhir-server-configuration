# ADR 0005: One IG catalogue; this repo declares, each system applies, sparked-status observes

- **Status**: Accepted. Decided by Kyle Pettigrew on 12 Dec 2026, after the December 2026 connectathon's IG loads were done by hand. **Amended 12 Dec 2026** (see [Amendment](#amendment-12-dec-2026)): the repository is named `aehrc/sparked-server-configuration`, not `aehrc/sparked-services`. **Amended again 12 Dec 2026** (see [legacy tx-dev versions](#amendment-12-dec-2026-legacy-tx-dev-versions)): 29 versions tx.dev serves are marked `not_in_feed`, not backfilled. **Amended a third time 12 Dec 2026** (see [versions from mutable hosts](#amendment-12-dec-2026-versions-from-mutable-hosts)): every entry pins its package's sha256, and a branch build's package is committed to this repository.
- **Technical scope**: this repository (renamed `aehrc/sparked-server-configuration` on 12 Dec 2026), `aehrc/sparked-status`, `aehrc/fhir-ig-feeder`, `aehrc/sparked-argo`, `aehrc/sparked-infrastructure`, `aehrc/sparked-renovate-config`; the `hl7au` test kit and Inferno platform repositories by proposal only.

## Context

For the December 2026 connectathon, AU Base 7.0.0-preview1, AU Core 3.0.0-preview1 and AU PS 1.1.0-draft reached Smile `aucore` (#148, #158), tx.dev (the `fhir-ig-feeder` Publish package workflow, then a rolling restart of Ontoserver), the test kits and Inferno, each by hand, following [docs/runbooks/ig-release.md](../runbooks/ig-release.md). No IG Release Tracking issue (template 07) was opened for any of the three.

The fact "Sparked serves IG X at version Y" is written down separately in:

- the Smile seed: `startup_installation_specs` in `module-config/simplified-multinode.yaml`, `module-config/packages/*.json`, the mappedFiles in `module-config/values-common.yaml` and the rendered `deploy/smilecdr/mapped-files.yaml`;
- the `hl7au-dev` Atomio feed that tx.dev syndicates from;
- each kit's `config.<version>.json`, and the Inferno platform's Gemfiles, warmer list and kit pages;
- the event manifest's `servers[].igs` (`events/2026-12-melbourne.yaml`);
- `data/ig-releases.toml` in `aehrc/sparked-status`;
- the runbook's scope table.

Nothing joins them except the runbook. The IG release automation edits the seed in place: in #148, `scripts/apply_ig_release.py` swapped out AU Base 6.1.1-draft instead of adding beside it (runbook step 2.2 still documents replace-in-place as the expected result), and wrote a Terraform edit that does not parse.

This repository was meant as the front door where people ask the Sparked team for changes. It has since become two more things: the deploy source for Smile (the Argo CD Application `smilecdr` in `aehrc/sparked-argo` reads `module-config/` and `deploy/smilecdr/` from `main`, since #127 and #128) and the home of the event manifests and participant guides. It also carries `terminology-servers/` and the TX Content Change form (04), whose tx.dev path edits a file nothing has deployed since `aehrc/sparked-argo` #285, and whose tx.hl7 path is dead too: the tx-hl7 feeder is not deployed (`aehrc/sparked-argo` #72, runbook section 1). So a repository named for the FHIR server looks as if it controls the terminology servers.

The front door has to stay public. Of the 24 IG Release requests since October 2025, 16 were filed by someone other than the release lead, and SMART client requests come from app developers (most recently #168).

## Decision

### Three jobs, three homes

1. **Declare: this repository, renamed `aehrc/sparked-server-configuration`, public.** It holds the IG catalogue (below), the event manifests, the participant guides, the request forms, the rendered Confluence and Zulip text, and Smile's own configuration, moved under `smile/` (today's `module-config/`, `deploy/smilecdr/`, `terraform/` and `tfvars/`). It declares which versions tx.dev and Inferno should carry, but stores no credential for them and starts nothing in their repositories: they read the catalogue themselves.
2. **Apply: each system's own home, pulling from the public catalogue.** Smile is applied from this repository by Argo CD, as today. tx.dev feed entries are written by `aehrc/fhir-ig-feeder` (private), which reads the catalogue over plain HTTPS and keeps the write credential it already holds. Ontoserver's configuration stays in `aehrc/sparked-argo`. The kits and the Inferno platform stay in their `hl7au` repositories.
3. **Observe: `aehrc/sparked-status`.** It reads the catalogue without a credential and compares it with what each target serves (its `ig-versions` check already reads every target). It replaces `data/ig-releases.toml` with the catalogue's planned-release fields. Its per-IG check settings (the profile it reads, `kit_gem`, `inferno_suite_prefix`) and `data/expected-suites.toml` (suite ids and kit gem versions, which come from the Inferno platform, not from the catalogue) stay where they are. It gains no write credential for any service it checks.

### The catalogue

One file, `igs.yaml`, one entry per package version, with at least:

- `package` and `version`;
- `source`: `registry` (packages.fhir.org, the default) or the URL of a package outside it (a staging build or a branch build);
- `targets`: any of `smile`, `tx-dev`, `inferno-dev` (staging Inferno), `inferno` (production Inferno);
- `test_data`: the test data set and branch the version needs on `aucore`, when it needs one (runbook Phase 3);
- `dependency_overrides`: a declared dependency satisfied by another version, each with its reason and record, for example `hl7.fhir.uv.extensions.r4` 5.4.1 served as 5.3.0 under [ADR 0004](0004-uv-extensions-5.3.0-on-aucore.md);
- `unversioned_default`: which version the participant guide and sparked-status treat as the unversioned default;
- `retired`: set when the version should leave its targets;
- `not_in_feed`: the targets that serve the version although the feed they pull from does not hold it (only `tx-dev` today; see [the second amendment](#amendment-12-dec-2026-legacy-tx-dev-versions));
- the planned-release fields `ig-releases.toml` has today (expected date, announcement source, date confirmed, event), while the version is not yet published.

The file states what is wanted, never whether it has happened: whether a target serves the version is sparked-status's reading, not a field. The event manifest's `servers[].igs` refers to catalogue entries instead of restating them. The exact schema lands with the Phase 1 PR, with a JSON Schema checked in CI as the event manifests are. CI also enforces runbook constraint 1: an entry whose `source` is not `registry` cannot target `inferno-dev` or `inferno`, because the validator resolves IGs from the registry (`hl7au/au-fhir-inferno` #130).

### What follows from the file, and what does not

- **Adding a version follows from the file.** New versions are added beside the old ones; the generator never replaces a seeded entry. This reverses the replace-in-place behaviour runbook step 2.2 documents, and the runbook changes with Phase 1.
- **Retiring a version does not.** Smile's startup install is additive and an uninstall starts the expunge (runbook steps 2.3 and 2.4, #92), and the feeder workflow only adds or replaces entries. `retired` stops new deploys from seeding the version and marks it for the runbook's manual removal; it removes nothing by itself.
- **`unversioned_default` does not change Smile.** Which version an unversioned profile resolves to on Smile is not set by the seed (runbook step 2.3: superseded StructureDefinitions stay active). The field drives the participant guide's wording and sparked-status's checks only.

### How a version gets in

- **Watcher.** A scheduled workflow polls packages.fhir.org for each package id in the catalogue and opens one PR per run with every new version it found, with the targets of each package's previous version as the default. Coupled IGs therefore usually arrive together; when one arrives alone, the dependency check below fails the PR until its dependencies are added to the same PR (runbook constraint 3).
- **Slim request form.** The IG Release request form (01) stays, cut down, for versions the watcher cannot see: a staging package (AU PS 1.1.0-draft came from `staging.hl7.org.au`, #157) or a branch build (the AU eRequesting R1 branch, #56). It asks for the package id, version, package URL and targets, and its automation opens the same catalogue PR.
- **Merging the catalogue PR is the human decision**, and the merge opens the version's IG Release Tracking issue (07) in this repository automatically, so the tracker stays public.

### How each target follows

- **Smile.** A generator renders the seed specs, package JSONs and mapped files from the catalogue entries that target `smile`, in dependency order, replacing `apply_ig_release.py`. CI resolves each package's declared dependencies from its `package.json` and fails when a declared version is neither in the catalogue nor covered by a `dependency_overrides` entry. ADR 0004's content diff for each release that declares extensions 5.4.1 or later stays a review step (runbook step 2.2); the override records that it was done. The merge is the deploy, as today (runbook step 2.4).
- **tx.dev.** A workflow in `aehrc/fhir-ig-feeder`, on a schedule and on manual dispatch, reads the catalogue, runs its Publish package dry run for each `tx-dev` entry the feed lacks (except those marked `not_in_feed: [tx-dev]`), and applies them. Whether tx.dev's nightly preload (15:00 UTC) picks up an entry added since the last startup has not been observed (runbook step 1.2, **unverified**). Until it has, the entry is loaded by a rolling restart by hand, as in December.
- **Inferno (proposal to the `hl7au` kit maintainers).** The same pull: the kit's generate workflow reads the catalogue for `inferno-dev` and `inferno` entries and opens its PR with an App token so CI runs on it, and an automatic kit gem bump in `au-fhir-inferno` is backed by a platform CI assertion (runbook section 10, items 3, 6 and 7). Staging before production stays a person's call (runbook constraint 8). These repositories are not Sparked's to change unilaterally; if the maintainers decline, the kits stay manual and sparked-status still tracks them.
- **Test data.** Unchanged: the loader and runbook Phase 3. The catalogue's `test_data` field tells the release lead and sparked-status what the version needs.
- **Event freezes.** Every automated step reads the event manifest's `freeze` window and holds inside it (runbook constraint 9).

### Confluence and Zulip

The renderer that already turns the event manifest into the participant guide also renders, from the catalogue and the manifest, the Sparked section for the HL7 Confluence track pages and the Zulip announcements ("AU Core X is on the Sparked server, tx.dev and Inferno", freeze start and end, known issues). A person applies and sends them. Nothing in CI writes to `confluence.hl7.org`: its AWS WAF challenges non-browser clients (the team's own Confluence client works around it with a browser identity; from a runner this is **unverified**), and a runner getting past it would mean a personal access token behind a browser identity on HL7's system. Two proposals follow:

- **To HL7 AU, who own the track pages:** keep the version facts on one Sparked-owned Confluence page that the track pages include through the Excerpt Include macro. For December 2026, a Confluence search on 12 Dec 2026 found five pages carrying Sparked version facts: four track and participant pages in the HA space and the Inferno Test Kit Guide in HAAUCOREWG.
- **For Zulip:** after the templates have held for a couple of cycles, a Zulip bot account for the Sparked team posts them from a workflow. Whether chat.fhir.org lets members create bots is **unverified**.

### Forms

- **Retire 04 (TX Content Change).** Both its paths are dead (Context). `scripts/update_tx_helm_values.py` and `terminology-servers/tx-dev-helm-values.yaml` go with it. `terminology-servers/tx-hl7-helm-values.yaml` stays: the parked `fhir-ig-feeders` ApplicationSet in `aehrc/sparked-argo` names it as its re-enable path.
- **Keep 07 (IG Release Tracking), opened by the catalogue merge** instead of by hand, so requesters can follow a release without access to sparked-status (private until DTR approval, page VPN-only). Its checklist keeps the stages sparked-status cannot read: test data reload, smoke run, the tx.hl7 hand-off and the announcement (runbook Phases 3 and 7).
- **Slim 01 (IG Release request)** as above.
- **Keep 02, 03, 05 and 06** (configuration change, operational request, SMART app registration, general request): these are real requests to the team. 05 registered #168 automatically.

### Rename

The repository became `aehrc/sparked-server-configuration` on 12 Dec 2026 (see [Amendment](#amendment-12-dec-2026); this section first named `aehrc/sparked-services`). GitHub redirects the old web and git URLs (checked 12 Dec 2026: the web URL answers 301 and `git ls-remote` on the old URL reaches the repository), but an OIDC trust matches the token's subject exactly, and an Argo CD project matches source URLs exactly. Everything that names the repository changes in one coordinated set of PRs, outside an event freeze:

- `aehrc/sparked-infrastructure` `sparkey-eks/iam.tf` (`github_repository = "aehrc/sparked-fhir-server-configuration"`): the role this repository's test data workflows assume. A stale trust breaks Load, Clear and Manage Test Data. It was changed first to trust the old name and both forms of the planned `sparked-services` name, so it still has to trust the subject the renamed repository presents (Amendment) before those workflows can assume the role.
- `aehrc/sparked-argo`: `projects/proj-sparked.yaml` `sourceRepos` (both names during the change, or the `smilecdr` Application is refused), `apps/smilecdr.yaml` `repoURL` and `valueFiles`, the parked `apps/fhir-ig-feeders.yaml`, and `scripts/check-smilecdr-pairing.py` (a raw URL to `main/terraform/main.tf`, which the `smile/` move also changes).
- `aehrc/sparked-renovate-config` `renovate-global.json5` `repositories`.
- This repository: the participant guide and its Confluence links, the README and docs. Done on 12 Dec 2026 for the README, docs, request forms, workflows, scripts, catalogue and schemas, except the records of past work (the December 2026 event manifest and the guide and checklist rendered from it, ADRs 0002 and 0003, completed plans and runbooks), which keep the old URLs that GitHub redirects. AWS resources named or tagged with the old name (the IAM role `github-actions-sparked-fhir-server-configuration-ecr`, the `Repository` tag in `smile/terraform/main.tf`, the Secrets Manager inputs in `docs/smile-deploy-inputs.md`) keep it: they are real resource names and tags.

The move to `smile/` (Consequences) is one pull request here and one in `aehrc/sparked-argo`, merged in that order: `module-config/`, `deploy/smilecdr/`, `terraform/` and `tfvars/` are now `smile/module-config/`, `smile/deploy/`, `smile/terraform/` and `smile/tfvars/`. The relative layout under `smile/` is unchanged, so Terraform's `../module-config` references and its state key stay as they were. #150 rebases onto the moved paths after the move instead of landing first.

## Consequences

- **The move to `smile/` is one paired change.** The workflows and scripts that read `module-config/` (`validate-config.yml`, `register-smart-clients.yml`, `pr-merged.yml`, `issue-labeled.yml`, `scripts/sync_packages.py`, `scripts/render_smile_mapped_files.py` and others) and the relative `../module-config` paths in `terraform/main.tf` change with it, and the `aehrc/sparked-argo` changes above merge at the same time. Open PRs touching `module-config/` or `terraform/` (#150, #161) land or rebase first.
- **The runbook shrinks.** Phase 0, step 1.1 and step 2.1 become reviewing one catalogue PR, and missing dependency versions become a red check. ADR 0004's content diff, retirement, test data and the smoke run stay manual steps.
- **sparked-status keeps no write credential for any service it checks.** Its check workflow also holds `SLACK_BOT_TOKEN` and the (unset) sandbox canary client, which `docs/security-assessment/design.md` in that repository does not list; that document needs correcting regardless of this decision.
- **Smile's configuration stays public**, so requesters can still read it and propose changes to it in the same repository as their request.
- **One file to keep right instead of about six**, with sparked-status showing any difference between it and the targets.

## Rejected

- **sparked-status as the hub.** Its security design rests on reading public endpoints with no write credential for the services it checks; a hub that triggers deploys, feed writes or posts breaks that premise. It is also private until DTR approval, so requesters could not see or propose changes, and a monitor that declares its own target marks its own homework. Hosting only the file there removes the first objection, not the other two.
- **Moving Smile's configuration into `aehrc/sparked-argo`.** Both that and the `smile/` move change paths. The difference: in sparked-argo the configuration is private, so the people who request Smile changes could no longer read it or propose a change beside their request, and the change would fix nothing about tx.dev.
- **A new repository just for the catalogue.** An extra repository that splits the event manifests from the catalogue they refer to.
- **Keeping the separate lists and documenting them better.** That is today's runbook.
- **An orchestrator** (Argo Workflows, a custom controller). About two release requests a month, in bursts before events, do not justify one: generated PRs, pulled applies and a drift view are enough.
- **Pushing from this repository** (dispatching the feeder or kit workflows on merge). It needs a stored token in a public repository with write access to private and cross-organisation repositories; pulling needs none.
- **Auto-merging or auto-deploying to Smile.** A bad seed aborts startup (#148, #149) and a large package replacement starts a long expunge (#92); a person merges.
- **Restarting tx.dev automatically.** A rolling restart drops clients' requests while replicas rejoin: bursts of 503s were seen during the 2 Dec 2026 restart (operator notes, not in the runbook, **unverified** here). Once the nightly preload is seen to pick up new entries, no restart is needed at all.
- **Renovate for IG versions.** Renovate replaces a version; Sparked serves new versions beside the old ones.

## Order

1. **Phase 1:** the catalogue and its schema, sparked-status reading it, the Smile generator with its dependency checks, the auto-opened tracking issue, the rename and the move to `smile/`.
2. **Phase 2:** the feeder's pull of `tx-dev` entries, the watcher and the slim 01 form; record whether the nightly preload picks a new entry up.
3. **Phase 3:** the kit pull and gem bump with the `hl7au` maintainers, and the Confluence and Zulip renderers.

## What would reopen it

- sparked-status gaining a write credential for a service for another reason, which removes the main objection to hosting the catalogue there.
- HL7 AU giving Sparked a Confluence service account that its WAF admits, which makes a CI sync of the Sparked page reasonable.
- The `hl7au` maintainers declining the kit pull, which leaves Phase 3's kit part manual.
- Release volume rising well beyond a few a month, which would justify more than PR generation.

## Amendment, 12 Dec 2026

The repository was renamed to `aehrc/sparked-server-configuration` on 12 Dec 2026, not to the planned `aehrc/sparked-services`. The new name keeps continuity with the old one, and it signals that a merge here is a configuration change: it changes what tx.dev serves and rolls `aucore`. Requesters reach the forms through links, not by the repository's name, so the name need not describe the requests.

Since the rename, the repository's GitHub Actions OIDC token carries the immutable subject `repo:aehrc@3783873/sparked-server-configuration@1080851854` (3783873 is the `aehrc` organisation id, 1080851854 the repository id). A trust that matches the old name, or either form of `sparked-services`, does not match it.

Everything else in this decision stands.

## Amendment, 12 Dec 2026: legacy tx-dev versions

The first dry run of the feeder's catalogue pull (`aehrc/fhir-ig-feeder` run 48948249160, 12 Dec 2026) found 29 of the catalogue's 41 `tx-dev` versions missing from both feeds tx.dev syndicates: `hl7au-dev` (38 entries) and `hl7au-fragments` (6). tx.dev still serves them. The decommissioned tx-dev feeder loaded them between July 2024 and November 2025 (AU Core 0.3.0-ballot's `au-core-patient` has `meta.lastUpdated` 2024-07-26), and neither feed holds them now. They are the catalogue's `tx-dev` versions of AU Base from 4.2.0-preview to 6.0.0-preview (8), AU Core from 0.3.0-ballot to 2.0.0-preview (8), AU PS from 0.1.0-preview to 1.0.0-preview (7) and AU eRequesting from 0.1.0-ballot to 1.0.0-preview (6); `igs.yaml` lists each.

Decided by Kyle Pettigrew on 12 Dec 2026: mark them as legacy, do not backfill the feed. Each carries `not_in_feed: [tx-dev]` in `igs.yaml`. The field means the target serves the version but the feed it pulls from does not hold it, so:

- **The feeder does not add it.** The catalogue pull skips the entry and reports it as not in the feed by catalogue decision, outside its `--max-apply` count.
- **sparked-status still expects it served.** The field changes how the version reached tx.dev, not whether tx.dev should serve it.
- **CI keeps the field honest.** `scripts/ig_catalogue.py` accepts only targets fed from a feed (today `tx-dev`), each also one of the entry's `targets`.

The consequence: these 29 versions are not rebuildable from the feeds. They live only in tx.dev's Ontoserver database, so an Ontoserver rebuilt from the feeds (a fresh database, or a replacement server syndicating the same feeds) would lack them. Restoring them would mean backfilling the feed after all, or loading them by hand. A version that should leave tx.dev is retired as any other; dropping `not_in_feed` instead makes the next pull add it to the feed.

Everything else in this decision stands.

## Amendment, 12 Dec 2026: versions from mutable hosts

A source is mutable when its host can change or remove the bytes behind a URL. A branch build on `build.fhir.org` is: the auto-builder replaces it on every push and removes it with the branch, branches of one repository share a version label, and the response carries no content identity. A version from such a source would otherwise reach each target as whatever the URL served when that target read it.

Decided by Kyle Pettigrew on 12 Dec 2026:

- **Pin and vendor.** Form 01 reads a branch build's package once, records its `sha256` on the entry and commits the file as `ig-packages/<package>-<version>.tgz` (`vendored_file`) in the catalogue PR. `source` stays as provenance; no target reads it. Redistributing pre-publication HL7 AU packages from this public repository is accepted. A vendored package is at most 20 MiB.
- **Branch builds** are accepted only as `https://build.fhir.org/ig/hl7au/<repo>/branches/<branch>/package.tgz`, read from that URL with no redirect from or to build.fhir.org (so the entry records the bytes' URL and no other host's URL leads to an unvendored branch build), and target `smile` only: never `tx-dev`, whose feed takes published packages.
- **staging.hl7.org.au is refused.** It serves plain http only. A requester gives the https copy on hl7.org.au or packages.fhir.org.
- **Smile reads a vendored package through its customerlib bucket**, as it reads the generator jars: `smile/terraform/ig-packages.tf` uploads the committed file, aucore's `copyFiles` fetches it, and the seed installs it with a `file:` packageUrl. `scripts/smile_seed.py` renders all three from the catalogue, and its `--check` fails when they disagree with it. The upload is a local `terraform apply` from the PR branch before the merge, because the merge rolls aucore and a pod whose object is missing does not start. A removal is applied after the merge, once the rolled pod runs, because the pod before it fetches the object again on any restart.
- **`sha256` on every entry**, but a planned registry version not published yet: of the committed file when vendored, else of the package at its source. An entry with a source is pinned when it is added, planned or not, so the watcher has bytes to compare before it moves it to the registry. A `smile.package_url`, where Smile downloads instead of the source, meets the source policy (with hl7.org added, never a branch build or a `file:` path) and carries `smile.package_sha256`, the sha256 of what it serves: IPS 2.0.1's hl7.org copy differs from the registry's in `package.json` only. The existing entries were pinned once by `scripts/backfill_sha256.py`, from the bytes it downloaded (checked against the SHA-1 packages.fhir.org lists where it lists one). The watcher pins each version it adds, and a planned one once it is published. `scripts/ig_catalogue.py --check` holds every vendored file to its pin and refuses an `ig-packages/` file no entry names; `--check-deps` refuses a download from an entry's source or `smile.package_url` that does not match its pin.
- **A release that supersedes a vendored build** with the same bytes is proposed by the watcher as a move to the registry, deleting the file; with other bytes it is reported and left to a person.

AU PS 1.1.0-draft, which Smile already installed from a copy placed in S3 by hand (#158), is the first vendored entry: the registry's bytes match that copy's recorded sha256, so its seed, `copyFiles` and packageUrl stay as they were, and the S3 object becomes a Terraform resource.

The feeder (`aehrc/fhir-ig-feeder`) reads `sha256` and `vendored_file` from `igs.json` in a change of its own. Until then it reads each `tx-dev` entry from its source as before, without checking the pin. The one vendored `tx-dev` entry, AU PS 1.1.0-draft, has no source but the registry, which serves the pinned bytes; a branch build cannot target `tx-dev`.

Everything else in this decision stands.
