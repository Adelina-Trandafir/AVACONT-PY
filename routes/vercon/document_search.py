"""SLICE-VC08-27: search in the saved documents, by supplier / receiver name or by the name of a product on them.

A document matches when ONE of those names holds every typed word; case and diacritics do not count. The page keeps in
its tree only the documents found here. Read only.
"""
import unicodedata

from flask import request

from . import oi, receipt_tree
from .documents import _all, _name_join, _scope
from .nomenclatoare import NomError

FAMILIES = ('nir', 'bc', 'bp', 'bt')
_MIN_CHARS = 2   # spaces do not count; the page applies the same rule
_MAX_CHARS = 100


def fold(value):
    """The form in which the typed words and the stored names are compared."""
    text = unicodedata.normalize('NFKD', str(value or '').casefold())
    return ''.join(ch for ch in text if not unicodedata.combining(ch))


def words_of(query):
    words = fold(query).split()
    if len(''.join(words)) < _MIN_CHARS or len(query) > _MAX_CHARS:
        raise NomError('INVALID', 'Scrieți între %d și %d de caractere pentru căutare.' % (_MIN_CHARS, _MAX_CHARS), 422)
    return words


def matching(rows, words, keys=('name',)):
    """The ids of the documents having one name, among the columns `keys`, that holds every word."""
    found = set()
    for row in rows:
        if row['id'] not in found and any(all(word in name for word in words)
                                          for name in (fold(row[key]) for key in keys)):
            found.add(row['id'])
    return found


def _receipts(cursor, ctx, words):
    parties = _all(cursor, 'SELECT n.IdIntrare AS id, ' + receipt_tree._PARTY + ' AS name ' + receipt_tree._FROM, _scope(ctx))
    products = _all(cursor, 'SELECT DISTINCT i.IdIntrare AS id, pr.DenumireP AS name FROM VC_Intrari i ' + _name_join('i') +
                    ' WHERE i.SubunitId=%s AND i.GestiuneId=%s AND i.ExercitiuId=%s', _scope(ctx))
    # The first query alone says which receipts are in the tree (no storno, no annulled one).
    return (matching(parties, words) | matching(products, words)) & {row['id'] for row in parties}


def _consumption(cursor, ctx, words):
    where = ' WHERE h.SubunitId=%s AND h.GestiuneId=%s AND h.ExercitiuId=%s AND COALESCE(h.Retur,0)=0 AND h.Anulat=0'
    receivers = _all(cursor, 'SELECT h.IdBonConsum AS id, c.Denumire AS name FROM VC_Iesiri_H h LEFT JOIN VC_Clienti c '
                     'ON c.SubunitId=h.SubunitId AND c.GestiuneId=h.GestiuneId AND c.IDC=h.IDC' + where, _scope(ctx))
    products = _all(cursor, 'SELECT DISTINCT x.IdBonConsum AS id, pr.DenumireP AS name FROM VC_Iesiri x ' + _name_join('x') +
                    ' WHERE x.SubunitId=%s AND x.GestiuneId=%s AND x.ExercitiuId=%s', _scope(ctx))
    return (matching(receivers, words) | matching(products, words)) & {row['id'] for row in receivers}


def _custody(cursor, ctx, family, words):
    """BP / BT: there is no header table, every line carries its document id and its holders."""
    spec = oi.SPEC[family]
    old = 'old' in spec
    sql = ('SELECT DISTINCT t.{k} AS id, pr.DenumireP AS name, c.Denumire AS holder, {old} AS giver FROM {tb} t ' + _name_join('t') +
           ' LEFT JOIN VC_Clienti c ON c.SubunitId=t.SubunitId AND c.GestiuneId=t.GestiuneId AND c.IDC=t.{h}{oj} '
           'WHERE t.SubunitId=%s AND t.GestiuneId=%s AND t.ExercitiuId=%s AND t.{k} IS NOT NULL AND t.{k}<>0 AND t.Anulat=0').format(
        k=spec['key'], h=spec['holder'], tb=spec['table'], old='co.Denumire' if old else 'NULL',
        oj=' LEFT JOIN VC_Clienti co ON co.SubunitId=t.SubunitId AND co.GestiuneId=t.GestiuneId AND co.IDC=t.IDC_OLD' if old else '')
    return matching(_all(cursor, sql, _scope(ctx)), words, ('name', 'holder', 'giver'))


def register(bp, guard, scoped, session, build, need):
    @bp.get('/api/vercon/doc/<family>/search')
    @guard('read')
    def document_search(family):
        if family not in FAMILIES:
            raise NomError('NOT_FOUND', 'Căutarea nu este disponibilă pentru acest fel de document.', 404)
        need(family)
        vctx = scoped('read')
        words = words_of(request.args.get('q', ''))
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, family, False)
            if family == 'nir':
                # The page loads the receipt tree branch by branch, so it gets the found receipts themselves.
                return {'documents': receipt_tree.documents(cursor, ctx, ids=sorted(_receipts(cursor, ctx, words)))}
            if family == 'bc':
                return {'ids': sorted(_consumption(cursor, ctx, words))}
            return {'ids': sorted(_custody(cursor, ctx, family, words))}
