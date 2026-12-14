"""
admin_exec.py -- the verb of KBotAdmin's page «Interogari pe baze» that runs a SCRIPT (SLICE-ME23-05, any statement since SLICE-ME23-08).
admin_query.py only reads; this file is the only place where that page changes data or structure.

    query-exec-many --dbs D1,D2,... (--statements-b64 B | --statements-file P) [--limit N]
                                            every text of the JSON array B (or of the file P, for a script too long for a command line) on every
                                            named database (unit databases and AVACONT_COMUN), ONE call

Any statement runs, as typed, like in a database client: the page is the owner's and the confirmation (with its warnings) is in KBotAdmin.
Refused before anything runs (the whole call): USE (the databases are chosen in the tree) and DROP DATABASE / SCHEMA.

How it runs: database by database, each on its OWN connection (variables, temporary tables and transactions never pass from one database to the
next); inside a database the statements run in order, autocommit on unless the script says otherwise. A statement that fails stops THAT database
(the later statements are not tried there: they may depend on it); the other databases go on. A transaction the script leaves open is rolled
back and said in the answer.

The answer is {"results": [{"db", "statement", ...}]}: a statement that returns rows gives its table ("returned_rows": true, at most --limit
rows kept, the rest read and dropped), any other gives a one-column table «Randuri afectate»; a failed or skipped one has "error_text".
"note" says what else happened (more result sets, a transaction rolled back). This verb is NOT in admin_ops.WRITE_VERBS on purpose: the operator
asked for the log of these runs to stay local, in KBotAdmin (Logs\\interogari_baze.log), not in the server's operation journal.
"""
import time

from routes.admin_cli.admin_common import AdminError
from routes.admin_cli.admin_query import (DEFAULT_LIMIT, MAX_TOTAL_ROWS, _as_text, _cell, _check_limit, _columns, _load_script,
                                          _read_db, _refuse_statement)
from routes.schema_sync.schema_common import connect

STATEMENT_SECONDS = 300      # an ALTER of a big table may take long
DRAIN_CHUNK = 1000           # rows past the limit are read and dropped in pieces of this size

_AFFECTED_COLUMN = [{"name": "Randuri afectate", "pos": 1, "column_type": "bigint", "data_type": "bigint", "nullable": True}]


def _run_one(conn, text, limit, room):
    """
    One statement on an open connection. Rows are never cut with sql_select_limit: that could also cut an INSERT ... SELECT, so the result is
    read here and only the first min(limit, room) rows are kept.
    """
    cur = conn.cursor()
    try:
        started = time.monotonic()
        cur.execute(text)
        table, sets, affected = None, 0, 0
        while True:
            if cur.with_rows:
                sets += 1
                description = cur.description
                keep = max(min(limit, room), 0)
                fetched = cur.fetchmany(keep + 1)
                has_more = len(fetched) > keep
                while cur.fetchmany(DRAIN_CHUNK):
                    pass
                if table is None:
                    fetched = _as_text(fetched[:keep], description)
                    columns = _columns(description, fetched)
                    types = [c["data_type"] for c in columns]
                    rows = [[_cell(v, types[i]) for i, v in enumerate(row)] for row in fetched]
                    table = {"columns": columns, "returned_rows": True,
                             "page": {"offset": 0, "limit": limit, "rows": rows, "has_more": has_more}}
            elif cur.rowcount is not None and cur.rowcount > 0:
                affected += cur.rowcount
            if not cur.nextset():
                break
        if table is None:
            table = {"columns": _AFFECTED_COLUMN, "returned_rows": False,
                     "page": {"offset": 0, "limit": 1, "rows": [[affected]], "has_more": False}}
        table["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        if sets > 1:
            table["note"] = "%d seturi de rezultate; se arata primul." % sets
        return table
    finally:
        cur.close()


def _run_script(db, texts, limit, total):
    """The whole script on one database; returns (items, rows kept so far in the call)."""
    items = []
    conn = None
    failed_at, why = None, ""
    try:
        try:
            conn = connect(db)
            cur = conn.cursor()
            try:
                cur.execute("SET SESSION max_statement_time = %d" % STATEMENT_SECONDS)
            finally:
                cur.close()
        except Exception as err:            # this database only: the others still run
            why = str(err)
        for index, text in enumerate(texts):
            item = {"db": db, "statement": index}
            if why:
                item["error_text"] = why
            elif failed_at is not None:
                item["error_text"] = "Sarita: instructiunea %d a esuat pe aceasta baza." % (failed_at + 1)
            else:
                try:
                    item.update(_run_one(conn, text, limit, MAX_TOTAL_ROWS - total))
                    if item["returned_rows"]:
                        total += len(item["page"]["rows"])
                except Exception as err:    # it stops here, the message goes to the operator
                    failed_at = index
                    item["error_text"] = str(err)
            items.append(item)
        if conn is not None and conn.is_connected() and conn.in_transaction:
            conn.rollback()
            last = items[-1]
            open_note = "Tranzactie ramasa deschisa (fara COMMIT): anulata."
            last["note"] = (last.get("note", "") + " " + open_note).strip()
    finally:
        if conn is not None and conn.is_connected():
            conn.close()
    return items, total


def cmd_query_exec_many(args):
    _check_limit(args.limit)
    texts = _load_script(args.statements_b64, args.statements_file)
    for index, sql in enumerate(texts):
        try:
            _refuse_statement(sql)
        except AdminError as err:
            raise AdminError("Instructiunea %d: %s" % (index + 1, err))
    names = [n.strip() for n in (args.dbs or "").split(",") if n.strip()]
    if not names:
        raise AdminError("Alegeti cel putin o baza.")

    conn = connect()
    try:
        targets = []                    # (name asked for, database or None, why not)
        for name in names:
            try:
                found = _read_db(conn, name)
                if name.upper() == "ALL" or len(found) != 1:
                    raise AdminError("Dati bazele pe nume, nu ALL.")
                targets.append((name, found[0], ""))
            except AdminError as err:
                targets.append((name, None, str(err)))
    finally:
        if conn.is_connected():
            conn.close()

    results, total = [], 0
    for name, db, why in targets:
        if db is None:
            results.extend({"db": name, "statement": index, "error_text": why} for index in range(len(texts)))
            continue
        items, total = _run_script(db, texts, args.limit, total)
        results.extend(items)
    return {"results": results}


def register(sub):
    p = sub.add_parser("query-exec-many")
    p.add_argument("--dbs", required=True)                  # comma separated database names
    p.add_argument("--statements-b64", default="")          # base64 of a JSON array of statement texts
    p.add_argument("--statements-file", default="")         # or the same JSON array in a file KBotAdmin put in /tmp
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p.set_defaults(fn=cmd_query_exec_many)
