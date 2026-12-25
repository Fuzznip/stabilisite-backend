"""Website view of the trial board, for board members and staff.

Trialists do everything in their Discord channel; the site is where board
members pick up trials and leave vouches, and where staff record outcomes.
A trialist's only view is `/me`, which their own profile page shows.

The website server tells us who is signed in (`user_id`, a Discord ID), exactly
as it does for every other endpoint. What that person may do is decided here:
staff are site admins and board members are whoever the Discord role sync has
approved. Every action then runs through the same Controller the Discord bot
uses, so both front ends share one set of rules.

Discord IDs are returned as strings: they do not fit in a JavaScript number.
"""
import logging
import os

import sqlalchemy as sa
from flask import jsonify, request

from app import app, db
from helper.discord_helper import list_discord_channels, list_discord_roles
from models.models import Users
from models.trial_board import jobs as J, trials as T, volunteers as V
from services.trial_board import RuleError, TrialBoard
from services.trial_board_api import Controller, Settings, build_board, visible_to
from services.trial_board_members import ClanMembers

log = logging.getLogger(__name__)

# What a signed-in website user may ask for. Transport actions stay with the bot.
SITE_ACTIONS = {'join', 'leave', 'vouch', 'edit_vouch', 'extend', 'close', 'undo', 'pause', 'resume', 'recover'}
# Staff settle a message that did not send: `pending` sends it again,
# `cancelled` drops it. Recording a receipt needs Discord, so it is not offered.
SITE_RECOVERIES = {'pending', 'cancelled'}


class Viewer:
    """The signed-in user, with the board and the roles the rules need."""

    def __init__(self, user_id):
        self.settings = Settings.load(db.engine)
        self.board = build_board(db.engine, self.settings, ClanMembers())
        try:
            self.id = int(user_id)
        except (TypeError, ValueError):
            raise RuleError('Sign in to use the trial board.')
        account = Users.query.filter_by(discord_id=str(self.id)).first()
        self.is_staff = bool(account and account.is_admin)
        member = self.board.volunteer(self.id)
        self.is_volunteer = bool(member and member['approved'])
        roles = []
        if self.is_staff:
            roles.append(self.settings.staff_role_ids[0])
        if self.is_volunteer:
            roles.append(self.settings.volunteer_role_ids[0])
        self.actor = {'id': self.id, 'role_ids': roles}

    def run(self, action, data):
        return Controller(self.board, self.settings).run(action, data, self.actor)


def present_trial(trial):
    out = {key: trial[key] for key in ('id', 'status', 'created', 'deadline', 'revision', 'outcome', 'last_activity',
                                       'reason', 'closed_at', 'archive_at')}
    # Approved, and waiting for the trial period to end before they become a Quester.
    out['promotion_pending'] = trial['membership'] == 'promote'
    out['undoable'] = TrialBoard.undoable(trial)
    out['applicant'] = str(trial['applicant'])
    out['has_channel'] = trial['channel'] is not None
    out['volunteers'] = [str(u) for u in trial['volunteers']]
    out['vouches'] = [str(u) for u in trial['vouches']]
    return out


def people(ids):
    """Display names for the Discord IDs a page mentions."""
    wanted = {str(i) for i in ids if i}
    if not wanted:
        return {}
    rows = Users.query.filter(Users.discord_id.in_(wanted)).all()
    return {u.discord_id: {'name': u.runescape_name, 'rank': u.rank} for u in rows}


def trial_people(trials):
    return [i for t in trials for i in [t['applicant'], *t['volunteers'], *t['vouches']]]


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
            # Vouch notes and trialist details must not reach the logs.
            log.error('Trial board site request failed (%s)', type(error).__name__)
            return jsonify(error='The trial board is unavailable. Try again shortly.'), 503
    wrapper.__name__ = handler.__name__
    return wrapper


@app.route('/trial-board/site/me', methods=['GET'])
@guarded
def trial_board_me():
    """What one member needs to know: are they on the board, and their own open trial."""
    viewer = Viewer(request.args.get('user_id'))
    with db.engine.connect() as c:
        found = c.execute(sa.select(T.c.id).where(
            T.c.applicant == viewer.id, T.c.status.not_in(['closed', 'cancelled']))).scalar()
    trial = viewer.board.get(found) if found else None
    return jsonify(
        is_staff=viewer.is_staff, is_volunteer=viewer.is_volunteer,
        trial=present_trial(visible_to(trial, viewer.id)) if trial else None,
        people=people(trial['volunteers']) if trial else {},
        now=viewer.board.now(), trial_days=viewer.settings.trial_days)


@app.route('/trial-board/site/overview', methods=['GET'])
@guarded
def trial_board_overview():
    viewer = Viewer(request.args.get('user_id'))
    board = viewer.board
    # Reminders come due here as well as on the bot's poll, so the board keeps
    # moving when someone is looking at it.
    board.tick()
    queue, staff = [], None
    if viewer.is_staff or viewer.is_volunteer:
        queue = [visible_to(t, viewer.id) for t in board.list()]
    with db.engine.connect() as c:
        if viewer.is_staff:
            closed = [visible_to(board.get(i), viewer.id) for i in c.execute(
                sa.select(T.c.id).where(T.c.status == 'closed').order_by(T.c.id.desc()).limit(20)).scalars().all()]
            members = [str(u) for u in c.execute(
                sa.select(V.c.user_id).where(V.c.approved).order_by(V.c.user_id)).scalars()]
            staff = {
                'members': members,
                'closed': [present_trial(t) for t in closed],
                'issues': [dict(issue, applicant=str(issue['applicant'])) for issue in board.issues()],
                # Why the bot is holding its messages, if it is.
                'bot_problem': board.problem(),
                'queued_messages': c.execute(
                    sa.select(sa.func.count()).select_from(J).where(J.c.status == 'pending')).scalar_one(),
            }
    ids = trial_people(queue)
    if staff:
        ids += staff['members'] + trial_people(closed) + [issue['applicant'] for issue in staff['issues']]
    settings = viewer.settings
    return jsonify(
        paused=board.paused(), is_staff=viewer.is_staff, is_volunteer=viewer.is_volunteer, me=str(viewer.id),
        queue=[present_trial(t) for t in queue],
        staff=staff, people=people(ids), now=board.now(),
        days={'trial': settings.trial_days, 'quiet': settings.quiet_days,
              'vouch': settings.vouch_days, 'closing': settings.closing_days,
              'unclaimed': settings.unclaimed_days})


@app.route('/trial-board/site/trials/<int:number>', methods=['GET'])
@guarded
def trial_board_trial(number):
    viewer = Viewer(request.args.get('user_id'))
    trial = viewer.run('get', {'number': number})  # enforces who may see it
    # Staff and the whole board read every vouch, so anyone can speak up about what
    # others noticed. Never the trialist, even one who is on the board or staff themselves.
    notes = []
    if viewer.id != trial['applicant'] and (viewer.is_staff or viewer.is_volunteer):
        notes = [{'author': str(r['author']), 'recommendation': r['recommendation'],
                  'notes': r['notes'], 'created': r['created']} for r in viewer.board.vouches(number)]
    return jsonify(
        trial=present_trial(trial), vouches=notes, people=people(trial_people([trial])),
        paused=viewer.board.paused(), now=viewer.board.now(), me=str(viewer.id),
        viewer={'is_staff': viewer.is_staff, 'is_volunteer': viewer.is_volunteer,
                'is_applicant': viewer.id == trial['applicant']})


@app.route('/trial-board/site/actions', methods=['POST'])
@guarded
def trial_board_site_action():
    body = request.get_json(silent=True) or {}
    action, data = body.get('action'), body.get('data') or {}
    if action not in SITE_ACTIONS or not isinstance(data, dict):
        return jsonify(error='Unknown trial board action.'), 400
    if action == 'recover' and data.get('status') not in SITE_RECOVERIES:
        return jsonify(error='Unknown trial board action.'), 400
    viewer = Viewer(body.get('user_id'))
    result = viewer.run(action, data)
    return jsonify(result=present_trial(visible_to(result, viewer.id)) if isinstance(result, dict) else None)


# ---- settings: staff choose the channels, roles and reminder timings here

ID_FIELDS = ('queue_channel_id', 'staff_channel_id')
ROLE_FIELDS = ('staff_role_ids', 'volunteer_role_ids')
DEFAULT_DAYS = {'trial_days': 14, 'quiet_days': 3, 'vouch_days': 7, 'closing_days': 5, 'unclaimed_days': 2}


def require_admin(user_id):
    """Settings work before the board is set up, so this cannot go through Viewer."""
    account = Users.query.filter_by(discord_id=str(user_id)).first() if user_id else None
    if not account or not account.is_admin:
        raise RuleError('Only staff can change the trial board settings.')
    return int(account.discord_id)


def present_settings():
    """The saved settings (or blanks), plus the server's channels and roles to choose from."""
    try:
        current = Settings.load(db.engine)
    except RuleError:
        current = None
    if current:
        values = {name: str(getattr(current, name)) for name in ID_FIELDS}
        values.update({name: [str(r) for r in getattr(current, name)] for name in ROLE_FIELDS})
        values.update({name: getattr(current, name) for name in Settings.DAYS})
    else:
        values = {**{name: '' for name in ID_FIELDS}, **{name: [] for name in ROLE_FIELDS}, **DEFAULT_DAYS}
    channels = list_discord_channels()
    return {
        'configured': current is not None,
        'settings': values,
        # None when the bot cannot be asked; the page then takes IDs by hand.
        'channels': [c for c in channels if c.get('type') == 'text'] if channels is not None else None,
        'roles': list_discord_roles(),
    }


def parse_settings(body):
    def snowflake(value):
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    def number(value):
        return value if type(value) is int else snowflake(value) if isinstance(value, str) else 0
    if not isinstance(body, dict) or not all(isinstance(body.get(name), list) for name in ROLE_FIELDS):
        raise RuleError('Choose a trial board channel, a staff channel and the roles.')
    return Settings(
        Settings.guild(), snowflake(body.get('queue_channel_id')), snowflake(body.get('staff_channel_id')),
        sorted({snowflake(r) for r in body['staff_role_ids']}), sorted({snowflake(r) for r in body['volunteer_role_ids']}),
        **{name: number(body.get(name)) for name in Settings.DAYS})


@app.route('/trial-board/site/settings', methods=['GET'])
@guarded
def trial_board_settings():
    require_admin(request.args.get('user_id'))
    return jsonify(present_settings())


@app.route('/trial-board/site/settings', methods=['PUT'])
@guarded
def trial_board_save_settings():
    body = request.get_json(silent=True) or {}
    actor = require_admin(body.get('user_id'))
    parse_settings(body.get('settings')).save(db.engine, actor)
    return jsonify(present_settings())
