# routes/avacont/introducere_date/operatii/NoteC_salarii.py
"""SLICE-AV03-03. What the save of a pay roll does to the accounting operations already booked on its rows (Access Salarii2015.SavStat_Click): the amount
of an operation changes, or the operation goes; then the documents of THAT pay roll left without operations go (the note stays, as in Access). An operation
in a closed month, paid or with an ordonantare stops the whole save."""
import logging

from . import NoteC
from .NoteC_tranzactie import NoteCEroare

logger = logging.getLogger(__name__)


def verifica_operatie_salarii(cursor, id_oper, k_nume, k_schimba_suma):
    """Locks the operation and refuses what may not be touched. k_nume = the pay-roll row, for the message; k_schimba_suma = the amount will change (else
    the operation will be deleted)."""
    from ...modificare_date.operatii import citire
    cursor.execute("SELECT IdOper FROM TZ_Oper WHERE IdOper = %s FOR UPDATE", (id_oper,))
    cursor.fetchall()
    rows = citire.operatii(cursor, "o.IdOper = %s", (id_oper,))
    if not rows:
        raise NoteCEroare("%s: operația contabilă nu mai există. Reîncărcați statul." % k_nume, "OPERATIE_LIPSA")
    r = rows[0]
    inchidere = NoteC.data_ultimei_inchideri(cursor, r["IdSubunitate"], r["An"])
    motiv = None
    if NoteC.perioada_inchisa(r["DataDocument"], inchidere):
        motiv = "operația contabilă este într-o lună sau într-un an închis"
    elif r["IdOP"] is not None or r["PlatiPeEvidenta"] or r["FacturiPlatite"]:
        motiv = "operația contabilă este plătită"
    elif r["IdOrdTbl"] is not None and r["OrdRand"] is not None:
        motiv = "operația contabilă are o ordonanțare generată"
    elif k_schimba_suma and (int(r["LiniiDebit"]) != 1 or int(r["LiniiCredit"]) != 1):
        motiv = "operația contabilă are mai multe linii de debit sau de credit"
    if motiv:
        raise NoteCEroare("%s (document %s): %s. Nu s-a salvat nimic." % (k_nume, r["NumarDocument"] or "", motiv), "OPERATIE_BLOCATA")


def modifica_operatii_salarii(cursor, id_salarii_h, k_modificari, k_stergeri):
    """k_modificari: [(IdOper, new amount)] (already checked); k_stergeri: [IdOper]. Runs in the caller's transaction (NoteC.salvare)."""
    for id_oper, suma in k_modificari:
        cursor.execute("UPDATE TZ_Debit SET Suma = %s WHERE IdOper = %s", (suma, id_oper))
        cursor.execute("UPDATE TZ_Credit SET Suma = %s WHERE IdOper = %s", (suma, id_oper))
        NoteC.verifica_echilibru(cursor, id_oper)
    for id_oper in k_stergeri:
        NoteC.sterge_operatie(cursor, id_oper)
    cursor.execute("SELECT d.IdDocument FROM TZ_Documente d WHERE d.IdSalariiH = %s AND NOT EXISTS (SELECT 1 FROM TZ_Oper o WHERE o.IdDocument = d.IdDocument)",
                   (id_salarii_h,))
    for r in cursor.fetchall():
        NoteC.curata_goale(cursor, r["IdDocument"], None)
