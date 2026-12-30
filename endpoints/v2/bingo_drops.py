"""The drops that counted for a bingo's teams, newest first: the live feed and Recent Drops."""
import uuid

from flask import jsonify, request
from sqlalchemy import func, tuple_

from app import app, db
from models.models import Users
from models.new_events import Action, ChallengeProof, ChallengeStatus, Event, Team

MAX_LIMIT = 50


def _uuid(value):
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


@app.route('/v2/events/<event_id>/drops', methods=['GET'])
def get_bingo_drops(event_id):
    """Query: type (comma-separated action types), limit, before (a drop id; returns older ones)."""
    if not _uuid(event_id) or not Event.query.filter_by(id=event_id).first():
        return jsonify({'error': 'Event not found'}), 404

    query = (
        db.session.query(Action, Users.runescape_name, Team.id, func.max(ChallengeProof.img_path))
        .join(ChallengeProof, ChallengeProof.action_id == Action.id)
        .join(ChallengeStatus, ChallengeStatus.id == ChallengeProof.challenge_status_id)
        .join(Team, Team.id == ChallengeStatus.team_id)
        .join(Users, Users.id == Action.player_id)
        .filter(Team.event_id == event_id)
        # One drop can count towards several challenges.
        .group_by(Action.id, Users.runescape_name, Team.id)
    )
    if types := [t for t in request.args.get('type', '').split(',') if t]:
        query = query.filter(Action.type.in_(types))
    if before := request.args.get('before'):
        last = Action.query.filter_by(id=before).first() if _uuid(before) else None
        if not last:
            return jsonify({'error': 'before is not a drop'}), 400
        query = query.filter(tuple_(Action.date, Action.id) < (last.date, last.id))

    limit = min(MAX_LIMIT, max(1, request.args.get('limit', 10, type=int)))
    rows = query.order_by(Action.date.desc(), Action.id.desc()).limit(limit).all()
    return jsonify({'data': [
        {
            'id': str(action.id),
            'player': player,
            'team_id': str(team_id),
            'name': action.name,
            'source': action.source,
            'quantity': action.quantity,
            'type': action.type,
            'date': action.date.isoformat(),
            'img_path': img_path,
        }
        for action, player, team_id, img_path in rows
    ]}), 200
