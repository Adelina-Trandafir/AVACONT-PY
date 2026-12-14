"""Accounting wipe for the private KBotAdmin CLI: empties every accounting table (TZ_, Burse_, Sablon_, Salarii) of ONE unit database and the links of the received invoices to
their operations (EF_PrimiteOperatii), so the accounting data can be migrated again from the start.

WRITES, IRREVERSIBLE. The targets are fixed prefixes (`TZ_`, `Burse_`, `Sablon_`, `Salarii_`) plus the table `Salarii` and ONE named EF_ table, and every target is checked against that rule again right before it is
emptied. The structure stays; only rows go. Nothing else is touched: Parteneri, Clasificatii, FX_, AD_, VC_ and the other EF_ tables (the received invoices
themselves, their lines and messages) stay. The scholarship, template and payroll tables hold foreign keys into TZ_ tables (and TZ_Oper / TZ_Documente into them), and so does
EF_PrimiteOperatii (IdOperatie -> TZ_Oper, AV22-01); all of them are emptied here, so nothing is left pointing at a deleted row.
ONE TZ_ table is kept (slice ME01-54): TZ_Subunitati holds the units of the database (source, program code, project mark, parent),
which exist apart from the accounting data and which the unit data is going to point at. The migrator fills them in where they are.
The operator must type the database name as the confirmation (the command's typed value), checked here and not only in the client.
"""
from routes.admin_cli.admin_common import AdminError, _exec, _journal, _q, _rows

TITLE = "Golire date contabile"
TZ_PREFIX = "TZ_"
# The scholarship tables (AV20-15). Left full, their rows would point at the NEW operations and orders of the next migration (TRUNCATE restarts the ids).
BURSE_PREFIX = "Burse_"
# The templates (AV01-21) and the payroll (AV03-13), renamed out of TZ_. The payroll header is the table named like its group, without «_».
TEMPLATE_PREFIX = "Sablon_"
PAYROLL_PREFIX = "Salarii_"
PAYROLL_TABLE = "Salarii"
ACCOUNTING_PREFIXES = (TZ_PREFIX, BURSE_PREFIX, TEMPLATE_PREFIX, PAYROLL_PREFIX)
# The links of the received invoices to their accounting operations (booked in K-BOT or imported from Access): without the operations they point at nothing.
# The E-Factura import of Access puts the Access links back (it adds the links of invoices that already exist).
EF_TABLES = ("EF_PrimiteOperatii",)
# The statement of the scholarships (slice BRS0, prefix BurseStat_) is NOT accounting data and stays; its links into the emptied
# Burse_ tables are cleared, or they would point at the rows of the next migration (TRUNCATE restarts the ids).
STAT_LINKS = (("BurseStat_Randuri", "IdBursa"), ("BurseStat_Elevi", "IdBanca"))
# Never emptied, although they carry an accounting prefix (compared without case).
KEPT_TABLES = ("tz_subunitati",)
# The databases that only hold the structure: never emptied by this command.
REFUSED_DATABASES = ("avacont_sursa", "avacont_comun")


def _is_target(table):
    if table.casefold() in KEPT_TABLES:
        return False
    return table.startswith(ACCOUNTING_PREFIXES) or table == PAYROLL_TABLE or table in EF_TABLES


def _targets(conn, db):
    names = [r["name"] for r in _rows(
        conn, "SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_TYPE='BASE TABLE' "
              "ORDER BY TABLE_NAME", (db,))]
    found = [n for n in names if _is_target(n)]
    if not any(n.startswith(TZ_PREFIX) for n in found):
        raise AdminError("Baza «%s» nu are tabele TZ_: nu este o baza cu date contabile Avacont, nu se goleste nimic." % db)
    return found


def _count(conn, table):
    return int(_rows(conn, "SELECT COUNT(*) AS n FROM %s" % _q(table))[0]["n"])


def _clear_stat_links(conn, db):
    present = {r["name"] for r in _rows(
        conn, "SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME LIKE 'BurseStat%%'", (db,))}
    for table, column in STAT_LINKS:
        if table in present:
            _exec(conn, "UPDATE %s SET %s = NULL WHERE %s IS NOT NULL" % (_q(table), _q(column), _q(column)))


def wipe(conn, db, param, block):
    if db.casefold() in REFUSED_DATABASES:
        raise AdminError("Baza «%s» tine doar structura: golirea datelor contabile merge numai pe o baza de unitate. Nu s-a sters nimic." % db)
    typed = (param or "").strip()
    if typed.casefold() != db.casefold():
        raise AdminError("Confirmarea nu se potriveste: scrie exact numele bazei «%s» (ai scris «%s»). Nu s-a sters nimic." % (db, typed))
    targets = _targets(conn, db)
    before = {t: _count(conn, t) for t in targets}
    done = []
    try:
        # TRUNCATE is DDL (it commits by itself and resets AUTO_INCREMENT, which a new migration wants); the target tables reference each other,
        # so the checks are off for this session and back on afterwards.
        _exec(conn, "SET SESSION FOREIGN_KEY_CHECKS=0")
        for table in targets:
            if not _is_target(table):
                raise AdminError("Tabela «%s» nu tine de datele contabile: golirea se opreste." % table)
            _exec(conn, "TRUNCATE TABLE %s" % _q(table))
            done.append(table)
    except Exception as err:
        _journal_wipe(conn, db, "EROARE", "Golire date contabile oprita dupa %d din %d tabele (%s): %s" % (len(done), len(targets), ", ".join(done), err))
        raise
    finally:
        _exec(conn, "SET SESSION FOREIGN_KEY_CHECKS=1")
    _clear_stat_links(conn, db)
    left = {t: _count(conn, t) for t in targets}
    total = sum(before.values())
    problems = [t for t in targets if left[t]]
    _journal_wipe(conn, db, "OK", "%d tabele golite (%d TZ_, %d Burse_, %d Sablon_, %d Salarii, %d EF_), %d randuri sterse; au ramas randuri in: %s"
                  % (len(targets), sum(1 for t in targets if t.startswith(TZ_PREFIX)), sum(1 for t in targets if t.startswith(BURSE_PREFIX)),
                     sum(1 for t in targets if t.startswith(TEMPLATE_PREFIX)), sum(1 for t in targets if t == PAYROLL_TABLE or t.startswith(PAYROLL_PREFIX)),
                     sum(1 for t in targets if t in EF_TABLES), total,
                     ", ".join(problems) or "niciuna"))
    summary = block(db, TITLE, ["rezultat"],
                    [["%d tabele golite, %d randuri sterse din baza %s." % (len(targets), total, db)],
                     ["TOATE tabelele golite sunt goale." if not problems else "ATENTIE, au ramas randuri in: " + ", ".join(problems)]],
                    "Subunitatile (TZ_Subunitati), Parteneri, Clasificatii, FX_, AD_, VC_ si restul tabelelor EF_ nu au fost atinse. Migrarea poate fi rulata din nou pe aceasta baza: "
                    "Subunitati, Plan de conturi, Jurnale, Sabloane, Operatii, Plati, Burse; importul E-Factura din Access pune la loc legaturile facturilor.", raw=True)
    detail = block(db, TITLE + " - pe tabele", ["tabela", "randuri inainte", "randuri dupa"], [[t, str(before[t]), str(left[t])] for t in targets])
    return [summary, detail]


def _journal_wipe(conn, db, result, details):
    _journal(conn, "avacont_golire", db, "TZ_ + Burse_ + Sablon_ + Salarii + EF_PrimiteOperatii", details, result)
    conn.commit()
