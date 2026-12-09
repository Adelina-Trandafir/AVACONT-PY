# routes/avacont/introducere_date/operatii/NoteC_burse.py
"""
SLICE-AV20-09 (plan docs/PLANS/PLAN_AV_BURSE.md §1.2, §5, §7): the SAVE of the scholarships of one bank and month -- the evidence, the payment and the orders of
payment -- in the transaction of NoteC.salvare. The only place that writes the notes of the scholarships; the route only reads the request and answers.

The three ways of working (two ticks of the page, Access «OP / beneficiar» and «Operatii / beneficiar»):
    A  one order on the account of the bank       one evidence + one payment, ONE order (partner and account: the bank)
    B  one order per child (the default)          one evidence + one payment, ONE ORDER PER CHILD on the same payment (the partner of the notes is the bank,
                                                  the order names the holder of the account)
    C  one evidence and one payment per child     two operations and one order per child (the partner of every operation is the holder; a holder with no
                                                  partner in the unit gets one, Tip 3, after the operator said «Da»)
Evidence and payment are saved TOGETHER (Access): never only one of them. The operations are Tip / Fel «EB» (evidence) and «PB» (payment).

The request, read by burse_salvare._citeste_salvare:
    sid, an, id_luna, id_banca, ids [IdBursa ticked], op_pe, oper_pe (the two ticks), id_clsf, id_e, id_p, id_partener (the bank; A and B), id_cont, id_leg_ind,
    evidente [{idbursa | None, numar_nc, idnota, nota_noua, data, numar}], plati [{idbursa | None, numar_nc, idnota, nota_noua, data, explicatie, cod_ang, cod_ind}],
    confirmari [codes of the warnings the operator answered «Da»].
A and B carry ONE evidence and ONE payment (idbursa None); C one of each per child, for exactly the ticked children.
Returns {numarnc, note, an, mod, evidente, plati: [{idop, nrop, idoper}], valoare, parteneri_noi}.

The order text: ASCII, no comma, 1..75 characters (NoteC.text_op). In A it is the text of the payment row; in B and C the explanation of each child (a child without one:
«Virament burse»). The codes of angajament typed on the payment row win over the ones of the partner; they are not remembered (plan §1.2.8 is not ported).
The OPME is not ported yet (plan §3), so no order here is in an OPME; the BIC and the account of the unit stay empty on the order, as in every other flow.
"""
import logging
from decimal import Decimal

from utils import partner_accounts, persoane

from utils.current_source import UNITS_SQL
from . import NoteC
from .NoteC_contari import date_unitate
from .NoteC_contari_ajutatoare import MAX_EXPLICATIE_OP, _clasificatii, _sabloane, text_op
from .NoteC_tranzactie import TREZORERIE_BIC, NoteCEroare

logger = logging.getLogger(__name__)

TIP_EVIDENTA = "EB"
TIP_PLATA = "PB"
FEL_DOCUMENT_EVIDENTA = "EV. BURSE"
FEL_DOCUMENT_PLATA = "OP"
CONFIRMARE_PARTENERI = "PARTENERI_NOI"
EXPLICATIE_IMPLICITA = "Virament burse"
LIMITA_DOCUMENT = 100
LIMITA_COD = 255


def refuz(mesaj, status=409, reason="BURSE"):
    return NoteCEroare(mesaj, reason, status)


def mod_de_lucru(c):
    """A, B or C from the two ticks."""
    return ("C" if c["oper_pe"] else "B") if c["op_pe"] else "A"


def _marks(n):
    return ", ".join(["%s"] * n)


# ---------------------------------------------------------------------------------------------
# what is read before anything is written
# ---------------------------------------------------------------------------------------------
def luna_si_banca(cursor, sid, id_luna, id_banca):
    cursor.execute("SELECT IdLuna, An, Luna FROM Burse_Luni WHERE IdLuna = %s AND IdSubunitate = %s", (id_luna, sid))
    luna = cursor.fetchone()
    cursor.execute("SELECT IdBanca, Banca FROM Burse_Banci WHERE IdBanca = %s AND IdSubunitate = %s", (id_banca, sid))
    banca = cursor.fetchone()
    if luna is None or banca is None:
        raise refuz("Luna sau banca aleasă nu există în subunitate. Reîncărcați lista.", 404)
    return luna, banca


def copii_de_operat(cursor, c):
    """The ticked rows, locked, in the order of the list. Each must be of the bank and month and not operated yet."""
    ids = sorted(set(c["ids"]))
    if not ids:
        raise refuz("Nu este nicio bursă bifată.")
    cursor.execute("SELECT IdBursa, NrCrt, NumeCopil, NumeTitular, ContIBAN, CNP, Suma, Explicatie FROM Burse_Copii WHERE IdLuna = %s AND IdBanca = %s "
                   "AND IdBursa IN (" + _marks(len(ids)) + ") ORDER BY NrCrt, IdBursa FOR UPDATE", (c["id_luna"], c["id_banca"], *ids))
    randuri = cursor.fetchall()
    if len(randuri) != len(ids):
        raise refuz("Una dintre bursele bifate nu mai există în banca și luna alese. Reîncărcați lista.")
    cursor.execute("SELECT DISTINCT IdBursa FROM Burse_Oper WHERE IdBursa IN (" + _marks(len(ids)) + ")", tuple(ids))
    if cursor.fetchone() is not None:
        raise refuz("Una dintre bursele bifate are deja operații contabile. Reîncărcați lista.")
    for r in randuri:
        if r["Suma"] <= 0:
            raise refuz("Bursa «%s» nu are o sumă pozitivă." % (r["NumeCopil"] or r["NumeTitular"]))
    return randuri


def sabloane_alese(cursor, sid, sub, c):
    """(classification, evidence template and line, payment template and line): both templates are needed (Access)."""
    if c["id_e"] is None or c["id_p"] is None:
        raise refuz("Alegeți și șablonul de evidențiere, și pe cel de plată: bursele se salvează cu ambele.")
    index = _sabloane(cursor, sid)
    clsf = next((x for x in _clasificatii(cursor, index) if x["IdClsf"] == c["id_clsf"] and x["SS"] == sub["SursaSector"]), None)
    if clsf is None:
        raise refuz("Clasificația aleasă nu are șabloane de operații în subunitatea în lucru.")
    slot = index[(clsf["Cheie"], clsf["SS"])]
    if c["id_e"] not in {s["IdSablon"] for s in slot["E"]}:
        raise refuz("Șablonul de evidențiere ales nu se potrivește clasificației.")
    if c["id_p"] not in {s["IdSablon"] for s in slot["P"]}:
        raise refuz("Șablonul de plată ales nu se potrivește clasificației.")
    sablon_e, linie_e = NoteC.sablonul(cursor, c["id_e"], clsf["Forma"], "evidențiere")
    sablon_p, linie_p = NoteC.sablonul(cursor, c["id_p"], clsf["Forma"], "plată")
    return clsf, sablon_e, linie_e, sablon_p, linie_p


# ---------------------------------------------------------------------------------------------
# the holders of the accounts (modes B and C)
# ---------------------------------------------------------------------------------------------
def partener_dupa_cnp(cursor, ss, an, cnp):
    """IdPartener of the visible partner of the unit whose person has this CNP (or whose fiscal code is the CNP), else None. The partner's Tip does not matter."""
    cursor.execute("SELECT p.IdPartener FROM Parteneri p WHERE COALESCE(p.Ascuns, 0) = 0 AND p.IdUnitate IN (" + NoteC.SQL_UNITATI_SURSEI + ") "
                   "AND (p.CodFiscal = %s OR p.IdOm = (SELECT IdOm FROM Persoane WHERE CNP = %s)) ORDER BY p.IdPartener LIMIT 1", (ss, an, cnp, cnp))
    rand = cursor.fetchone()
    return rand["IdPartener"] if rand else None


def _cod_nou(cursor, id_unitate):
    """The next free short numeric Cod partener (one more than the biggest in the database, free in the unit), three digits at least: the rule of the supplier window."""
    cursor.execute("SELECT MAX(CAST(CodPartener AS UNSIGNED)) AS N FROM Parteneri WHERE CodPartener REGEXP '^[0-9]{1,6}$'")
    numar = int(cursor.fetchone()["N"] or 0) + 1
    while True:
        cursor.execute("SELECT 1 AS X FROM Parteneri WHERE IdUnitate = %s AND CodPartener = %s", (id_unitate, str(numar).zfill(3)))
        if cursor.fetchone() is None:
            return str(numar).zfill(3)
        numar += 1


def creeaza_partener(cursor, ss, an, r):
    """A beneficiary partner (Tip 3, the CNP as fiscal code) with its person and its account, for a holder that has none in the unit. Returns IdPartener."""
    cursor.execute("SELECT IdUnitate FROM " + UNITS_SQL + " U WHERE SursaSector = %s AND An = %s AND Ascuns = 0 ORDER BY IdUnitate LIMIT 1 FOR UPDATE", (ss, an))
    unitate = cursor.fetchone()
    if unitate is None:
        raise refuz("Unitatea sursei %s pe anul %d nu există: partenerul beneficiarului nu poate fi creat." % (ss, an))
    nume = (r["NumeTitular"] or r["NumeCopil"] or "").strip()
    if not nume:
        raise refuz("Bursa cu CNP %s nu are numele titularului: partenerul nu poate fi creat." % r["CNP"])
    cursor.execute("INSERT INTO Parteneri (IdUnitate, CodPartener, DenumirePartener, CodFiscal, Tip, Ascuns, Provenienta) VALUES (%s, %s, %s, %s, '3', 0, 'avacont')",
                   (unitate["IdUnitate"], _cod_nou(cursor, unitate["IdUnitate"]), nume[:255], r["CNP"]))
    id_partener = cursor.lastrowid
    persoane.link_partner(cursor, id_partener, r["CNP"], nume, None)
    return id_partener


def cont_al_titularului(cursor, id_partener, iban):
    """The IBAN of the row among the accounts of its holder (added when missing, the existing ones and the «implicit» mark stay as they are)."""
    cursor.execute("SELECT IdOm, IdFurnizor FROM Parteneri WHERE IdPartener = %s", (id_partener,))
    p = cursor.fetchone()
    owner = partner_accounts.owner_of_row(id_partener, p["IdFurnizor"], p["IdOm"])
    partner_accounts.ensure_account(cursor, owner, iban, None, partner_accounts.read_bic(cursor))


def titulari(cursor, c, sub, copii, mod):
    """{IdBursa: IdPartener | None} for B and C. C creates the missing partners, but only after the operator said «Da» (one question for all of them)."""
    ss, an = sub["SursaSector"], c["an"]
    gasiti = {r["IdBursa"]: partener_dupa_cnp(cursor, ss, an, r["CNP"]) for r in copii}
    if mod != "C":
        return gasiti, 0
    lipsa = [r for r in copii if gasiti[r["IdBursa"]] is None]
    cnp_lipsa = sorted({r["CNP"] for r in lipsa})
    if cnp_lipsa:
        NoteC.confirma(c["confirmari"], CONFIRMARE_PARTENERI,
                       "%d titulari de cont nu au partener în unitate. Se creează câte un partener nou (tip burse) pentru fiecare CNP. Continuați?" % len(cnp_lipsa))
    creati = {}
    for r in lipsa:
        if r["CNP"] not in creati:
            creati[r["CNP"]] = creeaza_partener(cursor, ss, an, r)
        gasiti[r["IdBursa"]] = creati[r["CNP"]]
    for r in copii:
        cont_al_titularului(cursor, gasiti[r["IdBursa"]], r["ContIBAN"])
    return gasiti, len(cnp_lipsa)


# ---------------------------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------------------------
def _leaga(cursor, ids_bursa, id_oper, tip):
    for id_bursa in ids_bursa:
        cursor.execute("INSERT INTO Burse_Oper (IdBursa, IdOper, Tip) VALUES (%s, %s, %s)", (id_bursa, id_oper, tip))


def _leaga_op(cursor, ids_bursa, id_op):
    for id_bursa in ids_bursa:
        cursor.execute("INSERT INTO Burse_Opuri (IdBursa, IdOP) VALUES (%s, %s)", (id_bursa, id_op))


def _evidenta(cursor, ctx, e, ids, suma, id_partener, id_nota):
    """One evidence operation (document «EV. BURSE») for the children `ids`. Returns (IdOper, IdDocument)."""
    antet, debit, credit = NoteC.operatie_din_sablon(cursor, ctx["sid"], ctx["sablon_e"], ctx["linie_e"], ctx["clsf"], TIP_EVIDENTA, e["data"], id_partener, suma)
    id_document, id_oper = NoteC.document_si_operatie(cursor, ctx["sid"], ctx["an"], id_nota, e["numar"], e["data"], FEL_DOCUMENT_EVIDENTA, TIP_EVIDENTA,
                                                      antet, debit, credit, ctx["user"])
    _leaga(cursor, ids, id_oper, "E")
    return id_oper, id_document


def _plata(cursor, ctx, p, id_nota, total, id_partener, ordine, evidenta):
    """One payment operation (document «OP» with the number of its first order) and its orders. ordine: [{ids, suma, header, den, cf, iban, id_partener}], in order;
    evidenta: {IdOper, Numar, Data, Total}. Returns (IdOper, [(IdOP, NrOP)])."""
    sid, an, user = ctx["sid"], ctx["an"], ctx["user"]
    numar = NoteC.numar_op_urmator(cursor, sid, blocheaza=True)
    id_document = NoteC.creeaza_document(cursor, id_nota, str(numar), p["data"], FEL_DOCUMENT_PLATA, TIP_PLATA, True, user)
    antet, debit, credit = NoteC.operatie_din_sablon(cursor, sid, ctx["sablon_p"], ctx["linie_p"], ctx["clsf"], TIP_PLATA, p["data"], id_partener, total)
    id_oper = NoteC.creeaza_operatie(cursor, sid, an, id_document, antet, debit, credit, user)
    rezultat = []
    for i, o in enumerate(ordine):
        header = dict(o["header"], IdOper=id_oper, IdSubunitate=sid, DataOP=p["data"], Valoare=o["suma"], IdPartener=o["id_partener"],
                      DenPartener=o["den"], CFPartener=o["cf"], ContBeneficiar=o["iban"], Documente=evidenta["Numar"])
        id_op, nr = NoteC.creeaza_op(cursor, header, user, numar=numar if i == 0 else None)
        NoteC.aloca_pe_operatii(cursor, id_oper, id_op, [{"IdOper": evidenta["IdOper"], "NumarDocument": evidenta["Numar"], "DataDocument": evidenta["Data"],
                                                          "Valoare": evidenta["Total"], "Platit": o["suma"]}], p["data"], total, user)
        _leaga_op(cursor, o["ids"], id_op)
        rezultat.append((id_op, nr))
    return id_oper, rezultat


def _cod(p, info):
    """The angajament code of a payment row: what the operator typed, else the one in force of the partner."""
    cod_ang = (p.get("cod_ang") or "").strip()[:LIMITA_COD]
    cod_ind = (p.get("cod_ind") or "").strip()[:LIMITA_COD]
    coduri = (info or {}).get("Coduri") or {}
    return cod_ang or coduri.get("CodAng") or None, cod_ind or coduri.get("CodInd") or None


def _explicatie_op(text):
    explicatie = text_op(text or "", MAX_EXPLICATIE_OP)
    return explicatie or EXPLICATIE_IMPLICITA


def _verifica_cerere(c, mod, copii):
    ids = sorted(r["IdBursa"] for r in copii)
    if c["oper_pe"] and not c["op_pe"]:
        raise refuz("«Operații pe beneficiar» se poate alege numai cu «OP pe beneficiar».", 400)
    if mod == "C":
        for cheie in ("evidente", "plati"):
            if sorted(x.get("idbursa") or 0 for x in c[cheie]) != ids:
                raise refuz("Fiecare bursă bifată are nevoie de rândul ei în documentul de evidențiere și în cel de plată.", 400)
    elif len(c["evidente"]) != 1 or len(c["plati"]) != 1 or c["evidente"][0].get("idbursa") or c["plati"][0].get("idbursa"):
        raise refuz("Evidențierea și plata au câte un singur rând în acest mod de lucru.", 400)
    for e in c["evidente"]:
        if not e["numar"] or len(e["numar"]) > LIMITA_DOCUMENT:
            raise refuz("Numărul documentului de evidențiere trebuie să aibă între 1 și %d de caractere." % LIMITA_DOCUMENT, 400)
        if e["numar_nc"] <= 0:
            raise refuz("Evidențierea nu are numărul notei contabile (obligatoriu).", 400)
    for p in c["plati"]:
        if p["numar_nc"] <= 0:
            raise refuz("Plata nu are numărul notei contabile (obligatoriu).", 400)


def salveaza_burse(cursor, db_name, user, c):
    """Books the evidence, the payment and the orders of the ticked scholarships (see the top of the file)."""
    sid, an = c["sid"], c["an"]
    sub = NoteC.subunitate_pentru(cursor, None, sid)
    luna, _banca = luna_si_banca(cursor, sid, c["id_luna"], c["id_banca"])
    mod = mod_de_lucru(c)
    copii = copii_de_operat(cursor, c)
    _verifica_cerere(c, mod, copii)
    clsf, sablon_e, linie_e, sablon_p, linie_p = sabloane_alese(cursor, sid, sub, c)
    inchidere = NoteC.data_ultimei_inchideri(cursor, sid, an)
    date = [("Data documentului de evidențiere", e["data"]) for e in c["evidente"]] + [("Data ordinului de plată", p["data"]) for p in c["plati"]]
    for eticheta, data in date:
        NoteC.verifica_data_document(data, an, inchidere, eticheta)
    NoteC.luna_noua(cursor, c["confirmari"], sid, an, [(None, data, eticheta) for eticheta, data in date])
    # the bank (A and B): its partner and, in A, its account and code
    id_banca_partener, iban_banca, info, banca_partener = None, None, None, None
    if mod != "C":
        banca_partener = NoteC.partener_al_sursei(cursor, c["id_partener"], sub["SursaSector"], an) if c["id_partener"] else None
        if banca_partener is None:
            raise refuz("Alegeți partenerul (banca) din listă.")
        id_banca_partener = c["id_partener"]
        info = NoteC.cont_si_coduri(cursor, id_banca_partener, c["id_clsf"], c["id_leg_ind"], c["id_cont"])
        # several codes and none in force: refused, unless the operator typed the code on the payment row
        if NoteC.motiv_fara_cod(info) and not (c["plati"][0].get("cod_ang") or "").strip():
            raise refuz(NoteC.motiv_fara_cod(info))
        if mod == "A":
            iban_banca = info["ContIBAN"]
            if not iban_banca:
                raise refuz(NoteC.motiv_fara_cont(info))
    id_titular, parteneri_noi = titulari(cursor, c, sub, copii, mod) if mod != "A" else ({}, 0)
    den_unit, cf_unit, program = date_unitate(cursor, db_name, clsf["SS"], an)
    ctx = {"sid": sid, "an": an, "user": user, "clsf": clsf, "sablon_e": sablon_e, "linie_e": linie_e, "sablon_p": sablon_p, "linie_p": linie_p}
    note = {}

    def id_nota_pentru(d):
        alegere = (d["idnota"], d["nota_noua"])
        if d["numar_nc"] not in note:
            note[d["numar_nc"]] = (NoteC.rezolva_nota(cursor, sid, an, user, d["numar_nc"], *alegere)[0], alegere)
        id_nota, anterioara = note[d["numar_nc"]]
        if alegere != anterioara:
            raise refuz("Aceeași notă contabilă are două destinații diferite în lot.")
        return id_nota

    def antet_op(p, info_partener):
        cod_ang, cod_ind = _cod(p, info_partener)
        return {"IdSubunitate": sid, "DenUnitate": den_unit, "CFUnitate": cf_unit, "pBIC": TREZORERIE_BIC, "CodAngajament": cod_ang, "CodIndicator": cod_ind,
                "CodProgram": program, "Tip": "B"}

    total = sum((r["Suma"] for r in copii), Decimal(0))
    plati, parte_evidenta = [], []
    if mod in ("A", "B"):
        e, p = c["evidente"][0], c["plati"][0]
        id_oper_e, _doc = _evidenta(cursor, ctx, e, [r["IdBursa"] for r in copii], total, id_banca_partener, id_nota_pentru(e))
        evidenta = {"IdOper": id_oper_e, "Numar": e["numar"], "Data": e["data"], "Total": total}
        header = antet_op(p, info)
        if mod == "A":
            ordine = [{"ids": [r["IdBursa"] for r in copii], "suma": total, "header": dict(header, Explicatie=_explicatie_op(p["explicatie"])),
                       "den": banca_partener["DenumirePartener"], "cf": banca_partener["CodFiscal"], "iban": iban_banca, "id_partener": id_banca_partener}]
        else:
            ordine = [{"ids": [r["IdBursa"]], "suma": r["Suma"], "header": dict(header, Explicatie=_explicatie_op(r["Explicatie"])), "den": r["NumeTitular"] or r["NumeCopil"],
                       "cf": r["CNP"], "iban": r["ContIBAN"], "id_partener": id_titular.get(r["IdBursa"])} for r in copii]
        id_oper_p, rezultat = _plata(cursor, ctx, p, id_nota_pentru(p), total, id_banca_partener, ordine, evidenta)
        _leaga([r["IdBursa"] for r in copii], id_oper_p, "P")
        plati = [{"idop": id_op, "nrop": nr, "idoper": id_oper_p} for id_op, nr in rezultat]
        parte_evidenta = [e]
    else:
        pe_copil_e = {x["idbursa"]: x for x in c["evidente"]}
        pe_copil_p = {x["idbursa"]: x for x in c["plati"]}
        for r in copii:
            e, p = pe_copil_e[r["IdBursa"]], pe_copil_p[r["IdBursa"]]
            id_partener = id_titular[r["IdBursa"]]
            info_titular = NoteC.cont_si_coduri(cursor, id_partener, c["id_clsf"], None, None)
            id_oper_e, _doc = _evidenta(cursor, ctx, e, [r["IdBursa"]], r["Suma"], id_partener, id_nota_pentru(e))
            evidenta = {"IdOper": id_oper_e, "Numar": e["numar"], "Data": e["data"], "Total": r["Suma"]}
            ordine = [{"ids": [r["IdBursa"]], "suma": r["Suma"], "header": dict(antet_op(p, info_titular), Explicatie=_explicatie_op(r["Explicatie"])),
                       "den": r["NumeTitular"] or r["NumeCopil"], "cf": r["CNP"], "iban": r["ContIBAN"], "id_partener": id_partener}]
            id_oper_p, rezultat = _plata(cursor, ctx, p, id_nota_pentru(p), r["Suma"], id_partener, ordine, evidenta)
            _leaga([r["IdBursa"]], id_oper_p, "P")
            plati += [{"idop": id_op, "nrop": nr, "idoper": id_oper_p} for id_op, nr in rezultat]
        parte_evidenta = c["evidente"]
    # D4: the partner chosen for the bank and the way (A = «Conventie») stay on the bank of the month for the next save
    if mod == "C":
        cursor.execute("UPDATE Burse_Banci SET Conventie = 0 WHERE IdBanca = %s", (c["id_banca"],))
    else:
        cursor.execute("UPDATE Burse_Banci SET IdPartener = %s, Conventie = %s WHERE IdBanca = %s", (id_banca_partener, 1 if mod == "A" else 0, c["id_banca"]))
    logger.info("[avacont.burse] salvare %s: luna %s/%s, mod %s, %d burse, %d ordine", db_name, luna["Luna"], luna["An"], mod, len(copii), len(plati))
    return {"numarnc": c["plati"][0]["numar_nc"], "note": sorted(note), "an": an, "mod": mod, "evidente": len(parte_evidenta), "plati": plati,
            "valoare": float(total), "parteneri_noi": parteneri_noi}
