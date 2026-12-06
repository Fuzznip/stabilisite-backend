"""Raid Forever (event type 'raids') endpoints.

Setup:   POST /v2/events/<id>/raids/setup      seed rules + bounty schedule
         POST /v2/events/<id>/raids/schedule   reshuffle the bounty schedule
         POST /v2/events/<id>/raids/reset       {confirm: <event id>}  (wipe progress)
         PUT  /v2/raids/kc-rules/<id>          {points}
         PUT  /v2/raids/drop-rules/<id>        {points?, trigger_id?}
         PUT  /v2/raids/bounty-windows/<id>    {raid}
Reads:   GET  /v2/events/<id>/raids/config | standings | players | bounties | recent
"""
import json
import uuid
from datetime import datetime, timezone

from app import app, db
from flask import jsonify, request
from helper.helpers import ModelEncoder
from models.new_events import (
    Event, RaidBountyWindow, RaidClear, RaidClearCredit, RaidClearSubmission, RaidDrop, RaidDropRule,
    RaidKcRule, Trigger,
)
from services import raids_rules as rules
from services import raids_service


def _require_raids_event(event_id):
    event = Event.query.get(event_id)
    if not event:
        return None, (jsonify({'error': 'Event not found'}), 404)
    if event.type != 'raids':
        return None, (jsonify({'error': 'Event is not a raids event'}), 400)
    return event, None


def _points_from(data):
    if not data or 'points' not in data:
        return None, (jsonify({'error': 'points is required'}), 400)
    points = data['points']
    if isinstance(points, bool) or not isinstance(points, int) or points < 0:
        return None, (jsonify({'error': 'points must be a non-negative integer'}), 400)
    return points, None


def _ok(payload, status=200):
    return json.dumps(payload, cls=ModelEncoder), status, {'Content-Type': 'application/json'}


# ── Setup ─────────────────────────────────────────────────────────────────────

@app.route('/v2/events/<event_id>/raids/setup', methods=['POST'])
def setup_raids_event(event_id):
    """Seed KC modes, drops and the bounty schedule. Refuses a second run."""
    event, err = _require_raids_event(event_id)
    if err:
        return err
    if RaidKcRule.query.filter_by(event_id=event.id).first() or \
            RaidDropRule.query.filter_by(event_id=event.id).first():
        return jsonify({'error': 'Event already has raid rules'}), 409

    kc, drops = raids_service.build_rules(event.id)
    seed = (request.get_json(silent=True) or {}).get('seed')
    windows = raids_service.build_schedule(event, seed=seed)
    return _ok({'kc_rules': kc, 'drop_rules': drops, 'bounty_windows': len(windows)}, 201)


@app.route('/v2/events/<event_id>/raids/schedule', methods=['POST'])
def reshuffle_raids_schedule(event_id):
    """Regenerate the bounty rotation. Refused once the event has started."""
    event, err = _require_raids_event(event_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if event.start_date <= datetime.now(timezone.utc) and not data.get('force'):
        return jsonify({'error': 'Event has started; pass force=true to reshuffle anyway'}), 409
    raids_service.build_schedule(event, seed=data.get('seed'))
    return _ok({'windows': raids_service.bounty_schedule(event.id)})


@app.route('/v2/events/<event_id>/raids/reset', methods=['POST'])
def reset_raids_progress(event_id):
    """Wipe every clear, credit and drop scored for the event (e.g. after a test
    run). Rules, teams and bounty windows stay. Body must be {"confirm": <event id>}."""
    event, err = _require_raids_event(event_id)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    if str(data.get('confirm')) != str(event.id):
        return jsonify({'error': 'Pass {"confirm": "<event id>"} to wipe this event\'s progress'}), 400
    drops = RaidDrop.query.filter_by(event_id=event.id).delete(synchronize_session=False)
    clear_ids = [c.id for c in RaidClear.query.with_entities(RaidClear.id).filter_by(event_id=event.id)]
    if clear_ids:
        RaidClearCredit.query.filter(RaidClearCredit.clear_id.in_(clear_ids)).delete(synchronize_session=False)
        RaidClearSubmission.query.filter(RaidClearSubmission.clear_id.in_(clear_ids)).delete(synchronize_session=False)
    clears = RaidClear.query.filter_by(event_id=event.id).delete(synchronize_session=False)
    db.session.commit()
    return _ok({'clears_deleted': clears, 'drops_deleted': drops})


@app.route('/v2/raids/kc-rules/<rule_id>', methods=['PUT'])
def update_raid_kc_rule(rule_id):
    rule = RaidKcRule.query.get(rule_id)
    if not rule:
        return jsonify({'error': 'Rule not found'}), 404
    points, err = _points_from(request.get_json(silent=True))
    if err:
        return err
    rule.points = points
    db.session.commit()
    return _ok(rule.serialize())


@app.route('/v2/raids/drop-rules/<rule_id>', methods=['PUT'])
def update_raid_drop_rule(rule_id):
    """Change a drop's points, or point it at another item trigger (e.g. when
    Dink's item name differs from the one set up). Both keys are optional."""
    rule = RaidDropRule.query.get(rule_id)
    if not rule:
        return jsonify({'error': 'Rule not found'}), 404
    data = request.get_json(silent=True) or {}
    if 'points' not in data and 'trigger_id' not in data:
        return jsonify({'error': 'points or trigger_id is required'}), 400

    if 'points' in data:
        points, err = _points_from(data)
        if err:
            return err
        rule.points = points

    if 'trigger_id' in data:
        try:
            trigger_id = uuid.UUID(str(data['trigger_id']))
        except ValueError:
            return jsonify({'error': 'trigger_id must be a UUID'}), 400
        trigger = Trigger.query.get(trigger_id)
        if not trigger:
            return jsonify({'error': 'Trigger not found'}), 404
        clash = RaidDropRule.query.filter(RaidDropRule.event_id == rule.event_id,
                                          RaidDropRule.trigger_id == trigger_id,
                                          RaidDropRule.id != rule.id).first()
        if clash:
            return jsonify({'error': 'Another drop in this event already uses that trigger'}), 409
        rule.trigger_id = trigger_id

    db.session.commit()
    return _ok(rule.serialize())


@app.route('/v2/raids/bounty-windows/<window_id>', methods=['PUT'])
def update_raid_bounty_window(window_id):
    window = RaidBountyWindow.query.get(window_id)
    if not window:
        return jsonify({'error': 'Window not found'}), 404
    raid = (request.get_json(silent=True) or {}).get('raid')
    if raid not in rules.RAID_KEYS:
        return jsonify({'error': f"raid must be one of: {', '.join(rules.RAID_KEYS)}"}), 400
    window.raid = raid
    db.session.commit()
    return _ok(window.serialize())


# ── Reads ─────────────────────────────────────────────────────────────────────

@app.route('/v2/events/<event_id>/raids/config', methods=['GET'])
def get_raids_config(event_id):
    event, err = _require_raids_event(event_id)
    if err:
        return err
    return _ok(raids_service.config(event.id))


@app.route('/v2/events/<event_id>/raids/standings', methods=['GET'])
def get_raids_standings(event_id):
    event, err = _require_raids_event(event_id)
    if err:
        return err
    return _ok(raids_service.standings(event.id))


@app.route('/v2/events/<event_id>/raids/players', methods=['GET'])
def get_raids_players(event_id):
    event, err = _require_raids_event(event_id)
    if err:
        return err
    return _ok({'data': raids_service.players(event.id)})


@app.route('/v2/events/<event_id>/raids/bounties', methods=['GET'])
def get_raids_bounties(event_id):
    event, err = _require_raids_event(event_id)
    if err:
        return err
    now = datetime.now(timezone.utc)
    current = raids_service.current_window(event.id, now)
    return _ok({'current_window_id': str(current.id) if current else None,
                'windows': raids_service.bounty_schedule(event.id)})


@app.route('/v2/events/<event_id>/raids/recent', methods=['GET'])
def get_raids_recent(event_id):
    event, err = _require_raids_event(event_id)
    if err:
        return err
    page = max(1, request.args.get('page', 1, type=int))
    per_page = min(100, max(1, request.args.get('per_page', 20, type=int)))
    team_id = request.args.get('team_id') or None
    return _ok(raids_service.recent(event.id, page=page, per_page=per_page, team_id=team_id))
