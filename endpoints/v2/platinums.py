"""Bingo platinum challenges: the bonus on each row and column, and the blackout."""
from flask import jsonify, request
from sqlalchemy.exc import IntegrityError

from app import app, db
from models.new_events import BingoPlatinum, Challenge, Event
from services import platinum_service


@app.route('/v2/events/<event_id>/platinums', methods=['GET'])
def get_platinums(event_id):
    """Each platinum, its challenge tree, and every team's unlock state and progress."""
    if not Event.query.filter_by(id=event_id).first():
        return jsonify({'error': 'Event not found'}), 404
    return jsonify({'data': platinum_service.overview(event_id)}), 200


@app.route('/v2/events/<event_id>/platinums', methods=['POST'])
def create_platinum(event_id):
    """Body: {kind: row|column|board, line_index, name, points, challenge}.

    A challenge is {quantity, trigger: {name, source?, type?}} or
    {quantity, children: [...]}. A leaf with quantity null counts every time.
    """
    event = Event.query.filter_by(id=event_id).first()
    if not event:
        return jsonify({'error': 'Event not found'}), 404
    if event.type != 'bingo':
        return jsonify({'error': 'Event is not a bingo'}), 400

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'No JSON received'}), 400
    if error := platinum_service.validate(data):
        return jsonify({'error': error}), 400
    try:
        platinum = platinum_service.create(event_id, data)
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'That line already has a platinum'}), 409
    return jsonify({'id': str(platinum.id)}), 201


@app.route('/v2/platinums/<id>', methods=['PUT'])
def update_platinum(id):
    """Change the name or points. Teams already awarded keep what they were paid."""
    platinum = BingoPlatinum.query.filter_by(id=id).first()
    if not platinum:
        return jsonify({'error': 'Platinum not found'}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data or set(data) - {'name', 'points'}:
        return jsonify({'error': 'Only name and points can be changed'}), 400
    if 'name' in data and not data['name']:
        return jsonify({'error': 'name cannot be empty'}), 400
    if 'points' in data and (type(data['points']) is not int or data['points'] < 0):
        return jsonify({'error': 'points must be a non-negative integer'}), 400
    for field, value in data.items():
        setattr(platinum, field, value)
    db.session.commit()
    return jsonify({'id': str(platinum.id), 'name': platinum.name, 'points': platinum.points}), 200


@app.route('/v2/platinums/<id>', methods=['DELETE'])
def delete_platinum(id):
    """Delete a platinum with its challenges and progress. Points already paid stay."""
    platinum = BingoPlatinum.query.filter_by(id=id).first()
    if not platinum:
        return jsonify({'error': 'Platinum not found'}), 404
    # Every link below the root challenge cascades, the platinum and its awards included.
    db.session.execute(db.delete(Challenge).where(Challenge.id == platinum.challenge_id))
    db.session.commit()
    return jsonify({'message': 'Platinum deleted'}), 200
