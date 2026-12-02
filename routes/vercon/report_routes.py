"""Report catalog, filters, snapshots and exact exports for all VERCON types."""
from decimal import Decimal
from utils import vercon_suppliers as fiscal_suppliers
from flask import Response, current_app, g, request
from . import report_catalog, report_data, report_output, report_service, report_excel, report_period, report_selection, protocol, stock
from .nomenclatoare import NomError
from . import report_identity
from . import report_balance
from . import report_mf
from . import report_receipt_dates
from . import report_purchase_order
from .stock_routes import optional_id


def selected_ids(key):
    raw = request.values.get(key + '_ids')
    if raw is None:
        return None
    try:
        parts = raw.split(',')
        if not 1 <= len(parts) <= 1000:
            raise ValueError()
        if key == 'supplier':
            values = list(dict.fromkeys(fiscal_suppliers.code(part) for part in parts))
            if any(not value or len(value) > 50 for value in values):
                raise ValueError()
            return values
        if any(not part.isdecimal() for part in parts):
            raise ValueError()
        values = list(dict.fromkeys(int(part) for part in parts))
        if any(value <= 0 for value in values):
            raise ValueError()
        return values
    except (ValueError, TypeError):
        raise NomError('INVALID', 'Selecția %s este invalidă.' % key, 422) from None


def selected_receipts():
    raw = request.values.get('receipt_selection')
    if raw is None:
        return None
    try:
        items = raw.split(',')
        if not 1 <= len(items) <= 1000:
            raise ValueError()
        chosen = set()
        for item in items:
            parts = item.split(':')
            if len(parts) != 4 or parts[0] not in ('receipt-product', 'receipt-document-product'):
                raise ValueError()
            values = []
            for index, value in enumerate(parts[1:]):
                if value == 'none' and (index == 0 or index == 1 and parts[0] == 'receipt-product'):
                    values.append(None)
                elif index == 0 and fiscal_suppliers.code(value) == value and 0 < len(value) <= 50:
                    values.append(value)
                elif index > 0 and value.isdecimal() and int(value) > 0:
                    values.append(int(value))
                else:
                    raise ValueError()
            chosen.add((parts[0], *values))
        return chosen
    except (ValueError, TypeError):
        raise NomError('INVALID', 'Selecția produselor de la furnizori este invalidă.', 422) from None


def selected_outgoing():
    raw = request.values.get('outgoing_selection')
    if raw is None:
        return None
    try:
        items = raw.split(',')
        if not 1 <= len(items) <= 1000:
            raise ValueError()
        chosen = set()
        for item in items:
            parts = item.split(':')
            if len(parts) != 5 or parts[0] != 'outgoing-item' or parts[1] not in ('account', 'receiver', 'all'):
                raise ValueError()
            scope, scope_id, document, product = parts[1:]
            if scope_id != 'none' and (not scope_id.isdecimal() or int(scope_id) <= 0):
                raise ValueError()
            if scope == 'all' and scope_id != 'none':
                raise ValueError()
            if not document.isdecimal() or int(document) <= 0:
                raise ValueError()
            if product != 'all' and (not product.isdecimal() or int(product) <= 0):
                raise ValueError()
            chosen.add((scope, None if scope_id == 'none' else int(scope_id), int(document), None if product == 'all' else int(product)))
        return chosen
    except (ValueError, TypeError):
        raise NomError('INVALID', 'Selecția bonurilor este invalidă.', 422) from None


def register(bp, guard, scoped, session, build):
    def selection():
        request_values = request.values
        params = {'start': protocol.to_date(request_values.get('start'), 'De la'),
                  'end': protocol.to_date(request_values.get('end'), 'Până la')}
        if params['start'] > params['end']:
            raise NomError('REPORT_PERIOD', 'Data de început trebuie să fie înaintea datei de sfârșit.', 422)
        params['receipt_selection'] = selected_receipts()
        params['outgoing_selection'] = selected_outgoing()
        params['mf_selection'] = report_mf.parse_selection(request_values.get('mf_selection'))
        for key in ('document', 'variant', 'category', 'supplier', 'receiver'):
            params[key] = optional_id(key, request_values)
            ids = selected_ids(key)
            if ids is not None:
                if params[key] is not None:
                    raise NomError('REPORT_FILTER', 'Folosiți o singură formă de selecție pentru ' + key + '.', 422)
                if len(ids) == 1:
                    params[key] = ids[0]
                else:
                    params[key + '_ids'] = ids
        for key in ('show_without_movements', 'page_break_accounts', 'group_by_receivers'):
            value = request_values.get(key, '0')
            if value not in ('0', '1'):
                raise NomError('REPORT_OPTION', 'Opțiunea de afișare este invalidă: ' + key + '.', 422)
            params[key] = value == '1'
        return params

    def owner(ctx):
        return (g.portal['email'], g.portal['db_name'], ctx['subunit'], ctx['gestiune'], ctx['exercitiu'])

    def cache():
        return current_app.extensions.setdefault('vercon_report_snapshots', report_service.Snapshots())

    @bp.get('/api/vercon/reports/identity')
    @guard('read')
    def identity():
        # Local printouts of an already loaded document need only its read right.
        vctx = scoped('read')
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
            return {**report_identity.read(cursor, g.portal['db_name'], ctx),
                    'gestiune_name': vctx['gestiune'].get('name', '')}

    @bp.get('/api/vercon/reports/catalog')
    @guard('raport')
    def catalog():
        vctx = scoped('raport')
        gest_type = vctx['gestiune']['type']
        online = request.args.get('presentation') == 'sfp'
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
            period = report_period.catalog_period(cursor, ctx)
            catalog_nodes = report_catalog.read(cursor)
        result = {'reports': report_catalog.catalog(catalog_nodes, gest_type, p_online=online), **period}
        if online:
            result['tree'] = report_catalog.tree(catalog_nodes, gest_type)
        return result

    @bp.get('/api/vercon/reports/<name>/selection')
    @guard('raport')
    def lookups(name):
        vctx = scoped('raport')
        params = selection()
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
            spec = report_catalog.spec_of(report_catalog.read(cursor), name, ctx['type'])
            source = report_data.Source(cursor, g.portal['db_name'], ctx, params)
            branch = request.args.get('branch')
            if branch is not None or spec.get('mf_selection'):
                return report_selection.selection_branch(source, spec, branch or 'root', recursive=request.args.get('recursive') == '1',
                                                         documents=request.args.get('selection_mode') == 'documents',
                                                         receivers=request.args.get('selection_mode') == 'receivers',
                                                         p_online=request.args.get('presentation') == 'sfp')
            variants = list(source.metadata().values())
            categories = {r['category']: r['account'] for r in variants}
            documents, suppliers, receivers = {}, {}, {}
            if spec['kind'] == 'food':
                for row in source.rows('food_history'):
                    if params['start'] <= stock.day_of(row['date']) <= params['end']:
                        documents[row['IdLista']] = f"{row['NumarLA']} / {row['date']}"
            else:
                custody = spec.get('ledger') == 'custody'
                oi_document = spec.get('family') in ('bp', 'bt', 'bs')
                query = 'oi_documents' if custody or oi_document else 'consumption' if spec.get('family') in ('bc', 'br') or spec['kind'].startswith('consumption') else 'receipts'
                if custody or oi_document:
                    categories = {r['category']: r['account'] for r in source.rows('oi_accounts')}
                    receivers = {r['receiver']: r['party'] for r in source.rows('oi_holders')}
                family = spec.get('family') or spec.get('incoming_family')
                for row in source.rows(query):
                    if row['annulled'] or family and row['family'] != family:
                        continue
                    if row.get('supplier') is not None:
                        suppliers[row['supplier']] = row['party'] or str(row['supplier'])
                    if row.get('receiver') is not None:
                        receivers[row['receiver']] = row['party'] or str(row['receiver'])
                    day = row['date']
                    if day is not None and params['start'] <= stock.day_of(day) <= params['end']:
                        documents[row['document']] = f"{row['family'].upper()} {row['number']} / {day} / {row.get('party') or ''}"
        def options(items):
            return [{'id': key, 'label': value} for key, value in items.items() if key is not None]
        return {'variants': [{'id': r['variant'], 'product': r['product'], 'category': r['category'], 'account': r['account'],
                             'name': r['name'], 'um': r['um'],
                             'label': (r['name'] or '') + ' · ' + str(r['code'] or r['variant']),
                             'variant_label': str(r['code'] or r['variant']) + ' / ' + (stock.quantity_text(Decimal(r['price']), ctx['scale']) if r['price'] is not None else '—') + ' lei'} for r in variants],
                'categories': options(categories), 'suppliers': options(suppliers), 'receivers': options(receivers),
                'documents': options(documents), 'spec': spec,
                'account_filter': bool(spec.get('ledger') == 'custody' or spec.get('family') in ('bp', 'bt', 'bs'))}

    @bp.route('/api/vercon/reports/<name>/generate', methods=['GET', 'POST'])
    @guard('raport')
    def generate(name):
        vctx = scoped('raport')
        params = selection()
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
            model = report_service.build(cursor, g.portal['db_name'], ctx, name, params, vctx['gestiune'].get('name', ''))
        return {**model, 'snapshot': cache().put(owner(ctx), model)}

    @bp.delete('/api/vercon/reports/export/<token>')
    @guard('raport')
    def release(token):
        # The viewer was closed: the saved model is not needed any more, so nothing stays on the disk.
        vctx = scoped('raport')
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
        cache().release(owner(ctx), token)
        return Response(status=204)

    @bp.get('/api/vercon/reports/export/<token>/<format_name>')
    @guard('raport')
    def export(token, format_name):
        if format_name not in ('pdf', 'xlsx'):
            raise NomError('REPORT_FORMAT', 'Format de export necunoscut.', 404)
        vctx = scoped('raport')
        with session(False) as cursor:
            ctx, _ = build(cursor, vctx, None, False)
            model = cache().get(owner(ctx), token)
            if model.get('letterhead_version') != report_identity.VERSION:
                raise NomError('REPORT_EXPIRED', 'Generați din nou raportul pentru antetul actualizat.', 409)
            spec = report_catalog.spec_of(report_catalog.read(cursor), model['report_name'], ctx['type'])
            if spec['id'] == report_purchase_order.REPORT_ID:
                form = model['layout'].get('form') == report_purchase_order.FORM
                if form != report_purchase_order.active(spec):
                    raise NomError('REPORT_EXPIRED', 'Generați din nou nota de comandă pentru macheta curentă.', 409)
            if (({'ledger', 'receipts'} & set(model.get('versions', {}).get('queries', {}))
                 or spec['kind'] == 'depreciation')
                    and model.get('receipt_stock_date_version') != report_receipt_dates.VERSION):
                raise NomError('REPORT_EXPIRED', 'Generați din nou raportul pentru calculul după data NIR-ului.', 409)
            if (spec.get('ledger') != 'custody' and spec['kind'] in ('balance', 'product', 'accounts')
                    and model.get('warehouse_balance_version') != report_balance.VERSION):
                raise NomError('REPORT_EXPIRED', 'Generați din nou raportul pentru rulajele actualizate ale balanței.', 409)
            widths = report_excel.read_widths(cursor, model) if format_name == 'xlsx' else None
        try:
            preview = format_name == 'pdf' and request.args.get('preview') == '1'
            data = report_output.pdf(model, preview=preview) if format_name == 'pdf' else report_output.xlsx(model, widths)
        except ImportError as error:
            raise NomError('REPORT_DEPENDENCY', 'Exportul necesită dependențele din requirements-reporting.txt pe server.', 503) from error
        mime = 'application/pdf' if format_name == 'pdf' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        filename = ''.join(c if c.isalnum() or c in '_-.' else '_' for c in model['filename']) + '.' + format_name
        return Response(data, mimetype=mime, headers={'Content-Disposition': f'attachment; filename="{filename}"'})
