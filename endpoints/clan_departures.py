"""Clan members who left the Discord server, and the staff follow-up.

The bot reports a leave, posts the returned departure in the staff channel, and
marks it actioned when staff confirm the player was removed in-game.
"""
import uuid

from flask import jsonify, request

from app import app, db
from models.models import ClanDeparture
from services.clan_membership import (
    mark_actioned, pending_departures, record_departure, serialize_departure,
)


def _find(departure_id: str):
    try:
        return db.session.get(ClanDeparture, uuid.UUID(departure_id))
    except ValueError:
        return None


@app.route("/clan-departures", methods=['POST'])
def post_clan_departure():
    """Reports that `discord_id` left the server. A clan member is removed from
    the clan and a departure is returned (201); for anyone else `departure` is null."""
    discord_id = (request.get_json(silent=True) or {}).get("discord_id")
    if not discord_id:
        return jsonify({"error": "discord_id is required"}), 400
    departure = record_departure(str(discord_id))
    if departure is None:
        return jsonify({"departure": None})
    return jsonify({"departure": serialize_departure(departure)}), 201


@app.route("/clan-departures", methods=['GET'])
def get_clan_departures():
    """Departures staff have not actioned yet, oldest first."""
    return jsonify([serialize_departure(departure) for departure in pending_departures()])


@app.route("/clan-departures/<departure_id>", methods=['PATCH'])
def patch_clan_departure(departure_id):
    """Records the Discord message staff were notified with."""
    departure = _find(departure_id)
    if departure is None:
        return jsonify({"error": "Departure not found"}), 404
    message_id = (request.get_json(silent=True) or {}).get("discord_message_id")
    if not message_id:
        return jsonify({"error": "discord_message_id is required"}), 400
    departure.discord_message_id = str(message_id)
    db.session.commit()
    return jsonify(serialize_departure(departure))


@app.route("/clan-departures/<departure_id>/action", methods=['POST'])
def action_clan_departure(departure_id):
    """Staff confirm the player was removed from the clan in-game. Repeating it
    is harmless: the first confirmation is kept and returned."""
    departure = _find(departure_id)
    if departure is None:
        return jsonify({"error": "Departure not found"}), 404
    actioned_by = (request.get_json(silent=True) or {}).get("actioned_by")
    if not actioned_by:
        return jsonify({"error": "actioned_by is required"}), 400
    return jsonify(serialize_departure(mark_actioned(departure, str(actioned_by))))
