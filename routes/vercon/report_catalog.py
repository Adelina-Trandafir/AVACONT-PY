"""SLICE-VC26-01. The report registry and online navigation in AVACONT_COMUN."""
import re
from collections import defaultdict

from .nomenclatoare import NomError
from .report_mf import SELECTION_MODES

NODE_TABLE = 'AVACONT_COMUN.VC_SFP'
OPTION_TABLE = 'AVACONT_COMUN.VC_SFP_OPTIUNI'
GESTIUNI = ('MATERIALE', 'ALIMENTE', 'OI', 'MF')
FILTERS = ('category', 'variant', 'supplier', 'receiver', 'document')
KINDS = ('accounts', 'balance', 'consumption', 'consumption_sheet', 'custody_statement',
         'depreciation', 'documents', 'document_summary', 'final', 'final_total', 'food',
         'inventory', 'inventory_total', 'product', 'purchases', 'receipts_summary', 'statement', 'suppliers')
FAMILIES = ('nir', 'storno', 'bc', 'br', 'bp', 'bt', 'bs', 'lista')
FIELDS = {
    'TIP_RAPORT': ('kind', 'TEXT', KINDS),
    'FAMILIE': ('family', 'TEXT', FAMILIES),
    'GRUP_RAPORT': ('group', 'TEXT', ()),
    'GRUP_ARBORE': ('tree_group', 'TEXT', ()),
    'REGISTRU': ('ledger', 'TEXT', ('custody',)),
    'FAMILIE_INTRARI': ('incoming_family', 'TEXT', FAMILIES),
    'GRUPARE': ('grouping', 'LISTA', ()),
    'FILTRE': ('filters', 'LISTA', FILTERS),
    'MOD_SELECTIE': ('selection_mode', 'TEXT', ('liste_la_radacina',)),
    'MOD_SELECTIE_OI_MF': ('mf_selection', 'TEXT', SELECTION_MODES),
    'SELECTIE_INTRARI': ('incoming_selection', 'DA_NU', ()),
    'SELECTIE_IESIRI': ('outgoing_selection', 'DA_NU', ()),
    'INCLUDE_STORNO': ('include_storno', 'DA_NU', ()),
    'INCLUDE_RETURURI': ('include_returns', 'DA_NU', ()),
    'CENTRALIZAT': ('summary', 'DA_NU', ()),
    'DOCUMENT_OBLIGATORIU': ('document_required', 'DA_NU', ()),
    'VARIANTA_OBLIGATORIE': ('variant_required', 'DA_NU', ()),
    'FURNIZOR_OBLIGATORIU': ('supplier_required', 'DA_NU', ()),
    'OPTIUNE_DOCUMENTE': ('document_options', 'DA_NU', ()),
    'OPTIUNE_PRIMITORI': ('receiver_options', 'DA_NU', ()),
    'FILTRE_IESIRI': ('outgoing_filters', 'DA_NU', ()),
}
EXTRA = {
    'GESTIUNI': ('LISTA', GESTIUNI),
    'ETICHETA_RAPORT': ('TEXT', ()),
    'INCLUS_IN_CATALOG': ('DA_NU', ()),
    'ORDINE_CATALOG': ('NUMAR', ()),
}
OPTION_FORMATS = {**{key: (field[1], field[2]) for key, field in FIELDS.items()}, **EXTRA}
VALUE_TYPES = ('TEXT', 'DA_NU', 'LISTA', 'NUMAR')
CODE = re.compile(r'[A-Z0-9_]{1,80}\Z')
REPORT_CODE = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9_ -]{0,79}\Z')


def bad_config(p_message):
    return NomError('REPORT_CATALOG_CONFIG', p_message, 422)


def read(p_cursor, *, p_lock=False):
    """Use one snapshot for the tree and its options. The editor also locks both tables."""
    try:
        p_cursor.execute(f'''
            SELECT n.COD_NOD AS code, n.COD_PARINTE AS parent, n.DENUMIRE AS label,
                   n.ORDINE AS sort_order, n.ARE_COPII AS has_children, n.COD_RAPORT AS report,
                   n.VIZIBIL AS visible, o.CHEIE_OPTIUNE AS option_key,
                   o.TIP_VALOARE AS option_type, o.VALOARE AS option_value
            FROM {NODE_TABLE} AS n
            LEFT JOIN {OPTION_TABLE} AS o ON o.COD_NOD=n.COD_NOD
            ORDER BY n.COD_NOD, o.CHEIE_OPTIUNE''' + (' FOR UPDATE' if p_lock else ''))
        rows = p_cursor.fetchall()
    except Exception as error:
        if getattr(error, 'errno', None) != 1146:
            raise
        raise NomError('REPORT_CATALOG_MISSING',
                       'Catalogul de rapoarte lipsește. Executați scriptul SQL VC26_01.', 503) from None
    if not rows:
        raise NomError('REPORT_CATALOG_EMPTY', 'Catalogul de rapoarte este gol. Încărcați datele inițiale VC26_01.', 503)
    nodes = {}
    for row in rows:
        code = row['code']
        if code not in nodes:
            nodes[code] = {
                'code': code, 'parent': row['parent'], 'label': row['label'], 'order': row['sort_order'],
                'has_children': bool(row['has_children']), 'report': row['report'], 'visible': bool(row['visible']),
                'options': [],
            }
        if row['option_key'] is not None:
            nodes[code]['options'].append({'key': row['option_key'], 'type': row['option_type'], 'value': row['option_value']})
    return nodes


def option_value(p_option):
    key, kind, value = p_option['key'], p_option['type'], p_option['value'].strip()
    expected, choices = OPTION_FORMATS.get(key, (kind, ()))
    if kind != expected:
        raise bad_config(f'Opțiunea {key} folosește tipul {expected}.')
    if kind == 'LISTA':
        parsed = [part.strip() for part in value.split(',') if part.strip()]
        if not choices or all(part in choices for part in parsed):
            return parsed
    elif kind == 'DA_NU':
        if value.casefold() in ('0', '1', 'da', 'nu'):
            return value.casefold() in ('1', 'da')
    elif kind == 'NUMAR':
        if re.fullmatch(r'[+-]?[0-9]{1,9}', value):
            return int(value)
    elif kind == 'TEXT' and (not choices or value in choices):
        return value
    raise bad_config(f'Valoare invalidă pentru opțiunea {key}.')


def node_options(p_node):
    return {option['key']: option_value(option) for option in p_node['options']}


def report_spec(p_node, p_options, p_types):
    spec = {field[0]: p_options[key] for key, field in FIELDS.items() if key in p_options}
    if 'kind' not in spec or 'filters' not in spec or not p_options.get('GESTIUNI'):
        raise bad_config(f"Raportul {p_node['code']} are nevoie de TIP_RAPORT, FILTRE și GESTIUNI.")
    if spec['kind'] in ('documents', 'document_summary', 'food') and 'family' not in spec:
        raise bad_config(f"Completați FAMILIE pentru raportul {p_node['code']}.")
    if spec.get('selection_mode') == 'liste_la_radacina' and (
            spec['kind'] != 'food' or spec['filters'] != ['document']):
        raise bad_config(f"Selecția listelor la rădăcină cere tipul food și filtrul document ({p_node['code']}).")
    spec.setdefault('group', 'Magazie')
    spec.setdefault('mf_selection', None)
    return {**spec, 'id': p_node['report'], 'label': p_options.get('ETICHETA_RAPORT') or p_node['label'], 'types': p_types}


def definitions(p_nodes):
    options = {code: node_options(node) for code, node in p_nodes.items()}
    types_by_id = defaultdict(set)
    for code, node in p_nodes.items():
        if node['report']:
            types_by_id[node['report'].casefold()].update(options[code].get('GESTIUNI', ()))
    specs = {}
    for code, node in p_nodes.items():
        if node['report']:
            allowed = types_by_id[node['report'].casefold()]
            specs[code] = report_spec(node, options[code], [kind for kind in GESTIUNI if kind in allowed])
    return options, specs


def spec_of(p_nodes, p_name, p_gest_type=None):
    matching = [node for node in p_nodes.values() if (node['report'] or '').casefold() == str(p_name).casefold()]
    if not matching:
        raise NomError('REPORT_UNKNOWN', 'Raportul nu există în catalog.', 404)
    options = [(node, node_options(node)) for node in matching]
    types = {kind for _, properties in options for kind in properties.get('GESTIUNI', ())}
    candidates = [(node, properties) for node, properties in options
                  if p_gest_type is None or p_gest_type in properties.get('GESTIUNI', ())]
    if not candidates:
        raise NomError('FORM_NOT_AVAILABLE', 'Raportul nu este disponibil pentru acest tip de gestiune.', 403)
    if p_gest_type is not None and len(candidates) > 1:
        raise bad_config(f'Raportul {p_name} are mai multe definiții pentru gestiunea {p_gest_type}.')
    node, properties = min(candidates, key=lambda p_entry: (
        not any(kind in ('MATERIALE', 'ALIMENTE') for kind in p_entry[1].get('GESTIUNI', ())),
        p_entry[1].get('ORDINE_CATALOG', 0), p_entry[0]['label']))
    return report_spec(node, properties, [kind for kind in GESTIUNI if kind in types])


def catalog(p_nodes, p_gest_type, *, p_online=False):
    options, specs = definitions(p_nodes)
    ordered = sorted(specs, key=lambda p_code: options[p_code].get('ORDINE_CATALOG', 0))
    return [specs[code] for code in ordered if p_gest_type in options[code]['GESTIUNI']
            and (options[code].get('INCLUS_IN_CATALOG', True) or p_online and p_nodes[code]['visible'])]


def tree(p_nodes, p_gest_type):
    children = defaultdict(list)
    for code, node in p_nodes.items():
        if node['visible'] and p_gest_type in node_options(node).get('GESTIUNI', GESTIUNI):
            children[node['parent']].append(code)

    def visit(p_parent):
        result = []
        for code in children[p_parent]:
            node = p_nodes[code]
            label = node['label']
            item = {'label': label, 'sortType': 'number', 'sortValue': node['order'],
                    'sortThen': [{'type': 'text', 'value': label}]}
            if node['has_children']:
                descendants = visit(code)
                if descendants:
                    result.append({**item, 'id': f'reports:{code}', 'children': descendants})
            elif node['report']:
                result.append({**item, 'id': f"doc:{node['report']}"})
        return result

    return visit(None)
