        created_by=user.id,
        created_at=now,
        note=payload.note,
    )
    seg2 = DowntimeSegment(
        raw_stop_id=stop.id,
        source_stop_ids=json.dumps([stop.stop_id]),
        machine_id=stop.machine_id,
        shift_date=s2_date,
        shift_id=s2_shift,
        start_ts=_iso(split_point),
        end_ts=_iso(end),
        duration_sec=int((end - split_point).total_seconds()),
        reason_id=r2.id if r2 else None,
        subreason_id=sr2.id if sr2 else None,
        taxonomy_version_id=version.id if r2 else None,
        completeness="complete" if r2 else None,
        origin="manual_split",
        supersedes_segment_id=prior[0].id if prior else None,
        active=True,
        created_by=user.id,
        created_at=now,
        note=payload.note,
    )
    db.add(seg1)
    db.add(seg2)
    db.flush()
    amendment_rows: list[AmendmentLog] = []
    if affected_signoffs:
        after_state = {
            "stop_id": stop.stop_id,
            "action": "split",
            "split_point_ts": payload.split_point_ts,
            "active_manual_segments": [segment_to_dict(db, seg1), segment_to_dict(db, seg2)],
            "tag_state": stop_tag_state_snapshot(db, stop),
        }
        amendment_rows = add_amendments(
            db,
            affected_signoffs,
            user=user,
            action="split",
            entity_type="stop_split",
            entity_id=stop.stop_id,
            before_value=before_state,
            after_value=after_state,
            reason=payload.amendment_reason or "",
            now_iso=now,
        )
        db.flush()
    db.commit()
    db.refresh(seg1)
    db.refresh(seg2)

    return {
        "ok": True,
        "stop_id": stop.stop_id,
        "machine": machine.name if machine else None,
        "message": "Stop split into 2 contiguous segments. Raw stop remains immutable.",
        "amendment_logged": bool(affected_signoffs),
        "amendment_ids": [a.id for a in amendment_rows],
        "segments": [
            {
                "id": seg1.id, "start_ts": seg1.start_ts, "end_ts": seg1.end_ts, "duration_sec": seg1.duration_sec,
                "shift_date": seg1.shift_date, "shift_id": seg1.shift_id, "reason_code": payload.first_reason_code, "subreason_code": payload.first_subreason_code,
            },
            {
                "id": seg2.id, "start_ts": seg2.start_ts, "end_ts": seg2.end_ts, "duration_sec": seg2.duration_sec,
                "shift_date": seg2.shift_date, "shift_id": seg2.shift_id, "reason_code": payload.second_reason_code, "subreason_code": payload.second_subreason_code,
            },
        ],
    }


@app.post("/api/stops/merge")
def merge_stops(
    payload: MergeRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_role("supervisor", "manager")),
):
    """
    Merge contiguous stops (e.g. S-1008 + S-1009) into one logical downtime segment.
    Raw stops remain immutable.
    """
    if len(payload.stop_ids) < 2:
        raise HTTPException(status_code=400, detail="Provide at least 2 stop_ids to merge")
    stops = []
    for sid in payload.stop_ids:
        stops.append(get_stop_or_404(db, sid))
    # ensure same machine and contiguous
    machine = _ensure_same_machine_and_contiguous(db, stops)
    stops_sorted = sorted(stops, key=lambda x: _parse_iso(x.start_ts))
    merged_start = _parse_iso(stops_sorted[0].start_ts)
    merged_end = _parse_iso(stops_sorted[-1].end_ts)

    # Post-sign-off protection: any stop in a signed-off shift requires amendment_reason.
    affected_signoffs = require_amendment_if_signed(db, merged_start, merged_end, payload.amendment_reason)
    before_state = None
    if affected_signoffs:
        prior_segs: dict[int, DowntimeSegment] = {}
        for st in stops_sorted:
            for sg in active_manual_segments_for_stop(db, st):
                prior_segs[sg.id] = sg
        before_state = {
            "action": "merge",
            "stop_ids": [s.stop_id for s in stops_sorted],
            "stops": [stop_tag_state_snapshot(db, s) for s in stops_sorted],
            "active_manual_segments": [segment_to_dict(db, sg) for sg in prior_segs.values()],
        }

    version = get_taxonomy_by_label(db, payload.taxonomy_version) if payload.taxonomy_version else get_active_taxonomy(db)
    reason = subreason = None
    if payload.reason_code:
        if not payload.subreason_code:
            raise HTTPException(status_code=400, detail="subreason_code required when reason_code is provided")
        reason = get_reason_in_version(db, version, payload.reason_code, parent_id=None)
        subreason = get_reason_in_version(db, version, payload.subreason_code, parent_id=reason.id)

    now = _iso(utcnow())
    # deactivate any prior active segments for these stops
    for s in stops_sorted:
        prior = db.query(DowntimeSegment).filter(DowntimeSegment.raw_stop_id == s.id, DowntimeSegment.active == True).all()  # noqa: E712
        for seg in prior:
            seg.active = False

    # determine shift by merged start
    ts = merged_start.astimezone(IST)
    # reuse shift_for logic inline
    def shift_for(ts: datetime) -> tuple[str, str]:
        local = ts.astimezone(IST)
        d = local.date()
        for day_offset in (0, -1):
            day = d + timedelta(days=day_offset)
            for sid in ("A", "B", "C"):
                ws, we = shift_window(day.strftime("%Y-%m-%d"), sid)
                if ws <= ts < we:
                    return day.strftime("%Y-%m-%d"), sid
        h = local.hour
        if 6 <= h < 14:
            return d.strftime("%Y-%m-%d"), "A"
        if 14 <= h < 22:
            return d.strftime("%Y-%m-%d"), "B"
        if h >= 22:
            return d.strftime("%Y-%m-%d"), "C"
        return (d - timedelta(days=1)).strftime("%Y-%m-%d"), "C"

    shift_date, shift_id = shift_for(merged_start)
    seg = DowntimeSegment(
        raw_stop_id=stops_sorted[0].id,  # primary anchor
        source_stop_ids=json.dumps([s.stop_id for s in stops_sorted]),
        machine_id=machine.id,
        shift_date=shift_date,
        shift_id=shift_id,
        start_ts=_iso(merged_start),
        end_ts=_iso(merged_end),
        duration_sec=int((merged_end - merged_start).total_seconds()),
        reason_id=reason.id if reason else None,
        subreason_id=subreason.id if subreason else None,
        taxonomy_version_id=version.id if reason else None,
        completeness="complete" if reason else None,
        origin="manual_merge",
        active=True,
        created_by=user.id,
        created_at=now,
        note=payload.note,
    )
    db.add(seg)
    db.flush()
    amendment_rows: list[AmendmentLog] = []
    if affected_signoffs:
        after_state = {
            "action": "merge",
            "stop_ids": [s.stop_id for s in stops_sorted],
            "merged_segment": segment_to_dict(db, seg),
            "stops": [stop_tag_state_snapshot(db, s) for s in stops_sorted],
        }
        amendment_rows = add_amendments(
            db,
            affected_signoffs,
            user=user,
            action="merge",
            entity_type="stop_merge",
            entity_id="+".join(s.stop_id for s in stops_sorted),
            before_value=before_state,
            after_value=after_state,
            reason=payload.amendment_reason or "",
            now_iso=now,
        )
        db.flush()
    db.commit()
    db.refresh(seg)

    return {
        "ok": True,
        "merged_stop_ids": [s.stop_id for s in stops_sorted],
        "machine": machine.name,
        "message": "Stops merged into one logical segment. Raw stops remain immutable.",
        "amendment_logged": bool(affected_signoffs),
        "amendment_ids": [a.id for a in amendment_rows],
        "segment": {
            "id": seg.id,