# utils/unitati_proiect.py
"""
Project units (slice AV24-01; since SLICE-0133-05 the mark is `TZ_Subunitati.Proiect`).

A project unit has no classifications of its own as far as K-BOT is concerned: they are not offered, not shown and not
matched; the classification of the unit that is NOT a project, on the same sector+source, is the one used. The rows of
`Clasificatii` of a project stay in the table (their old budgets and corrections hang on them), only unused.

Not covered on purpose: the routes that bring data from Access (their rows are matched by the Access id, which belongs to
the unit it came from); KBotAdmin then moves those rows (routes/admin_cli/unitati_proiect.py). Partners are not
classifications and are left per unit.
"""


def not_project(unit_column: str) -> str:
    """
    SQL condition: the unit named by `unit_column` is not a project. A NULL unit passes.

    `unit_column` must be qualified (`C.IdUnitate`, `Clasificatii.IdUnitate`): written bare it would name the column of
    the sub-query itself and the condition would no longer look at the outer row.
    """
    if "." not in unit_column:
        raise ValueError(f"Coloana unitatii trebuie calificata: {unit_column!r}")
    return f"NOT EXISTS (SELECT 1 FROM TZ_Subunitati PU WHERE PU.IdUnitateAccess = {unit_column} AND PU.Proiect = 1)"
