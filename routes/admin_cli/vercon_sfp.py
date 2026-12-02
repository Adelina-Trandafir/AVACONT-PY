"""KBotAdmin editor for the shared VERCON report catalog (SLICE-VC26-01)."""
import base64
from contextlib import closing
import hashlib
import json
import os
import re
import stat

from routes.schema_sync.schema_common import connect
from routes.vercon import report_catalog as sfp
from routes.vercon.nomenclatoare import NomError
from routes.vercon.report_store import layout_slug
from .admin_common import AdminError


def version(p_nodes):
    payload = json.dumps(p_nodes, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def snapshot(p_nodes):
    return {'version': version(p_nodes), 'nodes': list(p_nodes.values()),
            'value_types': sfp.VALUE_TYPES, 'option_formats': sfp.OPTION_FORMATS}


def read(p_args):
    try:
        with closing(connect()) as conn, closing(conn.cursor(dictionary=True)) as cursor:
            return snapshot(sfp.read(cursor))
    except NomError as error:
        raise AdminError(str(error)) from error


def uploaded_payload(p_path):
    if not re.fullmatch(r'/tmp/kbot-vercon-sfp-[0-9a-f]{32}\.json', p_path):
        raise AdminError('Calea fișierului temporar al catalogului nu este validă.')
    try:
        with os.fdopen(os.open(p_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise AdminError('Fișierul temporar al catalogului nu este valid.')
            os.unlink(p_path)
            data = stream.read(2000001) if info.st_size <= 2000000 else b''
    except OSError as error:
        raise AdminError('Fișierul temporar al catalogului nu a putut fi citit.') from error
    if not data or len(data) > 2000000:
        raise AdminError('Lotul catalogului este gol sau depășește 2 MB.')
    return data


def changes(p_args):
    try:
        if p_args.payload_file:
            data = uploaded_payload(p_args.payload_file)
        else:
            if len(p_args.payload) > 100000:
                raise ValueError()
            data = base64.b64decode(p_args.payload, validate=True)
        edits = json.loads(data.decode('utf-8'))
        if not isinstance(edits, list) or not edits or len(edits) > 1000:
            raise ValueError()
    except (ValueError, UnicodeError) as error:
        raise AdminError('Modificările trimise nu sunt valide.') from error
    result = {}
    for edit in edits:
        if not isinstance(edit, dict):
            raise AdminError('Format de nod invalid.')
        code = str(edit.get('code') or '').strip().upper()
        parent = str(edit.get('parent') or '').strip().upper() or None
        label = str(edit.get('label') or '').strip()
        report = str(edit.get('report') or '').strip() or None
        order, visible, has_children = edit.get('order'), edit.get('visible'), edit.get('has_children')
        if not sfp.CODE.fullmatch(code) or code in result:
            raise AdminError(f'Cod de nod invalid sau repetat: {code}.')
        if parent is not None and not sfp.CODE.fullmatch(parent):
            raise AdminError(f'Cod părinte invalid pentru {code}.')
        if not label or len(label) > 200 or report and not sfp.REPORT_CODE.fullmatch(report):
            raise AdminError(f'Denumire sau cod de raport invalid pentru {code}.')
        if type(order) is not int or not -(2 ** 31) <= order < 2 ** 31:
            raise AdminError(f'Ordine invalidă pentru {code}.')
        if type(visible) is not bool or type(has_children) is not bool:
            raise AdminError(f'Vizibilitatea sau tipul de nod este invalid pentru {code}.')
        options = edit.get('options')
        if not isinstance(options, list) or len(options) > 150:
            raise AdminError(f'Lista de opțiuni este invalidă pentru {code}.')
        by_key = {}
        for option in options:
            key = str(option.get('key') or '').strip().upper() if isinstance(option, dict) else ''
            if not sfp.CODE.fullmatch(key) or key in by_key:
                raise AdminError(f'Cheie de opțiune invalidă sau repetată la {code}: {key}.')
            kind, value = option.get('type'), option.get('value')
            if kind not in sfp.VALUE_TYPES or not isinstance(value, str) or len(value) > 4000:
                raise AdminError(f'Tip sau valoare invalidă pentru {code} / {key}.')
            row = {'key': key, 'type': kind, 'value': value.strip()}
            parsed = sfp.option_value(row)
            if kind == 'DA_NU':
                row['value'] = '1' if parsed else '0'
            by_key[key] = row
        result[code] = {'code': code, 'parent': parent, 'label': label, 'order': order,
                        'has_children': has_children, 'report': report, 'visible': visible,
                        'options': [by_key[key] for key in sorted(by_key)]}
    return result


def validate(p_nodes):
    options, _ = sfp.definitions(p_nodes)
    identities, file_names, depths = {}, {}, {}
    for code, node in p_nodes.items():
        seen = {code}
        parent = node['parent']
        while parent is not None:
            if parent not in p_nodes or parent in seen or len(seen) > 50:
                raise AdminError(f'Părintele nodului {code} lipsește sau formează o ierarhie invalidă.')
            seen.add(parent)
            parent = p_nodes[parent]['parent']
        depths[code] = len(seen)
        report = node['report']
        if report:
            for kind in options[code]['GESTIUNI']:
                identity = (report.casefold(), kind)
                if identity in identities:
                    raise AdminError(f'Raportul {report} este configurat de mai multe ori pentru {kind}.')
                identities[identity] = code
            slug = layout_slug(report)
            saved = file_names.setdefault(slug, report)
            if saved != report and {saved.casefold(), report.casefold()} != {'nir', 'nir_storno'}:
                raise AdminError(f'Rapoartele {saved} și {report} ar folosi aceeași machetă.')
    return depths


def write_node(p_cursor, p_before, p_node):
    code = p_node['code']
    p_cursor.execute(f'''
        INSERT INTO {sfp.NODE_TABLE}
            (COD_NOD, COD_PARINTE, DENUMIRE, ORDINE, ARE_COPII, COD_RAPORT, VIZIBIL)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE COD_PARINTE=VALUES(COD_PARINTE), DENUMIRE=VALUES(DENUMIRE),
            ORDINE=VALUES(ORDINE), ARE_COPII=VALUES(ARE_COPII),
            COD_RAPORT=VALUES(COD_RAPORT), VIZIBIL=VALUES(VIZIBIL)''',
        (code, p_node['parent'], p_node['label'], p_node['order'], p_node['has_children'], p_node['report'], p_node['visible']))
    old = {item['key']: item for item in p_before.get('options', ())}
    new = {item['key']: item for item in p_node['options']}
    if old.keys() - new.keys():
        p_cursor.executemany(f'DELETE FROM {sfp.OPTION_TABLE} WHERE COD_NOD=%s AND CHEIE_OPTIUNE=%s',
                             [(code, key) for key in sorted(old.keys() - new.keys())])
    modified = [item for key, item in new.items() if old.get(key) != item]
    if modified:
        p_cursor.executemany(f'''
            INSERT INTO {sfp.OPTION_TABLE} (COD_NOD, CHEIE_OPTIUNE, TIP_VALOARE, VALOARE)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE TIP_VALOARE=VALUES(TIP_VALOARE), VALOARE=VALUES(VALOARE)''',
            [(code, item['key'], item['type'], item['value']) for item in modified])


def save(p_args):
    try:
        edited = changes(p_args)
        with closing(connect()) as conn, closing(conn.cursor(dictionary=True)) as cursor:
            conn.start_transaction()
            try:
                before = sfp.read(cursor, p_lock=True)
                pending = {key: value for key, value in edited.items() if before.get(key) != value}
                if pending and version(before) != p_args.version:
                    raise AdminError('Catalogul a fost modificat între timp. Recitiți catalogul înainte de salvare.')
                depths = validate({**before, **pending})
                for code in sorted(pending, key=lambda p_code: (depths[p_code], p_code)):
                    write_node(cursor, before.get(code, {}), pending[code])
                result = snapshot(sfp.read(cursor))
                conn.commit()
                return result
            except Exception:
                conn.rollback()
                raise
    except NomError as error:
        raise AdminError(str(error)) from error


def register(p_sub):
    command = p_sub.add_parser('vercon-sfp-get')
    command.set_defaults(fn=read)
    command = p_sub.add_parser('vercon-sfp-save')
    command.add_argument('--version', required=True)
    payload = command.add_mutually_exclusive_group(required=True)
    payload.add_argument('--payload')
    payload.add_argument('--payload-file')
    command.set_defaults(fn=save)
