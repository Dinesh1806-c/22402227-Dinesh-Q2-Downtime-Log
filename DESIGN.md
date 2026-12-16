# The CNC Shop-Floor Downtime Log — DESIGN

## 1. Overview
Unit-2 shop-floor PWA for capturing CNC downtime, tagging causes fast (gloved hands), surviving flaky Wi-Fi, and producing auditor-grade shift reports. 24 machines / 6 cells / 3 IST shifts (A 06:00–14:00, B 14:00–22:00, C 22:00–06:00).

**Stack:** FastAPI (uvicorn, HTTPS :8080) + SQLite (WAL) + Vanilla JS PWA (Service Worker + IndexedDB). Single box on the shop LAN; no Docker required.
**Users:** Operators (Ravi, Meena, Karthik), Supervisor (Anitha), Manager (Suresh).

## 2. Architecture
| Component | Responsibility |
|---|---|
| **PWA (Vanilla JS)** | Glove-sized tap targets, offline queue (IndexedDB), cached taxonomy, conflict/review badges, supervisor review + sign-off screens, Suresh's live dashboard (SSE polling). |
| **FastAPI** | Auth (PIN → session token), stop ingestion, tag upsert, conflict resolution, shift slicing, reports, sign-off/amendment. OpenAPI for testability. |
| **SQLite (WAL)** | Single source of truth. `journal_mode=WAL`, `foreign_keys=ON`, migrations on boot, nightly file backup. |
| **Sync layer** | Idempotent mutation replay: every offline mutation carries `client_mutation_id` (unique), `device_id`, `client_ts`. Server dedupes on it — replays are safe. |

**Data at rest on tablets:** app shell + active taxonomy + pending mutation payloads only. No PINs, no PII, no reports. Logout / reimage → IndexedDB and Cache Storage wiped. HTTPS (self-signed, trusted on managed tablets) is mandatory for Service Worker.

## 3. Data Model (core)
| Table | Purpose / key fields |
|---|---|
| `users`, `machines` | Roles (`operator/supervisor/manager`), PIN hash; 24 machines with cell. |
| `taxonomy_versions`, `reason_codes` | Versioned trees (`v3`, `v4`), `effective_from`, `status`; reason → sub-reason + extra-input rules + supervisor-only flag. |
| `raw_stops` | **Immutable** feed events: `stop_id, machine_id, start_ts, end_ts(null=open)`. Never updated. |
| `tag_events` | **Append-only** tag log: `raw_stop_id, reason_id, subreason_id, taxonomy_version_id, extra_inputs, tagged_by, device_id, client_ts, server_ts, client_mutation_id, state(active/superseded/conflict)`. |
| `downtime_segments` | Reportable units (per shift/date), created by auto-slice or manual split/merge; `supersedes_segment_id` linkage, `active` flag. |
| `shift_signoffs` | `shift_id, shift_date, snapshot_json, snapshot_sha256, signed_by, signed_at` — immutable. |
| `amendment_log` | Append-only: `signoff_id, entity, field, old_value, new_value, changed_by, changed_at, reason` (mandatory, non-empty). |
| `conflict_queue` | Derived + persisted: `raw_stop_id, state(open/resolved), resolution_tag_id, resolved_by`. |

**Indexes:** `raw_stops(machine_id,start_ts)`, `tag_events(raw_stop_id,state)`, `downtime_segments(shift_date,shift_id)`, unique `tag_events(client_mutation_id)`.

## 4. The Four Open Design Questions

### Q1 — Glove-friendly speed (Anitha) vs. strict accuracy (Suresh)
**Decision: 2-tap provisional tagging for operators; strictness is enforced at sign-off, not at the tap.**
- Operator flow: tap stop → tap **Reason** → tap **Sub-reason**. Saved instantly; never blocked, never a modal form.
- Extra-input rules (comment ≥10 chars, `PN-xxxxx`) and the supervisor-only reason (`Planned maint / No prod`, hidden from operator role) are **not** enforced at tag time. Missing/invalid extras set `state = 'Needs Supervisor Review'` with a reason code (`missing_comment`, `invalid_pn`, `supervisor_only`).
- **Hard gate:** the sign-off screen lists every `Needs Supervisor Review` item; sign-off is blocked until each is completed or explicitly accepted with a reason. Suresh gets accuracy as a *completeness metric* (`% tagged`, `% complete`) instead of blocked operators.
- Result: Anitha's "don't block them" and Suresh's "a wrong reason is worse than no reason" both hold — fast capture, strict exit.

### Q2 — Offline conflict (Ravi TAB-C2 vs Meena on S-1003)
**Decision: append-only tag events + Supervisor Conflict Queue; never silent overwrite.**
- Both tags land in `tag_events` with their own `device_id` and timestamps; nothing is mutated or deleted.
- On sync, a conflict is detected when two **different users** submit different `(reason_id, subreason_id)` for the same `raw_stop`. Both rows get `state='conflict'`, and the stop is pushed to the **Supervisor Conflict Queue**.
- Anitha picks the canonical tag (or enters her own) → winner `active`, loser `superseded` (row preserved with audit metadata). Same-user re-tags resolve last-write-wins by `client_ts` (no conflict).
- Reports use only `active` tags; unresolved conflicts appear as a blocked sign-off item and as an untagged/ambiguous bucket in Suresh's dashboard.

### Q3 — Shift sign-off & immutability
**Decision: sign-off freezes an immutable ShiftSnapshot + SHA-256; later fixes are AmendmentLog rows.**
1. Anitha reviews: conflicts resolved, `Needs Supervisor Review` cleared (or accepted with reasons).
2. Sign-off materializes `snapshot_json` — shift header, raw stops, active segments, tags, per-reason totals, % tagged, open flags — stores it with `SHA-256(snapshot_json)` in `shift_signoffs`, and marks the shift `signed`.
3. Post-sign-off edits (Supervisor/Manager only) **never touch** `snapshot_json`, `raw_stops`, or `tag_events`. Each edit writes an `amendment_log` row: `old_value, new_value, changed_by, changed_at, reason` (mandatory).
4. Verification: `SHA-256(re-serialized snapshot) == stored hash` → proves the signed numbers were not silently altered. Live dashboard shows original → change → who → why, plus a "signed + N amendments" banner.

### Q4 — Shift-boundary crossing & Taxonomy v4 during offline
**Decision: slice at aggregation time; validate offline tags against the taxonomy version cached at tag creation.**
- **Slicing:** `raw_stops` stay whole; report queries intersect each interval with the shift calendar. S-1003 `13:40–14:25` → Shift A `13:40–14:00` = 20 min, Shift B `14:00–14:25` = 25 min (same for S-1005 @22:00, S-1007 @06:00). Open stop (S-1006, `end=null`) uses `min(now, shift_end)` and is flagged `open`. Manual split/merge (Anitha's 40-min → 15 + 25) creates new `downtime_segments` rows superseding auto-sliced ones — raw feed untouched. Contiguous blips (S-1008+S-1009) are merge candidates surfaced in the supervisor queue.
- **Taxonomy v4 @14:00:** every `tag_event` stores `taxonomy_version_id`. A tablet offline through the rollout keeps validating against the **v3 payload cached in IndexedDB**; the tag is accepted on sync because validation is pinned to its cached version, not the server's current version. Server never rewrites old tags; reports resolve labels by stored version, with an optional mapping table for cross-version rollups.

## 5. API Surface (representative)
`POST /api/auth/login|logout` · `GET /api/taxonomy/active` · `POST /api/stops` · `POST /api/tags` (idempotent, batch-capable) · `GET /api/queue/conflicts` · `POST /api/tags/{id}/resolve` · `GET /api/reports/shift?date=&shift=` (sliced) · `GET /api/reports/daily` (drivers, % tagged) · `POST /api/segments/split|merge` · `POST /api/shifts/{id}/signoff` · `POST /api/shifts/{id}/amendments` · `GET /api/shifts/{id}/audit` · `GET /api/live` (Suresh).
All mutating endpoints: role check + server-side validation + audit log.

## 6. Operational Notes
- **Run:** `uvicorn app.main:app --host 0.0.0.0 --port 8080 --ssl-certfile certs/cert.pem --ssl-keyfile certs/key.pem`.
- **Offline test path (README):** disconnect network → open PWA → tag stops → reconnect → Background-Sync flush → verify idempotent replay and conflict queue.
- **Perf:** tag write < 200 ms LAN; full-shift catch-up batch ≤ 500 mutations.
- **Future:** second plant → add `plant_id` to stops/shifts/taxonomy (schema is plant-qualified from day one).
