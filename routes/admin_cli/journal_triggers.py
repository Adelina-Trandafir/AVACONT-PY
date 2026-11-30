"""
journal_triggers.py -- the row journal of slice JRN1-01 (plan: docs/PLANS/PLAN_JRN0_JURNAL_OPERATII.md, stage 1).

For every journaled table of one database it generates three triggers that copy each changed row into
AVACONT_JURNAL.JRN_Rows (sql/JRN1_01_jurnal_randuri.sql), and keeps them current by COMPARISON, never by reading
SQL text:

    desired    generated now from information_schema (columns, primary key, cascading foreign keys)
    installed  information_schema.TRIGGERS, the names starting with trg_jrn_
    recorded   AVACONT_JURNAL.JRN_Triggers: the signature generated at install and the hash of the body the server kept

A trigger is current when it exists, its recorded signature equals the one generated now and the hash of the body
the server holds equals the recorded one. Anything else is rebuilt by `apply`. Triggers that are not trg_jrn_ are
never touched.

The triggers:
    trg_jrn_<table>_ai   AFTER INSERT   A, the new row
    trg_jrn_<table>_au   AFTER UPDATE   M, old and new row, only when a kept column really changed (text compared as BINARY;
                                        the columns that change by themselves, ON UPDATE current_timestamp, do not count)
    trg_jrn_<table>_bd   BEFORE DELETE  S, the old row, then every row a foreign key will delete (CASCADE) or empty
                                        (SET NULL) with it, down the whole chain: MariaDB fires no trigger for those rows

Every body starts with a CONTINUE HANDLER: a journal write that fails (table missing, right missing, disk full) is
counted in @jrn_failed and the user's write goes on. @jrn_skip = 1 on a connection writes nothing (migrations).
@jrn_op / @jrn_user tie the row to the operation of the API (slice JRN1-02).

CLI:      journal-triggers --db D|ALL|AVACONT_COMUN --mode check|apply|remove
KBotAdmin: the page «Triggere» (slice ME07-01, routes/admin_cli/journal_page.py) uses compare / apply / remove.
"""
import hashlib

import mysql.connector

from routes.admin_cli.admin_common import AdminError, _q, _resolve_db, _rows
from routes.schema_sync.schema_common import COMMON_DB, connect

JOURNAL_DB = "AVACONT_JURNAL"
PREFIX = "trg_jrn_"
# Bump GENERATOR_VERSION with every change of what the triggers look like, and put beside it the slice of that change:
# the «Triggere» page of KBotAdmin names it as the slice that brought the new triggers.
GENERATOR_VERSION = "1"
GENERATOR_SLICE = "SLICE-JRN1-01"
MAX_CASCADE_DEPTH = 6
ROWKEY_MAX = 500
LOCK_WAIT_SECONDS = 15
SQL_FILE = "sql/JRN1_01_jurnal_randuri.sql"

STATE_OK = "la zi"
STATE_MISSING = "lipseste"
STATE_STALE = "in urma"
STATE_EXTRA = "in plus"

# Whole tables left out: file content, locks and temporary rows, journals of their own, idempotency stores, migration leftovers.
SKIP_TABLES = {t.casefold() for t in (
    "FX_PDF_BUCATI",
    "AD_Lock", "FX_NumberLock", "VC_ContextLock", "AD_PortalChallenges", "EF_TokenStart",
    "Jurnal", "FX_LoginLog", "FX_RaportErori", "VC_Audit", "VC_Operations", "AD_Operations", "Interogari_Unice",
    "Vizite_Site", "CHAT_CITIRI", "FX_AjutorIntrebari", "tbl_rename_map",
)}
SKIP_TABLE_PREFIXES = ("mig_", "schema_diff_")

# Column types that hold files: never journaled.
FILE_TYPES = {"tinyblob", "blob", "mediumblob", "longblob", "binary", "varbinary"}

# Text columns that hold files, and secrets: never journaled.
SKIP_COLUMNS = {(t.casefold(), c.casefold()) for t, c in (
    ("FX_DDF_REV_ATT", "DateFisier"), ("FX_DDF_REV_PRT", "DateFisier"), ("FX_ORD_ATT", "Imagine"),
    ("FX_Receptii_IMG", "IMG"), ("FX_Rezervarii_IMG", "IMG"), ("FX_Extrase_F", "XML"),
    ("AD_EXTRASE_EMAIL", "PAROLA"), ("EF_Token", "AccessTokenCrypt"), ("EF_Token", "RefreshTokenCrypt"),
    ("FX_Inregistrari", "ParolaHash"), ("FX_Inregistrari", "Payload"),
)}

# Text types are compared as BINARY in the update trigger, so a change of case or accent counts as a change.
TEXT_TYPES = {"char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set"}

_TARGET = ("`%s`.`JRN_Rows` (OpKey, UserName, ChangedAt, DbName, TableName, Action, FromCascade, RowKey, OldValues, "
           "NewValues, DbAccount, ConnectionId)" % JOURNAL_DB)


# ---------------------------------------------------------------------------
# The structure of one database
# ---------------------------------------------------------------------------
class _Table:
    __slots__ = ("name", "columns", "pk", "kept", "compared", "skip_reason")

    def __init__(self, name):
        self.name = name
        self.columns = []        # (name, data_type, extra)
        self.pk = []
        self.kept = []
        self.compared = []
        self.skip_reason = ""


def _structure(conn, db):
    """name -> _Table, and parent name -> [(child, rule, [(child_column, parent_column)])] for ON DELETE CASCADE / SET NULL."""
    tables = {}
    for r in _rows(conn, "SELECT c.TABLE_NAME AS t, c.COLUMN_NAME AS c, c.DATA_TYPE AS ty, c.EXTRA AS ex "
                         "FROM information_schema.COLUMNS c JOIN information_schema.TABLES b "
                         "ON b.TABLE_SCHEMA = c.TABLE_SCHEMA AND b.TABLE_NAME = c.TABLE_NAME "
                         "WHERE c.TABLE_SCHEMA = %s AND b.TABLE_TYPE = 'BASE TABLE' "
                         "ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION", (db,)):
        tables.setdefault(r["t"], _Table(r["t"])).columns.append((r["c"], (r["ty"] or "").lower(), (r["ex"] or "").lower()))
    for r in _rows(conn, "SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.KEY_COLUMN_USAGE "
                         "WHERE TABLE_SCHEMA = %s AND CONSTRAINT_NAME = 'PRIMARY' ORDER BY TABLE_NAME, ORDINAL_POSITION", (db,)):
        if r["t"] in tables:
            tables[r["t"]].pk.append(r["c"])

    for t in tables.values():
        folded = t.name.casefold()
        if folded in SKIP_TABLES or folded.startswith(SKIP_TABLE_PREFIXES):
            t.skip_reason = "exclusa (fisiere, blocaje, jurnale sau resturi de migrare)"
        elif not t.pk:
            t.skip_reason = "fara cheie primara"
        t.kept = [c for c, ty, _ex in t.columns if ty not in FILE_TYPES and (folded, c.casefold()) not in SKIP_COLUMNS]
        t.compared = [c for c, ty, ex in t.columns
                      if c in t.kept and "on update" not in ex]

    links = {}
    for r in _rows(conn, "SELECT k.TABLE_NAME AS child, k.REFERENCED_TABLE_NAME AS parent, k.CONSTRAINT_NAME AS fk, "
                         "k.COLUMN_NAME AS c, k.REFERENCED_COLUMN_NAME AS pc, r.DELETE_RULE AS rul "
                         "FROM information_schema.KEY_COLUMN_USAGE k JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
                         "ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.TABLE_NAME = k.TABLE_NAME "
                         "AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
                         "WHERE k.TABLE_SCHEMA = %s AND k.REFERENCED_TABLE_SCHEMA = %s "
                         "AND r.DELETE_RULE IN ('CASCADE', 'SET NULL') "
                         "ORDER BY k.REFERENCED_TABLE_NAME, k.TABLE_NAME, k.CONSTRAINT_NAME, k.ORDINAL_POSITION", (db, db)):
        if r["child"] not in tables or r["parent"] not in tables:
            continue
        edges = links.setdefault(r["parent"], [])
        key = (r["child"], r["fk"])
        if not edges or (edges[-1][0], edges[-1][3]) != key:
            edges.append((r["child"], r["rul"], [], r["fk"]))
        edges[-1][2].append((r["c"], r["pc"]))
    return tables, links


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------
def _lit(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _json(alias, columns, nulls=()):
    """JSON_OBJECT('c', alias.`c`, ...); the columns in `nulls` are written as NULL (the row after a SET NULL)."""
    return "JSON_OBJECT(" + ", ".join(
        "%s, %s" % (_lit(c), "NULL" if c in nulls else "%s.%s" % (alias, _q(c))) for c in columns) + ")"


def _values(db, table, action, cascade, rowkey, old, new):
    return ("@jrn_op, @jrn_user, UTC_TIMESTAMP(3), %s, %s, %s, %d, LEFT(%s, %d), %s, %s, USER(), CONNECTION_ID()"
            % (_lit(db), _lit(table), _lit(action), cascade, rowkey, ROWKEY_MAX, old, new))


def _changed(table, types):
    if not table.compared:
        return "1 = 1"
    parts = []
    for c in table.compared:
        if types.get(c) in TEXT_TYPES:
            parts.append("BINARY OLD.%s <=> BINARY NEW.%s" % (_q(c), _q(c)))
        else:
            parts.append("OLD.%s <=> NEW.%s" % (_q(c), _q(c)))
    return "NOT (" + " AND ".join(parts) + ")"


def _cascade(db, tables, links, root):
    """The INSERT ... SELECT statements that journal the rows the foreign keys of `root` delete or empty, and the tables read."""
    statements, read = [], set()

    def walk(parent, path, depth):
        for child, rule, pairs, _fk in links.get(parent, ()):
            if child in [p[0] for p in path] or child == root:
                continue                                    # a cycle: the rows of a self reference are not followed
            alias = "c%d" % (depth + 1)
            prev = path[-1][1] if path else "OLD"
            cond = " AND ".join("%s.%s = %s.%s" % (alias, _q(c), prev, _q(pc)) for c, pc in pairs)
            here = path + [(child, alias, cond)]
            source = "FROM %s.%s %s" % (_q(db), _q(child), alias)
            for i in range(len(here) - 1, 0, -1):
                source += " JOIN %s.%s %s ON %s" % (_q(db), _q(here[i - 1][0]), here[i - 1][1], here[i][2])
            source += " WHERE " + here[0][2]
            table = tables[child]
            read.add(child)
            if not table.skip_reason:
                rowkey = _json(alias, table.pk)
                old = _json(alias, table.kept)
                if rule == "CASCADE":
                    statements.append("INSERT INTO %s SELECT %s %s" % (_TARGET, _values(db, child, "S", 1, rowkey, old, "NULL"), source))
                else:
                    new = _json(alias, table.kept, nulls={c for c, _pc in pairs})
                    statements.append("INSERT INTO %s SELECT %s %s" % (_TARGET, _values(db, child, "M", 1, rowkey, old, new), source))
            if rule == "CASCADE" and depth + 1 < MAX_CASCADE_DEPTH:
                walk(child, here, depth + 1)

    walk(root, [], 0)
    return statements, read


def _body(statements, condition=""):
    return ("BEGIN\n"
            "  DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET @jrn_failed = IFNULL(@jrn_failed, 0) + 1;\n"
            "  IF IFNULL(@jrn_skip, 0) = 0" + (" AND " + condition if condition else "") + " THEN\n"
            + "".join("    %s;\n" % s for s in statements) +
            "  END IF;\n"
            "END")


def _trigger_name(table, suffix):
    name = PREFIX + table + "_" + suffix
    if len(name) <= 64:
        return name
    return PREFIX + hashlib.sha1(table.encode("utf-8")).hexdigest()[:20] + "_" + suffix


def _sha(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def desired(conn, db, label=None):
    """trigger name -> spec, and the tables left out with the reason. The structure is read from `db`; `label` (default `db`) is
    the database name written into the trigger text, so a reference set that does not depend on one database can be built."""
    tables, links = _structure(conn, db)
    db = label or db
    out, skipped = {}, []

    def add(table, suffix, timing, event, body, read):
        name = _trigger_name(table, suffix)
        out[name] = {
            "table": table, "timing": timing, "event": event, "body": body, "read": sorted(read),
            "signature": _sha("|".join((GENERATOR_VERSION, db, table, timing, event, body))),
            "ddl": "CREATE TRIGGER %s.%s %s %s ON %s.%s FOR EACH ROW %s" % (_q(db), _q(name), timing, event, _q(db), _q(table), body),
        }

    for name in sorted(tables):
        t = tables[name]
        cascade, read = _cascade(db, tables, links, name)
        if t.skip_reason:
            skipped.append((name, t.skip_reason))
            if cascade:   # a table left out still journals the rows its foreign keys delete in journaled tables
                add(name, "bd", "BEFORE", "DELETE", _body(cascade), read | {name})
            continue
        types = {c: ty for c, ty, _ex in t.columns}
        add(name, "ai", "AFTER", "INSERT",
            _body(["INSERT INTO %s VALUES (%s)" % (_TARGET, _values(db, name, "A", 0, _json("NEW", t.pk), "NULL", _json("NEW", t.kept)))]),
            {name})
        add(name, "au", "AFTER", "UPDATE",
            _body(["INSERT INTO %s VALUES (%s)" % (_TARGET, _values(db, name, "M", 0, _json("NEW", t.pk), _json("OLD", t.kept), _json("NEW", t.kept)))],
                  _changed(t, types)),
            {name})
        add(name, "bd", "BEFORE", "DELETE",
            _body(["INSERT INTO %s VALUES (%s)" % (_TARGET, _values(db, name, "S", 0, _json("OLD", t.pk), _json("OLD", t.kept), "NULL"))] + cascade),
            read | {name})
    return out, skipped


# ---------------------------------------------------------------------------
# What is there, and the comparison
# ---------------------------------------------------------------------------
def _installed(conn, db):
    return {r["n"]: {"table": r["t"], "body": r["b"]}
            for r in _rows(conn, "SELECT TRIGGER_NAME AS n, EVENT_OBJECT_TABLE AS t, ACTION_STATEMENT AS b "
                                 "FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = %s AND TRIGGER_NAME LIKE 'trg\\_jrn\\_%'", (db,))}


def _recorded(conn, db):
    try:
        return {r["n"]: r for r in _rows(conn, "SELECT TriggerName AS n, TableName AS t, Signature AS s, BodyHash AS h "
                                               "FROM `%s`.`JRN_Triggers` WHERE DbName = %%s" % JOURNAL_DB, (db,))}
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) in (1049, 1146):
            raise AdminError("Lipseste baza %s sau tabela JRN_Triggers: rulati intai %s." % (JOURNAL_DB, SQL_FILE))
        raise


def compare(conn, db):
    """[(trigger, table, state)] for every trigger generated or installed, and the tables left out."""
    want, skipped = desired(conn, db)
    have = _installed(conn, db)
    rec = _recorded(conn, db)
    rows = []
    for name, spec in want.items():
        got, mark = have.get(name), rec.get(name)
        if got is None:
            state = STATE_MISSING
        elif (mark is None or mark["s"] != spec["signature"] or mark["h"] != _sha(got["body"])
              or got["table"] != spec["table"]):
            state = STATE_STALE
        else:
            state = STATE_OK
        rows.append((name, spec["table"], state))
    for name, got in have.items():
        if name not in want:
            rows.append((name, got["table"], STATE_EXTRA))
    return want, rows, skipped


def _ddl(conn, sql):
    cur = conn.cursor()
    try:
        cur.execute(sql)
    finally:
        cur.close()


def _guard_binlog(conn):
    v = _rows(conn, "SELECT @@log_bin AS b, @@log_bin_trust_function_creators AS t")[0]
    if int(v["b"] or 0) == 1 and int(v["t"] or 0) == 0:
        raise AdminError("Jurnalul binar este pornit fara log_bin_trust_function_creators = 1, deci contul nu poate crea triggere. "
                         "Adaugati linia in configurarea MariaDB (planul JRN0, etapa 0) si reporniti serverul.")


def apply(conn, db, progress=None):
    """Rebuilds every trigger that is not current and drops the trg_jrn_ ones nothing generates. -> [(trigger, table, done, error)]
    progress(done, total), when given, is called after every trigger (the «Triggere» page shows it as it happens)."""
    _guard_binlog(conn)
    want, rows, _skipped = compare(conn, db)
    _ddl(conn, "SET SESSION lock_wait_timeout = %d" % LOCK_WAIT_SECONDS)
    done = []
    todo = [r for r in rows if r[2] != STATE_OK]
    for name, table, state in todo:
        if progress is not None and done:
            progress(len(done), len(todo))
        try:
            _ddl(conn, "DROP TRIGGER IF EXISTS %s.%s" % (_q(db), _q(name)))
            if state == STATE_EXTRA:
                _rows_exec(conn, "DELETE FROM `%s`.`JRN_Triggers` WHERE DbName = %%s AND TriggerName = %%s" % JOURNAL_DB, (db, name))
                done.append((name, table, "scos", ""))
                continue
            _ddl(conn, want[name]["ddl"])
            done.append((name, table, "creat" if state == STATE_MISSING else "refacut", ""))
        except mysql.connector.Error as err:
            done.append((name, table, "EROARE", "[%s] %s" % (getattr(err, "errno", "?"), err)))
    # The body the server kept is read ONCE for the whole database (information_schema.TRIGGERS is slow), then recorded.
    made = [d for d in done if d[2] in ("creat", "refacut")]
    if made:
        have = _installed(conn, db)
        for name, table, _what, _err in made:
            spec = want[name]
            _rows_exec(conn, "INSERT INTO `%s`.`JRN_Triggers` (DbName, TriggerName, TableName, Signature, BodyHash, TablesRead, InstalledAt) "
                             "VALUES (%%s, %%s, %%s, %%s, %%s, %%s, UTC_TIMESTAMP()) ON DUPLICATE KEY UPDATE TableName = VALUES(TableName), "
                             "Signature = VALUES(Signature), BodyHash = VALUES(BodyHash), TablesRead = VALUES(TablesRead), "
                             "InstalledAt = VALUES(InstalledAt)" % JOURNAL_DB,
                       (db, name, table, spec["signature"], _sha(have.get(name, {}).get("body")), ",".join(spec["read"])))
    stale = [n for n in _recorded(conn, db) if n not in want]
    for name in stale:
        _rows_exec(conn, "DELETE FROM `%s`.`JRN_Triggers` WHERE DbName = %%s AND TriggerName = %%s" % JOURNAL_DB, (db, name))
    return done


def remove(conn, db):
    """Drops every trg_jrn_ trigger of the database and forgets them. -> [(trigger, table, done, error)]"""
    _ddl(conn, "SET SESSION lock_wait_timeout = %d" % LOCK_WAIT_SECONDS)
    done = []
    for name, got in sorted(_installed(conn, db).items()):
        try:
            _ddl(conn, "DROP TRIGGER IF EXISTS %s.%s" % (_q(db), _q(name)))
            done.append((name, got["table"], "scos", ""))
        except mysql.connector.Error as err:
            done.append((name, got["table"], "EROARE", "[%s] %s" % (getattr(err, "errno", "?"), err)))
    _recorded(conn, db)    # a clear message when the journal database is missing
    _rows_exec(conn, "DELETE FROM `%s`.`JRN_Triggers` WHERE DbName = %%s" % JOURNAL_DB, (db,))
    return done


def _rows_exec(conn, sql, params):
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
    finally:
        cur.close()


# ---------------------------------------------------------------------------
# Blocks for KBotAdmin
# ---------------------------------------------------------------------------
def _check_blocks(conn, db, block):
    _want, rows, skipped = compare(conn, db)
    counts = {}
    for _n, _t, state in rows:
        counts[state] = counts.get(state, 0) + 1
    summary = block(db, "Jurnal - triggere, sumar", ["stare", "triggere"],
                    [[s, counts.get(s, 0)] for s in (STATE_OK, STATE_MISSING, STATE_STALE, STATE_EXTRA)],
                    "«%s» = generat din structura de azi si neschimbat de la instalare. Orice alta stare se repara cu «Aplica» din pagina «Triggere»."
                    % STATE_OK)
    detail = block(db, "Jurnal - triggere de refacut", ["trigger", "tabela", "stare"],
                   [list(r) for r in rows if r[2] != STATE_OK], "Goala = totul este la zi.")
    left = block(db, "Jurnal - tabele fara jurnal", ["tabela", "motiv"], [list(s) for s in skipped],
                 "O tabela exclusa care sterge in cascada randuri din tabele cu jurnal primeste totusi triggerul de stergere.")
    return [summary, detail, left]


def _done_block(db, title, done, block):
    errors = sum(1 for d in done if d[2] == "EROARE")
    return block(db, title, ["trigger", "tabela", "facut", "eroare"], [list(d) for d in done],
                 ("%d erori." % errors) if errors else "Fara erori.")


# ---------------------------------------------------------------------------
# CLI verb (also reaches AVACONT_COMUN)
# ---------------------------------------------------------------------------
def _cmd_journal_triggers(args, _block):
    conn = connect()
    try:
        if (args.db or "").casefold() == COMMON_DB.casefold():
            dbs = [COMMON_DB]
        else:
            dbs = _resolve_db(conn, args.db)
            if args.mode != "check" and len(dbs) != 1:
                raise AdminError("Triggerele se aplica sau se scot pe o singura baza.")
        blocks = []
        for db in dbs:
            if args.mode == "check":
                blocks.extend(_check_blocks(conn, db, _block))
            elif args.mode == "apply":
                blocks.append(_done_block(db, "Jurnal - triggere aplicate", apply(conn, db), _block))
            else:
                blocks.append(_done_block(db, "Jurnal - triggere scoase", remove(conn, db), _block))
        return {"blocks": blocks}
    finally:
        conn.close()


def register(sub, block):
    p = sub.add_parser("journal-triggers")
    p.add_argument("--db", required=True)
    p.add_argument("--mode", choices=("check", "apply", "remove"), default="check")
    p.set_defaults(fn=lambda k_args: _cmd_journal_triggers(k_args, block))
