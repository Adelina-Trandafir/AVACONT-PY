"""Zilele lucrătoare ale unei luni pentru navetă (SLICE-SC01-12).

Zile lucrătoare = zilele de luni până vineri minus sărbătorile legale care cad în ele. Sărbătorile stau în
AVACONT_COMUN.ZileLibere și vin de la același serviciu ca în AdeChit, la «Descarcă zile libere» din Nomenclatoare.
Un an fără nicio sărbătoare salvată este un an nedescărcat: nu se presupune nimic despre el.
"""

from calendar import monthrange
from datetime import date

from utils.database import COMMON_DB

from .catalog import NavetaError


def _holidays(p_cursor, p_year):
    p_cursor.execute(f"SELECT Data, Denumire FROM {COMMON_DB}.ZileLibere WHERE Data >= %s AND Data < %s ORDER BY Data",
                     (date(p_year, 1, 1), date(p_year + 1, 1, 1)))
    return p_cursor.fetchall()


def _calculation(p_year, p_month, p_rows):
    """Calculul unei luni din sărbătorile anului."""
    days_in_month = monthrange(p_year, p_month)[1]
    weekend = sum(date(p_year, p_month, day).weekday() >= 5 for day in range(1, days_in_month + 1))
    holidays = [{"data": row["Data"].isoformat(), "denumire": row["Denumire"], "inWeekend": row["Data"].weekday() >= 5}
                for row in p_rows if row["Data"].month == p_month]
    deducted = sum(not item["inWeekend"] for item in holidays)
    return {"luna": p_month, "descarcat": bool(p_rows), "zileCalendaristice": days_in_month, "zileWeekend": weekend,
            "sarbatori": holidays, "maxim": days_in_month - weekend - deducted}


def month_calendar(p_cursor, p_month):
    """Calculul lunii, cu toate părțile lui, ca operatorul să vadă de unde vine maximul."""
    return _calculation(p_month.year, p_month.month, _holidays(p_cursor, p_month.year))


def year_calendar(p_cursor, p_year):
    """Cele douăsprezece luni ale anului."""
    rows = _holidays(p_cursor, p_year)
    return [_calculation(p_year, month, rows) for month in range(1, 13)]


def missing_text(p_year):
    return f"Zilele libere din {p_year} nu sunt descărcate. Apăsați «Descarcă zile libere» în Nomenclatoare."


def download(p_cursor, p_year):
    """Aduce sărbătorile anului și le pune în tabel pe loc, după dată (fără commit)."""
    # Import târziu: AdeChit își încarcă propriile rute odată cu pachetul.
    from routes.adechit import working_days_holidays
    from routes.adechit.domain import DomainError

    try:
        answer = working_days_holidays.download(p_year)
    except DomainError as error:
        raise NavetaError(str(error), error.status)
    days = {date.fromisoformat(item["date"]): item["name"][:255] for month in answer["months"] for item in month["holidays"]}
    if not days:
        raise NavetaError(f"Serviciul de zile libere nu are nicio sărbătoare pentru {p_year}.", 502)
    p_cursor.execute(f"SELECT Data FROM {COMMON_DB}.ZileLibere WHERE Data >= %s AND Data < %s",
                     (date(p_year, 1, 1), date(p_year + 1, 1, 1)))
    gone = [row["Data"] for row in p_cursor.fetchall() if row["Data"] not in days]
    for day, name in sorted(days.items()):
        p_cursor.execute(f"INSERT INTO {COMMON_DB}.ZileLibere (Data, Denumire) VALUES (%s, %s) "
                         "ON DUPLICATE KEY UPDATE Denumire = VALUES(Denumire)", (day, name))
    for day in gone:
        p_cursor.execute(f"DELETE FROM {COMMON_DB}.ZileLibere WHERE Data = %s", (day,))
    return len(days)
