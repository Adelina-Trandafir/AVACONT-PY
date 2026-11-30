"""
admin_ops.py -- the KBotAdmin commands that write, in the operation journal (slice JRN1-02).

One AVACONT_JURNAL.JRN_Operations row per verb that writes (AppName KBOTADMIN, Method CLI): inserted before the
verb runs, completed with its exit code (0 = done) and error. While it runs, every connection the CLI opens
carries @jrn_op / @jrn_user (schema_common.JOURNAL_SESSION), so the rows of the trg_jrn_ triggers point to it.

The bulk commands (wipes before a new migration, the DEMO clone, the MF import) set @jrn_skip = 1: they are
journaled as ONE operation, without their rows (plan JRN0: migrations enter only as an operation).

Best effort: a journal that cannot be written never stops the command; the reason goes to stderr.
"""
import json
import sys
import uuid

import mysql.connector

from routes.admin_cli.admin_common import _actor
from routes.schema_sync import schema_common

JOURNAL_DB = "AVACONT_JURNAL"
BODY_MAX = 256 * 1024

# Verbs that write (the WRITE lines of admin_cli's docstring); `command` writes when its whitelist entry says so.
WRITE_VERBS = {"grant", "revoke", "acct-add", "acct-role", "acct-remove", "privileges-sync", "clear-must-change",
               "must-change-all", "must-change", "ensure-role", "logs-clear", "request-approve", "request-reject",
               "request-link", "backup", "demo-clone", "vercon-mf-import", "triggers-apply"}
BULK_VERBS = {"demo-clone", "vercon-mf-import"}
BULK_COMMANDS = {"vercon_golire", "avacont_golire"}


def _what(args, commands):
    """(route, writes, bulk) of the invocation; admin_cli's subparsers store the verb in args.command."""
    verb = getattr(args, "command", None) or "?"
    if verb == "command":
        name = getattr(args, "name", "") or ""
        entry = commands.get(name)
        return "command:" + name, bool(entry and entry[2]), name in BULK_COMMANDS
    if verb == "journal-triggers":
        return verb + ":" + getattr(args, "mode", "check"), getattr(args, "mode", "check") != "check", False
    return verb, verb in WRITE_VERBS, verb in BULK_VERBS


def _sent(args):
    data = {k: v for k, v in vars(args).items() if not callable(v)}
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text if len(text) <= BODY_MAX else text[:BODY_MAX] + " [taiat la 256 KB]"


def begin(args, commands):
    """The OpKey of a command that writes (row inserted, connections tagged), else None."""
    try:
        route, writes, bulk = _what(args, commands)
        if not writes:
            return None
        op = uuid.uuid4().hex
        conn = schema_common.connect()
        try:
            cur = conn.cursor()
            cur.execute("INSERT INTO `%s`.`JRN_Operations` (OpKey, StartedAt, UserName, DbName, MachineName, Ip, AppName, Method, "
                        "Route, Path, RequestBody) VALUES (%%s, UTC_TIMESTAMP(3), %%s, %%s, %%s, %%s, %%s, %%s, %%s, %%s, %%s)" % JOURNAL_DB,
                        (op, _actor(), (getattr(args, "db", None) or None), "KBotAdmin", "ssh", "KBOTADMIN", "CLI", route[:255],
                         route[:500], _sent(args)))
            cur.close()
        finally:
            conn.close()
        schema_common.JOURNAL_SESSION.update({"op": op, "user": _actor(), "skip": 1 if bulk else None})
        return op
    except (mysql.connector.Error, schema_common.SchemaSyncError) as err:
        sys.stderr.write("[jrn] KBotAdmin operation not journaled: %s\n" % err)
        return None


def end(op, code, error):
    if not op:
        return
    schema_common.JOURNAL_SESSION.clear()
    try:
        conn = schema_common.connect()
        try:
            cur = conn.cursor()
            cur.execute("UPDATE `%s`.`JRN_Operations` SET EndedAt = UTC_TIMESTAMP(3), "
                        "DurationMs = TIMESTAMPDIFF(MICROSECOND, StartedAt, UTC_TIMESTAMP(3)) DIV 1000, "
                        "StatusCode = %%s, ErrorText = %%s WHERE OpKey = %%s" % JOURNAL_DB,
                        (code, (error or None) and str(error)[:4000], op))
            cur.close()
        finally:
            conn.close()
    except (mysql.connector.Error, schema_common.SchemaSyncError) as err:
        sys.stderr.write("[jrn] KBotAdmin operation end not journaled: %s\n" % err)
