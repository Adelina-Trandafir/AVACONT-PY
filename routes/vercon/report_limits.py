"""Size limit of the ticked report selections (ids and composite selection items)."""
from .nomenclatoare import NomError


# A whole warehouse ticked account by account easily passes 1000 price variants.
# The request body is still capped by the web framework (500 kB of form data).
SELECTION_LIMIT = 20000


def split(raw):
    """Comma-separated selection -> items; a clear refusal above the limit."""
    items = raw.split(',')
    if len(items) > SELECTION_LIMIT:
        raise NomError('REPORT_FILTER', 'Sunt bifate %d poziții, iar limita este %d. Bifați «Selectează TOATE» '
                       'sau mai puține poziții.' % (len(items), SELECTION_LIMIT), 422)
    return items
