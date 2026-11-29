"""Frozen repair fixtures. Only schema, specification, source and sample are model-visible."""

import sqlite3

TASKS = {
    "accounts": (
        "acct(id INTEGER PRIMARY KEY); txn(acct_id INTEGER, amount INTEGER)",
        "Return every account id and its total strictly positive amount "
        "(zero if none), ordered by id.",
        "SELECT acct.id, SUM(amount) FROM acct JOIN txn ON id=acct_id GROUP BY id",
        [
            ([(1,), (2,)], [(1, 4), (2, 0)]),
            ([(2,), (4,), (5,)], [(2, -7), (2, 3), (2, 3), (5, None)]),
            ([(9,), (1,)], []),
        ],
    ),
    "latest": (
        "events(id INTEGER PRIMARY KEY, device TEXT, tick INTEGER)",
        "Return device and id of its latest event. At equal tick "
        "choose greatest id. Sort by device.",
        "SELECT device, MAX(id) FROM events GROUP BY device ORDER BY device",
        [
            ([(1, "a", 2), (3, "a", 1)],),
            ([(9, "z", 7), (2, "a", 4), (7, "a", 4), (10, "a", 3)],),
            ([],),
        ],
    ),
    "second": (
        "scores(team TEXT, score INTEGER)",
        "Return every team and second highest DISTINCT non-null score; "
        "NULL if fewer than two. Sort by team.",
        "SELECT team, MIN(score) FROM scores GROUP BY team ORDER BY team",
        [
            ([("a", 8), ("a", 2), ("a", 5)],),
            ([("x", 7), ("x", 7), ("x", 6), ("z", None), ("y", -1)],),
            ([("b", -3), ("b", None), ("b", -1), ("b", -2), ("a", 1), ("a", 1)],),
        ],
    ),
}


def expected(task, tables):
    if task == "accounts":
        accounts, txns = tables
        return [(i, sum(v for k, v in txns if k == i and v and v > 0)) for (i,) in sorted(accounts)]
    rows = tables[0]
    if task == "latest":
        return [
            (d, max((t, i) for i, device, t in rows if device == d)[1])
            for d in sorted({d for _, d, _ in rows})
        ]
    result = []
    for team in sorted({t for t, _ in rows}):
        values = sorted({s for t, s in rows if t == team and s is not None}, reverse=True)
        result.append((team, values[1] if len(values) > 1 else None))
    return result


def grade(task, sql, sample_only=False):
    schema, _, _, cases = TASKS[task]
    for tables in cases[:1] if sample_only else cases[1:]:
        db = sqlite3.connect(":memory:")
        try:
            for definition, rows in zip(schema.split("; "), tables, strict=True):
                db.execute("CREATE TABLE " + definition)
                table = definition.split("(")[0]
                for row in rows:
                    db.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in row)})", row)
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100000)
            db.set_authorizer(
                lambda act, *_: (
                    sqlite3.SQLITE_OK
                    if act
                    in {
                        sqlite3.SQLITE_SELECT,
                        sqlite3.SQLITE_READ,
                        sqlite3.SQLITE_FUNCTION,
                        sqlite3.SQLITE_RECURSIVE,
                    }
                    else sqlite3.SQLITE_DENY
                )
            )
            from time import monotonic

            deadline = monotonic() + 0.5
            db.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
            got = db.execute(sql).fetchmany(32)
            want = expected(task, tables)
            if got != want:
                return f"expected {want}, got {got}"
        except sqlite3.Error as exc:
            return str(exc)
        finally:
            db.close()
    return "pass"
