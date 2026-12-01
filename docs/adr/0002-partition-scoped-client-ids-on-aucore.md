# ADR 0002: Client-assigned ids are unique per partition on aucore (a hand-edited index)

- **Status**: Superseded by [ADR 0003](0003-database-partition-mode-on-aucore.md) on 2026-12-01. aucore moved to a Database Partition Mode database (`aucore_dbpm`) at 13:24 AEDT that day and the database `aucore` that carried this index was dropped at about 17:55 AEDT, so nothing below applies to a live database; it is kept as history.
- **Previous status**: Accepted, applied 2026-12-01 09:02 AEDT on aucore. Decided by Kyle Pettigrew on 1 Dec 2026 ("Apply now", over a snapshot rehearsal first), after the risks below were put to him by two sessions.
- **Technical scope**: the `aucore` node's FHIR database (Aurora PostgreSQL 16.13, cluster `smile-smilecluster-sparkey`, database `aucore`), Smile CDR 2026.05.R01 (HAPI FHIR 8.10.0). Other nodes are unchanged.

## Context

In Smile's standard ("legacy") schema, `hfj_resource` carries the unique constraint `idx_res_type_fhir_id (res_type, fhir_id)` with no partition column, so a client-assigned id (resource type plus id) is unique across every partition, and a soft-deleted resource keeps its id until expunged. On aucore that meant: the same `PUT Patient/x` in two sandbox partitions answered 409 HAPI-0825 in the second, even after the first deleted it; and a participant who PUT the published AU Core test data into a sandbox got 409 on every resource, because `DEFAULT` already holds those ids. The sandbox's own starter data avoids this only by prefixing ids with the sandbox id. Measured on aucore on 1 Dec 2026 with two test sandboxes (aehrc/sparked-sandbox, harness `idprobe.sh`).

HAPI's id resolution is already partition aware in legacy mode (`IdHelperService` adds a partition predicate; the forced-id cache key includes the partition ids), so the global uniqueness comes from that one constraint. Smile's supported route to per-partition ids is Database Partition Mode (`database_partition_mode.enabled`), which needs a fresh database and a reload: HAPI cannot migrate an existing schema between the modes.

## Decision

Replace the constraint with partition-scoped unique indexes, keeping the name so HAPI still maps a same-partition clash to 409:

```sql
begin;
set local lock_timeout = '10s';
alter table hfj_resource drop constraint idx_res_type_fhir_id;
create unique index idx_res_type_fhir_id on hfj_resource (partition_id, res_type, fhir_id);
create unique index idx_res_type_fhir_id_dflt on hfj_resource (res_type, fhir_id) where partition_id is null;  -- DEFAULT rows carry partition_id NULL
commit;
```

Applied from a temporary psql pod in the `smile` namespace (with a temporary NetworkPolicy, both deleted afterwards) using the `smile-smilecluster-aucore` credentials; the write lock lasted about 1.5 s (135,594 rows, 79 MB). Manual cluster snapshot taken first: `sbx-ids-index-pre-20261201`.

Verified on aucore after the change: the same client id 201 in two sandboxes, still 201 after the first deletes it; the published `Patient/hennessy-billy` PUT unprefixed into two sandboxes 201, each reading its own copy; `DEFAULT/Patient/hennessy-billy` unchanged (v1), its `_id` search returning only DEFAULT's copy; DEFAULT metadata, identifier and `_include` searches 200; a DEFAULT write with a sandbox token still 403; a starter load and two tenant-wipe clears fine. A local Smile 2026.05.R01 with the same change kept reads, `_id` search, references, `_include`, `$everything`, history and conditional update and delete per partition with duplicates in DEFAULT and two sandboxes, and restarted cleanly twice.

## Consequences

- **Before any Smile CDR upgrade, a restore, or a switch to Database Partition Mode, read this ADR.** A migration that rebuilds `idx_res_type_fhir_id` on `(res_type, fhir_id)` fails once the same id exists in two partitions. Find duplicates with `select res_type, fhir_id, count(*) from hfj_resource group by 1, 2 having count(*) > 1;`.
- **Revert** (tested in a rolled-back transaction on the live schema before applying; works only while that query returns no rows, so expunge duplicates first):
  ```sql
  begin;
  drop index idx_res_type_fhir_id_dflt;
  drop index idx_res_type_fhir_id;
  alter table hfj_resource add constraint idx_res_type_fhir_id unique (res_type, fhir_id);
  commit;
  ```
- An all-partitions read (`/_ALL/Type/id`) of a duplicated id answers 412 HAPI-1099 "Non-unique ID".
- Conditional create (`If-None-Exist`) of the same identifier in a second partition answered 409 (`hfj_res_search_url`). The supported key `partitioning.conditional_create_duplicate_identifiers.enabled: true` on aucore's persistence module fixes it; set in `module-config/simplified-multinode.yaml` on 1 Dec 2026 (Kyle: "lets turn it on now"), which rolled the node.
- This is a hand edit to a vendor-managed schema; Smile support's view is not yet known. Not tested with duplicates: the consent script's and the AU PS `$summary` module's behaviour (no change observed in the post-checks).

## Rejected

- Database Partition Mode now: needs a fresh database and full reload; planned for after the December 2026 event.
- A Java interceptor or a rewrite in front of Smile mapping ids per tenant: rewrites every id, reference, Bundle URL, header and operation output; weeks of work, and a missed path leaks.
- Telling participants to prefix ids or POST: not enough at an event where loading the same published JSON is the interop test.
- A snapshot rehearsal on a scratch cluster first: chosen against by Kyle for time.

## What would reopen it

Smile support advising against it, a planned Smile upgrade, any sign that a read resolves across partitions, or the move to Database Partition Mode (which supersedes this ADR).
