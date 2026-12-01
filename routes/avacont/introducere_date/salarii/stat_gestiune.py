# routes/avacont/introducere_date/salarii/stat_gestiune.py
"""
Renaming and deleting a pay roll (slice AV03-06; Access: the tree menu of Salarii2019, LA_STAT in rename mode and the delete of SalariiH).

Rename, as Access: month, year and explanation of the header, whatever is booked on the pay roll.
Delete, as Access: refused while the pay roll has accounting operations; else the pay roll goes with its rows. One difference decided by the operator
(30.11.2026): a pay roll with EDUSAL payments is refused too (Access left them behind without their pay roll), so nothing disappears silently.

Both run inside the caller's transaction (NoteC.salvare).
"""
from .stat_incarcare import antet_salvat
from .stat_model import StatEroare

MESAJ_ARE_OPERATII = ("Ștatul de plată selectat NU POATE FI ȘTERS pentru că are operații contabile asociate!\n"
                      "Șterge operațiile mai întâi, apoi vei putea șterge și ștatul!")
MESAJ_ARE_EDUSAL = "Statul de plată selectat nu poate fi șters pentru că are plăți din fișierul EDUSAL. Nu s-a șters nimic."

# The lines of one pay roll.
_LINIILE = ("TZ_Salarii_Stat_Linii l JOIN TZ_Salarii_Stat r ON r.IdSalarii = l.IdSalarii")


def redenumeste(cursor, id_stat, luna, an, explicatie):
    antet_salvat(cursor, id_stat, blocheaza=True)
    cursor.execute("UPDATE TZ_Salarii SET Luna = %s, An = %s, Explicatie = %s WHERE IdSalariiH = %s", (luna, an, explicatie, id_stat))
    return {"idsalariih": id_stat}


def _exista(cursor, sql, valori):
    cursor.execute(sql, valori)
    return bool(cursor.fetchall())


def sterge(cursor, id_stat):
    antet_salvat(cursor, id_stat, blocheaza=True)
    # A document of the pay roll, or an operation tied to one of its rows even if its document is not.
    if (_exista(cursor, "SELECT IdDocument FROM TZ_Documente WHERE IdSalariiH = %s LIMIT 1", (id_stat,))
            or _exista(cursor, "SELECT o.IdOper FROM TZ_Oper o JOIN TZ_Salarii_Stat r ON r.IdSalarii = o.IdSalarii "
                               "WHERE r.IdSalariiH = %s LIMIT 1", (id_stat,))
            or _exista(cursor, "SELECT o.IdOper FROM TZ_Oper o JOIN TZ_Salarii_Stat_Linii l ON l.IdSalariiLinie = o.IdSalariiLinie "
                               "JOIN TZ_Salarii_Stat r ON r.IdSalarii = l.IdSalarii WHERE r.IdSalariiH = %s LIMIT 1", (id_stat,))):
        raise StatEroare(MESAJ_ARE_OPERATII, "ARE_OPERATII")
    if (_exista(cursor, "SELECT IdEdusal FROM TZ_SalariiEdusal WHERE IdSalariiH = %s LIMIT 1", (id_stat,))
            or _exista(cursor, "SELECT e.IdEdusal FROM TZ_SalariiEdusal e JOIN TZ_Salarii_Stat_Linii l ON l.IdSalariiLinie = e.IdSalariiLinie "
                               "JOIN TZ_Salarii_Stat r ON r.IdSalarii = l.IdSalarii WHERE r.IdSalariiH = %s LIMIT 1", (id_stat,))):
        raise StatEroare(MESAJ_ARE_EDUSAL, "ARE_EDUSAL")
    # A PC line points to its VA line: the links go first, then the lines, the ANG rows and the header.
    cursor.execute("UPDATE " + _LINIILE + " SET l.IDLVA = NULL WHERE r.IdSalariiH = %s AND l.IDLVA IS NOT NULL", (id_stat,))
    cursor.execute("DELETE l FROM " + _LINIILE + " WHERE r.IdSalariiH = %s", (id_stat,))
    cursor.execute("DELETE FROM TZ_Salarii_Stat WHERE IdSalariiH = %s", (id_stat,))
    cursor.execute("DELETE FROM TZ_Salarii WHERE IdSalariiH = %s", (id_stat,))
    return {"idsalariih": id_stat}
