# routes/efactura/primite_access*.py -- DEPRECATED (slice ME13-02, 15.12.2026)

`primite_access.py`, `primite_access_jurnal.py`, `primite_access_legare.py` and `primite_access_routes.py`
carried the exchange between K-BOT and the Access e-invoice store (slice 00EF-43): `/api/efactura/primite/access/*`.
The K-BOT client no longer has the buttons that called them.

- `primite_access_routes` is **no longer imported** in `routes/efactura/__init__.py`: the routes are not registered.
- The files stay on disk, untouched. `primite_ke_propuneri.py` only mentions `primite_access_legare.py` in a comment.

To bring the routes back: re-add `from . import primite_access_routes` in `routes/efactura/__init__.py`.
