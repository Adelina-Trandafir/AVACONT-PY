# routes/migrare -- DEPRECATED (slice ME13-02, 15.12.2026)

This package (the `.accdb`-push migration pipeline of slice 0044: `migrare.py`, `parser.py`, `routing.py`,
`validate.py`, `execute.py`, `tables.py`, `storage.py`, `dump.py`, `jobs.py`, `accdb.py`) belonged to
`KBot.Migrator`, which is deprecated. Only `AVC.Migrator` is in use, and it does not call these routes.

- `migrare_bp` is **no longer imported or registered** in `main.py`: the routes do not exist on the server.
- The files stay on disk, untouched, in case the pipeline is needed again. Nothing here is maintained.
- Other code still imports single modules of it (not the blueprint): `scripts/extrase_clsf_0080.py`
  (`routes.migrare.parser.parse_value`), `utils/clsf_pair.py` (mentions `execute.py`), and the tests
  `tests/test_migrare_*.py`.

To bring the routes back: re-add the import and `app.register_blueprint(migrare_bp)` in `main.py`.
