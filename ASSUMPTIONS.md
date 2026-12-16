# The CNC Shop-Floor Downtime Log — ASSUMPTIONS

## 1. Roles, Auth & Devices
- Roles: **Operator** (create stops/tags, view own), **Supervisor** (resolve conflicts, clear review queue, split/merge, sign off, amend), **Manager** (reports, live dashboard, amend). Seeded users: Ravi 1111, Meena 2222, Karthik 3333 (operators), Anitha 4444 (supervisor), Suresh 5555 (manager).
- Auth is a shared-tablet PIN login with a short session and a visible "acting as" indicator; server session token lives in memory only (never persisted on the tablet).
- Tablets are 2018 Android, 2 GB RAM, old-but-current Chrome: Service Worker, IndexedDB and `fetch` are assumed available; Background Sync is used with a reconnect-triggered fallback flush.
- Devices are managed and trusted with the deployment's self-signed certificate; HTTPS-only outbound via proxy is satisfied because everything (app + API) is on `:8080`.

## 2. Offline & Data-on-Device
- Wi-Fi on C2/C5 is assumed down for most of a shift; all capture paths must work fully offline and reconcile later.
- "Zero sensitive data on tablets" = no PINs/passwords, no personnel data, no reports/exports, no PII beyond opaque user/machine IDs needed for the mutation queue. Cached: app shell, active taxonomy, pending mutations.
- Shared tablets may be wiped without warning → the device holds no authoritative data; the server is the only source of truth. Logout and an explicit "Clear device data" action wipe IndexedDB + Cache Storage.
- Offline tags carry `device_id`, `client_ts` and `client_mutation_id`; server time is authoritative for `server_ts`/audit, client time is kept for LWW tie-breaks and forensics (assumed drift ≤ a few minutes).

## 3. Stops, Tags & Conflict Semantics
- `raw_stops` come from the automated feed (and manual fallback) and are immutable: `end = null` means still running; feed imperfections (open stops, contiguous blips) are expected data, not errors.
- Operators are **never blocked**: a 2-tap tag is always accepted. Extra-input rules (comment ≥10 chars, `PN-#####+5 digits`) and supervisor-only reasons are validated *after the fact* → `Needs Supervisor Review`.
- **Assumed intent of the review queue:** missing/invalid extras are completed by the supervisor before sign-off; an accepted-as-is item requires a written reason. Sign-off is blocked while the queue is non-empty (exception sign-off is out of scope for v1).
- Conflicts = two different users tagging different reason/sub-reason for one stop (e.g., Ravi "Waiting for material" vs Meena "Machine breakdown" on S-1003). Both tags persist append-only; nothing is silently overwritten or deleted; supervisor resolution records winner/loser with audit metadata.
- Same user re-tagging their own stop = last-write-wins on `client_ts`; duplicate replays are neutralized by the unique `client_mutation_id`.
- Reports count a stop as *tagged* only when it has one `active` tag; conflict-pending stops are reported separately (they still count as downtime, but are excluded from reason-driver rankings until resolved).

## 4. Shifts, Slicing & Reporting
- Shift calendar: A 06:00–14:00, B 14:00–22:00, C 22:00–06:00, plant-local IST, stored as UTC with local rule evaluation (DST not an issue in IST but the rule is timezone-driven anyway).
- Boundary-crossing stops are attributed by **deterministic intersection at query time**: S-1003 → 20 min Shift A + 25 min Shift B. Raw records are never split or edited; slicing is reproducible from raw data alone.
- Manual split/merge is supervisor-only and applies to reportable segments only, with `supersedes_segment_id` linkage so the auto-sliced original remains derivable (audit trail intact).
- Open stops at report/sign-off time use `min(now, shift_end)` for provisional duration and are flagged `open` in the report and snapshot.
- The daily view assumes Suresh's two headline metrics: **top downtime drivers per shift** (by reason, ranked) and **% of downtime tagged** (tagged duration / total stop duration), refreshed on a live screen (poll/SSE, ~5 s cadence).

## 5. Taxonomy Versioning (v3 → v4 @ 14:00 today)
- Taxonomy versions are immutable once published; v4's exact changes are unknown today, so nothing in the schema depends on a specific v4 code set (codes are data, not code).
- Every tag is validated against the taxonomy version **cached on the device at tag creation** and stores `taxonomy_version_id`; the server accepts a tag whose pinned version was valid at `client_ts`, even if the device never saw v4.
- Old tags are never re-labeled on upgrade. Cross-version reporting uses an optional mapping table; unmapped codes roll up under their original version label (acceptable for v1).
- A device that syncs after the rollout swaps its cached payload on next sync; the next tag then uses v4.

## 6. Sign-Off, Amendments & Audit
- Sign-off is an explicit supervisor action producing a canonical `snapshot_json` + SHA-256. The snapshot is frozen; verification = re-hash and compare.
- Post-sign-off corrections are allowed (Anitha's "nobody should stop me") but only as `amendment_log` rows with old value, new value, user, timestamp, and a **mandatory non-empty reason**; the original snapshot and raw stops are never mutated.
- Amendments are visible in the shift audit view, on Suresh's live screen, and in exports; reports display "signed + N amendments".
- Amendment authority: Supervisor and Manager (matching the brief's roles); operator role has no post-sign-off write path at all.

## 7. Operational & Reliability
- Single-node, single-plant deployment for v1 (second plant later → `plant_id` column assumed sufficient). Volume: hundreds to low thousands of stops/day → SQLite on local disk is adequate.
- WAL mode + nightly file backup; recovery = restore last backup + replay queued device mutations (idempotency makes replay safe).
- Health endpoint + structured logs cover sync failures, conflict backlog, and failed sign-offs.
- Out of scope for the 90-minute slice: PLC/machine-feed integration beyond ingest, SSO, photo attachments, multi-site replication, advanced analytics.
