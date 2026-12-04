# routes/avacont/introducere_date/operatii/NoteC_burse_elimina.py
"""
SLICE-AV20-10 (plan docs/PLANS/PLAN_AV_BURSE.md §1.3, D9, D10): taking beneficiaries out of the operations they were saved in, on the page «Burse», in the transaction of
NoteC.salvare. The rows stay in the month, WITHOUT operations (they can be operated again); the operations are changed in place: their ids stay.

For each payment operation touched:
  * nothing is left on it  -> the whole payment goes (its orders, its allocations, the operation), and so does its evidence when nothing is left on that either;
  * children stay on it    -> the orders of the removed children go (an order shared by several children, way A, only loses their amount), the debit and the credit
                              of the payment operation are reduced by what was taken out, the allocations follow; the evidence is reduced the same way.
The way C (one evidence and one payment per child) is always the first case: taking a child out never touches the operations of the others (Access put the total of the
rest on the operations of the removed child, mistake 6 of the plan).
Refused (nothing written): a payment or evidence in a closed period, with an ordonantare, an order in an OPME or confirmed by a bank statement.
The delete of a whole payment from «Modificare operatii» stays refused for a payment with several orders (AV20-04): it goes from here, by taking out every beneficiary.
"""
import logging
from decimal import Decimal

from . import NoteC
from .NoteC_burse import luna_si_banca, refuz, _marks

logger = logging.getLogger(__name__)


def _copii(cursor, c):
    ids = sorted(set(c["ids"]))
    if not ids:
        raise refuz("Nu este nicio bursă de scos din operații.", 400)
    cursor.execute("SELECT IdBursa, Suma, NumeCopil FROM TZ_BurseCopii WHERE IdLuna = %s AND IdBanca = %s AND IdBursa IN (" + _marks(len(ids)) + ") FOR UPDATE",
                   (c["id_luna"], c["id_banca"], *ids))
    randuri = {r["IdBursa"]: r for r in cursor.fetchall()}
    if len(randuri) != len(ids):
        raise refuz("Una dintre burse nu mai există în banca și luna alese. Reîncărcați lista.")
    return randuri


def _legaturi(cursor, ids):
    """{IdBursa: {'E': IdOper | None, 'P': IdOper | None}} of the rows taken out."""
    out = {i: {"E": None, "P": None} for i in ids}
    cursor.execute("SELECT IdBursa, IdOper, Tip FROM TZ_BurseOper WHERE IdBursa IN (" + _marks(len(ids)) + ") ORDER BY IdBursaOper", tuple(ids))
    for r in cursor.fetchall():
        if r["Tip"] in out[r["IdBursa"]]:
            out[r["IdBursa"]][r["Tip"]] = r["IdOper"]
    return out


def _ramase(cursor, id_oper, tip, scoase):
    """The rows that stay on the operation after `scoase` (a set of IdBursa) is taken out."""
    cursor.execute("SELECT IdBursa FROM TZ_BurseOper WHERE IdOper = %s AND Tip = %s", (id_oper, tip))
    return [r["IdBursa"] for r in cursor.fetchall() if r["IdBursa"] not in scoase]


def _document(cursor, id_oper):
    cursor.execute("SELECT o.IdOper, o.IdOrdTbl, d.IdDocument, d.DataDocument, d.NumarDocument, n.IdNota, n.IdSubunitate, n.An FROM TZ_Oper o "
                   "JOIN TZ_Documente d ON d.IdDocument = o.IdDocument JOIN TZ_NoteC n ON n.IdNota = d.IdNota WHERE o.IdOper = %s FOR UPDATE", (id_oper,))
    return cursor.fetchone()


def _verifica_operatia(cursor, id_oper, eticheta):
    doc = _document(cursor, id_oper)
    if doc is None:
        return None
    if doc["IdOrdTbl"] is not None:
        raise refuz("%s are o ordonanțare generată. Ștergeți întâi ordonanțarea." % eticheta)
    if NoteC.perioada_inchisa(doc["DataDocument"], NoteC.data_ultimei_inchideri(cursor, doc["IdSubunitate"], doc["An"])):
        raise refuz("%s face parte dintr-o perioadă închisă și nu se mai poate schimba." % eticheta)
    return doc


def _curata(cursor, doc):
    """The document and the note left without operations go (a migrated operation may have no document row: nothing to clean)."""
    if doc is not None:
        NoteC.curata_goale(cursor, doc["IdDocument"], doc["IdNota"])


def _scade(cursor, id_oper, suma):
    """Reduces the one debit line and the one credit line of the operation by `suma` and checks the balance."""
    for tabel in ("TZ_Debit", "TZ_Credit"):
        cursor.execute("SELECT COUNT(*) AS N FROM " + tabel + " WHERE IdOper = %s", (id_oper,))
        if int(cursor.fetchone()["N"]) != 1:
            raise refuz("Operația %d nu are o singură linie de debit și de credit; schimbați-o din «Modificare operații»." % id_oper)
        cursor.execute("UPDATE " + tabel + " SET Suma = Suma - %s WHERE IdOper = %s", (suma, id_oper))
    NoteC.verifica_echilibru(cursor, id_oper)
    cursor.execute("SELECT SUM(Suma) AS S FROM TZ_Credit WHERE IdOper = %s", (id_oper,))
    nou = cursor.fetchone()["S"] or Decimal(0)
    if nou < 0:
        raise refuz("Operația %d ar rămâne cu o sumă negativă." % id_oper)
    return nou


def _sterge_plata_completa(cursor, id_oper, doc):
    cursor.execute("SELECT IdOP FROM TZ_OPuri WHERE IdOper = %s FOR UPDATE", (id_oper,))
    ordine = [r["IdOP"] for r in cursor.fetchall()]
    for id_op in ordine:
        motiv = NoteC.motiv_blocare(cursor, id_op)
        if motiv:
            raise refuz(motiv + " Plata și ordinul nu se mai pot șterge.")
    if ordine:
        cursor.execute("DELETE FROM TZ_BurseOpuri WHERE IdOP IN (" + _marks(len(ordine)) + ")", tuple(ordine))
    cursor.execute("DELETE FROM TZ_PlatiFacturi WHERE IdPlata = %s", (id_oper,))
    cursor.execute("DELETE FROM TZ_OPuri WHERE IdOper = %s", (id_oper,))
    cursor.execute("DELETE FROM TZ_BurseOper WHERE IdOper = %s", (id_oper,))
    NoteC.sterge_operatie(cursor, id_oper)
    _curata(cursor, doc)


def _scoate_din_plata(cursor, id_oper, scoase, suma_scoasa, copii):
    """Partial: the orders of the removed children go (or lose their amount), the payment operation is reduced, the allocations follow."""
    for id_bursa in scoase:
        cursor.execute("SELECT bp.IdBursaOp, bp.IdOP, p.Valoare FROM TZ_BurseOpuri bp JOIN TZ_OPuri p ON p.IdOP = bp.IdOP "
                       "WHERE bp.IdBursa = %s AND p.IdOper = %s FOR UPDATE", (id_bursa, id_oper))
        legatura = cursor.fetchone()
        if legatura is None:
            continue
        motiv = NoteC.motiv_blocare(cursor, legatura["IdOP"])
        if motiv:
            raise refuz(motiv + " Bursa nu se mai poate scoate din plată.")
        cursor.execute("DELETE FROM TZ_BurseOpuri WHERE IdBursaOp = %s", (legatura["IdBursaOp"],))
        cursor.execute("SELECT COUNT(*) AS N FROM TZ_BurseOpuri WHERE IdOP = %s", (legatura["IdOP"],))
        if int(cursor.fetchone()["N"]) == 0:
            cursor.execute("DELETE FROM TZ_PlatiFacturi WHERE IdOP = %s", (legatura["IdOP"],))
            cursor.execute("DELETE FROM TZ_OPuri WHERE IdOP = %s", (legatura["IdOP"],))
        else:   # an order shared by several children (way A) only loses the amount of this one
            suma = copii[id_bursa]["Suma"]
            cursor.execute("UPDATE TZ_OPuri SET Valoare = Valoare - %s WHERE IdOP = %s", (suma, legatura["IdOP"]))
            cursor.execute("UPDATE TZ_PlatiFacturi SET Platit = Platit - %s WHERE IdOP = %s", (suma, legatura["IdOP"]))
    nou = _scade(cursor, id_oper, suma_scoasa)
    cursor.execute("UPDATE TZ_PlatiFacturi SET ValoarePlata = %s WHERE IdPlata = %s", (nou, id_oper))
    cursor.execute("UPDATE TZ_PlatiFacturi SET Diferenta = ValoareFactura - Platit WHERE IdPlata = %s", (id_oper,))
    cursor.execute("DELETE FROM TZ_BurseOper WHERE IdOper = %s AND Tip = 'P' AND IdBursa IN (" + _marks(len(scoase)) + ")", (id_oper, *scoase))


def elimina_burse(cursor, user, c):
    """Takes the beneficiaries c['ids'] out of the operations (see the top of the file). Returns {eliminate, plati_sterse, evidente_sterse}."""
    sid = c["sid"]
    NoteC.subunitate_pentru(cursor, None, sid)
    luna_si_banca(cursor, sid, c["id_luna"], c["id_banca"])
    copii = _copii(cursor, c)
    scoase = set(copii)
    legaturi = _legaturi(cursor, sorted(scoase))
    if any(l["E"] is None and l["P"] is None for l in legaturi.values()):
        raise refuz("Una dintre bursele alese nu are operații contabile.")
    # 1. what is checked before anything is written
    plati = sorted({l["P"] for l in legaturi.values() if l["P"] is not None})
    evidente = sorted({l["E"] for l in legaturi.values() if l["E"] is not None})
    documente = {i: _verifica_operatia(cursor, i, "Plata" if i in plati else "Evidențierea") for i in plati + evidente}
    # 2. the payments, then the evidence
    plati_sterse = evidente_sterse = 0
    for id_oper in plati:
        scoase_aici = {i for i in scoase if legaturi[i]["P"] == id_oper}
        if not _ramase(cursor, id_oper, "P", scoase):
            _sterge_plata_completa(cursor, id_oper, documente[id_oper])
            plati_sterse += 1
        else:
            _scoate_din_plata(cursor, id_oper, scoase_aici, sum((copii[i]["Suma"] for i in scoase_aici), Decimal(0)), copii)
    for id_oper in evidente:
        scoase_aici = {i for i in scoase if legaturi[i]["E"] == id_oper}
        if not _ramase(cursor, id_oper, "E", scoase):
            cursor.execute("SELECT COUNT(*) AS N FROM TZ_PlatiFacturi WHERE IdEvidentiere = %s", (id_oper,))
            if int(cursor.fetchone()["N"]):
                raise refuz("Evidențierea mai este plătită pentru alte burse: scoateți întâi plata acestora.")
            cursor.execute("DELETE FROM TZ_BurseOper WHERE IdOper = %s", (id_oper,))
            NoteC.sterge_operatie(cursor, id_oper)
            _curata(cursor, documente[id_oper])
            evidente_sterse += 1
        else:
            nou = _scade(cursor, id_oper, sum((copii[i]["Suma"] for i in scoase_aici), Decimal(0)))
            cursor.execute("UPDATE TZ_PlatiFacturi SET ValoareFactura = %s, Diferenta = %s - Platit WHERE IdEvidentiere = %s", (nou, nou, id_oper))
            cursor.execute("DELETE FROM TZ_BurseOper WHERE IdOper = %s AND Tip = 'E' AND IdBursa IN (" + _marks(len(scoase_aici)) + ")", (id_oper, *scoase_aici))
    logger.info("[avacont.burse] eliminare: %d burse, %d plati si %d evidente sterse", len(scoase), plati_sterse, evidente_sterse)
    return {"eliminate": len(scoase), "plati_sterse": plati_sterse, "evidente_sterse": evidente_sterse}
