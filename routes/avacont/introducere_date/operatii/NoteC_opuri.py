# routes/avacont/introducere_date/operatii/NoteC_opuri.py
"""
SLICE-AV02-14 -- the WRITING of «Ordine de plata» (OP Cod Bare, the Access form OPuri): add, modify and delete an order, in the transaction of NoteC.salvare.

Rules (operator, 09.12.2026; «as in Access» unless said):
- An order added here has NO payment operation (IdOper NULL); its ticked invoices are saved with it (TZ_PlatiFacturi.IdPlata NULL, script AV02_14).
- The amount paid on each invoice is typed PER invoice; the upper limit is what is left to pay on that evidence: its value minus what the OTHER orders
  allocated (what this order allocated before counts as free). The total of the order is the total of the allocations; with no allocation the order has the
  amount the caller sends.
- A modified order keeps its rows: allocations are changed IN PLACE (same IdAlocare), a new one is added, an unticked one is deleted (never delete-and-recreate).
- A LOCKED order (in an OPME, or confirmed by a bank statement: NoteC.motiv_blocare) can be neither modified nor deleted; the same lock keeps the editors of its
  payment operation closed (NoteC_editor). The state «OPME signed and uploaded to FOREXE» is not stored yet: any OPME locks, which includes the signed ones.
- Modifying an order that HAS a payment operation moves the operation with it (debit and credit amount, number and date of the document, date of the operation),
  as Access does, but only when the period is open, no ordonantare was generated from the payment and the payment has no other order (scholarships).
- The beneficiary account is one of the partner's accounts (cont_si_coduri). The angajament code is the one the operator chose among those of the partner on the
  classification (`id_leg`, slice OP01-01; the indicator follows from it); without a choice a new order takes the only one of the partner on the classification
  (a warning when there is none), a modified one keeps its own.
- The payer IBAN (ContUnitate) is the treasury IBAN of the classification chosen (utils/iban_trezorerie.py, the unit's SursaCont on TZ_Subunitati, script ME01_56): required
  for a NEW order, recomputed when a classification is sent, kept otherwise. The beneficiary BIC is not written.
- Explanation: ASCII, no comma, 1..75 (text_op). The number: the next free one (provisional on screen, real here), or a number the operator typed when it is free.
"""
from decimal import Decimal

from utils.iban_trezorerie import iban_trezorerie

from . import NoteC
from .NoteC_contari import date_unitate
from .NoteC_contari_ajutatoare import MAX_EXPLICATIE_OP, MIN_EXPLICATIE_OP, text_op
from .NoteC_tranzactie import TREZORERIE_BIC, NoteCEroare

FARA_COD_ANGAJAMENT = "FARA_COD_ANGAJAMENT"


def _refuz(mesaj, status=409, reason="OP", camp=None):
    return NoteCEroare(mesaj, reason, status, camp=camp)


def _numar_liber(cursor, sid, numar, id_op):
    """True when no other order of the range (the unit with PlajaComunaOPuri, else the subunit) carries this number."""
    comuna = NoteC.plaja_comuna(cursor, sid)
    sql = "SELECT 1 AS X FROM TZ_OPuri WHERE NrOP = %s AND IdOP <> %s" + ("" if comuna else " AND IdSubunitate = %s") + " LIMIT 1"
    cursor.execute(sql, (numar, id_op or 0) if comuna else (numar, id_op or 0, sid))
    return cursor.fetchone() is None


def sursa_cont(cursor, sid):
    """The treasury code of the subunit (TZ_Subunitati.SursaCont, script ME01_56), or None when the column is missing or empty."""
    cursor.execute("SHOW COLUMNS FROM TZ_Subunitati LIKE 'SursaCont'")
    if cursor.fetchone() is None:
        return None
    cursor.execute("SELECT SursaCont FROM TZ_Subunitati WHERE IdSubunitate = %s", (sid,))
    rand = cursor.fetchone()
    return ((rand or {}).get("SursaCont") or "").strip() or None


def iban_platitor(cursor, sid, ss, id_clsf):
    """The treasury IBAN of the payer for a classification of the subunit's source (Access CreeazaConturiIBAN)."""
    sursa = sursa_cont(cursor, sid)
    if sursa is None:
        raise _refuz("Subunitatea nu are codul de trezorerie (SursaCont): rulați scriptul ME01_56 și migrați din nou unitatea, sau completați codul.", camp="IdClsf")
    cursor.execute("SELECT Capitol, Subcapitol, Articol, Alineat, SS FROM Clasificatii WHERE IDClsf = %s", (id_clsf,))
    rand = cursor.fetchone()
    if rand is None or rand["SS"] != ss:
        raise _refuz("Clasificația nu aparține sursei în lucru.", camp="IdClsf")
    return iban_trezorerie(sursa, rand["Capitol"], rand["Subcapitol"], rand["Articol"], rand["Alineat"])


def _evidente(cursor, ids, sid, an):
    """{IdOper: (NumarDocument, DataDocument)} of the evidence operations (Tip E) of the subunit, of the year and of the PREVIOUS year (the same database after the port of 2027), among `ids`."""
    if not ids:
        return {}
    marks = ", ".join(["%s"] * len(ids))
    cursor.execute("SELECT o.IdOper, d.NumarDocument, d.DataDocument FROM TZ_Oper o JOIN TZ_Documente d ON d.IdDocument = o.IdDocument "
                   "JOIN TZ_NoteC n ON n.IdNota = d.IdNota WHERE o.IdOper IN (" + marks + ") AND o.Tip = 'E' AND n.IdSubunitate = %s AND n.An IN (%s, %s)",
                   tuple(ids) + (sid, an, an - 1))
    return {r["IdOper"]: (r["NumarDocument"], r["DataDocument"]) for r in cursor.fetchall()}


def _muta_operatia(cursor, vechi, data, numar, total, inchidere):
    """Moves the payment operation of the order with it (Access: Debit / Credit amount, number and date of the document, date of the operation)."""
    id_oper = vechi["IdOper"]
    cursor.execute("SELECT COUNT(*) AS N FROM TZ_OPuri WHERE IdOper = %s AND IdOP <> %s", (id_oper, vechi["IdOP"]))
    if int(cursor.fetchone()["N"] or 0) > 0:
        raise _refuz("Plata are mai multe ordine de plată (burse) și nu se modifică de aici.")
    cursor.execute("SELECT o.IdDocument, o.IdOrdTbl, d.DataDocument FROM TZ_Oper o JOIN TZ_Documente d ON d.IdDocument = o.IdDocument "
                   "WHERE o.IdOper = %s FOR UPDATE", (id_oper,))
    doc = cursor.fetchone()
    if doc is None:
        raise _refuz("Operația plății ordinului nu mai există.", 404)
    if doc["IdOrdTbl"] is not None:
        raise _refuz("Plata are o ordonanțare generată. Ștergeți întâi ordonanțarea.")
    if NoteC.perioada_inchisa(doc["DataDocument"], inchidere):
        raise _refuz("Plata face parte dintr-o perioadă închisă și nu se mai poate modifica.")
    for tabel in ("TZ_Debit", "TZ_Credit"):
        cursor.execute("SELECT COUNT(*) AS N FROM " + tabel + " WHERE IdOper = %s", (id_oper,))
        if int(cursor.fetchone()["N"]) != 1:
            raise _refuz("Plata nu are o singură linie de debit și de credit și nu se modifică de aici.")
        cursor.execute("UPDATE " + tabel + " SET Suma = %s WHERE IdOper = %s", (total, id_oper))
    cursor.execute("UPDATE TZ_Documente SET NumarDocument = %s, DataDocument = %s WHERE IdDocument = %s", (str(numar), data, doc["IdDocument"]))
    cursor.execute("UPDATE TZ_Oper SET DataOperatie = %s WHERE IdOper = %s", (data, id_oper))
    NoteC.verifica_echilibru(cursor, id_oper)


def salveaza_op(cursor, db_name, user, c):
    """c: sid, an, id_op (None = a new order), id_partener, data_op, explicatie, cod_program (or None), id_cont (or None), id_clsf (or None), valoare (or None),
    numar_op (or None), alocari {IdOper: amount}, confirmari. Returns {idop, nrop, valoare}."""
    sid, an = c["sid"], c["an"]
    sub = NoteC.subunitate_pentru(cursor, None, sid)
    ss = sub["SursaSector"]
    nou = c["id_op"] is None
    vechi = None
    inchidere = NoteC.data_ultimei_inchideri(cursor, sid, an)
    if not nou:
        cursor.execute("SELECT * FROM TZ_OPuri WHERE IdOP = %s AND IdSubunitate = %s FOR UPDATE", (c["id_op"], sid))
        vechi = cursor.fetchone()
        if vechi is None:
            raise NoteC.PlatiEroare("Ordinul de plată nu a fost găsit în subunitatea aleasă.", "OP_INEXISTENT", 404)
        motiv = NoteC.motiv_blocare(cursor, c["id_op"])
        if motiv:
            raise NoteC.PlatiEroare(motiv + " Ordinul nu se mai poate modifica.", "OP_BLOCAT")
        if NoteC.perioada_inchisa(vechi["DataOP"], inchidere):
            raise _refuz("Ordinul de plată face parte dintr-o perioadă închisă și nu se mai poate modifica.", camp="DataOP")
    partener = NoteC.partener_al_sursei(cursor, c["id_partener"], ss, an)
    if partener is None:
        raise _refuz("Beneficiarul ales nu este un partener al sursei și anului de lucru.", camp="IdPartener")
    data = c["data_op"]
    if data.year != an:
        raise _refuz("Data ordinului trebuie să fie în anul de lucru (%d)." % an, camp="DataOP")
    if NoteC.perioada_inchisa(data, inchidere):
        raise _refuz("Data ordinului face parte dintr-o perioadă închisă.", camp="DataOP")
    explicatie = text_op(c["explicatie"], MAX_EXPLICATIE_OP)
    if len(explicatie) < MIN_EXPLICATIE_OP:
        raise _refuz("Explicația ordinului de plată trebuie să aibă între %d și %d caractere." % (MIN_EXPLICATIE_OP, MAX_EXPLICATIE_OP), camp="Explicatie")

    # the invoices: what the order allocated before, and what each one may still take
    vechi_alocari, anterioare = {}, []
    if vechi is not None:
        cursor.execute("SELECT IdAlocare, IdEvidentiere, Platit, NumarDocument FROM TZ_PlatiFacturi WHERE IdOP = %s FOR UPDATE", (c["id_op"],))
        for r in cursor.fetchall():
            if r["IdEvidentiere"] is None:
                anterioare.append(r)   # an invoice of the previous year (migrated): kept as it is
            else:
                vechi_alocari[r["IdEvidentiere"]] = r
    noi = {i: NoteC.cent(s) for i, s in c["alocari"].items() if NoteC.cent(s) != 0}
    evidente = _evidente(cursor, list(noi), sid, an)
    valori = NoteC.valori_pe_operatii(cursor, list(noi), c["id_partener"]) if noi else {}
    legaturi = NoteC.primite_pe_evidentieri(cursor, list(noi), strict=False) if noi else {}
    for i, platit in noi.items():
        if i not in evidente or valori[i][0] == 0:
            raise _refuz("Factura aleasă nu este o evidență a beneficiarului în subunitatea și anul de lucru.", camp="Alocari")
        liber = valori[i][2] + (NoteC.cent(vechi_alocari[i]["Platit"]) if i in vechi_alocari else Decimal(0))
        if not NoteC.in_limita(platit, liber):
            raise _refuz("Suma plătită pe factura %s nu poate depăși restul de plată (%s)." % (evidente[i][0], liber), camp="Alocari")
    total = sum(noi.values(), Decimal(0)) + sum((NoteC.cent(r["Platit"]) for r in anterioare), Decimal(0))
    if not noi and not anterioare:
        total = NoteC.cent(c["valoare"] if c["valoare"] is not None else 0)
    if total <= 0:
        raise _refuz("Valoarea ordinului de plată trebuie să fie pozitivă.", camp="Valoare")
    documente = ";".join([str(evidente[i][0]) for i in noi] + [str(r["NumarDocument"]) for r in anterioare if r["NumarDocument"]])

    # the number
    if c["numar_op"] is not None:
        numar = c["numar_op"]
        if (nou or numar != vechi["NrOP"]) and not _numar_liber(cursor, sid, numar, c["id_op"]):
            raise _refuz("Numărul %d este folosit de alt ordin de plată." % numar, camp="NrOP")
    else:
        numar = vechi["NrOP"] if vechi is not None else NoteC.numar_op_urmator(cursor, sid, blocheaza=True)

    # the beneficiary account (and, for a NEW order, the angajament code of the partner on the classification)
    info = NoteC.cont_si_coduri(cursor, c["id_partener"], c["id_clsf"], c.get("id_leg"), c["id_cont"])
    iban = info["ContIBAN"] if (nou or c["id_cont"] is not None or vechi["IdPartener"] != c["id_partener"]) else (vechi["ContBeneficiar"] or info["ContIBAN"])
    if not iban:
        raise _refuz(NoteC.motiv_fara_cont(info), camp="ContBeneficiar")
    if nou:
        if NoteC.motiv_fara_cod(info):
            raise _refuz(NoteC.motiv_fara_cod(info))
        cod_ang = (info["Coduri"] or {}).get("CodAng") or None
        cod_ind = (info["Coduri"] or {}).get("CodInd") or None
        if cod_ang is None or cod_ind is None:
            NoteC.confirma(c["confirmari"], FARA_COD_ANGAJAMENT, "Beneficiarul nu are cod de angajament și indicator pe această clasificație. Continuați fără ele?")
    elif c.get("id_leg") is not None:
        # slice OP01-01: the operator chose another code of the partner on the classification (cont_si_coduri refuses a code that is not the partner's)
        cod_ang = (info["Coduri"] or {}).get("CodAng") or None
        cod_ind = (info["Coduri"] or {}).get("CodInd") or None
    else:
        cod_ang, cod_ind = vechi["CodAngajament"], vechi["CodIndicator"]
    cont_platitor = vechi["ContUnitate"] if vechi is not None else None
    if c["id_clsf"] is not None:
        cont_platitor = iban_platitor(cursor, sid, ss, c["id_clsf"])
    elif nou:
        raise _refuz("Alegeți clasificația ordinului de plată (din ea se face IBAN-ul plătitorului).", camp="IdClsf")
    den_unit, cf_unit, program = date_unitate(cursor, db_name, ss, an)
    cod_program = c["cod_program"] or (vechi["CodProgram"] if vechi is not None else None) or program

    if nou:
        cursor.execute(
            "INSERT INTO TZ_OPuri (IdOper, IdSubunitate, NrOP, DataOP, Valoare, Explicatie, Documente, IdPartener, DenPartener, CFPartener, ContBeneficiar, "
            "DenUnitate, CFUnitate, ContUnitate, pBIC, CodAngajament, CodIndicator, CodProgram, Auto, Tip, DataIN, UN) "
            "VALUES (NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 'F', NOW(), %s)",
            (sid, numar, data, total, explicatie, documente, c["id_partener"], partener["DenumirePartener"], partener["CodFiscal"], iban, den_unit, cf_unit,
             cont_platitor, TREZORERIE_BIC, cod_ang, cod_ind, cod_program, user))
        id_op, id_plata = cursor.lastrowid, None
    else:
        if vechi["IdOper"] is not None:
            _muta_operatia(cursor, vechi, data, numar, total, inchidere)
        cursor.execute("UPDATE TZ_OPuri SET NrOP = %s, DataOP = %s, Valoare = %s, Explicatie = %s, Documente = %s, IdPartener = %s, DenPartener = %s, "
                       "CFPartener = %s, ContBeneficiar = %s, ContUnitate = %s, CodProgram = %s, CodAngajament = %s, CodIndicator = %s WHERE IdOP = %s",
                       (numar, data, total, explicatie, documente, c["id_partener"], partener["DenumirePartener"], partener["CodFiscal"], iban, cont_platitor,
                        cod_program, cod_ang, cod_ind, c["id_op"]))
        id_op, id_plata = c["id_op"], vechi["IdOper"]

    # the allocations, in place: changed ones keep their row, new ones are added, unticked ones go
    for i, r in vechi_alocari.items():
        if i not in noi:
            cursor.execute("DELETE FROM TZ_PlatiFacturi WHERE IdAlocare = %s", (r["IdAlocare"],))
    adaugate = []
    for i, platit in noi.items():
        valoare = valori[i][0]
        if i in vechi_alocari:
            cursor.execute("UPDATE TZ_PlatiFacturi SET Platit = %s, ValoareFactura = %s, Diferenta = %s WHERE IdAlocare = %s",
                           (platit, valoare, valoare - platit, vechi_alocari[i]["IdAlocare"]))
        else:
            adaugate.append({"IdOper": i, "IdPrimita": (legaturi.get(i) or (None,))[0], "NumarDocument": evidente[i][0], "DataDocument": evidente[i][1],
                             "Valoare": valoare, "Platit": platit})
    if adaugate:
        NoteC.aloca_pe_operatii(cursor, id_plata, id_op, adaugate, data, total, user)
    cursor.execute("UPDATE TZ_PlatiFacturi SET ValoarePlata = %s, DataPlata = %s, NrOP = %s, IdPlata = %s WHERE IdOP = %s", (total, data, numar, id_plata, id_op))
    return {"idop": id_op, "nrop": numar, "valoare": float(total)}


def sterge_op(cursor, id_op, sid, an):
    """Deletes an UNLOCKED order (Access bDel): the row of the order goes. The allocations of a payment stay on the payment (their order is emptied); the allocations of an
    order with no payment go with it. Returns the number of the order."""
    NoteC.subunitate_pentru(cursor, None, sid)
    cursor.execute("SELECT IdOP, IdOper, NrOP, DataOP FROM TZ_OPuri WHERE IdOP = %s AND IdSubunitate = %s FOR UPDATE", (id_op, sid))
    op = cursor.fetchone()
    if op is None:
        raise NoteC.PlatiEroare("Ordinul de plată nu a fost găsit în subunitatea aleasă.", "OP_INEXISTENT", 404)
    motiv = NoteC.motiv_blocare(cursor, id_op)
    if motiv:
        raise NoteC.PlatiEroare(motiv + " Ordinul nu se mai poate șterge.", "OP_BLOCAT")
    if NoteC.perioada_inchisa(op["DataOP"], NoteC.data_ultimei_inchideri(cursor, sid, an)):
        raise _refuz("Ordinul de plată face parte dintr-o perioadă închisă și nu se mai poate șterge.")
    cursor.execute("SELECT 1 AS X FROM Burse_Opuri WHERE IdOP = %s LIMIT 1", (id_op,))
    if cursor.fetchone() is not None:
        raise _refuz("Ordinul aparține unei burse și se șterge din pagina «Burse».")
    if op["IdOper"] is None:
        cursor.execute("DELETE FROM TZ_PlatiFacturi WHERE IdOP = %s", (id_op,))
    else:
        cursor.execute("UPDATE TZ_PlatiFacturi SET IdOP = NULL, NrOP = NULL WHERE IdOP = %s", (id_op,))
    cursor.execute("DELETE FROM TZ_OPuri WHERE IdOP = %s", (id_op,))
    return int(op["NrOP"])
