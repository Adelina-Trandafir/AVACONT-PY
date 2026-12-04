"""
admin_dbview.py -- the verbs of KBotAdmin's page «Tabele» (sliceless). All of them only READ.

    db-tables --db D                        the tables and views of one unit database (name, engine, estimated rows, sizes)
    db-table  --db D --table T [--limit N] [--where-json J]
                                            one table: its columns, keys, indexes, what refers to it, and the first page of rows
    db-rows   --db D --table T --offset O --limit N [--where-json J]     a further page of rows
    db-distinct --db D --table T --column C [--where-json J] [--like S] [--limit N]
                                            the values column C holds (no NULL, no repeats), for a pick list; with --like only the
                                            values that contain S, those that start with it first; else sorted
        --where-json: a JSON object {column: value}; only the rows where every column equals its value (the linked-table jump of the page)
    --filter-json J (db-table / db-rows): the column-filter conditions of the page, searched on the SERVER over the whole table (ME04-02):
        a JSON list of {"c": column, "o": op, "a": operand, "b": second operand}; op is one of eq ne contains ncontains begins nbegins
        ends nends lt gt between empty nempty; every condition must hold (AND), together with --where-json
    db-cell   --db D --table T --column C (--key-json J | --offset O)   the WHOLE content of one cell (text or blob)

A cell in a page is shown short on purpose (a page travels over SSH as one JSON line):
    null            -> null
    blob column     -> {"b": length}                       (the bytes never leave the server in a page)
    long text       -> {"t": first TEXT_PREVIEW chars, "more": true}   only when the text is longer than that
    anything else   -> its value (dates and decimals as strings, so nothing is rounded on the way)
db-cell returns the full content of one cell (capped, see CELL_TEXT_CAP / CELL_BLOB_CAP).

Only the unit databases are reachable (admin_common._resolve_db); the table and the column are checked against
information_schema before they reach SQL, and quoted.
"""
import base64
import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from routes.admin_cli.admin_common import AdminError, _iso, _q, _resolve_db, _rows, _unit_dbs
from routes.schema_sync.schema_common import COMMON_DB, SOURCE_DB, connect

MAX_PAGE = 5000
DEFAULT_PAGE = 1000
DISTINCT_LIMIT = 2000         # values of a pick list (db-distinct)
TEXT_PREVIEW = 32000          # characters of a long text that travel inside a page
CELL_TEXT_CAP = 4000000       # characters of one text cell db-cell returns
CELL_BLOB_CAP = 8 * 1024 * 1024   # bytes of one blob cell db-cell returns

BLOB_TYPES = {"tinyblob", "blob", "mediumblob", "longblob", "binary", "varbinary"}
LONG_TEXT_TYPES = {"text", "mediumtext", "longtext"}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _s(value):
    """information_schema may hand text back as bytes: always a str (or None)."""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", "replace")
    return str(value)


def _i(value):
    return None if value is None else int(value)


def _one_db(conn, wanted):
    # The common schema is readable here (read-only browser): the page shows it when the root of the tree is chosen.
    if (wanted or "").casefold() == COMMON_DB.casefold():
        return COMMON_DB
    dbs = _resolve_db(conn, wanted)
    if (wanted or "").upper() == "ALL" or len(dbs) != 1:
        raise AdminError("Alegeți o singură bază.")
    return dbs[0]


_TABLE_FIELDS = ("SELECT TABLE_NAME AS name, TABLE_TYPE AS kind, ENGINE AS engine, TABLE_ROWS AS rows_est, "
                 "DATA_LENGTH AS data_bytes, INDEX_LENGTH AS index_bytes, AUTO_INCREMENT AS auto_increment, "
                 "CREATE_TIME AS created, UPDATE_TIME AS updated, TABLE_COLLATION AS table_collation, "
                 "TABLE_COMMENT AS comment FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s")


def _tables(conn, db):
    return _rows(conn, _TABLE_FIELDS + " ORDER BY TABLE_NAME", (db,))


def _table_row(conn, db, table):
    # SLICE-ME02-10: one table, not the whole schema (the statistics of every table were read to find one).
    for row in _rows(conn, _TABLE_FIELDS + " AND TABLE_NAME = %s", (db, table)):
        if _s(row["name"]) == table:
            return row
    raise AdminError("Tabelul «%s» nu există în baza «%s»." % (table, db))


def _columns(conn, db, table):
    out = []
    for r in _rows(conn,
                   "SELECT COLUMN_NAME AS name, ORDINAL_POSITION AS pos, COLUMN_TYPE AS column_type, DATA_TYPE AS data_type, "
                   "CHARACTER_MAXIMUM_LENGTH AS char_len, NUMERIC_PRECISION AS num_prec, NUMERIC_SCALE AS num_scale, "
                   "DATETIME_PRECISION AS dt_prec, IS_NULLABLE AS nullable, COLUMN_DEFAULT AS default_value, EXTRA AS extra, "
                   "COLUMN_KEY AS col_key, COLLATION_NAME AS collation, COLUMN_COMMENT AS comment "
                   "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION",
                   (db, table)):
        out.append({
            "name": _s(r["name"]), "pos": _i(r["pos"]), "column_type": _s(r["column_type"]),
            "data_type": (_s(r["data_type"]) or "").lower(), "char_len": _i(r["char_len"]),
            "num_prec": _i(r["num_prec"]), "num_scale": _i(r["num_scale"]), "dt_prec": _i(r["dt_prec"]),
            "nullable": (_s(r["nullable"]) or "").upper() == "YES", "default_value": _s(r["default_value"]),
            "extra": _s(r["extra"]) or "", "col_key": _s(r["col_key"]) or "", "collation": _s(r["collation"]),
            "comment": _s(r["comment"]) or "",
        })
    return out


def _primary_key(conn, db, table):
    """The primary key columns in key order. SLICE-ME02-10: read from STATISTICS (schema and table both fixed, so MariaDB opens only
    this table); the former join of TABLE_CONSTRAINTS with KEY_COLUMN_USAGE fixed the schema on one side only and took ~4 s."""
    return [_s(r["col"]) for r in _rows(
        conn,
        "SELECT COLUMN_NAME AS col FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND INDEX_NAME = 'PRIMARY' ORDER BY SEQ_IN_INDEX", (db, table))]


def _primary_key_of(indexes):
    """The primary key columns out of the list `_indexes` already returned (no further query)."""
    for idx in indexes:
        if idx["name"] == "PRIMARY":
            return list(idx["columns"])
    return []


def _foreign_keys(conn, db, table):
    """The keys this table points out with: one entry per constraint, columns in key order."""
    rules = {_s(r["name"]): r for r in _rows(
        conn,
        "SELECT CONSTRAINT_NAME AS name, UPDATE_RULE AS upd, DELETE_RULE AS del FROM information_schema.REFERENTIAL_CONSTRAINTS "
        "WHERE CONSTRAINT_SCHEMA = %s AND TABLE_NAME = %s", (db, table))}
    out = {}
    for r in _rows(
            conn,
            "SELECT CONSTRAINT_NAME AS name, COLUMN_NAME AS col, REFERENCED_TABLE_SCHEMA AS ref_db, REFERENCED_TABLE_NAME AS ref_table, "
            "REFERENCED_COLUMN_NAME AS ref_col FROM information_schema.KEY_COLUMN_USAGE "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s AND REFERENCED_TABLE_NAME IS NOT NULL "
            "ORDER BY CONSTRAINT_NAME, ORDINAL_POSITION", (db, table)):
        name = _s(r["name"])
        fk = out.setdefault(name, {"name": name, "columns": [], "ref_db": _s(r["ref_db"]), "ref_table": _s(r["ref_table"]),
                                   "ref_columns": [], "on_update": _s(rules.get(name, {}).get("upd")),
                                   "on_delete": _s(rules.get(name, {}).get("del"))})
        fk["columns"].append(_s(r["col"]))
        fk["ref_columns"].append(_s(r["ref_col"]))
    return list(out.values())


def _referencing_schemas(conn, db):
    """The schemas whose tables may hold a key that points INTO `db` (SLICE-ME02-10). Filtering on the referenced table only makes MariaDB
    open the tables of EVERY schema (~3 s); fixing the schema of the referencing table keeps it to a few. From the real DDL of 22.09.2026 the
    only keys across schemas go from a unit database to AVACONT_COMUN, so: a key into a unit table comes from that unit database (or COMUN, kept
    as cheap insurance); a key into COMUN comes from the unit databases, which all follow the template AVACONT_SURSA: SLICE-ME02-12 reads that ONE
    schema instead of the 27 unit databases (reading them all took ~6 s and raised the memory of MariaDB by ~0.7 GB). A cross-schema key of another
    shape, or a unit database that has not caught up with the template, would not show here."""
    schemas = [db]
    if db.casefold() == COMMON_DB.casefold():
        schemas.append(SOURCE_DB)
    else:
        schemas.append(COMMON_DB)
    seen = set()
    return [s for s in schemas if not (s.casefold() in seen or seen.add(s.casefold()))]


def _referenced_by(conn, db, table):
    """The keys of OTHER tables that point at this one."""
    out = {}
    for schema in _referencing_schemas(conn, db):
        for r in _rows(
                conn,
                "SELECT CONSTRAINT_SCHEMA AS from_db, CONSTRAINT_NAME AS name, TABLE_NAME AS from_table, COLUMN_NAME AS col, "
                "REFERENCED_COLUMN_NAME AS ref_col FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME = %s "
                "ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION", (schema, db, table)):
            key = (_s(r["from_db"]), _s(r["from_table"]), _s(r["name"]))
            ref = out.setdefault(key, {"name": key[2], "from_db": key[0], "table": key[1], "columns": [], "ref_columns": []})
            ref["columns"].append(_s(r["col"]))
            ref["ref_columns"].append(_s(r["ref_col"]))
    return list(out.values())


def _indexes(conn, db, table):
    out = {}
    for r in _rows(
            conn,
            "SELECT INDEX_NAME AS name, NON_UNIQUE AS non_unique, INDEX_TYPE AS index_type, COLUMN_NAME AS col "
            "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s "
            "ORDER BY INDEX_NAME, SEQ_IN_INDEX", (db, table)):
        name = _s(r["name"])
        idx = out.setdefault(name, {"name": name, "unique": int(r["non_unique"]) == 0, "type": _s(r["index_type"]), "columns": []})
        idx["columns"].append(_s(r["col"]))
    return list(out.values())


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------
def _select_list(columns):
    """Blobs travel as their length, long texts as a preview: a page never carries bulky cells."""
    parts = []
    for c in columns:
        q = _q(c["name"])
        if c["data_type"] in BLOB_TYPES:
            parts.append("LENGTH(%s) AS %s" % (q, q))
        elif c["data_type"] in LONG_TEXT_TYPES:
            parts.append("LEFT(%s, %d) AS %s" % (q, TEXT_PREVIEW + 1, q))
        else:
            parts.append(q)
    return ", ".join(parts)


def _cell(value, data_type):
    if value is None:
        return None
    if data_type in BLOB_TYPES:
        return {"b": int(value)}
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
    if isinstance(value, str) and data_type in LONG_TEXT_TYPES and len(value) > TEXT_PREVIEW:
        return {"t": value[:TEXT_PREVIEW], "more": True}
    return value


def _order_by(pk):
    return (" ORDER BY " + ", ".join(_q(c) for c in pk)) if pk else ""


def _where(columns, where_json):
    """The optional filter of a page: a JSON object {column: value}, rows where EVERY column equals its value (the linked-table
    jump: the cell the operator double-clicked, plus the other columns of a composite key). Every column is checked against the
    real columns before it reaches SQL; the values travel as parameters."""
    if not where_json:
        return "", []
    try:
        filters = json.loads(where_json)
    except ValueError as err:
        raise AdminError("Filtrul nu poate fi citit: %s" % err)
    if not isinstance(filters, dict) or not filters:
        raise AdminError("Filtrul trebuie să fie un obiect «coloană: valoare».")
    names = {c["name"] for c in columns}
    parts, params = [], []
    for col, value in filters.items():
        if col not in names:
            raise AdminError("Coloana «%s» nu există în tabelul cerut." % col)
        if value is None or isinstance(value, (dict, list)):
            raise AdminError("Filtrul acceptă doar valori simple (text, număr, dată).")
        parts.append("%s = %%s" % _q(col))
        params.append(value)
    return " WHERE " + " AND ".join(parts), params


FILTER_TEXT_OPS = {"contains", "ncontains", "begins", "nbegins", "ends", "nends"}
FILTER_VALUE_OPS = {"eq", "ne", "lt", "gt"}


def _like_pattern(text, op):
    """The LIKE pattern of a text condition: the user's % _ and backslash are escaped so they are searched as plain characters."""
    safe = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    if op in ("contains", "ncontains"):
        return "%" + safe + "%"
    if op in ("begins", "nbegins"):
        return safe + "%"
    return "%" + safe


def _filter_parts(columns, filter_json):
    """The column-filter conditions of the page as SQL (parts joined by AND) and their parameters. Every column is checked
    against the real columns; operands and operators never reach SQL as text, operands travel as parameters."""
    if not filter_json:
        return [], []
    try:
        conditions = json.loads(filter_json)
    except ValueError as err:
        raise AdminError("Căutarea nu poate fi citită: %s" % err)
    if not isinstance(conditions, list) or not conditions:
        raise AdminError("Căutarea trebuie să fie o listă de condiții.")
    names = {c["name"] for c in columns}
    parts, params = [], []
    for cond in conditions:
        if not isinstance(cond, dict):
            raise AdminError("O condiție de căutare nu e validă.")
        col, op = cond.get("c"), cond.get("o")
        if col not in names:
            raise AdminError("Coloana «%s» nu există în tabelul cerut." % col)
        q = _q(col)
        a, b = cond.get("a"), cond.get("b")
        if op == "empty":
            parts.append("(%s IS NULL OR TRIM(%s) = '')" % (q, q))
        elif op == "nempty":
            parts.append("(%s IS NOT NULL AND TRIM(%s) <> '')" % (q, q))
        elif op in FILTER_TEXT_OPS:
            if not isinstance(a, str):
                raise AdminError("Condiția cere un text.")
            negate = op.startswith("n")
            parts.append("(%s %s %%s)" % (q, "IS NULL OR %s NOT LIKE" % q if negate else "LIKE"))
            params.append(_like_pattern(a, op))
        elif op in FILTER_VALUE_OPS:
            if a is None or isinstance(a, (dict, list)):
                raise AdminError("Condiția cere o valoare simplă.")
            sign = {"eq": "=", "ne": "<>", "lt": "<", "gt": ">"}[op]
            if op == "ne":
                parts.append("(%s IS NULL OR %s <> %%s)" % (q, q))
            else:
                parts.append("%s %s %%s" % (q, sign))
            params.append(a)
        elif op == "between":
            if a is None or b is None or isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
                raise AdminError("«Între» cere două valori simple.")
            parts.append("%s BETWEEN %%s AND %%s" % q)
            params.extend([a, b])
        else:
            raise AdminError("Condiția «%s» nu există." % op)
    return parts, params


def _page(conn, db, table, columns, pk, offset, limit, where_json="", filter_json=""):
    where, params = _where(columns, where_json)
    extra, extra_params = _filter_parts(columns, filter_json)
    if extra:
        where = (where + " AND " if where else " WHERE ") + " AND ".join(extra)
        params = list(params) + extra_params
    sql = "SELECT %s FROM %s.%s%s%s LIMIT %d OFFSET %d" % (
        _select_list(columns), _q(db), _q(table), where, _order_by(pk), limit + 1, offset)
    cur = conn.cursor()
    try:
        cur.execute(sql, params or None)
        fetched = cur.fetchall()
    finally:
        cur.close()
    has_more = len(fetched) > limit
    types = [c["data_type"] for c in columns]
    rows = [[_cell(v, types[i]) for i, v in enumerate(row)] for row in fetched[:limit]]
    return {"offset": offset, "limit": limit, "rows": rows, "has_more": has_more}


def _check_limit(limit):
    if limit < 1 or limit > MAX_PAGE:
        raise AdminError("Numărul de rânduri cerut trebuie să fie între 1 și %d." % MAX_PAGE)
    return limit


# ---------------------------------------------------------------------------
# Verbs
# ---------------------------------------------------------------------------
def cmd_db_tables(args):
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        counts = {}
        for r in _rows(conn, "SELECT TABLE_NAME AS name, COUNT(*) AS n FROM information_schema.COLUMNS "
                             "WHERE TABLE_SCHEMA = %s GROUP BY TABLE_NAME", (db,)):
            counts[_s(r["name"])] = int(r["n"])
        tables = []
        for r in _tables(conn, db):
            name = _s(r["name"])
            tables.append({"name": name, "kind": _s(r["kind"]), "engine": _s(r["engine"]), "rows_est": _i(r["rows_est"]) or 0,
                           "data_bytes": _i(r["data_bytes"]) or 0, "index_bytes": _i(r["index_bytes"]) or 0,
                           "columns_n": counts.get(name, 0), "comment": _s(r["comment"]) or ""})
        return {"db": db, "tables": tables}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_db_table(args):
    limit = _check_limit(args.limit)
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        row = _table_row(conn, db, args.table)
        table = _s(row["name"])
        columns = _columns(conn, db, table)
        indexes = _indexes(conn, db, table)
        pk = _primary_key_of(indexes)     # SLICE-ME02-10: no separate query for the key
        info = {"name": table, "kind": _s(row["kind"]), "engine": _s(row["engine"]), "rows_est": _i(row["rows_est"]) or 0,
                "data_bytes": _i(row["data_bytes"]) or 0, "index_bytes": _i(row["index_bytes"]) or 0,
                "auto_increment": _i(row["auto_increment"]), "created": _iso(row["created"]), "updated": _iso(row["updated"]),
                "collation": _s(row["table_collation"]), "comment": _s(row["comment"]) or ""}
        return {"db": db, "info": info, "columns": columns, "primary_key": pk,
                # SLICE-ME02-11: --no-keys = the client fills both from its catalog (db-keys), so no query on information_schema for them
                "foreign_keys": [] if args.no_keys else _foreign_keys(conn, db, table),
                "referenced_by": [] if args.no_keys else _referenced_by(conn, db, table),
                "indexes": indexes,
                "page": _page(conn, db, table, columns, pk, 0, limit, args.where_json, args.filter_json)}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_db_keys(args):
    """SLICE-ME02-11: the catalog of foreign keys the client keeps for one database: every key that starts in `--db` (with its update and
    delete rules) and every key of the other schemas that may point into it (`_referencing_schemas`). One query per schema, once per session;
    the client then answers «keys of this table» and «referenced by» for every table without asking the server again."""
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        keys = []
        for schema in _referencing_schemas(conn, db):
            own = schema.casefold() == db.casefold()
            sql = ("SELECT CONSTRAINT_NAME AS name, TABLE_NAME AS from_table, COLUMN_NAME AS col, REFERENCED_TABLE_SCHEMA AS ref_db, "
                   "REFERENCED_TABLE_NAME AS ref_table, REFERENCED_COLUMN_NAME AS ref_col FROM information_schema.KEY_COLUMN_USAGE "
                   "WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL")
            params = [schema]
            if not own:
                sql += " AND REFERENCED_TABLE_SCHEMA = %s"
                params.append(db)
            sql += " ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION"
            rules = {}
            if own:
                for r in _rows(conn, "SELECT CONSTRAINT_NAME AS name, TABLE_NAME AS from_table, UPDATE_RULE AS upd, DELETE_RULE AS del "
                                     "FROM information_schema.REFERENTIAL_CONSTRAINTS WHERE CONSTRAINT_SCHEMA = %s", (schema,)):
                    rules[(_s(r["from_table"]), _s(r["name"]))] = r
            grouped = {}
            for r in _rows(conn, sql, params):
                key = (_s(r["from_table"]), _s(r["name"]))
                fk = grouped.get(key)
                if fk is None:
                    rule = rules.get(key, {})
                    fk = grouped[key] = {"from_db": schema, "from_table": key[0], "name": key[1], "columns": [],
                                         "ref_db": _s(r["ref_db"]), "ref_table": _s(r["ref_table"]), "ref_columns": [],
                                         "on_update": _s(rule.get("upd")), "on_delete": _s(rule.get("del"))}
                fk["columns"].append(_s(r["col"]))
                fk["ref_columns"].append(_s(r["ref_col"]))
            keys.extend(grouped.values())
        return {"db": db, "keys": keys}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_db_rows(args):
    limit = _check_limit(args.limit)
    if args.offset < 0:
        raise AdminError("Poziția cerută nu e validă.")
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        table = _s(_table_row(conn, db, args.table)["name"])
        return {"page": _page(conn, db, table, _columns(conn, db, table), _primary_key(conn, db, table), args.offset, limit,
                              args.where_json, args.filter_json)}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_db_distinct(args):
    """The values a column of a table really holds (no NULL, no repeats, sorted), optionally only in the rows that match
    --where-json and only the values that contain --like: what the page offers to choose from while the operator types, so a
    linked-table jump can never ask for a value that is not there."""
    limit = _check_limit(args.limit)
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        table = _s(_table_row(conn, db, args.table)["name"])
        columns = _columns(conn, db, table)
        wanted = [c for c in columns if c["name"] == args.column]
        if not wanted:
            raise AdminError("Coloana «%s» nu există în tabelul «%s»." % (args.column, table))
        data_type = wanted[0]["data_type"]
        if data_type in BLOB_TYPES or data_type in LONG_TEXT_TYPES:
            raise AdminError("Coloana «%s» (%s) e prea mare ca să se aleagă dintr-o listă." % (args.column, data_type))
        where, params = _where(columns, args.where_json)
        q = _q(args.column)
        where += (" AND " if where else " WHERE ") + q + " IS NOT NULL"
        order = q
        if args.like:
            # Only the values that CONTAIN the typed text, those that START with it first (the pick list that follows the typing).
            escaped = args.like.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += " AND CAST(%s AS CHAR) LIKE %%s" % q
            order = "(CAST(%s AS CHAR) LIKE %%s) DESC, %s" % (q, q)
            params = list(params) + ["%" + escaped + "%", escaped + "%"]
        cur = conn.cursor()
        try:
            cur.execute("SELECT %s FROM %s.%s%s GROUP BY %s ORDER BY %s LIMIT %d" % (q, _q(db), _q(table), where, q, order, limit + 1),
                        params or None)
            fetched = cur.fetchall()
        finally:
            cur.close()
        return {"column": args.column, "values": [_cell(row[0], data_type) for row in fetched[:limit]],
                "has_more": len(fetched) > limit}
    finally:
        if conn.is_connected():
            conn.close()


def cmd_db_cell(args):
    conn = connect()
    try:
        db = _one_db(conn, args.db)
        table = _s(_table_row(conn, db, args.table)["name"])
        columns = _columns(conn, db, table)
        wanted = [c for c in columns if c["name"] == args.column]
        if not wanted:
            raise AdminError("Coloana «%s» nu există în tabelul «%s»." % (args.column, table))
        column = wanted[0]
        pk = _primary_key(conn, db, table)
        q = _q(column["name"])
        is_blob = column["data_type"] in BLOB_TYPES
        if is_blob:
            select = "SUBSTRING(%s, 1, %d), LENGTH(%s)" % (q, CELL_BLOB_CAP, q)
        else:
            select = "LEFT(%s, %d), CHAR_LENGTH(%s)" % (q, CELL_TEXT_CAP, q)
        params = []
        if args.key_json:
            try:
                key = json.loads(args.key_json)
            except ValueError as err:
                raise AdminError("Cheia rândului nu poate fi citită: %s" % err)
            if not pk or not isinstance(key, dict) or set(key) != set(pk):
                raise AdminError("Cheia rândului nu se potrivește cu cheia primară a tabelului.")
            where = " WHERE " + " AND ".join("%s = %%s" % _q(c) for c in pk)
            params = [key[c] for c in pk]
            tail = " LIMIT 1"
        elif args.offset is not None and args.offset >= 0:
            where = ""
            tail = _order_by(pk) + " LIMIT 1 OFFSET %d" % args.offset
        else:
            raise AdminError("Lipsește cheia sau poziția rândului.")
        cur = conn.cursor()
        try:
            cur.execute("SELECT %s FROM %s.%s%s%s" % (select, _q(db), _q(table), where, tail), params)
            found = cur.fetchone()
        finally:
            cur.close()
        if found is None:
            raise AdminError("Rândul nu mai există (tabelul s-a schimbat între timp). Reîncărcați tabelul.")
        content, length = found
        if content is None:
            return {"kind": "null", "length": 0, "truncated": False}
        length = int(length)
        if is_blob:
            raw = bytes(content)
            return {"kind": "blob", "length": length, "truncated": length > len(raw), "b64": base64.b64encode(raw).decode("ascii")}
        text = _s(content)
        return {"kind": "text", "length": length, "truncated": length > len(text), "text": text}
    finally:
        if conn.is_connected():
            conn.close()


def register(sub):
    p = sub.add_parser("db-tables")
    p.add_argument("--db", required=True)
    p.set_defaults(fn=cmd_db_tables)

    p = sub.add_parser("db-table")
    p.add_argument("--db", required=True)
    p.add_argument("--table", required=True)
    p.add_argument("--limit", type=int, default=DEFAULT_PAGE)
    p.add_argument("--where-json", default="")
    p.add_argument("--filter-json", default="")
    p.add_argument("--no-keys", action="store_true")
    p.set_defaults(fn=cmd_db_table)

    p = sub.add_parser("db-keys")
    p.add_argument("--db", required=True)
    p.set_defaults(fn=cmd_db_keys)

    p = sub.add_parser("db-rows")
    p.add_argument("--db", required=True)
    p.add_argument("--table", required=True)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=DEFAULT_PAGE)
    p.add_argument("--where-json", default="")
    p.add_argument("--filter-json", default="")
    p.set_defaults(fn=cmd_db_rows)

    p = sub.add_parser("db-distinct")
    p.add_argument("--db", required=True)
    p.add_argument("--table", required=True)
    p.add_argument("--column", required=True)
    p.add_argument("--where-json", default="")
    p.add_argument("--like", default="")
    p.add_argument("--limit", type=int, default=DISTINCT_LIMIT)
    p.set_defaults(fn=cmd_db_distinct)

    p = sub.add_parser("db-cell")
    p.add_argument("--db", required=True)
    p.add_argument("--table", required=True)
    p.add_argument("--column", required=True)
    p.add_argument("--key-json", default="")
    p.add_argument("--offset", type=int, default=None)
    p.set_defaults(fn=cmd_db_cell)
