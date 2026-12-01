# routes/avacont/introducere_date/salarii/documente_rute.py
"""
The routes of the documents of a pay roll (slice AV03-06, part 2). They only read the request, call `documente` and answer.

    GET  /api/avacont/salarii/documente?idsalariih=<n>&fel=ANG|VA|PC|PN&an=<work year>
        -> 200 { "idsalariih", "fel", "zecimale", "refuznou": text | null,
                 "nou": [ {id, clasificatie, explicatie, contdebit, contdebitden, partdebit, partdebitden, contcredit, contcreditden, partcredit,
                           partcreditden, stat, altedoc, rest} ],
                 "documente": [ {iddocument, idnota, numarnc, an, numar, data, feldocument, idjurnal, compartiment,
                                 "operatii": [ {idoper, idrand, ..., stat, altedoc, curent} ]} ],
                 "note": [ {idnota, numar} ], "jurnale": [ {id, cod, denumire} ], "compartimente": [text] }
    POST /api/avacont/salarii/documente/adauga
        { idsalariih, fel, an, idnota | numarnc, numar, data (yyyy-mm-dd), feldocument, idjurnal, compartiment, randuri: [ {id, rest, suma} ] }
        -> 200 { "idsalariih", "iddocument", "numarnc", "total" }
    POST /api/avacont/salarii/documente/modifica
        { iddocument, an, idnota | numarnc, numar, data, feldocument, idjurnal, compartiment, operatii: [ {idoper, vechi, suma} ] (all of the document,
          suma 0 = given up), randuri: [ {id, rest, suma} ] (rows added) }
        -> 200 { "idsalariih", "iddocument", "numarnc", "total" }
    POST /api/avacont/salarii/documente/sterge-operatie   { idoper }       -> 200 { "idsalariih", "operatii" }
    POST /api/avacont/salarii/documente/sterge-document   { iddocument }   -> 200 { "idsalariih", "operatii" }
    A refusal is {error, reason}; nothing is written.
"""
from flask import g, request

from routes.auth.guard import require_session

from ... import avacont_bp
from . import documente
from .stat import _citire, _intreg, _raspuns, _scriere
from .stat_model import StatEroare


def _fel(valoare):
    fel = str(valoare or "").strip().upper()
    if fel not in documente.FELURI:
        raise StatEroare("Felul documentului nu este valid.", "CAMP", 400)
    return fel


@avacont_bp.route("/api/avacont/salarii/documente", methods=["GET"])
@require_session
def get_salarii_documente():
    def lucru(cursor):
        return documente.lista(cursor, _intreg(request.args.get("idsalariih"), "idsalariih"), _fel(request.args.get("fel")),
                               _intreg(request.args.get("an"), "an", 1000, 9999))

    return _raspuns("documente", "Eroare la citirea documentelor statului", lambda: _citire(lucru))


@avacont_bp.route("/api/avacont/salarii/documente/adauga", methods=["POST"])
@require_session
def post_salarii_document_adauga():
    user = g.session.username

    def lucru(cursor, corp):
        return documente.adauga(cursor, user, _intreg(corp.get("idsalariih"), "idsalariih"), _fel(corp.get("fel")),
                                _intreg(corp.get("an"), "an", 1000, 9999), corp)

    return _raspuns("document", "Eroare la salvarea documentului de salarii", _scriere("document adaugat", lucru))


@avacont_bp.route("/api/avacont/salarii/documente/modifica", methods=["POST"])
@require_session
def post_salarii_document_modifica():
    user = g.session.username

    def lucru(cursor, corp):
        return documente.modifica(cursor, user, _intreg(corp.get("iddocument"), "iddocument"), _intreg(corp.get("an"), "an", 1000, 9999), corp)

    return _raspuns("document", "Eroare la modificarea documentului de salarii", _scriere("document modificat", lucru))


@avacont_bp.route("/api/avacont/salarii/documente/sterge-operatie", methods=["POST"])
@require_session
def post_salarii_sterge_operatie():
    def lucru(cursor, corp):
        return documente.sterge_operatie(cursor, _intreg(corp.get("idoper"), "idoper"))

    return _raspuns("stergere operatie", "Eroare la ștergerea operației", _scriere("operatie stearsa", lucru))


@avacont_bp.route("/api/avacont/salarii/documente/sterge-document", methods=["POST"])
@require_session
def post_salarii_sterge_document():
    def lucru(cursor, corp):
        return documente.sterge_document(cursor, _intreg(corp.get("iddocument"), "iddocument"))

    return _raspuns("stergere document", "Eroare la ștergerea documentului", _scriere("document sters", lucru))
