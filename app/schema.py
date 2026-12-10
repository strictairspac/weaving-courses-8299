VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL CHECK(sequence > 0),
    body TEXT NOT NULL,
    withdrawn INTEGER NOT NULL CHECK(withdrawn IN (0,1))
);
CREATE TABLE IF NOT EXISTS changes (
    change_no INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    body TEXT NOT NULL,
    withdrawn INTEGER NOT NULL,
    UNIQUE (document_id, sequence)
);
CREATE TABLE IF NOT EXISTS policies (
    revision INTEGER PRIMARY KEY AUTOINCREMENT,
    body TEXT NOT NULL,
    author TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS releases (
    generation INTEGER PRIMARY KEY AUTOINCREMENT,
    revision INTEGER NOT NULL REFERENCES policies(revision),
    parent INTEGER REFERENCES releases(generation),
    high_water INTEGER NOT NULL,
    checksum TEXT NOT NULL,
    reason TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS release_documents (
    generation INTEGER NOT NULL REFERENCES releases(generation),
    document_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (generation, document_id)
);
CREATE TABLE IF NOT EXISTS postings (
    generation INTEGER NOT NULL REFERENCES releases(generation),
    term TEXT NOT NULL,
    document_id TEXT NOT NULL,
    frequency INTEGER NOT NULL,
    PRIMARY KEY (generation, term, document_id)
);
CREATE TABLE IF NOT EXISTS live (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    generation INTEGER NOT NULL REFERENCES releases(generation)
);
CREATE TABLE IF NOT EXISTS journal (
    event INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    generation INTEGER,
    details TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS requests (
    actor TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    response TEXT NOT NULL,
    PRIMARY KEY (actor, key)
);
CREATE TABLE IF NOT EXISTS impressions (
    id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    generation INTEGER NOT NULL,
    ids TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS responses (
    impression TEXT NOT NULL REFERENCES impressions(id) ON DELETE CASCADE,
    item TEXT NOT NULL,
    event TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (impression, item, event)
);
CREATE INDEX IF NOT EXISTS changes_by_document ON changes(document_id, change_no DESC);
CREATE INDEX IF NOT EXISTS impression_actor ON impressions(actor, generation);
CREATE INDEX IF NOT EXISTS journal_generation ON journal(generation, event DESC);
CREATE TABLE IF NOT EXISTS lesson_sheets (
    sheet_id TEXT PRIMARY KEY,
    shift_id TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('issued')),
    payload TEXT NOT NULL,
    decision_target TEXT NOT NULL,
    issue_actor TEXT NOT NULL,
    issue_key TEXT NOT NULL,
    dispatch_id TEXT NOT NULL,
    card_state TEXT NOT NULL DEFAULT 'unsigned',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS lesson_sheet_checks (
    sheet_id TEXT NOT NULL REFERENCES lesson_sheets(sheet_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    check_id TEXT NOT NULL,
    machine TEXT NOT NULL,
    drill TEXT NOT NULL,
    expected_minutes INTEGER NOT NULL,
    match_ok INTEGER NOT NULL CHECK(match_ok IN (0,1)),
    resolved_course_id TEXT,
    resolution TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (sheet_id, seq),
    UNIQUE (sheet_id, check_id)
);
CREATE TABLE IF NOT EXISTS lesson_dispatches (
    dispatch_id TEXT PRIMARY KEY,
    sheet_id TEXT NOT NULL UNIQUE REFERENCES lesson_sheets(sheet_id),
    master_id TEXT NOT NULL,
    target_machine TEXT NOT NULL,
    target_group TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'issued',
    actor TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS lesson_card_receipts (
    sheet_id TEXT PRIMARY KEY REFERENCES lesson_sheets(sheet_id) ON DELETE CASCADE,
    receipt_status TEXT NOT NULL,
    delivered INTEGER NOT NULL CHECK(delivered IN (0,1)),
    signer TEXT,
    location TEXT,
    signed_at TEXT,
    events TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS lesson_checks_sheet ON lesson_sheet_checks(sheet_id, seq);
CREATE INDEX IF NOT EXISTS lesson_sheets_shift ON lesson_sheets(shift_id);
CREATE INDEX IF NOT EXISTS lesson_card_status ON lesson_card_receipts(receipt_status);
"""
