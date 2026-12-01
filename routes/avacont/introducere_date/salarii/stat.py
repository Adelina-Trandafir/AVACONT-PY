# routes/avacont/introducere_date/salarii/stat.py
"""
The routes of the monthly pay roll (slice AV03-03; the Access form Salarii2015, and AV03-06: the tree of Salarii2019). They only read the request, call the
load / calculation / save / tree / rename / delete and answer.

    GET  /api/avacont/salarii/context?idsubunitate=<n>&an=<yyyy>
        -> 200 { "subunitate": {idsubunitate, denumire, capitol, sursasector}, "forme": [{clsff, denumire}]   (the forms of the year, for a new pay roll),
                 "state": [{idsalariih, clsff, formadenumire, an, luna, explicatie, zecimale, ang, va, pc, pn, arepn, diferit,
                            stare, frunze: {ANG, VA, PC, PN}}] }   (every year, in the order of the tree; a state is nimic | tot | partial | diferit)
    POST /api/avacont/salarii/stat/redenumeste   { idsalariih, luna, an, explicatie }   -> 200 { "idsalariih" }
    POST /api/avacont/salarii/stat/sterge        { idsalariih }                         -> 200 { "idsalariih" }
        409 = the pay roll has accounting operations or EDUSAL payments; nothing is deleted.
    GET  /api/avacont/salarii/stat?idsalariih=<n>                                              (a saved pay roll)
    GET  /api/avacont/salarii/stat?idsubunitate=<n>&clsff=<f>&an=<yyyy>&luna=<m>&zecimale=0|2  (a new one, from the template)
        -> 200 { "antet": {idsalariih | null, idsubunitate, clsff, an, luna, explicatie, zecimale}, "versiune": text,
                 "articole": [ { "ids", "clasificatie", "explicatie", "eroare" | null,
                                 "randuri": [ { "cheie", "fel": "ANG" | "VA" | "PC" | "PN", "explicatie", "contdebit", "contdebitden", "partdebit" (code),
                                                "partdebitden", "contcredit", "contcreditden", "partcredit" (code), "partcreditden",
                                                "cm", "idl" | null, "idlva" | null, "suma" | null, "salvat", "operatii": n,
                                                "inregistrat": sum of the operations, "eroare" | null } ],
                                 "totaluri": { "va", "plati", "diferit" } } ],
                 "lasateafara": [ { "clasificatie", "explicatie", "motiv" } ] }
    POST /api/avacont/salarii/stat/calculeaza
        { the header (idsalariih, or idsubunitate + clsff + an + luna + zecimale), "versiune", "randuri": [ {cheie, suma | null} ] (every row, as it is),
          "modificat": {cheie, suma | null} }
        -> 200 { "randuri": [ {cheie, suma} ] (only the ones the window must change), "avertismente": [text], "totaluri": {"<ids>": {...}},
                 "intrebare": text | null, "confirmari": [code] }
        409 = the amount is refused (the window keeps the old one).
        "intrebare": the change touches booked operations; the window asks it at once. «No» = the window keeps the old amounts and drops the answer;
        «yes» = it applies "randuri" and keeps "confirmari", which it sends with the save.
    POST /api/avacont/salarii/stat/salveaza
        { the header, "explicatie", "versiune", "randuri": [ {cheie, suma | null} ], "confirmari": [every code answered «yes»] }
        -> 200 { "idsalariih", "operatii_modificate", "operatii_sterse", "mesaj" | null }
        409 with reason CONFIRMARE and "confirmare": code -> only for operations nobody was asked about (a row left untouched whose operation has another
        amount): the window asks the question in "error" and sends again with the code added to "confirmari".
"""
import logging
from decimal import Decimal, InvalidOperation

from flask import g, request

from routes.auth.guard import require_session
from utils.database import get_kbot_connection

from ... import avacont_bp
from ...common import json_utf8
from ..operatii import NoteC
from . import stat_arbore, stat_calcul, stat_gestiune, stat_incarcare, stat_intrebari, stat_salvare
from .stat_model import Antet, StatEroare, versiune

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")


def _intreg(valoare, nume, minim=1, maxim=2147483647):
    text = str(valoare).strip() if valoare is not None and not isinstance(valoare, bool) else ""
    if not (text.isascii() and text.isdigit()) or not minim <= int(text) <= maxim:
        raise StatEroare("Câmpul «%s» lipsește sau nu este valid." % nume, "CAMP", 400)
    return int(text)


def _suma(valoare):
    """Decimal with at most two decimals, or None for an empty amount. Nothing is rounded."""
    if valoare is None or valoare == "":
        return None
    try:
        suma = Decimal(str(valoare))
        if not suma.is_finite() or abs(suma) >= Decimal("10000000000000000") or suma != suma.quantize(CENT):
            raise InvalidOperation
    except (InvalidOperation, ValueError) as err:
        raise StatEroare("Suma «%s» nu este validă (cel mult două zecimale)." % valoare, "SUMA", 400) from err
    return suma.quantize(CENT)


def _antet_din(date_cerere):
    """The header of a request: only the number for a saved pay roll, every field for a new one. The explanation is read as it is."""
    explicatie = str(date_cerere.get("explicatie") or "").strip()
    if date_cerere.get("idsalariih") not in (None, ""):
        return Antet(_intreg(date_cerere.get("idsalariih"), "idsalariih"), 0, "", 0, 0, explicatie, 0)
    clsff = str(date_cerere.get("clsff") or "").strip()
    if not clsff or len(clsff) > 10:
        raise StatEroare("Alegeți forma.", "CAMP", 400)
    zecimale = _intreg(date_cerere.get("zecimale"), "zecimale", 0, 2)
    if zecimale == 1:
        raise StatEroare("Statul are 0 sau 2 zecimale.", "CAMP", 400)
    return Antet(None, _intreg(date_cerere.get("idsubunitate"), "idsubunitate"), clsff, _intreg(date_cerere.get("an"), "an", 1000, 9999),
                 _intreg(date_cerere.get("luna"), "luna", 0, 99), explicatie, zecimale)


def _corp():
    corp = request.get_json(silent=True)
    if not isinstance(corp, dict):
        raise StatEroare("Corp JSON lipsă sau nevalid.", "CERERE", 400)
    return corp


def _sume(corp):
    randuri = corp.get("randuri")
    if not isinstance(randuri, list):
        raise StatEroare("Lista de rânduri lipsește.", "CERERE", 400)
    sume = {}
    for r in randuri:
        if not isinstance(r, dict) or not isinstance(r.get("cheie"), str) or r["cheie"] in sume:
            raise StatEroare("Un rând nu este valid sau apare de două ori.", "CERERE", 400)
        sume[r["cheie"]] = _suma(r.get("suma"))
    return sume


def _numar(valoare):
    return None if valoare is None else float(valoare)


def _totaluri_json(art):
    t = stat_calcul.totaluri(art)
    return {"va": float(t["va"]), "plati": float(t["plati"]), "diferit": t["diferit"]}


def _stat_json(stat):
    def partener(id_partener):
        """(code, name); both empty without a partner."""
        return stat.parteneri.get(id_partener, ("", ""))

    def cont(id_cont):
        return stat.conturi.get(id_cont, "")

    a = stat.antet
    cheie_va = {r.idl: r.cheie for art in stat.articole for r in art.linii}
    articole = []
    for art in stat.articole:
        randuri = [{"cheie": r.cheie, "fel": r.fel, "explicatie": r.explicatie, "contdebit": r.simbol_debit, "contdebitden": cont(r.cont_debit),
                    "partdebit": partener(r.part_debit)[0], "partdebitden": partener(r.part_debit)[1], "contcredit": r.simbol_credit,
                    "contcreditden": cont(r.cont_credit), "partcredit": partener(r.part_credit)[0], "partcreditden": partener(r.part_credit)[1],
                    "cm": r.este_cm, "idl": r.idl,
                    "idlva": r.idl_va, "cheieva": cheie_va.get(r.idl_va), "suma": _numar(r.suma), "salvat": r.salvat, "operatii": len(r.operatii),
                    "inregistrat": _numar(sum((s for _, s in r.operatii), Decimal(0))) if r.operatii else None, "eroare": r.eroare}
                   for r in art.randuri()]
        articole.append({"ids": art.ids, "clasificatie": art.clasificatie, "explicatie": art.explicatie, "eroare": art.eroare, "randuri": randuri,
                         "totaluri": _totaluri_json(art)})
    return {"antet": {"idsalariih": a.id_stat, "idsubunitate": a.id_subunitate, "clsff": a.clsff, "an": a.an, "luna": a.luna,
                      "explicatie": a.explicatie, "zecimale": a.zecimale},
            "versiune": versiune(stat), "articole": articole,
            "lasateafara": [{"clasificatie": c, "explicatie": e, "motiv": m} for c, e, m in stat.lasate_afara]}


def _raspuns(eticheta, mesaj, lucru):
    """Runs `lucru()` and turns every refusal and failure into the answer of the route."""
    db_name = g.session.db_name
    try:
        return json_utf8(lucru(), 200)
    except StatEroare as err:
        return json_utf8(err.corp(), err.status)
    except NoteC.NoteCEroare as err:
        return json_utf8(err.corp(), err.status)
    except Exception as err:
        logger.error("[avacont.salarii] %s %s: %s", eticheta, db_name, err, exc_info=True)
        return json_utf8({"error": "%s: %s" % (mesaj, err)}, 500)


def _citire(lucru):
    """`lucru(cursor)` on a connection of the unit database that writes nothing."""
    conn = get_kbot_connection(g.session.db_name)
    try:
        return lucru(conn.cursor(dictionary=True))
    finally:
        conn.close()


@avacont_bp.route("/api/avacont/salarii/context", methods=["GET"])
@require_session
def get_salarii_context():
    """The forms of the subunit in the year and the tree of its pay rolls."""
    def lucru(cursor):
        id_subunitate = _intreg(request.args.get("idsubunitate"), "idsubunitate")
        an = _intreg(request.args.get("an"), "an", 1000, 9999)
        sub = NoteC.subunitate_pentru(cursor, None, id_subunitate)
        return {"subunitate": {"idsubunitate": sub["IdSubunitate"], "denumire": sub["Denumire"], "capitol": sub["Capitol"],
                               "sursasector": sub["SursaSector"]},
                "forme": stat_incarcare.forme(cursor, sub, an), "state": stat_arbore.state(cursor, id_subunitate)}

    return _raspuns("context", "Eroare la citirea datelor pentru salarii", lambda: _citire(lucru))


@avacont_bp.route("/api/avacont/salarii/stat", methods=["GET"])
@require_session
def get_salarii_stat():
    """A saved pay roll, or a new one composed from the salary template."""
    def lucru(cursor):
        antet = _antet_din(request.args)
        if antet.id_stat is not None:
            antet = stat_incarcare.antet_salvat(cursor, antet.id_stat)
        return _stat_json(stat_incarcare.incarca(cursor, antet))

    return _raspuns("incarcare", "Eroare la încărcarea statului de salarii", lambda: _citire(lucru))


@avacont_bp.route("/api/avacont/salarii/stat/calculeaza", methods=["POST"])
@require_session
def post_salarii_stat_calculeaza():
    """What changes in the pay roll when one amount is written. Nothing is saved."""
    def lucru(cursor):
        corp = _corp()
        antet = _antet_din(corp)
        if antet.id_stat is not None:
            antet = stat_incarcare.antet_salvat(cursor, antet.id_stat)
        sume = _sume(corp)
        modificat = corp.get("modificat")
        if not isinstance(modificat, dict) or not isinstance(modificat.get("cheie"), str):
            raise StatEroare("Rândul modificat lipsește.", "CERERE", 400)
        stat = stat_incarcare.incarca(cursor, antet)
        randuri = stat.randuri_dupa_cheie()
        if versiune(stat) != corp.get("versiune") or set(sume) != set(randuri) or modificat["cheie"] not in randuri:
            raise StatEroare(stat_salvare.MESAJ_SCHIMBAT, "SCHIMBAT")
        for cheie, (_, rand) in randuri.items():
            rand.suma = sume[cheie]
        art, rand = randuri[modificat["cheie"]]
        inainte = {c: r.suma for c, (_, r) in randuri.items()}
        avertismente = stat_calcul.aplica(art, rand, _suma(modificat.get("suma")))
        # The changed row goes back too when the rules gave it another amount than the one written (PN over the limit).
        trimise = dict(sume)
        trimise[modificat["cheie"]] = _suma(modificat.get("suma"))
        intrebare, coduri = stat_intrebari.intrebare_pentru_schimbare(stat, art, inainte)
        return {"randuri": [{"cheie": c, "suma": _numar(r.suma)} for c, (_, r) in randuri.items() if r.suma != trimise[c]],
                "avertismente": avertismente, "totaluri": {str(art.ids): _totaluri_json(art)}, "intrebare": intrebare, "confirmari": coduri}

    return _raspuns("calcul", "Eroare la calculul statului de salarii", lambda: _citire(lucru))


@avacont_bp.route("/api/avacont/salarii/stat/salveaza", methods=["POST"])
@require_session
def post_salarii_stat_salveaza():
    """Saves the pay roll and changes the operations already booked on it, in one transaction."""
    db_name = g.session.db_name
    user = g.session.username

    def lucru():
        corp = _corp()
        antet = _antet_din(corp)
        if not antet.explicatie or len(antet.explicatie) > 100:
            raise StatEroare("Explicația statului trebuie să aibă între 1 și 100 de caractere.", "CAMP", 400)
        confirmari = corp.get("confirmari") or []
        if not isinstance(confirmari, list):
            raise StatEroare("Lista de confirmări nu este validă.", "CERERE", 400)
        cerere = {"antet": antet, "versiune": corp.get("versiune"), "sume": _sume(corp), "confirmari": confirmari}
        with NoteC.salvare(db_name) as conn:
            rezultat = stat_salvare.salveaza(conn.cursor(dictionary=True), user, cerere)
        logger.info("[avacont.salarii] %s by %s: statul %s salvat, %s operatii modificate, %s sterse", db_name, user, rezultat["idsalariih"],
                    rezultat["operatii_modificate"], rezultat["operatii_sterse"])
        return rezultat

    return _raspuns("salvare", "Eroare la salvarea statului de salarii", lucru)


def _scriere(eticheta, lucru):
    """`lucru(cursor, corp)` inside the one transaction of the accounting writes."""
    db_name = g.session.db_name
    user = g.session.username

    def tranzactie():
        corp = _corp()
        with NoteC.salvare(db_name) as conn:
            rezultat = lucru(conn.cursor(dictionary=True), corp)
        logger.info("[avacont.salarii] %s by %s: statul %s, %s", db_name, user, rezultat["idsalariih"], eticheta)
        return rezultat

    return tranzactie


@avacont_bp.route("/api/avacont/salarii/stat/redenumeste", methods=["POST"])
@require_session
def post_salarii_stat_redenumeste():
    """Changes the month, the year and the explanation of a saved pay roll."""
    def lucru(cursor, corp):
        id_stat = _intreg(corp.get("idsalariih"), "idsalariih")
        luna = _intreg(corp.get("luna"), "luna", 0, 99)
        an = _intreg(corp.get("an"), "an", 1000, 9999)
        explicatie = str(corp.get("explicatie") or "").strip()
        if not explicatie or len(explicatie) > 100:
            raise StatEroare("Explicația statului trebuie să aibă între 1 și 100 de caractere.", "CAMP", 400)
        return stat_gestiune.redenumeste(cursor, id_stat, luna, an, explicatie)

    return _raspuns("redenumire", "Eroare la redenumirea statului de salarii", _scriere("redenumit", lucru))


@avacont_bp.route("/api/avacont/salarii/stat/sterge", methods=["POST"])
@require_session
def post_salarii_stat_sterge():
    """Deletes a pay roll that has nothing booked on it."""
    def lucru(cursor, corp):
        return stat_gestiune.sterge(cursor, _intreg(corp.get("idsalariih"), "idsalariih"))

    return _raspuns("stergere", "Eroare la ștergerea statului de salarii", _scriere("sters", lucru))
