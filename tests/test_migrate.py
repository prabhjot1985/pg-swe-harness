from harness.db.migrate import migrate, migration_files


def test_migrations_idempotent(dsn):
    assert migration_files()
    assert migrate(dsn) == []  # already applied by the session fixture
