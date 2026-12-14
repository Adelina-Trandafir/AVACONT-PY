"""
admin_schema_dump.py -- the verb of KBotAdmin's page «Tabele» that saves a dump of a database or of one table (SLICE-ME24-01). It only READS.

    schema-dump --db D [--table T] [--data]
                                            mariadb-dump of database D (or of its table / view T) into a temporary file on the server:
                                            structure only, or with the rows when --data is given. The answer is {"db", "table", "data",
                                            "path", "size"}; KBotAdmin downloads the file over SFTP and deletes it.

D is a unit database, AVACONT_COMUN or AVACONT_SURSA. The dump has no CREATE DATABASE / USE (it restores into the database it is given to);
a whole database also carries its views, triggers, routines and events. A file left behind (the program closed, the line dropped) is removed by
a later run once it is older than KEEP_SECONDS.
"""
import glob
import os
import subprocess
import tempfile
import time

from config import DB_CONFIG_NEW
from routes.admin_cli.admin_common import AdminError, _resolve_db, _rows
from routes.schema_sync.schema_common import COMMON_DB, SOURCE_DB, connect
from routes.schema_sync.schema_execute import find_dump_tool

FILE_PREFIX = "kbot_admin_dump_"
KEEP_SECONDS = 6 * 3600


def _dump_db(conn, wanted):
    """The database to dump: the common or the source schema by name, else one unit database."""
    for schema in (COMMON_DB, SOURCE_DB):
        if (wanted or "").casefold() == schema.casefold():
            return schema
    found = _resolve_db(conn, wanted)
    if (wanted or "").upper() == "ALL" or len(found) != 1:
        raise AdminError("Alegeti o singura baza.")
    return found[0]


def _table_name(conn, db, wanted):
    """The table or view as the server spells it; AdminError when database db has none of that name."""
    for row in _rows(conn, "SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                     (db, wanted)):
        name = row["name"]
        name = name.decode("utf-8") if isinstance(name, (bytes, bytearray)) else str(name)
        if name == wanted:
            return name
    raise AdminError("Tabelul «%s» nu exista in baza «%s»." % (wanted, db))


def _remove_old_files():
    limit = time.time() - KEEP_SECONDS
    for path in glob.glob(os.path.join(tempfile.gettempdir(), FILE_PREFIX + "*.sql")):
        try:
            if os.path.getmtime(path) < limit:
                os.remove(path)
        except OSError:
            pass        # another run removed it, or it is not ours to remove


def cmd_schema_dump(args):
    conn = connect()
    try:
        db = _dump_db(conn, args.db)
        table = _table_name(conn, db, args.table) if args.table else ""
    finally:
        if conn.is_connected():
            conn.close()

    tool = find_dump_tool()
    if not tool:
        raise AdminError("mysqldump / mariadb-dump nu a fost gasit pe server.")
    command = [tool,
               "--host=%s" % DB_CONFIG_NEW["host"],
               "--port=%s" % DB_CONFIG_NEW["port"],
               "--user=%s" % DB_CONFIG_NEW["user"],
               "--default-character-set=utf8mb4",
               "--single-transaction",
               "--triggers"]
    command.append("--hex-blob" if args.data else "--no-data")
    if not table:
        command += ["--routines", "--events"]
    command.append(db)
    if table:
        command.append(table)

    _remove_old_files()
    handle, path = tempfile.mkstemp(prefix=FILE_PREFIX, suffix=".sql")     # readable by the owner only
    done = False
    try:
        with os.fdopen(handle, "wb") as out:
            proc = subprocess.run(command, stdout=out, stderr=subprocess.PIPE, check=False,
                                  env=dict(os.environ, MYSQL_PWD=str(DB_CONFIG_NEW["password"])))     # not on the command line
        if proc.returncode != 0:
            raise AdminError("mysqldump a esuat (cod %d): %s" % (proc.returncode, proc.stderr.decode("utf-8", "replace").strip()))
        size = os.path.getsize(path)
        if size == 0:
            raise AdminError("Dump-ul a iesit gol.")
        done = True
        return {"db": db, "table": table, "data": bool(args.data), "path": path, "size": size}
    finally:
        if not done and os.path.exists(path):
            os.remove(path)


def register(sub):
    p = sub.add_parser("schema-dump")
    p.add_argument("--db", required=True)
    p.add_argument("--table", default="")          # empty = the whole database
    p.add_argument("--data", action="store_true")  # with the rows; without it only the structure
    p.set_defaults(fn=cmd_schema_dump)
