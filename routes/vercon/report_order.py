"""Typed sort metadata for labels that contain both document numbers and dates."""


def document_order(day, number, p_identity=None):
    day = day.date() if hasattr(day, 'hour') else day
    value = day.isoformat() if hasattr(day, 'isoformat') else str(day) if day is not None else None
    order = [{'type': 'number', 'value': number}]
    if p_identity is not None:
        order.append({'type': 'number', 'value': p_identity})
    return {'sortType': 'date', 'sortValue': value,
            'sortDirection': 'desc', 'sortThen': order}
