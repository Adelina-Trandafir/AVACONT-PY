"""Project units for the private KBotAdmin CLI (slice ME22-01; the column is slice AV24-01).

A unit marked `TZ_Subunitati.Proiect = 1` keeps no classification in use: whatever points at one of its classifications is moved to
the SAME classification (Capitol, Subcapitol, Articol, Alineat, SS) of a unit that is not a project and has that sector+source.
A classification the base unit does not have yet is added to it first.

WHICH BASE UNIT, by exact keys only: the visible, non-project units of the sector+source; when there are several, those of the
project's year. Among them, the one that already has the classification. If none has it and there is exactly one unit, it is added
there. Everything else (no unit, several rows, several units and none has it) is listed and left as it is.

WHAT MOVES: every column called IdClsf and every foreign key to Clasificatii.IDClsf, with the row's IdUnitate where the table
has one; rows of the project unit with no classification at all move to the base unit too.
WHAT STAYS: the project's rows in Clasificatii and their budgets and corrections (Clasificatii_Buget, Clasificatii_Rectificari,
the revenue budgets), and the partners. A row that cannot move because the base classification already has its twin (a unique key)
stays and is counted.

`units` and `check` only read; `set_flag` and `repair` WRITE (one transaction per database, noted in the Jurnal).
"""
from utils.current_source import UNITS_SQL
from routes.admin_cli.admin_common import AdminError, _exec, _journal, _q, _rows
from routes.admin_cli.clasificatii_dubluri import _link_columns
from utils import clsf_pair

TITLE = 'Unitati proiect'
LIST_TITLE = TITLE + ' - lista'
SUMMARY_TITLE = TITLE + ' - sumar'
DETAIL_TITLE = TITLE + ' - detaliu'
REPAIR_TITLE = TITLE + ' - actualizare'
REPAIR_COLUMN = 'reparabile'
DETAIL_LIMIT = 1000
CHUNK = 500
# Classification links that stay where they are: the project's old budgets and corrections.
KEPT_TABLES = ('clasificatii_buget', 'clasificatii_rectificari')
# The tables whose IdUnitate follows the classification (partners and budgets keep theirs).
UNIT_TABLES = ('FX_Indicatori', 'FX_Plati', 'FX_Receptii', 'FX_Receptii_RHR', 'FX_Extrase_H', 'FX_Extrase', 'FX_DDF_REV_SA',
               'FX_DDF_REV_SB', 'FX_ORD_TBL', 'EF_PrimiteOperatii', 'FX_Indicatori_Buget', 'FX_Alegeri_Unitate')
# Unique keys that contain the classification: the other columns of the key. A row with a twin on the base classification stays.
TWIN_KEYS = {'FX_Indicatori_Buget': (), 'Parteneri_Coduri': ('IdPartener',),
             'Salarii_EdusalLegatura': ('IdSubunitate', 'Explicatie', 'IbanBeneficiar', 'IDL')}
NO_COLUMN = ('Baza nu are coloana TZ_Subunitati.Proiect: rulati docs/PLANS/PLAN_SUBUNITATE_SURSA_script.sql, apoi incercati din nou.')


def _columns(conn, db):
    """{table (lower case): {column (lower case): column}} of one database."""
    out = {}
    for r in _rows(conn, 'SELECT TABLE_NAME AS t, COLUMN_NAME AS c FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s', (db,)):
        out.setdefault(r['t'].casefold(), {})[r['c'].casefold()] = r['c']
    return out


def _has_nomenclator(columns):
    return 'tz_subunitati' in columns and 'clasificatii' in columns


def _note(db, block, title, text):
    return block(db, title, ['rezultat'], [[text]], raw=True)


# ---------------------------------------------------------------------------
# The list of units and the tick (the grid of the page)
# ---------------------------------------------------------------------------
def units(conn, db, block):
    columns = _columns(conn, db)
    if not _has_nomenclator(columns):
        raise AdminError('Baza nu are tabelele TZ_Subunitati si Clasificatii.')
    if 'proiect' not in columns['tz_subunitati']:
        raise AdminError(NO_COLUMN)
    rows = _rows(conn, 'SELECT U.IdUnitate, U.Detalii, U.SursaSector, U.An, U.CodProgram, U.Ascuns, U.Proiect, '
                       '(SELECT COUNT(*) FROM Clasificatii C WHERE C.IdUnitate = U.IdUnitate) AS n '
                       'FROM ' + UNITS_SQL + ' U ORDER BY U.An, U.SursaSector, U.IdUnitate')
    return [block(db, LIST_TITLE, ['idunitate', 'detalii', 'ss', 'an', 'codprogram', 'ascuns', 'proiect', 'clasificatii'],
                  [[r['IdUnitate'], r['Detalii'], r['SursaSector'], r['An'], r['CodProgram'], int(r['Ascuns'] or 0),
                    int(r['Proiect'] or 0), int(r['n'])] for r in rows])]


def set_flag(conn, db, param, block):
    """WRITES. `param` = «IdUnitate;0» or «IdUnitate;1»."""
    parts = param.split(';')
    if len(parts) != 2 or not parts[0].strip().isdigit() or parts[1].strip() not in ('0', '1'):
        raise AdminError('Valoarea asteptata este IdUnitate;0 sau IdUnitate;1.')
    id_unitate, flag = int(parts[0]), int(parts[1])
    columns = _columns(conn, db)
    if not _has_nomenclator(columns) or 'proiect' not in columns['tz_subunitati']:
        raise AdminError(NO_COLUMN)
    conn.start_transaction()
    try:
        found = _rows(conn, 'SELECT Denumire AS Detalii, Proiect FROM TZ_Subunitati WHERE IdUnitateAccess=%s FOR UPDATE', (id_unitate,))
        if not found:
            raise AdminError('Unitatea %d nu exista in baza %s.' % (id_unitate, db))
        _exec(conn, 'UPDATE TZ_Subunitati SET Proiect=%s WHERE IdUnitateAccess=%s', (flag, id_unitate))
        _journal(conn, 'unitati_proiect_bifa', db, 'TZ_Subunitati', 'IdUnitate %d (%s): Proiect %d -> %d'
                 % (id_unitate, found[0]['Detalii'], int(found[0]['Proiect'] or 0), flag))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return [_note(db, block, TITLE, 'Unitatea %d (%s): proiect = %s.' % (id_unitate, found[0]['Detalii'], 'DA' if flag else 'NU'))]


# ---------------------------------------------------------------------------
# The plan: where every project classification goes
# ---------------------------------------------------------------------------
def _base_units(units_list, ss, year):
    """The units a classification of `ss` can move to (visible, not a project); several -> those of the project's year."""
    found = [u for u in units_list if not u['Proiect'] and not u['Ascuns'] and (u['SursaSector'] or '').upper() == (ss or '').upper()]
    if len(found) > 1:
        of_year = [u for u in found if u['An'] == year]
        if of_year:
            return of_year
    return found


def _key(row):
    return tuple(str(row[k] or '').rstrip().casefold() for k in ('Capitol', 'Subcapitol', 'Articol', 'Alineat', 'SS'))


def _plan(conn):
    """(items, projects, units): one item per classification of a project unit.

    item = {'row', 'unit' (the project unit), 'target' (IDClsf or None), 'add_to' (IdUnitate or None), 'problem' (text or '')}.
    """
    units_list = _rows(conn, 'SELECT IdUnitate, Detalii, SursaSector, An, Ascuns, Proiect FROM ' + UNITS_SQL + ' U')
    projects = {int(u['IdUnitate']): u for u in units_list if u['Proiect']}
    if not projects:
        return [], projects, units_list
    rows = _rows(conn, 'SELECT IDClsf, IdUnitate, Capitol, Subcapitol, Articol, Alineat, Denumire, Sector, Sursa, SS FROM Clasificatii '
                       'ORDER BY IdUnitate, Capitol, Subcapitol, Articol, Alineat, IDClsf')
    others = {}
    for r in rows:
        if r['IdUnitate'] is not None and int(r['IdUnitate']) not in projects:
            others.setdefault((int(r['IdUnitate']), _key(r)), []).append(int(r['IDClsf']))
    items = []
    for r in rows:
        if r['IdUnitate'] is None or int(r['IdUnitate']) not in projects:
            continue
        unit = projects[int(r['IdUnitate'])]
        item = {'row': r, 'unit': unit, 'target': None, 'target_unit': None, 'add_to': None, 'problem': ''}
        items.append(item)
        bases = _base_units(units_list, r['SS'], unit['An'])
        if not bases:
            item['problem'] = 'nicio unitate care nu e proiect pe %s' % r['SS']
            continue
        found = [(int(u['IdUnitate']), i) for u in bases for i in others.get((int(u['IdUnitate']), _key(r)), [])]
        if len(found) == 1:
            item['target_unit'], item['target'] = found[0]
        elif found:
            item['problem'] = 'apare de mai multe ori la baza (IDClsf %s)' % ', '.join(str(i) for _u, i in found)
        elif len(bases) == 1:
            item['add_to'] = item['target_unit'] = int(bases[0]['IdUnitate'])
        else:
            item['problem'] = '%d unitati de baza pe %s, niciuna nu o are' % (len(bases), r['SS'])
    return items, projects, units_list


def _chunks(values):
    for i in range(0, len(values), CHUNK):
        yield values[i:i + CHUNK]


def _marks(values):
    return ','.join(['%s'] * len(values))


def _links(conn, db):
    """(schema, table, column) of the classification links that move."""
    return [(s, t, c) for s, t, c in _link_columns(conn, db) if t.casefold() not in KEPT_TABLES]


def _held(conn, links, ids):
    """{IDClsf: {table: rows}}."""
    out = {}
    for schema, table, col in links:
        full = _q(schema) + '.' + _q(table)
        for part in _chunks(ids):
            for r in _rows(conn, 'SELECT %s AS id, COUNT(*) AS n FROM %s WHERE %s IN (%s) GROUP BY %s'
                                 % (_q(col), full, _q(col), _marks(part), _q(col)), tuple(part)):
                out.setdefault(int(r['id']), {})[table] = int(r['n'])
    return out


def _without_twins(conn, links_of_item, old, new):
    """The rows that can really move: those with a twin on the base classification stay for good and are not counted."""
    out = dict(links_of_item)
    for table, others in TWIN_KEYS.items():
        if new is None or table not in out:
            continue
        on = ' AND '.join(['b.IdClsf=%s'] + ['a.%s<=>b.%s' % (_q(c), _q(c)) for c in others])
        twins = int(_rows(conn, 'SELECT COUNT(*) AS n FROM %s a JOIN %s b ON %s WHERE a.IdClsf=%%s' % (_q(table), _q(table), on),
                          (new, old))[0]['n'])
        out[table] -= twins
        if out[table] <= 0:
            del out[table]
    return out


def _single_bases(projects, units_list):
    """{project IdUnitate: base IdUnitate} where the unit itself has exactly one base."""
    out = {}
    for id_unitate, unit in projects.items():
        bases = _base_units(units_list, unit['SursaSector'], unit['An'])
        if len(bases) == 1:
            out[id_unitate] = int(bases[0]['IdUnitate'])
    return out


def _loose_tables(columns):
    """(table, classification column or None) of the unit tables of this database."""
    for table in UNIT_TABLES:
        have = columns.get(table.casefold())
        if have and 'idunitate' in have:
            yield table, have.get('idclsf')


def _loose_where(clsf_column):
    """A row of the project unit that no classification decides."""
    where = 'IdUnitate=%s'
    if clsf_column:
        where += ' AND (%s IS NULL OR %s=0)' % (_q(clsf_column), _q(clsf_column))
    return where


def _loose_rows(conn, columns, bases):
    """{table: rows of the project units without a classification that can move to a base unit}."""
    out = {}
    for table, clsf in _loose_tables(columns):
        for project in bases:
            n = int(_rows(conn, 'SELECT COUNT(*) AS n FROM %s WHERE %s' % (_q(table), _loose_where(clsf)), (project,))[0]['n'])
            if n:
                out[table] = out.get(table, 0) + n
    return out


def _counted(by_table):
    return ', '.join('%s %d' % (t, n) for t, n in sorted(by_table.items())) or '-'


def _ready(conn, db, columns):
    """A refusal text when the database cannot be handled, else ''."""
    if 'proiect' not in columns['tz_subunitati']:
        return NO_COLUMN
    cursor = conn.cursor()
    try:
        done = {t.casefold() for t in clsf_pair.converted_tables(cursor, db)}
    finally:
        cursor.close()
    old = [t for t in clsf_pair.PAIR_TABLE_NAMES if 'idclsf' in columns.get(t.casefold(), {}) and t.casefold() not in done]
    if old:
        return ('Coloana IdClsf din %s tine inca numarul din Access (slice 0080-01 nerulat pe aceasta baza): nu se muta nimic.'
                % ', '.join(old))
    return ''


def check(conn, db, block):
    columns = _columns(conn, db)
    if not _has_nomenclator(columns):
        return []
    problem = _ready(conn, db, columns)
    if problem:
        return [_note(db, block, SUMMARY_TITLE, problem)]
    items, projects, units_list = _plan(conn)
    if not projects:
        return []
    held = _held(conn, _links(conn, db), [int(i['row']['IDClsf']) for i in items])
    for item in items:
        old = int(item['row']['IDClsf'])
        if old in held:
            held[old] = _without_twins(conn, held[old], old, item['target'])
    movable = sum(sum(held.get(int(i['row']['IDClsf']), {}).values()) for i in items if not i['problem'])
    loose = sum(_loose_rows(conn, columns, _single_bases(projects, units_list)).values())
    adds = len({(i['add_to'], _key(i['row'])) for i in items if i['add_to']})
    stuck = sum(1 for i in items if i['problem'])
    summary = block(db, SUMMARY_TITLE, ['unitati proiect', 'clasificatii ale lor', 'randuri de mutat', 'clasificatii de adaugat',
                                        'nerezolvate', REPAIR_COLUMN],
                    [[len(projects), len(items), movable + loose, adds, stuck, movable + loose + adds]],
                    'Unitati proiect: ' + ', '.join('%s (%s, %s)' % (u['Detalii'], u['SursaSector'], i) for i, u in sorted(projects.items())) +
                    '. Bugetele si rectificarile clasificatiilor de proiect raman unde sunt.')
    # Only what needs doing (or cannot be done): a project classification already added and no longer linked is not repeated.
    detail = []
    for item in items:
        row, links = item['row'], held.get(int(item['row']['IDClsf']), {})
        if item['problem']:
            action = 'NU SE POATE: ' + item['problem']
        elif item['add_to']:
            action = 'se adauga la unitatea %d' % item['add_to'] + (' si se muta randurile' if links else '')
        elif links:
            action = 'se muta pe IDClsf %d (unitatea %d)' % (item['target'], item['target_unit'])
        else:
            continue
        detail.append([item['unit']['IdUnitate'], '.'.join(str(row[k]) for k in ('Capitol', 'Subcapitol', 'Articol', 'Alineat')),
                       row['SS'], row['IDClsf'], _counted(links), action])
    if not detail:
        return [summary]
    # Raw: one untruncated line per classification, the first one naming the columns.
    head = ['unitate proiect', 'clsf', 'ss', 'IDClsf', 'legaturi', 'ce se face']
    return [summary, block(db, DETAIL_TITLE, head, [head] + detail[:DETAIL_LIMIT],
                           'Doar primele %d randuri.' % DETAIL_LIMIT if len(detail) > DETAIL_LIMIT else '', raw=True)]


# ---------------------------------------------------------------------------
# The move
# ---------------------------------------------------------------------------
def repair(conn, db, block):
    """WRITES. One database, one transaction; a refusal is returned as a block so that «all databases» goes on."""
    columns = _columns(conn, db)
    if not _has_nomenclator(columns):
        return []
    problem = _ready(conn, db, columns)
    if problem:
        return [_note(db, block, REPAIR_TITLE, problem)]
    conn.start_transaction(isolation_level='READ COMMITTED')
    try:
        if not _rows(conn, 'SELECT IdSubunitate FROM TZ_Subunitati WHERE Proiect=1 FOR UPDATE'):
            conn.rollback()
            return []
        result = _move(conn, db, columns, block)
        conn.commit()
        return result
    except AdminError as err:
        conn.rollback()
        return [_note(db, block, REPAIR_TITLE, 'Nu s-a schimbat nimic: %s' % err)]
    except Exception:
        conn.rollback()
        raise


def _move(conn, db, columns, block):
    items, projects, units_list = _plan(conn)
    added = {}
    for item in items:                                   # 1. the classifications the base unit does not have
        if not item['add_to']:
            continue
        key = (item['add_to'], _key(item['row']))
        if key not in added:
            row = item['row']
            cursor = conn.cursor()
            try:
                cursor.execute('INSERT INTO Clasificatii (IdUnitate, Capitol, Subcapitol, Articol, Alineat, Denumire, Sector, Sursa, SS) '
                               'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)',
                               (item['add_to'], row['Capitol'], row['Subcapitol'], row['Articol'], row['Alineat'], row['Denumire'],
                                row['Sector'], row['Sursa'], row['SS']))
                added[key] = int(cursor.lastrowid)
            finally:
                cursor.close()
        item['target'] = added[key]

    links = _links(conn, db)
    moves = [i for i in items if not i['problem']]
    held = _held(conn, links, [int(i['row']['IDClsf']) for i in moves])
    moved, left, pairs = {}, {}, []
    for item in moves:                                   # 2. every row that points at a project classification
        old, new, base = int(item['row']['IDClsf']), item['target'], item['target_unit']
        if not held.get(old):
            continue
        pairs.append('%d->%d' % (old, new))
        for schema, table, col in links:
            if table not in held[old]:
                continue
            sets, params = [_q(col) + '=%s'], [new]
            unit_column = columns.get(table.casefold(), {}).get('idunitate') if schema.casefold() == db.casefold() else None
            if unit_column and table in UNIT_TABLES:
                sets.append(_q(unit_column) + '=%s')
                params.append(base)
            full = _q(schema) + '.' + _q(table)
            # IGNORE: a row whose twin already sits on the base classification (unique key) stays, and is counted below.
            n = _exec(conn, 'UPDATE IGNORE %s SET %s WHERE %s=%%s' % (full, ', '.join(sets), _q(col)), tuple(params + [old]))
            if n:
                moved[table] = moved.get(table, 0) + n
            remaining = int(_rows(conn, 'SELECT COUNT(*) AS n FROM %s WHERE %s=%%s' % (full, _q(col)), (old,))[0]['n'])
            if remaining:
                left[table] = left.get(table, 0) + remaining

    units_moved = {}
    for project, base in _single_bases(projects, units_list).items():   # 3. rows of the project unit with no classification
        for table, clsf in _loose_tables(columns):
            n = _exec(conn, 'UPDATE IGNORE %s SET IdUnitate=%%s WHERE %s' % (_q(table), _loose_where(clsf)), (base, project))
            if n:
                units_moved[table] = units_moved.get(table, 0) + n

    stuck = sum(1 for i in items if i['problem'])
    if added or moved or units_moved:
        _journal(conn, 'unitati_proiect_repara', db, 'Clasificatii',
                 ('%d clasificatii adaugate (IDClsf %s). Randuri mutate: %s. Doar unitatea: %s. Ramase pe loc: %s. IDClsf vechi->nou: %s'
                  % (len(added), ', '.join(str(v) for v in added.values()) or '-', _counted(moved), _counted(units_moved),
                     _counted(left), ', '.join(pairs) or '-'))[:60000])
    text = ('Clasificatii adaugate: %d. Randuri mutate pe clasificatia de baza: %s. Randuri fara clasificatie mutate pe unitatea de baza: %s.'
            % (len(added), _counted(moved), _counted(units_moved)))
    if left:
        text += ' Ramase pe clasificatia de proiect, pentru ca exista deja un rand identic pe cea de baza: %s.' % _counted(left)
    if stuck:
        text += ' %d clasificatii nerezolvate (vedeti «Verifica»).' % stuck
    return [_note(db, block, REPAIR_TITLE, text)]
