import sqlite3, tempfile, os, pytest, gc

def _fresh_db(path):
    """Minimal schema matching production tables — enough to test migration."""
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS user_profile (
                id INTEGER PRIMARY KEY,
                pin_hash TEXT DEFAULT '',
                onboarded_at TEXT,
                tracked_companies TEXT DEFAULT '[]'
            );
            INSERT INTO user_profile (pin_hash) VALUES ('');

            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY,
                external_id TEXT,
                status TEXT DEFAULT 'saved'
            );

            CREATE TABLE IF NOT EXISTS resume_versions (
                id INTEGER PRIMARY KEY,
                filename TEXT,
                skills TEXT DEFAULT '[]'
            );
        """)

def test_migration_adds_user_id_columns():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        _fresh_db(db_path)
        from storage.migrate_add_user_id import migrate
        migrate(db_path)
        with sqlite3.connect(db_path) as conn:
            for table in ("user_profile", "applications", "resume_versions"):
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                assert "user_id" in cols, f"{table} missing user_id column"
            row = conn.execute("SELECT user_id FROM user_profile").fetchone()
            assert row[0] == "legacy"
    finally:
        gc.collect()
        try:
            os.unlink(db_path)
        except:
            pass

def test_migration_is_idempotent():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        _fresh_db(db_path)
        from storage.migrate_add_user_id import migrate
        migrate(db_path)
        migrate(db_path)  # must not raise
    finally:
        gc.collect()
        try:
            os.unlink(db_path)
        except:
            pass

def test_migration_adds_priority_columns():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    try:
        _fresh_db(db_path)
        from storage.migrate_add_user_id import migrate
        migrate(db_path)
        with sqlite3.connect(db_path) as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(user_profile)").fetchall()]
            assert "priority_companies" in cols
            assert "priority_mode" in cols
            assert "score_weights" in cols
    finally:
        gc.collect()
        try:
            os.unlink(db_path)
        except:
            pass


def test_setup_leaves_nothing_in_the_write_ahead_log(tmp_path):
    """The scheduled workflow saves the database file alone, so a connection left
    open by the setup would keep later writes out of the saved copy."""
    from storage.db import init_db

    db_path = str(tmp_path / "setup.db")
    gc.collect()
    gc.disable()  # an unclosed connection must not be tidied up behind the test
    try:
        init_db(db_path)
        wal = db_path + "-wal"
        assert not os.path.exists(wal) or os.path.getsize(wal) == 0
    finally:
        gc.enable()


def test_migration_closes_its_connection(tmp_path, monkeypatch):
    """A connection left open holds back SQLite's checkpoint until the garbage
    collector gets to it, which makes later file sizes depend on timing."""
    db_path = str(tmp_path / "close.db")
    _fresh_db(db_path)
    from storage.migrate_add_user_id import migrate

    opened = []
    real_connect = sqlite3.connect

    def recording_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)  # held here, so only close() can close it
        return conn

    monkeypatch.setattr(sqlite3, "connect", recording_connect)
    migrate(db_path)

    assert opened
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            conn.execute("SELECT 1")
