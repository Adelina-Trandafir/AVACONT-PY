"""Reservations that start from 0 for the private KBotAdmin CLI (slice ME11-01). Read only.

A reservation that is not an initial one must start from what the previous reservation of the same indicator ended on
(FX_Rezervari.R_Anterioara = the R_Definitiva of the row before it, ordered by DataRezervare, IDH). This lists the rows that
start from 0 although the row before them ended on a value: the fault fixed in slice 0092-03 (an indicator added after
definitivare was treated as new at the next download, so the whole total was written as the increase).
"""
from routes.admin_cli.admin_common import _rows

TITLE = 'Rezervari pornite de la 0'
TABLES = ('FX_Rezervari', 'FX_DDF_REV')

SQL = (
    'SELECT z.CodAngajament AS cod, z.CodIndicator AS ind, DATE(z.DataRezervare) AS zi, '
    'ROUND(p.R_Definitiva, 2) AS ant_ok, ROUND(z.R_Valoare, 2) AS marire_scrisa, '
    'ROUND(z.R_Definitiva - p.R_Definitiva, 2) AS marire_ok, ROUND(z.R_Definitiva, 2) AS total, '
    'r.NumarRev AS revizie, z.IDREV AS idrev, z.IDRZ AS idrz, z.IDH AS idh '
    'FROM FX_Rezervari z '
    'JOIN FX_Rezervari p ON p.IDRZ = ('
    '  SELECT q.IDRZ FROM FX_Rezervari q WHERE q.CodAI = z.CodAI AND q.IDH IS NOT NULL '
    '    AND (q.DataRezervare < z.DataRezervare OR (q.DataRezervare = z.DataRezervare AND q.IDH < z.IDH)) '
    '  ORDER BY q.DataRezervare DESC, q.IDH DESC LIMIT 1) '
    'LEFT JOIN FX_DDF_REV r ON r.IDREV = z.IDREV '
    'WHERE z.EInitiala = 0 AND z.IDH IS NOT NULL AND ABS(COALESCE(z.R_Anterioara, 0)) < 0.005 '
    '  AND ABS(COALESCE(p.R_Definitiva, 0)) > 0.005 '
    'ORDER BY z.CodAngajament, z.CodIndicator, z.DataRezervare, z.IDH'
)


def check(conn, db, block):
    have = {r['t'].casefold() for r in _rows(
        conn, 'SELECT TABLE_NAME AS t FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME IN (%s,%s)',
        (db,) + TABLES)}
    if any(t.casefold() not in have for t in TABLES):
        return block(db, TITLE, ['rezultat'], [['Baza nu are tabelele FX_ (nu este o baza FOREXE).']])
    data = _rows(conn, SQL)
    if not data:
        return block(db, TITLE, ['rezultat'], [['Nimic de corectat.']])
    note = ('Total: %d rezervari in %d angajamente. «revizie» completata = revizia e salvata si poate avea aceleasi cifre gresite; '
            'verificati-o. Doar citire.' % (len(data), len({r['cod'] for r in data})))
    return block(db, TITLE,
                 ['cod angajament', 'indicator', 'data', 'anterior corect', 'marire scrisa', 'marire corecta', 'total',
                  'revizie', 'IDREV', 'IDRZ', 'IDH'],
                 [[r['cod'], r['ind'], r['zi'], r['ant_ok'], r['marire_scrisa'], r['marire_ok'], r['total'],
                   r['revizie'], r['idrev'], r['idrz'], r['idh']] for r in data],
                 note)
