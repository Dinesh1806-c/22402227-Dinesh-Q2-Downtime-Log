    for r in v3_reasons:
        nr = ReasonCode(
            taxonomy_version_id=v4.id,
            code=r.code,
            label=r.label,
            sort_order=r.sort_order,
            supervisor_only=r.supervisor_only,
            extra_input_rule=r.extra_input_rule,
            active=True,
        )
        session.add(nr)
        session.flush()
        children = session.query(ReasonCode).filter(ReasonCode.parent_id == r.id).order_by(ReasonCode.sort_order).all()
        for c in children:
            session.add(ReasonCode(
                taxonomy_version_id=v4.id,
                parent_id=nr.id,
                code=c.code,
                label=c.label,
                sort_order=c.sort_order,
                supervisor_only=c.supervisor_only,
                extra_input_rule=c.extra_input_rule,
                active=True,
            ))
        # v4 change: add Sensor/IO fault under Machine breakdown
        if r.code == "MB":
            session.add(ReasonCode(
                taxonomy_version_id=v4.id,
                parent_id=nr.id,
                code="MB-SENSOR",
                label="Sensor/IO fault",
                sort_order=6,
                supervisor_only=False,
                extra_input_rule=None,
                active=True,
            ))
    session.flush()

    # Sample stops (exact)
    stops = [
        ("S-1001", "M01", "2026-11-10T06:12:00+05:30", "2026-11-10T06:31:00+05:30"),
        ("S-1003", "M05", "2026-11-10T13:40:00+05:30", "2026-11-10T14:25:00+05:30"),
        ("S-1004", "M05", "2026-11-10T14:25:00+05:30", "2026-11-10T14:40:00+05:30"),
        ("S-1005", "M09", "2026-11-10T21:30:00+05:30", "2026-11-10T22:30:00+05:30"),
        ("S-1006", "M09", "2026-11-10T22:50:00+05:30", None),
        ("S-1007", "M13", "2026-11-11T05:40:00+05:30", "2026-11-11T06:20:00+05:30"),
        ("S-1008", "M21", "2026-11-10T10:00:00+05:30", "2026-11-10T10:03:00+05:30"),
        ("S-1009", "M21", "2026-11-10T10:03:00+05:30", "2026-11-10T10:41:00+05:30"),
    ]
    for sid, mname, start, end in stops:
        session.add(RawStop(
            stop_id=sid,
            machine_id=machine_by_name[mname].id,
            start_ts=start,
            end_ts=end,
            source="machine_feed",
            created_at=start,
        ))

    session.commit()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# DB-level immutability guards: signed snapshots can never be updated/deleted,
# and amendment_logs is strictly append-only (UPDATE/DELETE abort at the engine).
IMMUTABILITY_TRIGGERS = [
    (
        "trg_shift_signoffs_no_update",
        "BEFORE UPDATE ON shift_signoffs BEGIN SELECT RAISE(ABORT, 'shift_signoffs is immutable'); END",
    ),
    (
        "trg_shift_signoffs_no_delete",
        "BEFORE DELETE ON shift_signoffs BEGIN SELECT RAISE(ABORT, 'shift_signoffs is immutable'); END",
    ),
    (
        "trg_amendment_logs_no_update",
        "BEFORE UPDATE ON amendment_logs BEGIN SELECT RAISE(ABORT, 'amendment_logs is append-only'); END",
    ),
    (
        "trg_amendment_logs_no_delete",
        "BEFORE DELETE ON amendment_logs BEGIN SELECT RAISE(ABORT, 'amendment_logs is append-only'); END",
    ),
]


def init_db():
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        for name, body in IMMUTABILITY_TRIGGERS:
            conn.exec_driver_sql(f"CREATE TRIGGER IF NOT EXISTS {name} {body}")
    db = SessionLocal()
    try:
        seed_db(db)
    finally:
        db.close()
