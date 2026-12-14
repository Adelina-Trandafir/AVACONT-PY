# routes/forexe/__init__.py
"""
Blueprint FOREXE — punctul de intrare al pachetului.

Expune `forexe_bp`, `logger` si `_dlog`. Rutele sunt definite in submodule
(angajamente.py ...) si se inregistreaza pe forexe_bp prin importul de la final.

IMPORTANT (ordine import): forexe_bp / logger / _dlog trebuie definite INAINTE de
`from . import angajamente`, pentru ca submodulul face `from . import forexe_bp`.
(Acelasi tipar ca routes/ord/__init__.py si routes/ddf/__init__.py.)
"""
import logging

from flask import Blueprint

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Switch logging verbose (debug). Seteaza False in productie.
# ---------------------------------------------------------------------------
DEBUG_LOG: bool = True


def _dlog(msg: str) -> None:
    """Log verbose doar daca DEBUG_LOG este activ (utilitar optional)."""
    if DEBUG_LOG:
        logger.debug(msg)


# ---------------------------------------------------------------------------
# Blueprint
# ---------------------------------------------------------------------------
forexe_bp = Blueprint("forexe", __name__)

# Inregistrarea rutelor (la final, dupa ce forexe_bp/logger/_dlog exista).
# angajamente.py -> POST /api/forexe/angajamente/upsert, GET /api/forexe/angajamente
# tree.py        -> GET /api/forexe/tree
# sumar.py       -> GET /api/forexe/sumar
# rezervari.py   -> GET /api/forexe/rezervari
# rezervari_reanaliza.py -> POST /api/forexe/rezervari/reanaliza
# receptii.py    -> GET /api/forexe/receptii
# receptii_refacere.py -> POST /api/forexe/receptii/refacere (instantaneele si liniile
#                   lipsa, refacute din FX_Istoric dupa IDH, felia 0062)
# plati.py       -> GET /api/forexe/plati
# ddf.py         -> GET /api/forexe/ddf
# istoric.py     -> GET /api/forexe/istoric
# ord.py         -> GET /api/forexe/ord
# ord_edit.py    -> POST /api/forexe/ord/genereaza, GET /api/forexe/ord/draft/<idordp>,
#                   GET /api/forexe/ord/zile, POST /api/forexe/ord/save,
#                   DELETE /api/forexe/ord/<idordp>,
#                   GET/PUT/DELETE /api/forexe/ord/att/<idordattp>/imagine  (felia 0049)
# ddf_edit.py    -> POST /api/forexe/ddf/genereaza,
#                   GET /api/forexe/ddf/draft/<iddf>/<idrev>,
#                   GET /api/forexe/ddf/clasificatii|parteneri|comp,
#                   POST /api/forexe/ddf/save,
#                   DELETE /api/forexe/ddf/rev/<idrev>, /api/forexe/ddf/<iddf>,
#                   /api/forexe/ddf/<iddf>/luna/<an>/<luna>,
#                   GET/PUT/DELETE /api/forexe/ddf/att/<idrevatt>/imagine,
#                   POST/DELETE /api/forexe/ddf/numar/*  (felia 0051)
# pdf.py         -> GET/PUT /api/forexe/ddf/pdf/<idrev>, GET/PUT /api/forexe/ord/pdf/<idordp>
# prelucrare.py  -> POST /api/forexe/prelucrare (ingestia FOREXE; pasii 1-2 in 0048-02)
# asociere.py    -> GET/POST /api/forexe/asociere (editorul R<->H de ORICAND, 0048-04)
# extrase.py     -> POST /api/forexe/extrase/import, GET /api/forexe/extrase/ultima
#                   (extrasele de cont SNM, felia 0057)
# extrase_lista.py -> GET /api/forexe/extrase/lista[?cod=] (vederea Extrase si fereastra
#                   Extrase de cont, felia 0080)
# extrase_pdf.py -> GET/PUT /api/forexe/extrase/pdf/<idexf> (the original PDF of a statement,
#                   slice EXT0-01, sql/EXT0_01_fx_extrase_pdf.sql)
# marcaj.py    -> POST /api/forexe/marcaj/rezerva (id-urile pe care pagina FOREXE le
#                   scrie in Motiv / Descriere inainte de salvare, felia 0076)
# angajament_dump.py -> GET /api/forexe/angajament/dump?db_name=&cod= (dump de
#                   diagnostic al unui angajament: toate tabelele FX_, fara extrase)
from . import angajamente  # noqa: E402,F401
from . import tree  # noqa: E402,F401
from . import sumar  # noqa: E402,F401
# sumar_angajamente.py -> POST /api/forexe/sumar-angajamente: K-BOT's budget + totals for a list of angajamente,
# next to what FOREXE's «Informatii complete angajamente active» export says (slice 0097-14).
from . import sumar_angajamente  # noqa: E402,F401
# sumar_angajamente_versiuni.py -> POST/GET /api/forexe/sumar-angajamente/versiuni[/<id>]: the HISTORY of that list,
# a new version only when something changed (slice 0097-14, sql/0097_14_sumar_angajamente_versiuni.sql).
from . import sumar_angajamente_versiuni  # noqa: E402,F401
from . import rezervari  # noqa: E402,F401
from . import rezervari_reanaliza  # noqa: E402,F401
# rezervari_legaturi.py -> POST /api/forexe/rezervari/repara-legaturi + the finder the tree route
# uses (slice 0114-26): reservations linked to a revision that does not cover them.
from . import rezervari_legaturi  # noqa: E402,F401
# ddf_program.py -> POST /api/forexe/ddf/repara-program + the rule «sector 01 -> 0000002510, otherwise
# 0000000000» and the finder the tree route uses (slice 0114-27): a document with the wrong program.
from . import ddf_program  # noqa: E402,F401
from . import istoric_luni  # noqa: E402,F401
from . import receptii  # noqa: E402,F401
from . import receptii_refacere  # noqa: E402,F401
from . import plati  # noqa: E402,F401
from . import ddf  # noqa: E402,F401
from . import istoric  # noqa: E402,F401
# `as ord_route`: importat simplu, numele `ord` ar umbri built-in-ul `ord()` in spatiul
# de nume al pachetului. Fisierul ramane `ord.py` (numele rutei), legarea nu.
from . import ord as ord_route  # noqa: E402,F401
# ord_edit.py = jumatatea de SCRIERE a ordonantarii (felia 0049). Fisier separat, ca ord.py
# (citirea vederii 0033) sa ramana neatins; `routes/ord/*` — clientul Access legacy pe
# X-Api-Key — nu se atinge deloc.
from . import ord_edit  # noqa: E402,F401
# ddf_edit.py = jumatatea de SCRIERE a documentului de fundamentare (felia 0051).
# Fisier separat, ca ddf.py (citirea vederii 0020) sa ramana neatins; `routes/ddf/*` —
# clientul Access legacy pe X-Api-Key — nu se atinge deloc.
from . import ddf_edit  # noqa: E402,F401
# ddf_parteneri.py = partenerii asociati unui DDF (FX_DDF_Parteneri): GET/POST
# /api/forexe/ddf/parteneri-asociati (butonul din Sumar, felia 0084-02) + functiile pe care le
# cheama ddf_edit.py la citire / salvare (pagina «Parteneri» a editorului, felia 0094-02).
from . import ddf_parteneri  # noqa: E402,F401
from . import pdf  # noqa: E402,F401
from . import prelucrare  # noqa: E402,F401
from . import asociere  # noqa: E402,F401
# extrase.py = importul extraselor de cont SNM (felia 0057): portul lui
# mdl_FX_Extrase.FX_Extrase_Prelucrare, mutat de pe partea de Access pe server.
from . import extrase  # noqa: E402,F401
# extrase_lista.py = reading the statements for the Extrase view / window (slice 0080).
from . import extrase_lista  # noqa: E402,F401
# extrase_pdf.py = the original statement PDF (slice EXT0-01). After pdf.py: it uses its code.
from . import extrase_pdf  # noqa: E402,F401
# angajament_dump.py = unealta de diagnostic (un angajament, toate tabelele lui, ca text).
from . import angajament_dump  # noqa: E402,F401
# marcaj.py = the ids the FOREXE page appends to what the operator types (slice 0076).
from . import marcaj  # noqa: E402,F401
# marcaj_motiv.py -> POST /api/forexe/marcaj/motiv: the reason typed in the FOREXE motive window, kept for the
# revision that follows (slice 0127; imported by ddf_edit.py, which offers it as the short description).
from . import marcaj_motiv  # noqa: E402,F401
# ddf_trimitere.py = sending a DDF revision KBOT -> forexecab (slice 0081). The import is
# not touched; ddf_edit.py (the editor's save) is not touched either.
from . import ddf_trimitere  # noqa: E402,F401
# ddf_director.py = the director's list of DDF revisions to sign, across units (slice 0081-06).
from . import ddf_director  # noqa: E402,F401
# ddf_flux.py = the signing flow of the DDFs created in K-BOT: the list of what is addressed to the user, a revision entering
# the flow, the compartment -> role table (slice 0124-03). ddf_flux_core.py holds the rules (no routes).
from . import ddf_flux  # noqa: E402,F401
# operatiuni.py = POST /api/forexe/operatiuni/necorectate: the «Operatiuni necorectate» the
# FOREXE landing page shows after login, saved into FX_Operatiuni (slice 0084).
from . import operatiuni  # noqa: E402,F401
# clasificatii_edit.py / parteneri_edit.py = the «Clasificatii bugetare» and «Parteneri» windows:
# classification tree, yearly budget + corrections, adding classifications; partners and their
# codes (slice 0087).
from . import clasificatii_edit  # noqa: E402,F401
from . import parteneri_edit  # noqa: E402,F401
# (The old «Preia date din Access» route, parteneri_access.py, was removed in slice AV19-05: AVC.Migrator brings the partners.)
# parteneri_anaf_sync.py = POST /api/forexe/nomenclatoare/parteneri/<id>/anaf-sync: the supplier of one partner read again
# from ANAF (the «Sincronizeaza ANAF» button of the window, slice 0093-02; AV19-05: into Furnizori).
from . import parteneri_anaf_sync  # noqa: E402,F401
# capturi.py = the captures K-BOT takes out of the FOREXE page while the operator works
# there (operator, 28.09.2026): PUT /api/forexe/capturi/rezervare/<idrev> and
# /api/forexe/capturi/receptie/<idrh> -> FX_Rezervarii_IMG / FX_Receptii_IMG.
from . import capturi  # noqa: E402,F401
# ord_receptie_plati.py = slice 02EF-13: the payment that comes from the bank statement is attached to the lines of an
# ordonantare made from a reception (automatic rule + by hand): POST /api/forexe/ord/leaga-plati-automat,
# GET /api/forexe/ord/plata/<id>/linii-candidate, POST /api/forexe/ord/leaga-plata.
from . import ord_receptie_plati  # noqa: E402,F401
# note_cab.py = the «Nota contabila corectie CAB» (F1135) K-BOT makes for the ERRRRRRRRRR
# operations of «Operatiuni necorectate» (slice 0088); its PDF goes through pdf.py (family _NC).
from . import note_cab  # noqa: E402,F401
# pdf_banc.py = PUT /api/forexe/banc/pdf/<tip>/<iddoc>: the signing benches' server mirror (slice
# 0078-05), ONLY for 000_DEMO -> KBOT_BANC_PDF (sql/0078_05_kbot_banc_pdf.sql). Bench only.
from . import pdf_banc  # noqa: E402,F401
# print_count.py = POST .../print: one more print of a DDF / ORD / CAB note / receipt shown in
# K-BOT (slice 0099, sql/0099_print_count.sql). After pdf.py: it uses its family descriptions.
from . import print_count  # noqa: E402,F401
# grupe.py = GET/POST /api/forexe/grupe..., POST .../grupe/alias: the groups of angajamente and
# the alias of an angajament (slice 0008-02, sql/0008_02_alias_grupe.sql).
from . import grupe  # noqa: E402,F401

# tipuri_angajament.py = GET /api/forexe/ddf/tipuri-angajament + the read / write of FX_Angajamente.IdTip,
# used by ddf_edit.py (slice 0131, sql/0131_01_*.sql).
from . import tipuri_angajament  # noqa: E402,F401
# receptii_observate.py = POST /api/forexe/receptii/data-schimbata: a reception whose date the
# operator changed in the FOREXE page of K-BOT is moved to the new date BEFORE the download, so
# step 4b does not create a second reception (slice 0076-01). After prelucrare_pasi (it reuses
# its candidate SQL).
from . import receptii_observate  # noqa: E402,F401
# finantare_cont.py = GET/PUT /api/forexe/finantare/cont, POST /api/forexe/finantare/cont/acces: the
# Finantare.Org account of a unit (e-mail + password encrypted with Fernet), slice ORG0-01.
from . import finantare_cont  # noqa: E402,F401
# finantare_buget_trim.py = GET/POST /api/forexe/finantare/bugete-trim: the history of the budget versions of finantare.org WITH THEIR
# QUARTERS (Excel files), each line linked to the nomenclator only by key, slices ORG0-02 / AV25-01 / AV25-06. After finantare_cont
# (it reuses its role check). (finantare_buget.py, the XML history, was removed in slice AV25-06.)
from . import finantare_buget_trim  # noqa: E402,F401
# clasificatii_preia_finantare.py = POST /api/forexe/nomenclatoare/clasificatii/preia-finantare: the button «Preia» of the window of
# differences writes the chosen rows into Clasificatii_Buget / Clasificatii_Rectificari with SursaValori = 2 (slice AV25-06).
from . import clasificatii_preia_finantare  # noqa: E402,F401
