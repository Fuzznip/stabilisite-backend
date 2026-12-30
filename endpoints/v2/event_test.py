"""Start and end an event's test mode. The site only offers this to admins."""
from flask import jsonify, request

from app import app
from helper.dink_server import reload_item_list
from models.new_events import Event
from services import event_test


@app.route('/v2/events/<uuid:event_id>/test', methods=['POST'])
def start_event_test(event_id):
    """Body: {players: existing|clan|admins, team_count?, thread_id?}."""
    if not Event.query.filter_by(id=event_id).first():
        return jsonify({'error': 'Event not found'}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'No JSON received'}), 400
    players, team_count, thread_id = data.get('players'), data.get('team_count', 2), data.get('thread_id') or None
    if players not in (event_test.EXISTING, event_test.CLAN, event_test.ADMINS):
        return jsonify({'error': 'players must be existing, clan or admins'}), 400
    if type(team_count) is not int or not 1 <= team_count <= event_test.MAX_TEAMS:
        return jsonify({'error': f'team_count must be 1 to {event_test.MAX_TEAMS}'}), 400
    if thread_id and not (isinstance(thread_id, str) and thread_id.isdecimal()):
        return jsonify({'error': 'A Discord thread ID is only digits'}), 400
    try:
        event = event_test.start(event_id, players, team_count, thread_id)
    except event_test.TestModeError as error:
        return jsonify({'error': str(error)}), 409
    return jsonify({'test_started_at': event.test_started_at.isoformat(), 'dink_reloaded': reload_item_list()}), 201


@app.route('/v2/events/<uuid:event_id>/test', methods=['DELETE'])
def end_event_test(event_id):
    """Ends the test and wipes its points, progress and random teams."""
    if not event_test.finish(event_id):
        return jsonify({'error': 'No test is running'}), 404
    # Best effort: it fails when no other event is on, and leftover items are ignored anyway.
    reload_item_list()
    return jsonify({'message': 'Test ended'}), 200
