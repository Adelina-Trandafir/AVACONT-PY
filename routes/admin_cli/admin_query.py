"""
admin_query.py -- the verb of KBotAdmin's tree group «_Interogari» (page «Tabele», sliceless). It only READS.

    query-run --db D --sql-b64 B [--params-b64 P] [--limit N]
                                            run one query text, written by the owner in KBotAdmin's own catalog, on database D
    query-run-many --dbs D1,D2,... --statements-b64 B [--limit N]
                                            (SLICE-ME23-01, page «Interogari pe baze») a whole batch in ONE call: every text of the JSON array B on
                                            every named database, one connection; the same checks, per text, as query-run

The query texts live in KBotAdmin (KBotAdmin/Interogari/*.sql), not on the server and not in the databases: the text travels
here, is checked, runs once, and nothing is stored. A parameter is written :name in the text; its value comes from
--params-b64 (base64 of a JSON object {name: value}, value = text, number, true/false or null).

What is checked before anything runs:
    - one statement only, and it starts with SELECT / WITH / SHOW / DESCRIBE / EXPLAIN;
    - no INTO OUTFILE / DUMPFILE, no locking read (FOR UPDATE, LOCK IN SHARE MODE), no executable comment (/*! ... */);
    - the connection is opened READ ONLY (START TRANSACTION READ ONLY) and a statement may take 60 seconds at most.
Every :name is replaced by a quoted literal made HERE (text escaped, numbers checked); the text then reaches the server with no
parameter list, so a literal % in a LIKE pattern passes untouched (see the note on mysql.connector and % in the project memory).

The answer has the shape of db-table's, without the keys: {"db", "columns": [...], "page": {...}, "elapsed_ms"} -- KBotAdmin shows
it in the same grid. A cell is null, a number, a string (dates and decimals as strings), or {"b": n} for a blob. A text longer
than TEXT_CAP characters is cut and ends with « ...».
"""
import base64
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

from routes.admin_cli.admin_common import AdminError, _resolve_db
from routes.schema_sync.schema_common import COMMON_DB, connect

MAX_LIMIT = 5000
DEFAULT_LIMIT = 2000
MAX_STATEMENTS = 50          # query-run-many: texts in one call
MAX_TOTAL_ROWS = 100000      # query-run-many: rows of all the results together; past it the other databases are not read (keeps the answer small enough for SSH)
TEXT_CAP = 32000
STATEMENT_SECONDS = 60
MAX_SCRIPT_STATEMENTS = 500             # a script (query-exec-many, query-check)
MAX_SCRIPT_BYTES = 2 * 1024 * 1024      # a script sent as a file
SCRIPT_FOLDER = "/tmp"
SCRIPT_PREFIX = "kbot-script-"          # KBotAdmin names its uploaded scripts so; no other file is read

_RX_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_RX_START = re.compile(r"^\s*(SELECT|WITH|SHOW|DESCRIBE|DESC|EXPLAIN)\b", re.IGNORECASE)
# what stands before the first word of a statement: spaces, comments, and the opener of an executable comment
_RX_LEAD = re.compile(r"^(?:\s+|--(?=\s)[^\n]*|#[^\n]*|/\*(?!M?!).*?\*/|/\*M?!\d*)*", re.DOTALL)
_RX_REFUSED = re.compile(r"(USE|DROP\s+(?:DATABASE|SCHEMA))\b", re.IGNORECASE)
_RX_FORBIDDEN = re.compile(r"\bINTO\s+(OUTFILE|DUMPFILE)\b|\bFOR\s+UPDATE\b|\bLOCK\s+IN\s+SHARE\s+MODE\b", re.IGNORECASE)

# mysql.connector FieldType names -> the data_type names KBotAdmin's grid knows (it decides the format and the alignment by them)
_TYPE_BY_FIELD = {
    "TINY": "tinyint", "SHORT": "smallint", "INT24": "mediumint", "LONG": "int", "LONGLONG": "bigint", "YEAR": "year",
    "DECIMAL": "decimal", "NEWDECIMAL": "decimal", "FLOAT": "float", "DOUBLE": "double",
    "DATE": "date", "NEWDATE": "date", "DATETIME": "datetime", "TIMESTAMP": "timestamp", "TIME": "time",
}

_TEXT_FIELDS = {"VAR_STRING", "STRING", "VARCHAR", "ENUM", "SET", "JSON"}


def _b64_text(value, what):
    try:
        return base64.b64decode(value.encode("ascii"), validate=True).decode("utf-8")
    except (ValueError, UnicodeError):
        raise AdminError("%s nu poate fi citit (base64 / UTF-8 invalid)." % what)


def _scan(sql, literals):
    """
    One pass over the text. Returns (text to run, text for the checks): comments are gone from both, quoted parts stay in the first
    and are blanked in the second, and every :name outside quotes becomes the quoted literal literals[name] in the first.
    """
    run, code, used = [], [], []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"`":
            j = i + 1
            while j < n:
                if sql[j] == "\\" and c != "`":
                    j += 2
                    continue
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise AdminError("Textul interogarii are un ghilimel neinchis.")
            run.append(sql[i:j + 1])
            code.append(" ")
            i = j + 1
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            if end < 0:
                raise AdminError("Textul interogarii are un comentariu /* ... */ neinchis.")
            if sql.startswith("/*!", i) or sql.startswith("/*M!", i):
                raise AdminError("Comentariile executabile (/*! ... */) nu sunt permise.")
            run.append(" ")
            code.append(" ")
            i = end + 2
        elif c == "#" or (sql.startswith("--", i) and (i + 2 >= n or sql[i + 2] in " \t\r\n")):
            end = sql.find("\n", i)
            i = n if end < 0 else end
            run.append(" ")
            code.append(" ")
        elif c == ":" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            name = _RX_NAME.match(sql, i + 1).group(0)
            if name not in literals:
                raise AdminError("Interogarea cere parametrul «%s», care nu a fost dat." % name)
            if name not in used:
                used.append(name)
            run.append(literals[name])
            code.append(" ")
            i += 1 + len(name)
        else:
            run.append(c)
            code.append(c)
            i += 1
    return "".join(run).strip(), "".join(code).strip(), used


def _literal(value, name):
    """A value of the parameters object as a SQL literal. Only plain values are accepted; the text is escaped here."""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise AdminError("Parametrul «%s» nu este un numar valid." % name)
        return repr(value)
    if isinstance(value, str):
        out = value.replace("\\", "\\\\").replace("'", "\\'").replace("\0", "\\0").replace("\n", "\\n").replace("\r", "\\r").replace("\x1a", "\\Z")
        return "'" + out + "'"
    raise AdminError("Parametrul «%s» are o valoare neacceptata (doar text, numar, da/nu sau gol)." % name)


def _read_db(conn, wanted):
    """query-run-many / query-check only: AVACONT_COMUN is readable too (SLICE-ME23-07); every other name goes through _resolve_db."""
    if (wanted or "").casefold() == COMMON_DB.casefold():
        return [COMMON_DB]
    return _resolve_db(conn, wanted)


def _first_words(sql):
    """The text of a statement from its first word on."""
    return sql[_RX_LEAD.match(sql).end():]


def _refuse_statement(sql):
    """What a script may not hold (SLICE-ME23-08): USE and DROP DATABASE / SCHEMA. Everything else runs as typed."""
    head = _first_words(sql)
    if not head.strip():
        raise AdminError("Textul instructiunii este gol.")
    found = _RX_REFUSED.match(head)
    if not found:
        return
    if found.group(1).upper() == "USE":
        raise AdminError("USE nu se accepta: bazele se aleg in arbore.")
    raise AdminError("DROP DATABASE / DROP SCHEMA nu se ruleaza din aceasta pagina.")


def _load_script(statements_b64, statements_file):
    """The statements of a script: from --statements-b64, or from the file KBotAdmin uploaded (--statements-file)."""
    if bool(statements_b64) == bool(statements_file):
        raise AdminError("Se cere exact unul: --statements-b64 sau --statements-file.")
    if statements_file:
        path = os.path.realpath(statements_file)
        if os.path.dirname(path) != os.path.realpath(SCRIPT_FOLDER) or not os.path.basename(path).startswith(SCRIPT_PREFIX):
            raise AdminError("Fisierul scriptului nu este unul trimis de KBotAdmin.")
        try:
            if os.path.getsize(path) > MAX_SCRIPT_BYTES:
                raise AdminError("Scriptul are peste %d octeti." % MAX_SCRIPT_BYTES)
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except (OSError, UnicodeError) as err:
            raise AdminError("Fisierul scriptului nu poate fi citit: %s" % err)
    else:
        raw = _b64_text(statements_b64, "Scriptul")
    try:
        statements = json.loads(raw)
    except ValueError as err:
        raise AdminError("Scriptul nu poate fi citit: %s" % err)
    if not isinstance(statements, list) or not statements or not all(isinstance(s, str) for s in statements):
        raise AdminError("Scriptul trebuie sa fie un sir de texte, cu cel putin unul.")
    if len(statements) > MAX_SCRIPT_STATEMENTS:
        raise AdminError("Cel mult %d instructiuni deodata." % MAX_SCRIPT_STATEMENTS)
    return statements


def _load_params(params_b64):
    if not params_b64:
        return {}
    try:
        params = json.loads(_b64_text(params_b64, "Parametrii"))
    except ValueError as err:
        raise AdminError("Parametrii nu pot fi cititi: %s" % err)
    if not isinstance(params, dict):
        raise AdminError("Parametrii trebuie sa fie un obiect «nume: valoare».")
    return params


def _as_text(fetched, description):
    """information_schema (and some SHOW) hand text columns back as bytes: a column of a text type whose bytes are valid UTF-8 is text."""
    from mysql.connector import FieldType
    textual = {i for i, d in enumerate(description) if FieldType.get_info(d[1]) in _TEXT_FIELDS}
    if not textual:
        return fetched
    out = []
    for row in fetched:
        row = list(row)
        for i in textual:
            if isinstance(row[i], (bytes, bytearray)):
                try:
                    row[i] = bytes(row[i]).decode("utf-8")
                except UnicodeDecodeError:
                    pass        # real binary content: stays bytes, shown as a blob
        out.append(row)
    return out


def _data_type(field_name, values):
    """The data_type name of a result column: by the type code the server sent, a text/blob split by what the cells really are."""
    kind = _TYPE_BY_FIELD.get(field_name)
    if kind:
        return kind
    if any(isinstance(v, (bytes, bytearray)) for v in values):
        return "blob"
    return "varchar"


def _cell(value, data_type):
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return {"b": len(value)}
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S") + (".%06d" % value.microsecond if value.microsecond else "")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, timedelta):
        total = int(value.total_seconds())
        sign = "-" if total < 0 else ""
        total = abs(total)
        return "%s%02d:%02d:%02d" % (sign, total // 3600, (total % 3600) // 60, total % 60)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str) and len(value) > TEXT_CAP:
        return value[:TEXT_CAP] + " ..."
    return value


def _columns(description, fetched):
    """The columns of the answer, in the shape of db-table's, with the facts the grid needs to format them."""
    from mysql.connector import FieldType
    out, seen = [], {}
    for index, desc in enumerate(description):
        values = [row[index] for row in fetched]
        field_name = FieldType.get_info(desc[1])
        data_type = _data_type(field_name, values)
        name = desc[0] if isinstance(desc[0], str) else desc[0].decode("utf-8", "replace")
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:      # two columns of the same name cannot both be a grid column
            name = "%s_%d" % (name, seen[name])
        column = {"name": name, "pos": index + 1, "column_type": data_type, "data_type": data_type, "nullable": True}
        if data_type == "decimal":
            column["num_prec"] = 18
            column["num_scale"] = max([0] + [max(0, -Decimal(v).as_tuple().exponent) for v in values if isinstance(v, Decimal)])
        elif data_type in ("datetime", "timestamp"):
            column["dt_prec"] = 6 if any(isinstance(v, datetime) and v.microsecond for v in values) else 0
        elif data_type == "varchar":
            column["char_len"] = max([1] + [len(v) for v in values if isinstance(v, str)])
        out.append(column)
    return out


def _check_limit(limit):
    if limit < 1 or limit > MAX_LIMIT:
        raise AdminError("Numarul de randuri cerut trebuie sa fie intre 1 si %d." % MAX_LIMIT)


def _checked_text(sql, params_b64):
    """The text to run, after the checks listed at the top of the file; AdminError when it must not run."""
    params = _load_params(params_b64)
    literals = {name: _literal(value, name) for name, value in params.items()}
    text, code, _used = _scan(sql, literals)
    code = code.rstrip("; \t\r\n")
    if not code:
        raise AdminError("Textul interogarii este gol.")
    if ";" in code:
        raise AdminError("Interogarea trebuie sa fie o singura instructiune (am gasit ';' in mijloc).")
    if not _RX_START.match(code):
        raise AdminError("Se accepta doar interogari care incep cu SELECT, WITH, SHOW, DESCRIBE sau EXPLAIN.")
    found = _RX_FORBIDDEN.search(code)
    if found:
        raise AdminError("Interogarea nu poate contine «%s»." % found.group(0).upper())
    return text.rstrip("; \t\r\n")


def _run_on(conn, db, text, limit):
    """Runs one checked text on one database of an open connection; the answer has the shape of db-table's."""
    conn.database = db
    cur = conn.cursor(buffered=True)   # sql_select_limit below keeps what is buffered to one page
    try:
        # The backslash escapes of _literal assume this mode is off; a query that sets nothing else keeps the server's own.
        cur.execute("SET SESSION sql_mode = REPLACE(@@sql_mode, 'NO_BACKSLASH_ESCAPES', '')")
        cur.execute("SET SESSION max_statement_time = %d" % STATEMENT_SECONDS)
        cur.execute("SET SESSION sql_select_limit = %d" % (limit + 1))      # one row more than a page: tells that there is more
        cur.execute("START TRANSACTION READ ONLY")
        started = time.monotonic()
        cur.execute(text)
        description = cur.description
        if description is None:
            raise AdminError("Interogarea nu intoarce randuri.")
        fetched = cur.fetchall()
        elapsed = int((time.monotonic() - started) * 1000)
        has_more = len(fetched) > limit
        fetched = _as_text(fetched[:limit], description)
        columns = _columns(description, fetched)
        types = [c["data_type"] for c in columns]
        rows = [[_cell(v, types[i]) for i, v in enumerate(row)] for row in fetched]
        cur.execute("ROLLBACK")
    finally:
        cur.close()
    return {"db": db, "columns": columns, "elapsed_ms": elapsed,
            "page": {"offset": 0, "limit": limit, "rows": rows, "has_more": has_more}}


def cmd_query_run(args):
    sql = _b64_text(args.sql_b64, "Textul interogarii")
    _check_limit(args.limit)
    text = _checked_text(sql, args.params_b64)

    conn = connect()
    try:
        dbs = _resolve_db(conn, args.db)
        if (args.db or "").upper() == "ALL" or len(dbs) != 1:
            raise AdminError("Alegeti o singura baza.")
        return _run_on(conn, dbs[0], text, args.limit)
    finally:
        if conn.is_connected():
            conn.close()


def _load_statements(statements_b64):
    """The list of query texts of --statements-b64 (base64 of a JSON array of strings)."""
    try:
        statements = json.loads(_b64_text(statements_b64, "Lista de interogari"))
    except ValueError as err:
        raise AdminError("Lista de interogari nu poate fi citita: %s" % err)
    if not isinstance(statements, list) or not statements or not all(isinstance(s, str) for s in statements):
        raise AdminError("Lista de interogari trebuie sa fie un sir de texte, cu cel putin unul.")
    if len(statements) > MAX_STATEMENTS:
        raise AdminError("Cel mult %d interogari deodata." % MAX_STATEMENTS)
    return statements


def cmd_query_run_many(args):
    """
    The whole batch in one call: every statement on every named database, over ONE connection. A statement that is not allowed refuses the whole call
    before anything runs; a database that cannot be used (it does not exist, the statement fails there) gives its own result with an error_text and the
    rest goes on. The answer is {"results": [{"db", "statement", ...db-table's shape or "error_text"}]}, statement by statement, databases in the order given.
    """
    _check_limit(args.limit)
    statements = _load_statements(args.statements_b64)
    texts = []
    for index, sql in enumerate(statements):
        try:
            texts.append(_checked_text(sql, ""))
        except AdminError as err:
            raise AdminError("Interogarea %d: %s" % (index + 1, err))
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
        results, total = [], 0
        for index, text in enumerate(texts):
            for name, db, why in targets:
                item = {"db": db or name, "statement": index}
                if db is None:
                    item["error_text"] = why
                elif total >= MAX_TOTAL_ROWS:
                    item["error_text"] = "S-a atins limita de %d randuri pentru o rulare; baza nu a fost citita." % MAX_TOTAL_ROWS
                else:
                    try:
                        answer = _run_on(conn, db, text, args.limit)
                        total += len(answer["page"]["rows"])
                        item.update(answer)
                    except Exception as err:        # this database only: the others still run (the message goes to the operator)
                        item["error_text"] = str(err)
                        try:
                            conn.rollback()
                        except Exception:
                            pass
                results.append(item)
        return {"results": results}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_query_check(args):
    """
    SLICE-ME23-03: asks the server whether each statement is valid on ONE database, without running it. A read goes through the same rules as query-run, any
    other statement (SLICE-ME23-08) only through those of a script, then PREPARE (parse and resolve tables and columns, nothing executed) and DEALLOCATE PREPARE. The answer is {"db", "count", "diagnostics": [...], "unchecked": [...]}:
    a diagnostic has statement (from 0), kind (rule / syntax / schema / server), message and errno; "unchecked" lists the statements this server cannot PREPARE
    (errno 1295, e.g. some SHOW forms): they are neither valid nor invalid. The connection is READ ONLY and closed at the end.
    """
    from mysql.connector import Error as DbError

    statements = _load_script(args.statements_b64, args.statements_file)
    if (args.db or "").upper() == "ALL":
        raise AdminError("Alegeti o singura baza pentru verificare.")
    conn = connect()
    try:
        found = _read_db(conn, args.db)
        if len(found) != 1:
            raise AdminError("Alegeti o singura baza pentru verificare.")
        db = found[0]
        conn.database = db
        cur = conn.cursor()
        try:
            cur.execute("SET SESSION sql_mode = REPLACE(@@sql_mode, 'NO_BACKSLASH_ESCAPES', '')")
            cur.execute("SET SESSION max_statement_time = %d" % STATEMENT_SECONDS)
            cur.execute("START TRANSACTION READ ONLY")
            diagnostics, unchecked = [], []
            for index, sql in enumerate(statements):
                try:
                    if _RX_START.match(_first_words(sql)) and "/*!" not in sql and "/*M!" not in sql:
                        text = _checked_text(sql, "")
                    else:
                        _refuse_statement(sql)
                        text = sql
                except AdminError as err:
                    diagnostics.append({"statement": index, "kind": "rule", "message": str(err), "errno": None})
                    continue
                cur.execute("SET @kbot_check_sql = %s", (text,))     # the text travels as a parameter of a fixed command
                try:
                    cur.execute("PREPARE kbot_check FROM @kbot_check_sql")
                except DbError as err:
                    if not conn.is_connected():
                        raise
                    if err.errno == 1295:                            # not supported by the prepared statement protocol
                        unchecked.append(index)
                        continue
                    kind = "server"
                    if err.errno in (1064, 1149):
                        kind = "syntax"
                    elif err.errno in (1054, 1146):
                        kind = "schema"
                    diagnostics.append({"statement": index, "kind": kind, "message": str(err), "errno": err.errno})
                else:
                    cur.execute("DEALLOCATE PREPARE kbot_check")
            cur.execute("ROLLBACK")
            return {"db": db, "count": len(statements), "diagnostics": diagnostics, "unchecked": unchecked}
        finally:
            cur.close()
    finally:
        if conn.is_connected():
            conn.close()


def register(sub):
    p = sub.add_parser("query-check")
    p.add_argument("--db", required=True)
    p.add_argument("--statements-b64", default="")          # base64 of a JSON array of statement texts
    p.add_argument("--statements-file", default="")         # or the same JSON array in a file KBotAdmin put in /tmp
    p.set_defaults(fn=cmd_query_check)

    p = sub.add_parser("query-run")
    p.add_argument("--db", required=True)
    p.add_argument("--sql-b64", required=True)
    p.add_argument("--params-b64", default="")
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p.set_defaults(fn=cmd_query_run)

    p = sub.add_parser("query-run-many")
    p.add_argument("--dbs", required=True)                  # comma separated database names
    p.add_argument("--statements-b64", required=True)       # base64 of a JSON array of query texts
    p.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    p.set_defaults(fn=cmd_query_run_many)
