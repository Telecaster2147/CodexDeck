"""Common allocation and compaction primitives for independent Home databases."""


def allocated_bytes(path):
    main = path.stat().st_blocks * 512
    try:
        wal = path.with_name(path.name + "-wal").stat().st_blocks * 512
    except FileNotFoundError:
        wal = 0
    return main, wal


def disk_bytes(path):
    return sum(allocated_bytes(path))


def _checkpoint(db):
    busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
        raise RuntimeError("WAL 正被读写事务占用")


def compact(db):
    db.execute("PRAGMA temp_store=MEMORY")
    _checkpoint(db)
    db.execute("VACUUM")
    _checkpoint(db)
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise RuntimeError("压缩后数据库检查失败")
