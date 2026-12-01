# ADR 0003: aucore's FHIR database runs in Database Partition Mode

- **Status**: Accepted, applied 2026-12-01 13:24 AEDT on aucore ([#143](https://github.com/aehrc/sparked-fhir-server-configuration/pull/143), merge `820dcb5`). Decided by Kyle Pettigrew on 1 Dec 2026. Supersedes [ADR 0002](0002-partition-scoped-client-ids-on-aucore.md). The old database `aucore` was dropped the same day, so this cannot be undone by a revert (see Rollback).
- **Technical scope**: the `aucore` node's FHIR persistence module, now on database `aucore_dbpm` (Aurora PostgreSQL 16.13, cluster `smile-smilecluster-sparkey`, owner role `aucore`), Smile CDR 2026.05.R01 (HAPI FHIR 8.10.0). Other nodes and the other Smile databases (cluster manager, audit, transaction) are unchanged.

## Context

aucore serves many tenants from one database: the read-only `DEFAULT` partition with the published AU Core and AU PS test data, PLATYPUS, FHIRFROG and one `SBX-<id>` partition per participant sandbox. In Smile's standard ("legacy") schema the unique constraint `idx_res_type_fhir_id (res_type, fhir_id)` has no partition column, so a client-assigned id is unique across every partition. A participant who PUT the published AU Core ids into a sandbox got 409 on every resource, because `DEFAULT` already holds those ids, and the same id could not exist in two sandboxes.

[ADR 0002](0002-partition-scoped-client-ids-on-aucore.md) bridged that on 1 Dec 2026 (09:02 AEDT) by hand-editing the vendor index to be partition scoped, and [#141](https://github.com/aehrc/sparked-fhir-server-configuration/pull/141) (09:48 AEDT) turned on `partitioning.conditional_create_duplicate_identifiers.enabled` so a conditional create of the same identifier works per partition. The index edit worked, but it is a change to a vendor-managed schema that a Smile upgrade can trip over, and it was always meant as a bridge.

Smile's supported route is Database Partition Mode (`database_partition_mode.enabled`), a supported Smile CDR feature in which the partition id is part of every primary key and `(partition_id, res_type, fhir_id)` is unique by the schema itself. HAPI cannot migrate an existing schema between the two modes: a move needs a fresh database and a reload.

## Decision

Run aucore's FHIR persistence module in Database Partition Mode on a new database, `aucore_dbpm`, built beside the old one and switched to in a single commit ([#143](https://github.com/aehrc/sparked-fhir-server-configuration/pull/143)) to the `aucore` persistence block of `module-config/simplified-multinode.yaml`:

```yaml
          database_partition_mode.enabled: true
          db.url: jdbc:postgresql://#{env['AUCORE_DB_URL']}:#{env['AUCORE_DB_PORT']}/aucore_dbpm?sslmode=require
```

The database name is written literally in `db.url` (it used to come from `AUCORE_DB_DATABASE`), so the name and the flag sit next to each other and change in one diff. Host, port, user and password still come from the `smilecdr-db-aucore` secret. The same commit set `package_registry.startup_installation_specs` to eight packages: AU Base 6.1.1-draft and AU Core 2.1.0-draft ahead of the six already listed. The old database served both, and a database built from the six specs alone lacks their 140 StructureDefinitions.

Keys that stay as they were: `partitioning.enabled`, `partition_selection_mode: REQUEST_TENANT`, `tenant_identification_strategy: URL_BASED`, and `partitioning.conditional_create_duplicate_identifiers.enabled: true` (still needed in this mode). `partitioning.default_partition_id` and `database_partition_mode.initial_schema` are unset.

## Consequences

- **The `DEFAULT` partition id is 0, not NULL.** Every `DEFAULT` row in `aucore_dbpm` has `partition_id = 0`. Any SQL, query or dashboard that selects `DEFAULT` with `partition_id is null` must use `partition_id = 0`. Nothing in the consent script, the sandbox engine or the user grants depends on the number: they all address `DEFAULT` by name.
- **The flag and the database name change together, both ways.** Smile does not refuse a mismatch on 2026.05.R01, contrary to the HAPI FHIR documentation ([Database Partition Mode](https://hapifhir.io/hapi-fhir/docs/server_jpa_partitioning/db_partition_mode.html) says the server will detect a mismatch and fail to start), so do not rely on that guard. In rehearsal, a node with the flag on, pointed at a legacy database, started cleanly and wrote 1,471 duplicate SearchParameters with partition id 0 into it; the flag off on a Database Partition Mode database starts and serves an empty `DEFAULT`. Never change one of `database_partition_mode.enabled` and the database name in `db.url` without the other, and never point either mode at a database built in the other.
- **No in-place migration.** Moving aucore back to a legacy schema, or moving another node into this mode, is a fresh database and a reload, as described under "How it was built".
- **History was reset by the copy.** Every `DEFAULT` resource is at `versionId` 1 with `meta.lastUpdated` on 1 Dec 2026; earlier versions, `meta.source` and delete tombstones did not carry over (a deleted id answers 404, not 410). The test data content is unchanged.
- **311 StructureDefinitions have new ids.** Packages that carry more than one version of a canonical URL (AU Base 6.1.1-draft and 7.0.0-ballot1, AU Core 2.1.0-draft and 3.0.0-ballot1, and their dependencies) get server-assigned UUID ids, which the rebuild minted afresh. A bookmark of `StructureDefinition/<uuid>` from before 1 Dec 2026 answers 404; lookups by canonical URL are unaffected. The other 649 kept their ids.
- **An all-partitions read of a duplicated id answers 412 HAPI-1099** ("Non-unique ID"), as it did under ADR 0002. Expected: the same id now legitimately exists in several partitions.
- **Upgrades.** Before any Smile CDR upgrade, read this ADR and confirm, from the release notes and with Smile support, that the target version's schema migration handles a Database Partition Mode schema. HAPI FHIR's own command-line migrator takes a flag for this mode (`hapi-fhir-cli migrate-database --flags database-partition-mode`, [Upgrading HAPI FHIR JPA](https://hapifhir.io/hapi-fhir/docs/server_jpa/upgrading.html)); how Smile's startup migration treats this schema is unverified. Rehearse the upgrade on a copy of the cluster restored from a snapshot before running it on aucore. ADR 0002's duplicate-id warning no longer applies: duplicates across partitions are what this schema is designed for.
- **Restores.** A database dump or snapshot of aucore holds a Database Partition Mode schema and must be served with the flag on and under the name in `db.url`. sparked-argo's `docs/runbooks/database-restore.md` names `aucore_dbpm` for the aucore node.

## How it was built and verified (1 Dec 2026)

1. `aucore_dbpm` was created empty, owner `aucore`, on the same Aurora cluster, with the RDS-managed master credential (the `aucore` role cannot create databases). It is outside Terraform `db_users` (see Follow-ups).
2. A throwaway "builder" Smile node (its own embedded cluster manager, flag on, the eight package specs, request validation off, reachable only by port-forward) created the schema and installed the packages, then took the partitions and the data. Request validation was off because several `DEFAULT` resources that live already held are rejected by the validator today.
3. `DEFAULT` was copied by a paged search dump of the live server and a single-transaction restore of PUTs through the builder: 1,502 of 1,502 resources, compared resource by resource against live: 0 missing, 0 extra, 0 different. A final re-dump and compare just before cutover gave the same result.
4. PLATYPUS (partition 1) was copied the same way: 98 of its 111 resources. Its 13 Provenance resources could not be read over REST, because Provenance is not in aucore's `resource_types.supported.whitelist`. FHIRFROG (partition 2) was created empty: frog-runner creates its own fixtures. Sandbox partitions were not copied: none was live at cutover, and the old ones were test sandboxes only.
5. The `hl7.fhir.uv.xver-r5.r4` 0.1.0 package, stored on the old database outside the spec list, was stored on the new one the same way (store only), so Endpoint validation matches.
6. Reads on the builder matched live: StructureDefinition 960 and SearchParameter 1,475 (same URL and version sets), `Patient/hennessy-billy` body, IHI identifier search, `_include`, `$summary` (the same four-entry document), and both AU Core patient profile versions.
7. The builder was stopped, #143 was merged at 13:24 AEDT, and the rolling update kept the old pod serving the old database until the new pod was Ready on `aucore_dbpm` (13:30:59); the old pod was gone at 13:31:47.

Checks on the public server after cutover:

- `DEFAULT` reads identical to a baseline taken before cutover: 960 StructureDefinitions, 1,475 SearchParameters, `$summary` the same four entries; an anonymous `DEFAULT` write refused.
- The published AU Core ids (for example `Patient/hennessy-billy`) PUT unprefixed into two sandboxes: 201 in both, each reading its own copy, `DEFAULT` unchanged.
- A conditional create (`If-None-Exist`) of the same identifier in two sandboxes: 201 in both.
- One sandbox's token on the other sandbox: refused. A `DEFAULT` write with a sandbox token: refused.
- `/_ALL/...` read of a duplicated id: 412 HAPI-1099 (expected, above).
- Sandbox create, starter data load, reset, expiry, the enforcement job and the register reconcile all ran clean on three test sandboxes, since expired. sparked-status stayed green apart from a known, unrelated check.

## Clean-up (1 Dec 2026)

- The builder node, the temporary psql pod and their NetworkPolicies were deleted the same afternoon.
- At about 17:55 AEDT, with the environment owner's approval, the old database `aucore` (legacy schema, ADR 0002 index) was **dropped** and the three manual cluster snapshots taken for this work (`sbx-ids-index-pre-20261201`, `sbx-dbpm-pre-build-20261201`, `sbx-dbpm-pre-cutover-20261201`) were **deleted**.
- A manual cluster snapshot `smile-post-dbpm-20261201` was taken after the drop as the first restore point holding `aucore_dbpm` (no participant data was on the server at the time).

## Rollback

Reverting #143 is **not** a rollback any more: it would point a legacy-mode node at a database name that no longer exists. Going back to a legacy schema is a rebuild in the other direction: a fresh database, a builder node with the flag off, a copy of each partition, then one commit that changes the flag and the database name together, and ADR 0002's index again if per-partition ids are still wanted. Aurora's automated backups keep one day, so a point-in-time restore of the cluster to before the drop is possible only until about 17:55 AEDT on 2 Dec 2026. If the empty `aucore` database described under Follow-ups ever exists, reverting #143 would not fail: the node would build a fresh legacy schema in it and serve an empty `DEFAULT`.

## Follow-ups

- **Terraform `db_users` still says `dbname = "aucore"`** for the `aucore` user, and the Secrets Manager secret `smile-SmileCluster-aucore-sparkey` (copied into `smilecdr-db-aucore`) still carries `dbname` `aucore`, a database that no longer exists. Smile does not read that field any more (`db.url` names `aucore_dbpm`), but a person connecting with the secret's `dbname` reaches nothing; connect to `aucore_dbpm`.
- **Changing that line to `aucore_dbpm` rotates the aucore password**, so it was left out of this change. A read-only `terraform plan` on 1 Dec 2026 with the change showed: the secret updated in place (description only); its `aws_secretsmanager_secret_version` replaced, because `secret_string_wo_version` hashes the user, host, database name, master secret and port; and all seven `create_app_user` Lambda invocations replaced, because their trigger hashes every database user's secret version. In the module source (`sdh-deps` v9.0.2, `modules/pgdb`), the replacement version is written with a newly generated password (an ephemeral `random_password` with no keepers). The Lambda then fails to log in as `aucore` with it, connects as the master user and runs `ALTER USER aucore WITH PASSWORD` with the new value; it skips `CREATE DATABASE` because `aucore_dbpm` exists. The other six users log in with their unchanged secrets and the Lambda returns without running SQL. The running aucore pod keeps its open connections, but new ones fail until the External Secrets copy refreshes (hourly, or a forced sync) and the pod restarts. Make that change only as a planned password rotation: apply, force the `smilecdr-db-aucore` sync, restart aucore, check.
- **Until then, a later apply can recreate an empty `aucore` database.** Any apply that changes any database user's secret version re-runs the Lambda for every user. For `aucore` it would fail to connect to the missing database, reset the role's password to the value already in the secret (no change) and run `CREATE DATABASE aucore OWNER aucore`. That empty database is harmless to the server, which does not read it, but misleading; drop it if it appears, or make the `db_users` change in the same planned window.
- PLATYPUS's 13 Provenance resources are restored by putting Provenance back on aucore's whitelist (#145) and re-running the Platypus repository's `scripts/seed-platypus-tenant.py --provenance-only`, which writes them deterministically.

## Rejected

- Staying on ADR 0002's index: a hand edit to a vendor schema, and a Smile upgrade that rebuilds `idx_res_type_fhir_id` fails once duplicates exist.
- Bulk export and import as the transport: slower (about three minutes each way per partition), needs extra configuration and a file host, and keeps no more history than a search dump.
- Switching the live node onto an empty database and loading afterwards: `DEFAULT` would be empty in public for the length of a cold boot and load.
- A second Smile node in the Helm release, or a new Aurora cluster: both change shared configuration or infrastructure for no gain at this size.

## What would reopen it

Smile advising against the mode on Aurora PostgreSQL, a Smile upgrade whose migration does not support it, a supported in-place migration between the modes becoming available, or a defect in the mode that affects reads across partitions.
