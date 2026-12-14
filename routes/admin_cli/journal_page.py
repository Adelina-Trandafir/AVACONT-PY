"""
journal_page.py -- the verbs of KBotAdmin's page «Triggere» (slice ME07-01). The triggers themselves are generated, compared,
installed and removed by journal_triggers.py (slice JRN1-01); this module only drives it for the page.

    triggers-state                                   every database (the units and AVACONT_COMUN) with what the journal tables say
                                                     about its trg_jrn_ triggers (fast: no information_schema), and the revisions
                                                     of the trigger schema (slice ME07-02)
    triggers-check --db D|ALL                        the real read: generated triggers compared with the installed ones, on one
                                                     database or on all (slow); progress as `LINE<TAB>text`, then the JSON answer
    triggers-apply --db D|ALL [--mode apply|remove]  brings the triggers of one database, or of all, up to date (or removes them);
                                                     prints one progress line per step as `LINE<TAB>text`, then the JSON answer
    triggers-rows --db D|ALL [--limit N]             the last rows the triggers wrote

A REVISION is one state of the trigger schema generated from AVACONT_SURSA, the template every unit is synced to (the
triggers are never installed there: provisioning refuses a template with triggers). It is generated with a placeholder in
place of the database name, so it does not depend on any one database. `triggers-state` and `triggers-apply` record a new
revision the first time they see that schema change (a write to AVACONT_JURNAL only, never to a unit), with:

    the slices that brought it    the generator slice (journal_triggers.GENERATOR_SLICE) when GENERATOR_VERSION changed, and
                                  the names of the queries run on AVACONT_SURSA since the previous revision («Interogare pe
                                  SURSA», ledger Interogari_Unice) that touch a table the changed triggers read; «necunoscut»
                                  when neither explains it
    what changed                  the triggers added / changed / removed and their tables

AVACONT_COMUN is not synced from AVACONT_SURSA: its triggers have a live state but are not part of the revisions' text.
Tables: sql/ME07_01_triggere_revizii.sql.
"""
import hashlib
import json

import mysql.connector

from routes.admin_cli import journal_triggers as jt
from routes.admin_cli.admin_common import AdminError, _iso, _resolve_db, _rows, _unit_dbs, write_out
from routes.one_time import sql_objects
from routes.one_time.runner import LEDGER, QueryRefused, prepare
from routes.schema_sync.schema_common import COMMON_DB, SOURCE_DB, connect

LABEL = "__BAZA__"                     # stands for the database name in the reference schema
PREVIEW_NAME = "citire.fara.nume"      # prepare() wants a valid name; reading a ledger text has none
SQL_FILE = "sql/ME07_01_triggere_revizii.sql"
UNKNOWN = "necunoscut"
ROWS_MAX = 500
VALUE_MAX = 2000
PROGRESS_EVERY = 50
APPLY_LOCK = "kbot_triggers"           # one «Aplica» / «Scoate» at a time on the whole server (SLICE-ME07-03)


def _line(text):
    """One progress line for KBotAdmin (AdminClient.CallStreamAsync). Never stops the work when the link is gone."""
    write_out(("LINE\t%s\n" % str(text).replace("\n", " ")).encode("utf-8"))


def _split(text):
    return [p for p in (text or "").split(",") if p]


# ---------------------------------------------------------------------------
# Revisions
# ---------------------------------------------------------------------------
def _revisions(conn):
    try:
        return _rows(conn, "SELECT IdRevision, GeneratorVersion, Slices, TablesChanged, Added, Changed, Removed, Items, Signature, "
                           "CreatedAt FROM `%s`.`JRN_TriggerRevisions` ORDER BY IdRevision" % jt.JOURNAL_DB)
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) in (1049, 1146):
            raise AdminError("Lipsesc tabelele istoricului de triggere: rulati intai %s." % SQL_FILE)
        raise


def _reference(conn):
    """{trigger: [table, signature, [tables read]]} generated from AVACONT_SURSA, and its signature."""
    want, _skipped = jt.desired(conn, SOURCE_DB, label=LABEL)
    items = {name: [spec["table"], spec["signature"], spec["read"]] for name, spec in want.items()}
    return items, hashlib.sha256(json.dumps(items, sort_keys=True).encode("utf-8")).hexdigest()


def _queries_touching(conn, tables, since):
    """Names of the queries run on AVACONT_SURSA after `since` that touch one of `tables` (casefolded)."""
    try:
        ledger = _rows(conn, "SELECT Nume, Interogare FROM `%s`.`%s` WHERE RulatLa > %%s ORDER BY RulatLa"
                       % (SOURCE_DB, LEDGER), (since,))
    except mysql.connector.Error as err:
        if getattr(err, "errno", None) == 1146:
            return []
        raise
    names = []
    for row in ledger:
        try:
            objects = sql_objects.describe(prepare(PREVIEW_NAME, row["Interogare"] or "")[0])
        except QueryRefused:
            continue
        if any((o.get("table") or "").casefold() in tables for o in objects):
            names.append(row["Nume"])
    return names


def _current_revision(conn):
    """The revisions, the newest one recorded first if the reference schema changed since the last one."""
    revisions = _revisions(conn)
    items, signature = _reference(conn)
    prev = revisions[-1] if revisions else None
    if prev is not None and prev["Signature"] == signature:
        return revisions
    old = json.loads(prev["Items"]) if prev is not None else {}
    added = [n for n in items if n not in old]
    removed = [n for n in old if n not in items]
    changed = [n for n in items if n in old and old[n][1] != items[n][1]]
    owners = sorted({items[n][0] for n in added + changed} | {old[n][0] for n in removed}, key=str.casefold)
    read = set()
    for n in added + changed:
        read.update(t.casefold() for t in items[n][2])
    for n in removed:
        read.update(t.casefold() for t in old[n][2])

    slices = []
    if prev is None or prev["GeneratorVersion"] != jt.GENERATOR_VERSION:
        slices.append(jt.GENERATOR_SLICE)
    if prev is not None:
        slices.extend(q for q in _queries_touching(conn, read, prev["CreatedAt"]) if q not in slices)
    if not slices:
        slices.append(UNKNOWN)

    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO `%s`.`JRN_TriggerRevisions` (GeneratorVersion, Slices, TablesChanged, Added, Changed, Removed, Items, "
                    "Signature) VALUES (%%s, %%s, %%s, %%s, %%s, %%s, %%s, %%s)" % jt.JOURNAL_DB,
                    (jt.GENERATOR_VERSION, ",".join(slices), ",".join(owners), len(added), len(changed), len(removed),
                     json.dumps(items, sort_keys=True), signature))
    finally:
        cur.close()
    return _revisions(conn)


# ---------------------------------------------------------------------------
# Targets
# ---------------------------------------------------------------------------
def _targets(conn, wanted):
    """ALL = every unit database and AVACONT_COMUN; otherwise one database (a unit, or AVACONT_COMUN)."""
    if (wanted or "").casefold() == COMMON_DB.casefold():
        return [COMMON_DB]
    if (wanted or "").upper() == "ALL":
        return _unit_dbs(conn) + [COMMON_DB]
    return _resolve_db(conn, wanted)


def _applied(conn):
    return {r["DbName"]: r for r in _rows(conn, "SELECT DbName, IdRevision, AppliedAt FROM `%s`.`JRN_TriggerDbs`" % jt.JOURNAL_DB)}


# ---------------------------------------------------------------------------
# Verbs
# ---------------------------------------------------------------------------
def _recorded_counts(conn):
    """{database: how many triggers JRN_Triggers says are installed}. Read from the journal tables only."""
    return {r["d"]: r["n"] for r in _rows(conn, "SELECT DbName AS d, COUNT(*) AS n FROM `%s`.`JRN_Triggers` GROUP BY DbName"
                                          % jt.JOURNAL_DB)}


def _entry(db, mark):
    return {"db": db, "ok": 0, "missing": 0, "stale": 0, "extra": 0, "excluded": 0, "error": "", "checked": False,
            "up_to_date": False, "revision": mark["IdRevision"] if mark else None,
            "applied_at": _iso(mark["AppliedAt"]) if mark else ""}


def _live_entry(conn, db, mark):
    """The state of one database read from the server itself: every trigger generated and every trigger installed, compared."""
    entry = _entry(db, mark)
    entry["checked"] = True
    try:
        _want, rows, skipped = jt.compare(conn, db)
        for _n, _t, state in rows:
            key = {jt.STATE_OK: "ok", jt.STATE_MISSING: "missing", jt.STATE_STALE: "stale", jt.STATE_EXTRA: "extra"}[state]
            entry[key] += 1
        entry["excluded"] = len(skipped)
    except (mysql.connector.Error, AdminError) as err:
        entry["error"] = str(err)
    entry["up_to_date"] = (entry["error"] == "" and entry["missing"] == 0 and entry["stale"] == 0 and entry["extra"] == 0
                           and entry["ok"] > 0)
    return entry


def cmd_check(args):
    """The real read: compares the triggers generated with the ones installed, on one database or on all. Slow on purpose; the
    page asks for it with a button, and after an «Aplica» that ended with errors."""
    conn = connect()
    try:
        applied = _applied(conn)
        targets = _targets(conn, args.db)
        dbs = []
        for i, db in enumerate(targets, 1):
            _line("[%d/%d] %s ..." % (i, len(targets), db))
            dbs.append(_live_entry(conn, db, applied.get(db)))
        return {"dbs": dbs}
    finally:
        conn.close()


def cmd_state(args):
    """The state the page opens with: the revisions and, per database, what the journal tables say (JRN_TriggerDbs, JRN_Triggers).
    The triggers themselves are not read here (information_schema is slow); `triggers-check` does that."""
    conn = connect()
    try:
        revisions = _current_revision(conn)
        latest = revisions[-1]["IdRevision"]
        applied = _applied(conn)
        counts = _recorded_counts(conn)
        dbs = []
        for db in _targets(conn, "ALL"):
            mark = applied.get(db)
            entry = _entry(db, mark)
            entry["ok"] = counts.get(db, 0)
            entry["up_to_date"] = mark is not None and mark["IdRevision"] >= latest and entry["ok"] > 0
            dbs.append(entry)
        out = []
        for r in reversed(revisions):
            behind = [d["db"] for d in dbs if (d["revision"] or 0) < r["IdRevision"]]
            out.append({"id": r["IdRevision"], "created_at": _iso(r["CreatedAt"]), "generator": r["GeneratorVersion"],
                        "slices": _split(r["Slices"]), "tables": _split(r["TablesChanged"]), "added": r["Added"],
                        "changed": r["Changed"], "removed": r["Removed"], "done": len(dbs) - len(behind), "total": len(dbs),
                        "missing": behind, "latest": r["IdRevision"] == latest})
        return {"revisions": out, "dbs": dbs, "latest": latest}
    finally:
        conn.close()


def cmd_apply(args):
    removing = args.mode == "remove"
    conn = connect()
    try:
        # A run whose KBotAdmin lost the link keeps working, so a second one must wait. The lock goes with the connection.
        if _rows(conn, "SELECT GET_LOCK(%s, 0) AS l", (APPLY_LOCK,))[0]["l"] != 1:
            raise AdminError("Serverul încă lucrează la triggere (o rulare pornită mai devreme). Încercați peste câteva minute.")
        targets = _targets(conn, args.db)
        latest = None
        if not removing:
            jt._guard_binlog(conn)
            latest = _current_revision(conn)[-1]["IdRevision"]
            _line("Revizia schemei de triggere: %d. Baze: %d." % (latest, len(targets)))
        else:
            _line("Se scot triggerele jurnalului din %d baze." % len(targets))
        results = []
        for i, db in enumerate(targets, 1):
            _line("[%d/%d] %s ..." % (i, len(targets), db))
            try:
                if removing:
                    done = jt.remove(conn, db)
                else:
                    done = jt.apply(conn, db, progress=lambda k_done, k_total, k_db=db:
                                    _line("   %s: %d / %d" % (k_db, k_done, k_total)) if k_done % PROGRESS_EVERY == 0 else None)
            except (mysql.connector.Error, AdminError) as err:
                _line("   %s: EROARE %s" % (db, err))
                results.append({"db": db, "created": 0, "rebuilt": 0, "removed": 0, "errors": 1, "error": str(err)})
                continue
            counts = {"creat": 0, "refacut": 0, "scos": 0, "EROARE": 0}
            for name, table, what, error in done:
                counts[what] = counts.get(what, 0) + 1
                if what == "EROARE":
                    _line("   %s: EROARE %s (%s): %s" % (db, name, table, error))
            if counts["EROARE"] == 0:
                cur = conn.cursor()
                try:
                    if removing:
                        cur.execute("DELETE FROM `%s`.`JRN_TriggerDbs` WHERE DbName = %%s" % jt.JOURNAL_DB, (db,))
                    else:
                        cur.execute("INSERT INTO `%s`.`JRN_TriggerDbs` (DbName, IdRevision, AppliedAt) VALUES (%%s, %%s, UTC_TIMESTAMP()) "
                                    "ON DUPLICATE KEY UPDATE IdRevision = VALUES(IdRevision), AppliedAt = VALUES(AppliedAt)"
                                    % jt.JOURNAL_DB, (db, latest))
                finally:
                    cur.close()
            if done or removing:
                _line("   %s: %d create, %d refacute, %d scoase, %d erori" % (db, counts["creat"], counts["refacut"], counts["scos"],
                                                                         counts["EROARE"]))
            else:
                _line("   %s: la zi, nimic de facut" % db)
            results.append({"db": db, "created": counts["creat"], "rebuilt": counts["refacut"], "removed": counts["scos"],
                            "errors": counts["EROARE"], "error": ""})
        return {"results": results, "revision": latest}
    finally:
        conn.close()


def cmd_rows(args):
    limit = max(1, min(ROWS_MAX, args.limit))
    where, params = "", []
    if (args.db or "").upper() != "ALL":
        where, params = "WHERE DbName = %s", [args.db]
    conn = connect()
    try:
        data = _rows(conn, "SELECT IdRow, ChangedAt, UserName, DbName, TableName, Action, FromCascade, RowKey, OpKey, "
                           "LEFT(OldValues, %d) AS o, LEFT(NewValues, %d) AS n FROM `%s`.`JRN_Rows` %s ORDER BY IdRow DESC LIMIT %d"
                           % (VALUE_MAX, VALUE_MAX, jt.JOURNAL_DB, where, limit), params)
    finally:
        conn.close()
    return {"rows": [{"id": r["IdRow"], "changed_at": _iso(r["ChangedAt"]), "user": r["UserName"] or "", "db": r["DbName"],
                      "table": r["TableName"], "action": r["Action"], "cascade": bool(r["FromCascade"]), "row_key": r["RowKey"] or "",
                      "op_key": r["OpKey"] or "", "before": r["o"] or "", "after": r["n"] or ""} for r in data]}


def register(sub):
    sub.add_parser("triggers-state").set_defaults(fn=cmd_state)
    p = sub.add_parser("triggers-check")
    p.add_argument("--db", required=True)
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser("triggers-apply")
    p.add_argument("--db", required=True)
    p.add_argument("--mode", choices=("apply", "remove"), default="apply")
    p.set_defaults(fn=cmd_apply)
    p = sub.add_parser("triggers-rows")
    p.add_argument("--db", required=True)
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(fn=cmd_rows)
