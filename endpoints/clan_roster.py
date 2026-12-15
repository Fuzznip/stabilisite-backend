"""The in-game clan roster: syncing it from Wise Old Man, reading it, and
linking accounts to the site users who own them."""
from flask import jsonify, request

from app import app, db
from models.models import Users
from services import clan_roster

MAX_EVENTS = 200


@app.route("/clan/roster/sync", methods=['POST'])
def sync_clan_roster():
    """Pulls the roster from Wise Old Man and posts what changed to staff.
    The bot calls this every hour; staff can also run it from the site."""
    return jsonify(clan_roster.sync_roster()), 200


@app.route("/clan/roster", methods=['GET'])
def get_clan_roster():
    """Accounts in the clan; with include_left=true, also those that have left."""
    include_left = request.args.get('include_left', '').lower() == 'true'
    return jsonify({'data': clan_roster.list_accounts(include_left=include_left)}), 200


@app.route("/clan/roster/summary", methods=['GET'])
def get_clan_roster_summary():
    """Counts, plus where the in-game clan and the site disagree."""
    return jsonify({'data': clan_roster.roster_summary()}), 200


@app.route("/clan/roster/events", methods=['GET'])
def get_clan_roster_events():
    """Joins, leaves, name changes and alt-rank changes, newest first."""
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), MAX_EVENTS))
    except ValueError:
        return jsonify({'error': 'limit must be a number'}), 400
    return jsonify({'data': clan_roster.list_events(limit)}), 200


def _account_from_body(data):
    """Return (account, None) or (None, error response)."""
    rsn = (data.get('rsn') or '').strip() if isinstance(data, dict) else ''
    if not rsn:
        return None, (jsonify({'error': 'rsn is required'}), 400)
    account = clan_roster.find_account(rsn)
    if account is None:
        return None, (jsonify({'error': f'No account named {rsn} on the clan roster'}), 404)
    return account, None


@app.route("/clan/roster/link", methods=['POST'])
def link_clan_account():
    """Body {rsn, discord_id}: makes that site user the owner of the roster account."""
    data = request.get_json(silent=True)
    account, error = _account_from_body(data)
    if error:
        return error
    user = Users.query.filter_by(discord_id=str(data.get('discord_id') or ''), is_active=True).first()
    if user is None:
        return jsonify({'error': 'No site account for that Discord user'}), 404

    problem = clan_roster.link_account(account, user)
    if problem:
        db.session.rollback()
        return jsonify({'error': problem}), 409
    db.session.commit()
    return jsonify({'data': clan_roster.serialize_account(account)}), 200


@app.route("/clan/roster/unlink", methods=['POST'])
def unlink_clan_account():
    """Body {rsn}: clears the roster account's owner."""
    account, error = _account_from_body(request.get_json(silent=True))
    if error:
        return error
    clan_roster.unlink_account(account)
    db.session.commit()
    return jsonify({'data': clan_roster.serialize_account(account)}), 200
