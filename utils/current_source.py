# utils/current_source.py
"""
The one place of the server that says what a sector-source brings with it (SLICE-0133-01,
docs/PLANS/PLAN_SUBUNITATE_SURSA.md): a subunit decides the source, and the source of the subunit decides the program.

Operator rule (08.12.2026): every sector 01 source has program 0000002510, every other one 0000000000.
"""

PROGRAM_SECTOR_01 = "0000002510"
PROGRAM_OTHER_SECTORS = "0000000000"

# The units of a database, in the shape the per-unit queries need them (SLICE-0133-05: TZ_Subunitati replaced the table
# `Unitati`). IdUnitate is the number the classifications, partners and documents carry: TZ_Subunitati.IdUnitateAccess.
# A derived table: write it where the table name stood, followed by an alias.
UNITS_SQL = (
    "(SELECT IdUnitateAccess AS IdUnitate, Denumire AS Detalii, SursaSector, An, CodProgram, "
    "IF(Activ = 1, 0, 1) AS Ascuns, Proiect FROM TZ_Subunitati WHERE IdUnitateAccess IS NOT NULL)"
)


def units_source(cursor) -> str:
    """UNITS_SQL, or the old table in a database that has only that one (100_ISJP: Vercon and Adechit, never synchronised)."""
    cursor.execute("SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
                   "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'TZ_Subunitati' AND COLUMN_NAME = 'Proiect'")
    if _first(cursor.fetchone()):
        cursor.execute("SELECT COUNT(*) AS n FROM TZ_Subunitati WHERE IdUnitateAccess IS NOT NULL")
        if _first(cursor.fetchone()):
            return UNITS_SQL
    return "Unitati"


def _first(row):
    """The only value of a row, from a dictionary cursor or a tuple one."""
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def program_for_source(sursa_sector) -> str:
    """The program code of a sector+source («01A»)."""
    return PROGRAM_SECTOR_01 if str(sursa_sector or "").strip().startswith("01") else PROGRAM_OTHER_SECTORS
