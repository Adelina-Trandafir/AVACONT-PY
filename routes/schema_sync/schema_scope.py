"""
schema_scope.py -- limit a schema comparison to the tables a query touched.

SLICE-ME21-01. The full comparison reads every table of AVACONT_SURSA and of
every target (about 200 tables, four information_schema queries each) and
checks the data under every key it is about to create. When one query on
AVACONT_SURSA touched eight objects, almost all of that work was spent on
tables the query never saw.

`--tables A,B,C` on schema_sync.py asks for the comparison of just those
tables. This module works out WHICH tables that really means, and cuts the
source down to them; nothing else of the comparison changes.

THE SCOPE IS NOT JUST THE NAMES GIVEN. The comparison reasons across keys:

  * a key's other end must exist in the schema being compared, or the key is
    reported as pointing at a table that does not exist;
  * a charset repair on a column is blocked by every key that touches the
    column, on either side, so those keys must be seen to be dropped and
    put back.

So the scope is the tables asked for, plus the tables their keys point at,
plus the tables whose keys point at them (one step each way, read from the
SOURCE). What this cannot see is a key that exists only in a target (the
source does not have it) and points at a table in scope: such a key is not
part of the scope, so a charset repair under it is not unblocked and fails at
execution with errno 1832 / 1833, which the run records. That is the price of
not reading the whole target; the full sync still catches it.
"""

from .schema_common import SOURCE_DB, SchemaSyncError
from .schema_introspect import Schema


def parse_tables(spec: str) -> list:
    """The comma separated names of `--tables`, in order, without repeats."""
    names = []
    for part in (spec or "").split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    if not names:
        raise SchemaSyncError("Lista de tabele este goală.")
    return names


def _points_into_source(ref_schema) -> bool:
    """True for a key whose other end is a table of the schema being compared."""
    return (ref_schema or "").lower() == SOURCE_DB.lower()


def resolve_scope(source: Schema, requested: list) -> list:
    """The tables to compare: those asked for plus the ones their keys tie them to.

    A name is matched to the source's own spelling when it differs only by
    case; a name the source does not have is kept as given (a table the query
    dropped exists only in the targets, and that is a real difference to find).
    """
    by_lower = {name.lower(): name for name in source.tables}
    asked = []
    for name in requested:
        actual = name if name in source.tables else by_lower.get(name.lower(), name)
        if actual not in asked:
            asked.append(actual)

    scope = set(asked)
    for name in asked:
        table = source.tables.get(name)
        if table is None:
            continue
        for fk in table.foreign_keys.values():
            if _points_into_source(fk.ref_schema) and fk.ref_table in source.tables:
                scope.add(fk.ref_table)

    wanted = set(asked)
    for table in source.tables.values():
        for fk in table.foreign_keys.values():
            if _points_into_source(fk.ref_schema) and fk.ref_table in wanted:
                scope.add(table.name)

    return sorted(scope)


def subset(schema: Schema, names) -> Schema:
    """The same schema, seen through the named tables only (the Table objects are shared, not copied)."""
    keep = set(names)
    return Schema(name=schema.name,
                  tables={name: table for name, table in schema.tables.items() if name in keep},
                  exists=schema.exists)
