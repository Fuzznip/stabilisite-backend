"""Authenticated bot-to-backend interface. Never expose the bot key in a browser.

Discord identity/roles are asserted by the trusted bot, not by website clients.
The backend repeats staff/board/participant checks on every operation.
"""
from dataclasses import dataclass, asdict
import hmac
import json
import logging
import os
import re
from flask import Blueprint, jsonify, request
from services.trial_board import DESTINATIONS, RuleError, TrialBoard

log = logging.getLogger(__name__)


def ident(value, label='ID'):
    if type(value) is not int or not 0 < value < 2**63:
        raise RuleError(f'{label} must be a positive integer Discord/database ID.')
    return value


@dataclass(frozen=True)
class Settings:
    guild_id: int
    queue_channel_id: int
    staff_channel_id: int
    staff_role_ids: list[int]
    volunteer_role_ids: list[int]
    trial_days: int = 14
    # Reminders: channel silent this long; no vouch this long after the start;
    # this long before the trial ends; no volunteer this long after the start.
    quiet_days: int = 3
    vouch_days: int = 7
    closing_days: int = 5
    unclaimed_days: int = 2

    @classmethod
    def from_env(cls):
        def roles(name):
            return [int(x.strip()) for x in os.environ.get(name, '').split(',') if x.strip()]

        def days(name, default):
            return int(os.getenv(name, str(default)))
        try:
            result = cls(int(os.getenv('TRIAL_BOARD_GUILD_ID', '0')),
                int(os.getenv('TRIAL_BOARD_QUEUE_CHANNEL_ID', '0')),
                int(os.getenv('TRIAL_BOARD_STAFF_CHANNEL_ID', '0')),
                roles('TRIAL_BOARD_STAFF_ROLE_IDS'), roles('TRIAL_BOARD_VOLUNTEER_ROLE_IDS'),
                days('TRIAL_BOARD_TRIAL_DAYS', 14), days('TRIAL_BOARD_QUIET_DAYS', 3),
                days('TRIAL_BOARD_VOUCH_DAYS', 7), days('TRIAL_BOARD_CLOSING_DAYS', 5),
                days('TRIAL_BOARD_UNCLAIMED_DAYS', 2))
            for value in [result.guild_id, result.queue_channel_id, result.staff_channel_id, *result.staff_role_ids, *result.volunteer_role_ids]:
                ident(value)
            if (not result.staff_role_ids or not result.volunteer_role_ids or
                set(result.staff_role_ids) & set(result.volunteer_role_ids) or
                result.queue_channel_id == result.staff_channel_id or
                not 1 <= result.trial_days <= 60 or
                not all(1 <= value <= 60 for value in (result.quiet_days, result.vouch_days, result.closing_days,
                                                    result.unclaimed_days))):
                raise ValueError()
            return result
        except (ValueError, RuleError):
            raise RuleError('Set valid backend trial channel, role and reminder configuration.')


def build_board(engine, settings):
    return TrialBoard(engine, quiet_days=settings.quiet_days, vouch_days=settings.vouch_days,
                      closing_days=settings.closing_days, unclaimed_days=settings.unclaimed_days)


class Controller:
    def __init__(self, service, settings):
        self.s, self.cfg = service, settings

    def run(self, action, data, actor):
        if not isinstance(data, dict):
            raise RuleError('data must be an object.')
        staff = False
        user = None
        if actor is not None:
            if not isinstance(actor, dict) or set(actor) != {'id', 'role_ids'}:
                raise RuleError('Supply the Discord actor and current roles.')
            user = ident(actor['id'])
            roles = actor['role_ids']
            if not isinstance(roles, list) or len(roles) > 250:
                raise RuleError('Invalid actor roles.')
            for role in roles:
                ident(role, 'Role ID')
            staff = bool(set(roles) & set(self.cfg.staff_role_ids))

        def require_staff():
            if not staff:
                raise RuleError('This action is for configured staff roles only.')

        def on_board():
            v = self.s.volunteer(user)
            return bool(v and v['approved'] and set(actor['role_ids']) & set(self.cfg.volunteer_role_ids))

        def require_board():
            if not on_board():
                raise RuleError('You need the trial board role in Discord first.')

        def target():
            """A trial by number, or the open trial of a named member."""
            if data.get('number') is not None:
                return ident(data['number'], 'Trial ID')
            return self.s.open_trial_for(ident(data.get('applicant'), 'Member ID'))

        internal = {'bootstrap', 'dispatch', 'ack', 'suspend', 'problem', 'role', 'roles', 'activity', 'channels'}
        if action in internal:
            if actor is not None:
                raise RuleError('This operation is for the Discord transport only.')
            if action == 'bootstrap':
                return {'config': asdict(self.cfg), 'paused': self.s.paused(), 'channels': self.s.channels()}
            if action == 'channels':
                return self.s.channels()
            if action == 'problem':
                # The bot holds its messages while a channel or its configuration is
                # wrong, says so here for staff to see on the website, and clears
                # it (message null) once fixed. Nothing needs resuming afterwards.
                self.s.report_problem(data.get('message'))
                return None
            if action == 'suspend':
                # Bots from before `problem` existed. It no longer pauses the board.
                self.s.report_problem('The bot found a problem with the trial channels or its configuration.')
                return None
            if action == 'role':
                if type(data.get('present')) is not bool:
                    raise RuleError('Say whether the member holds the trial board role.')
                return {'changed': self.s.sync_role(ident(data.get('user')), data['present'])}
            if action == 'roles':
                users = data.get('users')
                if not isinstance(users, list) or len(users) > 5000:
                    raise RuleError('Supply the current trial board role holders.')
                return {'changed': self.s.sync_roles([ident(u) for u in users])}
            if action == 'activity':
                return {'tracked': self.s.activity(ident(data.get('channel'), 'Channel ID'))}
            worker = data.get('worker', '')
            if not isinstance(worker, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,64}', worker):
                raise RuleError('Invalid worker identity.')
            if action == 'dispatch':
                if not self.s.acquire_worker(worker):
                    return None
                self.s.tick()
                job = self.s.next_job(worker)
                if job is None:
                    return None
                context = {'job': job, 'trial': self.s.get(job['trial'])}
                if job['kind'] == 'vouch':
                    context['feedback'] = self.s.feedback_record(json.loads(job['data'])['feedback'])
                return context
            job = self.s.job(ident(data.get('delivery'), 'Delivery ID'))
            job['claim_token'] = data.get('claim_token')
            status = data.get('status')
            # `cancelled`: the bot found the message was no longer needed.
            if status not in ('sent', 'failed', 'uncertain', 'cancelled'):
                raise RuleError('Invalid delivery result.')
            message, channel = data.get('message'), data.get('channel')
            if message is not None:
                ident(message, 'Message ID')
            if status == 'sent':
                self.check_destination(job, channel)
                if message is None:
                    raise RuleError('A sent delivery needs its Discord message ID.')
            self.s.finish_job(job, status, message, channel, 'Discord transport failure' if status in ('failed', 'uncertain') else None)
            return None

        if user is None:
            raise RuleError('A Discord actor is required.')
        if action == 'volunteer':
            return self.s.volunteer(user)
        if action in {'pause', 'resume', 'health', 'create', 'close', 'job', 'recover'}:
            require_staff()
            if action in ('pause', 'resume'):
                self.s.pause(action == 'pause', user)
            elif action == 'health':
                return {'paused': self.s.paused(), 'issues': self.s.issues()}
            elif action == 'create':
                channel, applicant = ident(data.get('channel')), ident(data.get('applicant'))
                if channel in (self.cfg.queue_channel_id, self.cfg.staff_channel_id):
                    raise RuleError('Choose a separate private application channel.')
                key = data.get('request_id')
                if not isinstance(key, str):
                    raise RuleError('A stable request ID is required.')
                return self.s.create(applicant, channel, self.cfg.trial_days, user, external_key=key)
            elif action == 'close':
                return self.s.close(target(), user, data.get('outcome'))
            elif action == 'job':
                return self.s.job(ident(data.get('delivery')))
            elif action == 'recover':
                job = self.s.job(ident(data.get('delivery')))
                status = data.get('status')
                # pending: send it again. sent: here is where it landed. cancelled: drop it.
                if status not in ('pending', 'sent', 'cancelled'):
                    raise RuleError('Choose a retry, a verified receipt, or to drop the message.')
                if status == 'sent':
                    ident(data.get('message'), 'Message ID')
                    self.check_destination(job, data.get('channel'))
                self.s.finish_job(job, status, data.get('message'), data.get('channel'), reconciliation=True)
            return None
        if action == 'list':
            if not staff:
                require_board()
            return self.s.list()[:100]
        if action in ('join', 'leave', 'vouch'):
            require_board()
            trial = target()
            if action == 'join':
                return self.s.join(trial, user)
            if action == 'leave':
                return self.s.leave(trial, user)
            return self.s.vouch(trial, user, data.get('recommendation'), data.get('notes'))
        if action == 'get':
            t = self.s.get(target())
            if not staff and user != t['applicant']:
                require_board()
            return t
        raise RuleError('Unknown trial action.')

    def check_destination(self, job, channel):
        t = self.s.get(job['trial'])
        dest = json.loads(job['data']).get('dest') or DESTINATIONS.get(job['kind'], 'trial')
        expected = {'queue': self.cfg.queue_channel_id, 'staff': self.cfg.staff_channel_id}.get(dest, t['channel'])
        if channel != expected:
            raise RuleError('Delivery receipt does not match its configured destination.')


def make_blueprint(service_factory, settings_factory=Settings.from_env):
    bp = Blueprint('trial_board', __name__)

    @bp.post('/trial-board/actions')
    def actions():
        expected = os.environ.get('TRIAL_BOARD_API_KEY', '')
        provided = request.headers.get('X-Trial-Board-Key', '')
        if not expected or not hmac.compare_digest(expected.encode(), provided.encode()):
            return jsonify(error='Invalid trial-board API key'), 401
        if os.getenv('TRIAL_BOARD_ENABLED', 'false').lower() != 'true':
            return jsonify(error='Backend trial coordination is disabled'), 503
        if request.content_length is not None and request.content_length > 32768:
            return jsonify(error='Request too large'), 413
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or set(payload) != {'guild_id', 'action', 'data', 'actor'}:
            return jsonify(error='Supply guild_id, action, data and actor'), 400
        try:
            settings = settings_factory()
            if type(payload['guild_id']) is not int or payload['guild_id'] != settings.guild_id:
                return jsonify(error='Wrong trial server'), 403
            if not isinstance(payload['action'], str):
                raise RuleError('Invalid action.')
            service = service_factory(settings)
            return jsonify(result=Controller(service, settings).run(payload['action'], payload['data'], payload['actor']))
        except RuleError as error:
            return jsonify(error=str(error)), 409
        except Exception as error:
            # Never expose SQL, notes, actor payloads or keys in logs/errors.
            log.error('Trial-board action %r failed (%s)', payload.get('action'), type(error).__name__)
            return jsonify(error='Trial backend unavailable. Check status before retrying.'), 503
    return bp
