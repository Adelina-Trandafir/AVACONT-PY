"""The documents waiting for the account's signature: DDF revisions, CAB correction notes and,
for the director, ordonantari.

Reuses the lists of KBOT Tray / the director window and the portal rights.
"""

import logging

import mysql.connector

from routes.forexe.ddf_director import SQL_NOTE_S2_PENDING, _SQL_NOTE_DE_SEMNAT, _SQL_ORD_DE_SEMNAT
from routes.forexe.ddf_director import _alte_documente_din as read_director_documents
from routes.forexe.ddf_director import _revizii_din as revizii_director
from routes.forexe.ddf_flux import _revizii_din as revizii_flux
from routes.forexe.ddf_flux_core import ROL_CONTABIL, ROL_DIRECTOR, roluri_vizibile

from .authors import citeste_metadate
from .card_details import read_commitment_names, read_note_authors


logger = logging.getLogger(__name__)

DOC_DDF = "DDF"
DOC_CAB_NOTE = "NC"
DOC_ORD = "ORD"

# CAB note (F1135): the director signs first (S1), the accountant second (S2).
_CAB_NOTE_QUERIES = {ROL_DIRECTOR: _SQL_NOTE_DE_SEMNAT, ROL_CONTABIL: SQL_NOTE_S2_PENDING}


def citeste_lista(v_unitati, v_cu_metadate=False, v_cache=None):
    rezultat = []
    necitite = {}
    for unitate in v_unitati:
        db = unitate["DC"]
        nume = unitate["NumeUnitate"] or db
        rol = unitate["Rol"]
        if not roluri_vizibile(rol):
            continue
        cheie = (db, rol)
        if v_cache is not None and cheie in v_cache:
            randuri, necitita = v_cache[cheie]
        else:
            randuri, necitita = _citeste_unitate(db, nume, rol)
            if v_cache is not None:
                v_cache[cheie] = (randuri, necitita)
        if necitita:
            necitite[db] = nume
        k_details, k_names = {}, {}
        if v_cu_metadate and randuri:
            try:
                k_details = _read_details(db, randuri)
                k_names = read_commitment_names(db, [k_row["cod"] for k_row in randuri.values()])
            except mysql.connector.Error:
                logger.exception("KbotMobil: the card details of unit %s could not be read", db)
                necitite[db] = nume
        rezultat.extend(
            {**rand, **k_details.get(k_key, {}), "nume_angajament": k_names.get(rand["cod"])}
            for k_key, rand in randuri.items()
        )
    return rezultat, necitite


def _read_details(v_db, v_rows):
    """(kind, key) -> author and dates. Read by kind: a DDF revision and a note may share a key."""
    k_revisions = [k_id for k_kind, k_id in v_rows if k_kind == DOC_DDF]
    k_notes = [k_id for k_kind, k_id in v_rows if k_kind == DOC_CAB_NOTE]
    k_details = {(DOC_DDF, k_id): k_data
                 for k_id, k_data in citeste_metadate(v_db, k_revisions).items()}
    k_details.update({(DOC_CAB_NOTE, k_id): k_data
                      for k_id, k_data in read_note_authors(v_db, k_notes).items()})
    return k_details


def _citeste_unitate(v_db, v_nume, v_rol):
    randuri = {}
    necitita = False
    cititori = [(revizii_flux, (v_db, v_nume, v_rol))]
    if v_rol == ROL_DIRECTOR:
        cititori.append((revizii_director, (v_db, v_nume)))
    for cititor, argumente in cititori:
        try:
            for rand in cititor(*argumente):
                randuri.setdefault((DOC_DDF, rand["idrev"]), _document(
                    DOC_DDF, rand, v_db, v_nume, rand.get("de_semnat") or v_rol))
        except mysql.connector.Error:
            logger.exception("KbotMobil: lista DDF din unitatea %s nu a putut fi citită", v_db)
            necitita = True

    k_note_query = _CAB_NOTE_QUERIES.get(v_rol)
    if k_note_query:
        try:
            for rand in read_director_documents(v_db, v_nume, k_note_query):
                randuri[(DOC_CAB_NOTE, rand["idrev"])] = _document(
                    DOC_CAB_NOTE, rand, v_db, v_nume, v_rol)
        except mysql.connector.Error:
            logger.exception("KbotMobil: the CAB note list of unit %s could not be read", v_db)
            necitita = True

    # An ordonantare reaches KBOT Mobil only for its approval.
    if v_rol == ROL_DIRECTOR:
        try:
            for rand in read_director_documents(v_db, v_nume, _SQL_ORD_DE_SEMNAT):
                randuri[(DOC_ORD, rand["idrev"])] = _document(DOC_ORD, rand, v_db, v_nume, v_rol)
        except mysql.connector.Error:
            logger.exception("KbotMobil: the ordonantare list of unit %s could not be read", v_db)
            necitita = True
    return randuri, necitita


def _document(v_kind, v_row, v_db, v_unit_name, v_role):
    """One list entry. `idrev` is the document's own key (IDREV, IDNC, IDORDP) and `revizie`
    its number."""
    return {
        "tip": v_kind,
        "db_name": v_db,
        "unitate": v_unit_name,
        "idrev": v_row["idrev"],
        "obiect": v_row["obiect_ddf"],
        "cod": v_row["cod_angajament"],
        "revizie": v_row["numar_rev"],
        "data_document": v_row["data_rev"],
        "rol_destinatar": v_role,
        "semnaturi": sorted({s.strip() for s in v_row["semnatura"].split(",") if s.strip()}),
    }
