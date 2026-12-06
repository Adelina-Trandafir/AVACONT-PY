"""Reutilizează listele DDF folosite de KBOT Tray și drepturile portalului."""

import logging

import mysql.connector

from routes.forexe.ddf_director import _revizii_din as revizii_director
from routes.forexe.ddf_flux import _revizii_din as revizii_flux
from routes.forexe.ddf_flux_core import ROL_DIRECTOR, roluri_vizibile

from .authors import citeste_metadate


logger = logging.getLogger(__name__)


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
        metadate = {}
        if v_cu_metadate and randuri:
            try:
                metadate = citeste_metadate(db, list(randuri))
            except mysql.connector.Error:
                logger.exception("KbotMobil: metadatele DDF din unitatea %s nu au putut fi citite", db)
                necitite[db] = nume
        rezultat.extend({**rand, **metadate.get(idrev, {})} for idrev, rand in randuri.items())
    return rezultat, necitite


def _citeste_unitate(v_db, v_nume, v_rol):
    randuri = {}
    necitita = False
    cititori = [(revizii_flux, (v_db, v_nume, v_rol))]
    if v_rol == ROL_DIRECTOR:
        cititori.append((revizii_director, (v_db, v_nume)))
    for cititor, argumente in cititori:
        try:
            for rand in cititor(*argumente):
                randuri.setdefault(rand["idrev"], {
                    "db_name": v_db,
                    "unitate": v_nume,
                    "idrev": rand["idrev"],
                    "obiect": rand["obiect_ddf"],
                    "cod": rand["cod_angajament"],
                    "revizie": rand["numar_rev"],
                    "data_document": rand["data_rev"],
                    "rol_destinatar": rand.get("de_semnat") or v_rol,
                    "semnaturi": sorted({s.strip() for s in rand["semnatura"].split(",") if s.strip()}),
                })
        except mysql.connector.Error:
            logger.exception("KbotMobil: lista DDF din unitatea %s nu a putut fi citită", v_db)
            necitita = True
    return randuri, necitita
