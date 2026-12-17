# routes/access.py
"""
TRANSITIONAL SHIM (slice ME13-02) -- every client is the same kind now.

Until slice ME13-02 (slice 0104) K-BOT asked this server, before its update check, whether the
e-mail it was given belongs to a client that also runs the Access application, and then asked for the
package of that kind. There is one package for everybody now and the new K-BOT never asks.

The route stays ONLY for the K-BOT builds that are still out there (built between slice 0104 and
ME13-02): they ask first and do not check for updates until they have an answer, so a missing route
would keep them on their old version for good. The answer is a fixed "not an Access client" and
touches no database; the update routes (routes/update.py) hand out the one package whatever the
client asked for.

    POST /api/access/client-type   (PUBLIC, pre-login)
    body  { "email": "..." }        (ignored)
    200   { "access": 0 }

REMOVE this file, its import and its register_blueprint line in main.py once no client older
than ME13-02 is left.
"""
from flask import Blueprint, jsonify

access_bp = Blueprint("access", __name__)


@access_bp.route("/api/access/client-type", methods=["POST"])
def client_type():
    return jsonify({"access": 0}), 200
