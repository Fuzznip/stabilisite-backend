"""Website view of the trial board.

The website server tells us who is signed in (`user_id`, a Discord ID), exactly
as it does for every other endpoint. What that person may do is decided here:
staff are site admins, board members are whoever the Discord role sync has
approved, and applicants are the participants of their own trial. Every action
then runs through the same Controller the Discord bot uses, so both front ends
share one set of rules.

Discord IDs are returned as strings: they do not fit in a JavaScript number.
"""
import json
import logging
import os

import sqlalchemy as sa
from flask import jsonify, request

from app import app, db
from models.models import Users
from models.trial_board import feedback as F, jobs as J, trials as T, volunteers as V
from services.trial_board import TrialBoard
from services.trial_board_api import Controller, Settings
from services.trial_board_windows import RuleError

log = logging.getLogger(__name__)

# What a signed-in website user may ask for. Transport and delivery-recovery
# actions stay with the bot.
SITE_ACTIONS = {
    'availability', 'away', 'applicant_availability', 'propose', 'confirm', 'reopen',
    'feedback', 'log', 'close', 'pause', 'resume', 'capacity',
}
OPEN = sa.not_(T.c.status.in_(['closed', 'cancelled']))


class Viewer:
    """The signed-in user, with the board and the roles the rules need."""

    def __init__(self, user_id):
        self.settings = Settings.from_env()
        self.board = TrialBoard(db.engine, shared_pool=self.settings.shared_pool)
        try:
            self.id = int(user_id)
        except (TypeError, ValueError):
            raise RuleError('Sign in to use the trial board.')
        account = Users.query.filter_by(discord_id=str(self.id)).first()
        self.is_staff = bool(account and account.is_admin)
        self.volunteer = self.board.volunteer(self.id)
        self.is_volunteer = bool(self.volunteer and self.volunteer['approved'])
        roles = []
        if self.is_staff:
            roles.append(self.settings.staff_role_ids[0])
        if self.is_volunteer:
            roles.append(self.settings.volunteer_role_ids[0])
        self.actor = {'id': self.id, 'role_ids': roles}

    def run(self, action, data):
        return Controller(self.board, self.settings).run(action, data, self.actor)


def present_trial(trial):
    out = dict(trial)
    for key in ('applicant', 'owner', 'channel', 'card'):
        out[key] = str(out[key]) if out.get(key) is not None else None
    out['windows'] = json.loads(out['windows'])
    return out


def present_volunteer(row, load=0):
    return {
        'user': str(row['user_id']), 'approved': row['approved'], 'active': row['active'],
        'capacity': row['capacity'], 'board': row['board'], 'zone': row['zone'],
        'windows': json.loads(row['windows']), 'load': load,
    }


def people(ids):
    """Display names for the Discord IDs a page mentions."""
    wanted = {str(i) for i in ids if i}
    if not wanted:
        return {}
    rows = Users.query.filter(Users.discord_id.in_(wanted)).all()
    return {u.discord_id: {'name': u.runescape_name, 'rank': u.rank} for u in rows}


def guarded(handler):
    """Shared feature switch and error mapping for every route below."""
    def wrapper(*args, **kwargs):
        if os.getenv('TRIAL_BOARD_ENABLED', 'false').lower() != 'true':
            return jsonify(error='The trial board is not enabled.'), 503
        try:
            return handler(*args, **kwargs)
        except RuleError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            # Feedback notes and applicant details must not reach the logs.
            log.error('Trial board site request failed (%s)', type(error).__name__)
            return jsonify(error='The trial board is unavailable. Try again shortly.'), 503
    wrapper.__name__ = handler.__name__
    return wrapper


@app.route('/trial-board/site/overview', methods=['GET'])
@guarded
def trial_board_overview():
    viewer = Viewer(request.args.get('user_id'))
    board = viewer.board
    # Expiry, matching and reminders advance here as well as on the bot's poll,
    # so the board keeps moving when someone is looking at it.
    board.tick(viewer.settings.offer_limit)
    with db.engine.connect() as c:
        mine = [dict(r) for r in c.execute(
            sa.select(T).where(T.c.applicant == viewer.id).order_by(T.c.id.desc()).limit(5)).mappings()]
        queue, staff = [], None
        if viewer.is_staff or viewer.is_volunteer:
            queue = [dict(r) for r in c.execute(sa.select(T).where(OPEN).order_by(T.c.deadline)).mappings()]
        loads = dict(c.execute(
            sa.select(T.c.owner, sa.func.count()).where(T.c.status.in_(['proposed', 'booked', 'review']))
            .group_by(T.c.owner)).all())
        if viewer.is_staff:
            staff = {
                'volunteers': [present_volunteer(dict(r), loads.get(r['user_id'], 0)) for r in c.execute(
                    sa.select(V).where(V.c.approved).order_by(V.c.user_id)).mappings()],
                'closed': [present_trial(dict(r)) for r in c.execute(
                    sa.select(T).where(sa.not_(OPEN)).order_by(T.c.id.desc()).limit(20)).mappings()],
                'issues': [dict(r) for r in c.execute(
                    sa.select(J.c.id, J.c.trial, J.c.kind, J.c.status)
                    .where(J.c.status.in_(['uncertain', 'failed'])).order_by(J.c.id)).mappings()],
                'queued_messages': c.execute(
                    sa.select(sa.func.count()).select_from(J).where(J.c.status == 'pending')).scalar_one(),
            }
    for trial in queue:
        trial['can_pick'] = bool(viewer.is_volunteer and trial['status'] == 'open'
                                 and board.available_slots(trial['id'], viewer.id))
    ids = [t[k] for t in mine + queue for k in ('applicant', 'owner')]
    if staff:
        ids += [v['user'] for v in staff['volunteers']]
        ids += [t[k] for t in staff['closed'] for k in ('applicant', 'owner')]
    return jsonify(
        paused=board.paused(), is_staff=viewer.is_staff, is_volunteer=viewer.is_volunteer,
        volunteer=present_volunteer(viewer.volunteer, loads.get(viewer.id, 0)) if viewer.is_volunteer else None,
        my_trials=[present_trial(t) for t in mine], queue=[present_trial(t) for t in queue],
        staff=staff, people=people(ids), now=board.now(), trial_days=viewer.settings.trial_days)


@app.route('/trial-board/site/trials/<int:number>', methods=['GET'])
@guarded
def trial_board_trial(number):
    viewer = Viewer(request.args.get('user_id'))
    trial = viewer.run('get', {'number': number})  # enforces who may see it
    slots, notes = [], []
    if viewer.is_volunteer and trial['status'] == 'open':
        slots = viewer.board.available_slots(number, viewer.id)
    if viewer.is_staff:
        with db.engine.connect() as c:
            notes = [{'author': str(r['author']), 'recommendation': r['recommendation'],
                      'notes': r['notes'], 'created': r['created']}
                     for r in c.execute(sa.select(F).where(F.c.trial == number).order_by(F.c.id)).mappings()]
    ids = [trial['applicant'], trial['owner']] + [n['author'] for n in notes]
    return jsonify(
        trial=present_trial(trial), slots=slots, feedback=notes, people=people(ids),
        paused=viewer.board.paused(), now=viewer.board.now(),
        viewer={'is_staff': viewer.is_staff, 'is_volunteer': viewer.is_volunteer,
                'is_applicant': viewer.id == trial['applicant'], 'is_owner': viewer.id == trial['owner']})


@app.route('/trial-board/site/actions', methods=['POST'])
@guarded
def trial_board_site_action():
    body = request.get_json(silent=True) or {}
    action, data = body.get('action'), body.get('data') or {}
    if action not in SITE_ACTIONS or not isinstance(data, dict):
        return jsonify(error='Unknown trial board action.'), 400
    viewer = Viewer(body.get('user_id'))
    if 'user' in data:
        try:
            data['user'] = int(data['user'])
        except (TypeError, ValueError):
            raise RuleError('Choose a board member.')
    result = viewer.run(action, data)
    return jsonify(result=present_trial(result) if isinstance(result, dict) and 'applicant' in result else result)
