"""
admin_exec.py -- the verb of KBotAdmin's page «Interogari pe baze» that WRITES (SLICE-ME23-05). admin_query.py only reads; this file is the
only place where that page changes data or structure.

    query-exec-many --dbs D1,D2,... --statements-b64 B
                                            every text of the JSON array B (DELETE ... or ALTER TABLE ... only) on every named unit database, one
                                            connection, ONE call

What is checked BEFORE anything runs (a text that fails refuses the whole call, nothing executes):
    - one statement per text, comments removed, no executable comment (/*! ... */);
    - it starts with DELETE, or with ALTER [ONLINE] [IGNORE] TABLE (no ALTER DATABASE / USER / EVENT / ...);
    - it names none of the protected schemas (AVACONT_COMUN, AVACONT_SURSA, information_schema, ...): the text runs INSIDE each database,
      table names are not qualified;
    - no INTO OUTFILE / DUMPFILE.
The databases are unit databases only (_resolve_db: never the common or the source schema, never ALL here -- the client sends the names).

How it runs: database by database; inside a database the statements run in order, each with autocommit (a DDL commits by itself anyway). A statement
that fails stops THAT database (the later statements are not tried there: they may depend on it); the other databases go on. Nothing is rolled
back after a success -- the client shows a confirmation with the databases and the statements before it ever calls this verb.

The answer has the shape of query-run-many's: {"results": [{"db", "statement", ...}]} where a successful item is a one-column table
«Randuri afectate» with one row, and a failed or skipped one has "error_text". This verb is NOT in admin_ops.WRITE_VERBS on purpose: the operator
asked for the log of these runs to stay local, in KBotAdmin (Logs\\interogari_baze.log), not in the server's operation journal.
"""
import re
import time

from routes.admin_cli.admin_common import AdminError, _resolve_db
from routes.admin_cli.admin_query import _b64_text, _load_statements, _scan
from routes.schema_sync.schema_common import FORBIDDEN_TARGETS, connect

STATEMENT_SECONDS = 300      # an ALTER of a big table may take long; the client waits 600 s for the whole call

_RX_WRITE = re.compile(r"^\s*(DELETE\b|ALTER\s+(ONLINE\s+)?(IGNORE\s+)?TABLE\b)", re.IGNORECASE)
_RX_FORBIDDEN = re.compile(r"\bINTO\s+(OUTFILE|DUMPFILE)\b", re.IGNORECASE)
_PROTECTED = sorted(FORBIDDEN_TARGETS | {"mysql", "sys", "performance_schema", "AVACONT_JURNAL"}, key=str.lower)
_RX_PROTECTED = re.compile(r"(?<![A-Za-z0-9_])(%s)(?![A-Za-z0-9_])" % "|".join(re.escape(n) for n in _PROTECTED), re.IGNORECASE)


def _checked_write(sql):
    """The text to run, after the checks listed at the top of the file; AdminError when it must not run."""
    text, code, _used = _scan(sql, {})
    code = code.rstrip("; \t\r\n")
    if not code:
        raise AdminError("Textul instructiunii este gol.")
    if ";" in code:
        raise AdminError("O instructiune trebuie sa fie una singura (am gasit ';' in mijloc).")
    if not _RX_WRITE.match(code):
        raise AdminError("Se accepta doar DELETE si ALTER TABLE.")
    found = _RX_FORBIDDEN.search(code)
    if found:
        raise AdminError("Instructiunea nu poate contine «%s»." % found.group(0).upper())
    text = text.rstrip("; \t\r\n")
    protected = _RX_PROTECTED.search(text)
    if protected:
        raise AdminError("Instructiunea numeste schema protejata «%s»; textul ruleaza in fiecare baza, cu nume de tabele necalificate." % protected.group(0))
    return text


def cmd_query_exec_many(args):
    statements = _load_statements(args.statements_b64)
    texts = []
    for index, sql in enumerate(statements):
        try:
            texts.append(_checked_write(sql))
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
                found = _resolve_db(conn, name)
                if name.upper() == "ALL" or len(found) != 1:
                    raise AdminError("Dati bazele pe nume, nu ALL.")
                targets.append((name, found[0], ""))
            except AdminError as err:
                targets.append((name, None, str(err)))
        results = []
        for name, db, why in targets:
            if db is None:
                for index in range(len(texts)):
                    results.append({"db": name, "statement": index, "error_text": why})
                continue
            failed_at = None
            for index, text in enumerate(texts):
                item = {"db": db, "statement": index}
                if failed_at is not None:
                    item["error_text"] = "Sarita: instructiunea %d a esuat pe aceasta baza." % (failed_at + 1)
                    results.append(item)
                    continue
                cur = None
                try:
                    conn.database = db
                    cur = conn.cursor()
                    cur.execute("SET SESSION max_statement_time = %d" % STATEMENT_SECONDS)
                    started = time.monotonic()
                    cur.execute(text)
                    affected = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
                    item.update({
                        "columns": [{"name": "Randuri afectate", "pos": 1, "column_type": "bigint", "data_type": "bigint", "nullable": True}],
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "page": {"offset": 0, "limit": 1, "rows": [[affected]], "has_more": False},
                    })
                except Exception as err:        # this database only: it stops here, the others still run (the message goes to the operator)
                    failed_at = index
                    item["error_text"] = str(err)
                finally:
                    if cur is not None:
                        cur.close()
                results.append(item)
        return {"results": results}
    finally:
        if conn.is_connected():
            conn.close()


def register(sub):
    p = sub.add_parser("query-exec-many")
    p.add_argument("--dbs", required=True)                  # comma separated database names
    p.add_argument("--statements-b64", required=True)       # base64 of a JSON array of DELETE / ALTER TABLE texts
    p.set_defaults(fn=cmd_query_exec_many)
