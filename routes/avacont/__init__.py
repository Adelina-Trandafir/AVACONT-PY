# routes/avacont/__init__.py
"""
Blueprint AVACONT -- the accounting part of the main application (slice family AV, stage 1).

Exposes `avacont_bp`. The routes live in submodules and register on it through the imports at
the end (same shape as routes/forexe/__init__.py: the blueprint must exist BEFORE the import,
because a submodule does `from . import avacont_bp`).

Auth: the bearer session of K-BOT (`require_session`), the unit database comes from the session
(`g.session.db_name`); the client never sends it.
"""
import logging

from flask import Blueprint

logger = logging.getLogger(__name__)

avacont_bp = Blueprint("avacont", __name__)

# configurari/plan_cont/  (slice AV01-04; sql/AVACONT/Configurari/PlanCont/AV01_04_conturi_sursa.sql)
#   subunitati.py -> GET/POST /api/avacont/subunitati, DELETE /api/avacont/subunitati/<id>  (TZ_Subunitati)
#   conturi.py    -> GET /api/avacont/conturi, GET /api/avacont/conturi/nomenclator,
#                    POST /api/avacont/conturi, DELETE /api/avacont/conturi/<id>            (TZ_PlanCont)
#   solduri.py    -> GET/POST /api/avacont/conturi/solduri (opening balances + turnovers)   (TZ_Solduri_Conturi)
# Layout rule (operator, 24.10.2026): routes/avacont/<category>/<module>/ ; only what several modules share stays here (common.py).
from .configurari.plan_cont import subunitati  # noqa: E402,F401
from .configurari.plan_cont import conturi  # noqa: E402,F401
from .configurari.plan_cont import solduri  # noqa: E402,F401
#   solduri_parteneri.py -> GET /api/avacont/parteneri/conturi, GET/POST /api/avacont/parteneri/solduri  (TZ_Solduri_Parteneri; slice AV01-08)
from .configurari.plan_cont import solduri_parteneri  # noqa: E402,F401
# configurari/jurnale/  (slice AV01-09; sql/AVACONT/Configurari/Jurnale/AV01_09_jurnale.sql)
#   jurnale.py    -> GET/POST /api/avacont/jurnale                                          (TZ_Jurnale)
from .configurari.jurnale import jurnale  # noqa: E402,F401
# configurari/clasificatii_venituri/  (slice AV01-11; sql/AVACONT/Configurari/ClasificatiiVenituri/AV01_11_clasificatii_venituri_buget.sql)
#   clasificatii_venituri.py -> GET /api/avacont/clasificatii-venituri (+ /nomenclator, /sumar, /<id>/buget), POST /adauga, POST /<id>/buget
#                               (Clasificatii_Venituri, Clasificatii_Venituri_Buget, Clasificatii_Venituri_Rectificari)
from .configurari.clasificatii_venituri import clasificatii_venituri  # noqa: E402,F401
# configurari/sablon_operatii/  (slice AV01-14; sql/AVACONT/Configurari/SablonOperatii/AV01_14_sablon_operatii.sql)
#   sablon_operatii.py -> GET/POST /api/avacont/sabloane-operatii                          (Sablon_Operatii, Sablon_OperatiiLinie)
from .configurari.sablon_operatii import sablon_operatii  # noqa: E402,F401
# introducere_date/operatii/  (stage 2; SLICE-AV08-04: every write of the accounting notes is in the NoteC_* files, gathered by NoteC.py; the routes below only read and answer)
#   op9.py          -> GET /api/avacont/operatii-diverse/context, POST /api/avacont/operatii-diverse/salveaza           (the Access form OP9)
#   facturi_plati.py -> GET /api/avacont/facturi-plati/context, GET .../deschise, POST .../salveaza, DELETE .../plata/<id>  (the Access form OPuri2017)
from .introducere_date.operatii import op9  # noqa: E402,F401
from .introducere_date.operatii import facturi_plati  # noqa: E402,F401
#   opuri.py        -> GET /api/avacont/opuri/lista, GET /api/avacont/opuri/<idop>  (slice AV02-10, the Access form OPuri: reading)
from .introducere_date.operatii import opuri  # noqa: E402,F401
from .introducere_date.operatii import note_manuale  # noqa: E402,F401
# modificare_date/operatii/  (slice AV02-05, the Access form ModificareNC1280; no DDL)
#   lista.py    -> GET /api/avacont/modificare-operatii/lista, GET .../info/<idoper>
#   stergere.py -> GET .../operatie/<id>/verifica, GET .../document/<id>/verifica, DELETE .../operatie/<id>, DELETE .../document/<id>
from .modificare_date.operatii import lista as modificare_operatii_lista  # noqa: E402,F401
from .modificare_date.operatii import stergere as modificare_operatii_stergere  # noqa: E402,F401
# configurari/sablon_salarii/  (slice AV01-15; sql/AVACONT/Configurari/SablonSalarii/AV01_15_sablon_salarii.sql)
#   sablon_salarii.py -> GET/POST /api/avacont/sabloane-salarii                           (Sablon_Salarii, Sablon_SalariiLinie)
from .configurari.sablon_salarii import sablon_salarii  # noqa: E402,F401
# introducere_date/salarii/  (slice AV03-03; the Access form Salarii2015; tables of AV03-02 / AV03-11)
#   stat.py -> GET /api/avacont/salarii/context, GET .../stat, POST .../stat/calculeaza, POST .../stat/salveaza
from .introducere_date.salarii import stat as salarii_stat  # noqa: E402,F401
#   documente_rute.py -> GET /api/avacont/salarii/documente, POST .../documente/adauga | sterge-operatie | sterge-document (slice AV03-06)
from .introducere_date.salarii import documente_rute as salarii_documente  # noqa: E402,F401
# introducere_date/burse/  (slice AV20-06; the tables of sql/AV20_03_01_burse.sql; plan docs/PLANS/PLAN_AV_BURSE.md, step 2 of §9)
#   burse.py -> GET /api/avacont/burse/context | banci | beneficiari, POST /api/avacont/burse/import  (Burse_*)
from .introducere_date.burse import burse  # noqa: E402,F401
#   burse_salvare.py -> POST /api/avacont/burse/salveaza | elimina  (slices AV20-09, AV20-10; the writing is in operatii/NoteC_burse*.py)
from .introducere_date.burse import burse_salvare  # noqa: E402,F401
from .introducere_date.transport_cadre import routes as transport_cadre  # noqa: E402,F401
# introducere_date/burse_stat/  (slices BRS0; the monthly scholarship statement, sql/AVACONT/IntroducereDate/StatBurse/)
from .introducere_date.burse_stat import routes as burse_stat  # noqa: E402,F401
# introducere_date/dispozitii/  (slice DISP-04; the Access form Disp2020; sql/AVACONT/IntroducereDate/DispozitiiBugetare/DISP_01_dispozitii.sql)
#   routes.py -> /api/avacont/dispozitii (context, list, one, salveaza, delete, extrase, extrase/verifica | leaga | dezleaga)   (TZ_Disp_*)
from .introducere_date.dispozitii import routes as dispozitii  # noqa: E402,F401
