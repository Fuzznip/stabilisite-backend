"""Trial workflow, HTTP authorization and PostgreSQL concurrency regression tests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
import uuid
from flask import Flask
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from models.trial_board import assignments as S, metadata, state, jobs as J, trials as T
from services.trial_board import DAY, RuleError, TrialBoard
from services.trial_board_api import Settings, make_blueprint


def database_url():
    direct = os.getenv('TRIAL_BOARD_TEST_DATABASE_URL')
    url = sa.make_url(direct) if direct else sa.URL.create('postgresql+psycopg2', username=os.getenv('DATABASE_USERNAME', 'stability'),
        password=os.getenv('DATABASE_PASSWORD', 'stabilisite'), host='127.0.0.1', port=5432,
        database='stability_test')
    if not (url.database or '').endswith('_test'):
        raise RuntimeError('Trial-board tests require a database ending in _test')
    return url


class FakeMembers:
    """Stands in for services.trial_board_members.ClanMembers."""

    def __init__(self, promotes=True):
        self.calls, self.promotes, self.broken = [], promotes, False

    def _record(self, name, ident, result=True):
        if self.broken:
            raise RuntimeError('Discord is down')
        self.calls.append((name, ident))
        return result

    def remove(self, user):
        return self._record('remove', user)

    def promote(self, user):
        return self._record('promote', user, self.promotes)

    def channel_closed(self, channel):
        return self._record('channel_closed', channel)


class TrialBoardTests(unittest.TestCase):
    def setUp(self):
        self.schema = 'trial_test_' + uuid.uuid4().hex
        self.base = sa.create_engine(database_url())
        with self.base.begin() as c:
            c.execute(sa.schema.CreateSchema(self.schema))
        self.engine = self.base.execution_options(schema_translate_map={'new_stability': self.schema})
        metadata.create_all(self.engine)
        with self.engine.begin() as c:
            c.execute(state.insert().values(id=1))
        self.now = int(datetime(2026, 11, 6, 12, tzinfo=timezone.utc).timestamp())
        self.s = TrialBoard(self.engine, clock=lambda: self.now)
        self.cfg = Settings(1, 100, 200, [300], [400])
        self.flask = Flask(__name__)
        self.flask.register_blueprint(make_blueprint(lambda cfg: self.s, lambda: self.cfg))
        self.client = self.flask.test_client()
        self.env = patch.dict(os.environ, {'TRIAL_BOARD_ENABLED': 'true', 'TRIAL_BOARD_API_KEY': 'test-only-key'})
        self.env.start()
        self.staff = {'id': 99, 'role_ids': [300]}
        self.user = {'id': 1, 'role_ids': []}
        self.voucher = {'id': 10, 'role_ids': [400]}
        self.other = {'id': 11, 'role_ids': [400]}

    def tearDown(self):
        self.env.stop()
        with self.base.begin() as c:
            c.execute(sa.schema.DropSchema(self.schema, cascade=True))
        self.base.dispose()

    def call(self, action, actor=None, **data):
        return self.client.post('/trial-board/actions', headers={'X-Trial-Board-Key': 'test-only-key'},
            json={'guild_id': 1, 'action': action, 'data': data, 'actor': actor})

    def result(self, action, actor=None, **data):
        response = self.call(action, actor, **data)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json['result']

    def ready(self):
        self.s.sync_roles([10, 11])

    def trial(self, user=1):
        return self.s.create(user, 150 + user, 14, 99)

    def jobs(self, trial=None):
        """(kind, data) of every queued message, oldest first."""
        with self.engine.connect() as c:
            query = sa.select(J.c.kind, J.c.data).where(J.c.status != 'cancelled').order_by(J.c.id)
            if trial is not None:
                query = query.where(J.c.trial == trial)
            return [(r.kind, json.loads(r.data)) for r in c.execute(query)]

    def nudges(self, trial):
        return [data['event'] for kind, data in self.jobs(trial) if kind == 'nudge']

    def drain(self, worker='one'):
        """Deliver everything pending, as the bot would."""
        self.s.acquire_worker(worker)
        sent = []
        while job := self.s.next_job(worker):
            self.s.finish_job(job, 'sent', job['id'] + 1000, None)
            sent.append(job['kind'])
        return sent

    # ---- the workflow

    def test_end_to_end_via_http(self):
        self.result('roles', users=[10, 11])
        t = self.result('create', self.staff, applicant=1, channel=151, request_id='app:123')
        self.assertEqual((t['status'], t['deadline']), ('open', self.now + 14 * DAY))
        joined = self.result('join', self.voucher, applicant=1)
        self.assertEqual(joined['volunteers'], [10])
        self.assertEqual([k for k, _ in self.jobs(t['id'])], ['card', 'welcome', 'card', 'assigned'])
        self.result('vouch', self.voucher, number=t['id'], recommendation='recommend', notes='Listened and participated well.')
        self.result('vouch', self.other, applicant=1, recommendation='more_time', notes='Quiet but followed calls.')
        seen = self.result('get', self.user, number=t['id'])   # the trialist sees who joined, never who vouched
        self.assertEqual((seen['volunteers'], seen['vouches']), ([10], []))
        self.assertEqual(self.result('get', self.voucher, number=t['id'])['vouches'], [10, 11])
        self.assertNotIn('notes', json.dumps(seen))
        closed = self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual((closed['status'], closed['outcome']), ('closed', 'accepted'))
        self.assertFalse(any('users' in name and 'trial_board' not in name for name in metadata.tables))

    # ---- verdicts

    def with_members(self, promotes=True):
        """Swap in a board whose rank changes are recorded instead of made."""
        self.members = FakeMembers(promotes)
        self.s = TrialBoard(self.engine, clock=lambda: self.now, members=self.members)
        return self.members

    def staff_events(self, trial):
        return [data['event'] for kind, data in self.jobs(trial) if kind == 'staff']

    def test_failed_trial_tells_them_why_removes_them_and_closes_the_channel_a_day_later(self):
        members = self.with_members()
        t = self.trial()
        self.drain()
        # The trialist is shown the reason, so there has to be one.
        self.assertEqual(self.call('close', self.staff, number=t['id'], outcome='declined').status_code, 409)
        self.assertEqual(self.call('close', self.staff, number=t['id'], outcome='declined', reason=' no ').status_code, 409)
        closed = self.result('close', self.staff, number=t['id'], outcome='declined', reason='Did not turn up to either raid.')
        self.assertEqual((closed['status'], closed['outcome'], closed['reason']),
                         ('closed', 'declined', 'Did not turn up to either raid.'))
        self.assertEqual(members.calls, [('remove', 1)])            # out of the clan straight away
        self.assertEqual((closed['membership'], closed['archive_at']), (None, self.now + DAY))
        self.assertEqual(self.drain(), ['card', 'verdict', 'staff'])
        self.now += DAY - 60
        self.s.tick()
        self.assertEqual(self.drain(), [])                           # still open for closing words
        self.now += 60
        self.s.tick()
        self.s.tick()
        self.assertEqual(self.drain(), ['archive'])                  # once, however often the clock ticks
        self.assertEqual(members.calls, [('remove', 1), ('channel_closed', 151)])
        self.now += 5 * DAY
        self.s.tick()
        self.assertEqual((self.drain(), len(members.calls)), ([], 2))

    def test_approved_trial_promotes_at_the_deadline_then_closes_the_channel_a_day_later(self):
        members = self.with_members()
        t = self.trial()
        self.drain()
        self.now += 6 * DAY
        closed = self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual((closed['membership'], closed['archive_at']), ('promote', None))
        self.assertEqual(self.drain(), ['card', 'verdict', 'staff'])
        self.now += 8 * DAY - 60
        self.s.tick()
        self.assertEqual((members.calls, self.drain()), ([], []))    # not until the trial period ends
        self.now += 60
        self.s.tick()
        self.s.tick()
        self.assertEqual(members.calls, [('promote', 1)])
        self.assertEqual(self.staff_events(t['id']), ['closed', 'promoted'])   # staff set the in-game rank
        self.assertEqual(self.drain(), ['promoted', 'staff'])
        self.assertEqual(self.s.get(t['id'])['archive_at'], self.now + DAY)
        self.now += DAY
        self.s.tick()
        self.assertEqual(self.drain(), ['archive'])
        self.assertEqual(members.calls[-1], ('channel_closed', 151))

    def test_approval_after_the_deadline_promotes_at_once(self):
        members = self.with_members()
        t = self.trial()
        self.now += 15 * DAY
        self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual(members.calls, [('promote', 1)])
        self.assertEqual(self.s.get(t['id'])['archive_at'], self.now + DAY)

    def test_approved_trialist_who_left_is_not_promoted_and_staff_are_told(self):
        members = self.with_members(promotes=False)
        t = self.trial()
        self.now += 15 * DAY
        self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual(members.calls, [('promote', 1)])
        self.assertEqual(self.staff_events(t['id'])[-2:], ['closed', 'not_promoted'])
        self.assertNotIn('promoted', [kind for kind, _ in self.jobs(t['id'])])
        self.assertEqual(self.s.get(t['id'])['archive_at'], self.now + DAY)

    def test_a_rank_change_that_fails_is_tried_again(self):
        members = self.with_members()
        members.broken = True
        t = self.trial()
        self.result('close', self.staff, number=t['id'], outcome='declined', reason='Left the clan chat.')
        self.assertEqual(self.s.get(t['id'])['membership'], 'remove')
        members.broken = False
        self.s.tick()
        self.assertEqual((members.calls, self.s.get(t['id'])['membership']), ([('remove', 1)], None))

    def test_withdrawn_trial_is_only_recorded(self):
        members = self.with_members()
        t = self.trial()
        self.drain()
        closed = self.result('close', self.staff, number=t['id'], outcome='withdrawn')
        self.assertEqual((closed['membership'], closed['archive_at'], closed['reason']), (None, None, None))
        self.now += 30 * DAY
        self.s.tick()
        self.assertEqual((self.drain(), members.calls), (['card', 'staff'], []))

    def test_misclicked_approval_is_undone_and_the_trialist_is_told(self):
        members = self.with_members()
        t = self.trial()
        self.drain()
        self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual(self.drain(), ['card', 'verdict', 'staff'])
        undone = self.result('undo', self.staff, applicant=1)
        self.assertEqual((undone['status'], undone['outcome'], undone['membership'], undone['closed_at']),
                         ('open', None, None, None))
        self.assertEqual(self.drain(), ['card', 'undone', 'staff'])
        self.assertEqual(self.staff_events(t['id']), ['closed', 'undone'])
        self.now += 15 * DAY
        self.s.tick()
        self.assertEqual(members.calls, [])                          # never promoted
        # The verdict can be given again, and is announced again.
        self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual(members.calls, [('promote', 1)])
        self.assertIn('verdict', self.drain())

    def test_undo_before_the_verdict_went_out_sends_nothing(self):
        self.with_members()
        t = self.trial()
        self.drain()
        self.s.close(t['id'], 99, 'accepted')
        self.s.undo(t['id'], 99)
        self.assertEqual(self.drain(), ['card'])                     # verdict and staff note dropped

    def test_only_harmless_verdicts_can_be_undone(self):
        members = self.with_members()
        t = self.trial()
        self.assertEqual(self.call('undo', self.staff, number=t['id']).status_code, 409)       # still open
        self.s.close(t['id'], 99, 'declined', 'Did not turn up to either raid.')
        self.assertEqual(self.call('undo', self.staff, number=t['id']).status_code, 409)       # already removed
        other = self.trial(2)
        self.now += 15 * DAY
        self.s.close(other['id'], 99, 'accepted')                    # promoted at once
        self.assertEqual(members.calls[-1], ('promote', 2))
        self.assertEqual(self.call('undo', self.staff, number=other['id']).status_code, 409)
        third = self.trial(3)
        self.s.close(third['id'], 99, 'withdrawn')
        self.ready()
        self.assertEqual(self.call('undo', self.voucher, number=third['id']).status_code, 409)  # staff only
        self.assertEqual(self.result('undo', self.staff, number=third['id'])['status'], 'open')

    def test_trial_without_a_channel_has_nothing_to_archive(self):
        members = self.with_members()
        t = self.s.create(1, None, 14, 99)
        self.s.close(t['id'], 99, 'declined', 'Did not turn up to either raid.')
        self.now += 2 * DAY
        self.s.tick()
        self.assertNotIn('archive', self.drain())
        self.assertEqual(members.calls, [('remove', 1)])

    def test_transcript_receipt_may_name_any_channel_but_the_one_being_deleted(self):
        self.with_members()
        t = self.trial()
        self.s.close(t['id'], 99, 'declined', 'Did not turn up to either raid.')
        self.now += DAY
        while context := self.result('dispatch', worker='one'):
            job = context['job']
            ack = dict(worker='one', delivery=job['id'], claim_token=job['claim_token'], status='sent', message=7000 + job['id'])
            if job['kind'] != 'archive':
                self.result('ack', channel={'card': 100, 'staff': 200}.get(job['kind'], 151), **ack)
                continue
            self.assertEqual(context['trial']['reason'], 'Did not turn up to either raid.')
            self.assertEqual(self.call('ack', channel=151, **ack).status_code, 409)
            self.assertEqual(self.call('ack', channel=None, **ack).status_code, 409)
            self.result('ack', channel=555, **ack)
        self.assertEqual(self.members.calls[-1], ('channel_closed', 151))

    def test_channel_deleted_by_hand_is_forgotten_but_a_dropped_archive_is_not(self):
        members = self.with_members()
        for user, bot_found_it_gone in ((1, True), (2, False)):
            t = self.trial(user)
            self.s.close(t['id'], 99, 'declined', 'Did not turn up to either raid.')
            self.drain()
            self.now += DAY
            self.s.tick()
            self.s.acquire_worker('one')
            job = self.s.next_job('one')
            self.assertEqual(job['kind'], 'archive')
            if bot_found_it_gone:
                self.s.finish_job(job, 'cancelled')
            else:
                # Staff drop it on the website; the channel may well still exist.
                self.s.finish_job(job, 'uncertain')
                self.s.finish_job(job, 'cancelled', reconciliation=True)
        self.assertEqual([c for c in members.calls if c[0] == 'channel_closed'], [('channel_closed', 151)])

    def test_join_announces_the_volunteer_and_leave_withdraws_them(self):
        self.ready()
        t = self.trial()
        self.s.join(t['id'], 10)
        self.assertIn(('assigned', {'user': 10}), self.jobs(t['id']))
        with self.assertRaises(RuleError):
            self.s.join(t['id'], 10)
        self.s.join(t['id'], 11)
        self.assertEqual(self.s.get(t['id'])['volunteers'], [10, 11])
        self.s.leave(t['id'], 10)
        self.assertEqual(self.s.get(t['id'])['volunteers'], [11])
        self.assertIn(('left', {'user': 10}), self.jobs(t['id']))
        with self.assertRaises(RuleError):
            self.s.leave(t['id'], 10)
        self.s.join(t['id'], 10)   # and they can come back
        self.assertEqual(self.jobs(t['id']).count(('assigned', {'user': 10})), 2)

    def test_vouching_does_not_join_and_tells_the_trialist_nothing(self):
        self.ready()
        t = self.trial()
        self.s.vouch(t['id'], 10, 'recommend', 'Did a quick raid together.')
        after = self.s.get(t['id'])
        self.assertEqual((after['volunteers'], after['vouches']), ([], [10]))
        kinds = [k for k, _ in self.jobs(t['id'])]
        self.assertEqual(kinds, ['card', 'welcome', 'card', 'vouch'])   # nothing new for the trial channel
        self.assertEqual(self.s.join(t['id'], 10)['volunteers'], [10])   # and they can still join
        self.assertIn(('assigned', {'user': 10}), self.jobs(t['id']))
        with self.assertRaises(RuleError):
            self.s.vouch(t['id'], 10, 'recommend', 'A second opinion from me.')

    def test_board_member_edits_their_own_vouch_and_staff_see_the_new_version(self):
        self.ready()
        t = self.trial()
        self.assertEqual(self.call('edit_vouch', self.voucher, number=t['id'], recommendation='concern',
                                   notes='Nothing to edit yet.').status_code, 409)
        self.s.vouch(t['id'], 10, 'recommend', 'Did a quick raid together.')
        # Not yet posted: staff will read the edited version when it goes out; no second message.
        self.result('edit_vouch', self.voucher, number=t['id'], recommendation='more_time', notes='Quiet on second look.')
        self.assertEqual([d for k, d in self.jobs(t['id']) if k == 'vouch'], [{'feedback': 1}])
        self.assertEqual(self.drain().count('vouch'), 1)
        # Already posted: staff get the updated vouch.
        self.result('edit_vouch', self.voucher, number=t['id'], recommendation='concern', notes='Left mid-raid twice.')
        self.assertEqual([d for k, d in self.jobs(t['id']) if k == 'vouch'][-1], {'feedback': 1, 'edited': True})
        self.assertEqual([(v['recommendation'], v['notes']) for v in self.s.vouches(t['id'])],
                         [('concern', 'Left mid-raid twice.')])
        self.assertEqual(self.call('edit_vouch', self.other, number=t['id'], recommendation='concern',
                                   notes='Not my vouch to edit.').status_code, 409)
        self.assertEqual(self.call('edit_vouch', self.voucher, number=t['id'], recommendation='great',
                                   notes='x').status_code, 409)
        self.s.close(t['id'], 99, 'withdrawn')
        self.assertEqual(self.call('edit_vouch', self.voucher, number=t['id'], recommendation='recommend',
                                   notes='Too late now.').status_code, 409)

    def test_only_board_members_act_and_never_on_their_own_trial(self):
        self.ready()
        t = self.trial(1)
        note = dict(recommendation='recommend', notes='Went well overall.')
        for action, extra in (('join', {}), ('leave', {}), ('vouch', note)):
            self.assertEqual(self.call(action, self.user, number=t['id'], **extra).status_code, 409)
            self.assertEqual(self.call(action, {'id': 50, 'role_ids': [400]}, number=t['id'], **extra).status_code, 409)   # role not synced
            self.assertEqual(self.call(action, {'id': 10, 'role_ids': []}, number=t['id'], **extra).status_code, 409)     # synced but role gone
        own = self.trial(10)   # a board member who is themselves on trial
        self.assertEqual(self.call('join', self.voucher, number=own['id']).status_code, 409)
        self.assertEqual(self.call('vouch', self.voucher, number=own['id'], **note).status_code, 409)
        self.assertEqual(self.call('vouch', self.voucher, number=t['id'], recommendation='great', notes='x').status_code, 409)
        self.assertEqual(self.call('join', self.voucher, applicant=2).status_code, 409)   # no open trial
        self.assertEqual(self.call('close', self.voucher, number=t['id'], outcome='accepted').status_code, 409)
        self.s.close(t['id'], 99, 'withdrawn')
        self.assertEqual(self.call('join', self.voucher, number=t['id']).status_code, 409)
        self.assertEqual(self.call('vouch', self.voucher, number=t['id'], **note).status_code, 409)

    def test_who_can_read_trials(self):
        self.ready()
        t = self.trial(1)
        self.result('get', self.user, number=t['id'])
        self.result('get', self.voucher, number=t['id'])
        self.result('get', self.staff, number=t['id'])
        self.assertEqual(self.call('get', {'id': 2, 'role_ids': []}, number=t['id']).status_code, 409)
        self.assertEqual(self.call('list', self.user).status_code, 409)
        self.assertEqual(len(self.result('list', self.voucher)), 1)

    # ---- reminders

    def test_quiet_reminder_after_three_silent_days_rearms_on_activity(self):
        self.ready()
        t = self.trial()
        self.s.join(t['id'], 10)
        self.now += 3 * DAY - 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), [])
        self.now += 60
        self.s.tick()
        self.assertEqual(self.jobs(t['id'])[-1], ('nudge', {'event': 'quiet', 'dest': 'trial'}))
        self.now += 2 * DAY
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), ['quiet'])          # one reminder per silence
        self.assertTrue(self.result('activity', channel=151)['tracked'])
        self.assertFalse(self.result('activity', channel=999)['tracked'])
        self.now += 3 * DAY - 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']).count('quiet'), 1)   # they talked; clock restarted
        self.now += 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']).count('quiet'), 2)

    def test_board_is_pinged_when_nobody_picks_a_trial_up_for_two_days(self):
        self.ready()
        t = self.trial()
        self.now += 2 * DAY - 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), [])
        self.now += 60
        self.s.tick()
        self.assertEqual(self.jobs(t['id'])[-1], ('nudge', {'event': 'unclaimed', 'dest': 'queue'}))
        self.now += 4 * DAY
        self.s.tick()
        # Once, and no quiet reminder in a channel with no volunteer to talk to.
        self.assertEqual(self.nudges(t['id']), ['unclaimed'])

    def test_unclaimed_ping_rearms_when_the_last_volunteer_steps_back(self):
        self.ready()
        t = self.trial()
        self.now += DAY
        self.s.join(t['id'], 10)
        self.now += 2 * DAY
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), [])                 # picked up in time
        self.s.leave(t['id'], 10)
        self.now += 2 * DAY - 60
        self.s.tick()
        self.assertNotIn('unclaimed', self.nudges(t['id']))
        self.now += 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']).count('unclaimed'), 1)

    def test_week_reminder_only_without_vouches(self):
        self.ready()
        quiet, vouched = self.trial(1), self.trial(2)
        self.s.vouch(vouched['id'], 10, 'recommend', 'Ran a few raids together.')
        self.now += 7 * DAY
        self.s.tick()
        self.assertIn(('nudge', {'event': 'week', 'dest': 'queue'}), self.jobs(quiet['id']))
        self.assertEqual(self.nudges(vouched['id']), [])          # vouched trials are left alone
        self.s.tick()
        self.assertEqual(self.nudges(quiet['id']).count('week'), 1)

    def test_closing_reminder_five_days_out_then_staff_at_the_deadline(self):
        self.ready()
        t = self.trial()
        self.s.vouch(t['id'], 10, 'recommend', 'Ran a few raids together.')
        self.now += 9 * DAY - 60
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), [])
        self.now += 60
        self.s.tick()
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), ['closing'])
        self.now += 5 * DAY
        self.s.tick()
        self.assertEqual(self.jobs(t['id'])[-1], ('staff', {'event': 'deadline'}))
        self.assertEqual(self.s.get(t['id'])['status'], 'open')   # deadlines never decide anything

    # ---- more time

    def test_extending_before_the_end_adds_days_and_the_reminders_come_round_again(self):
        self.ready()
        t = self.trial()
        self.s.vouch(t['id'], 10, 'more_time', 'Only managed one raid so far.')
        self.now += 10 * DAY
        self.s.tick()
        self.drain()
        extended = self.result('extend', self.staff, applicant=1, days=7)
        self.assertEqual((extended['status'], extended['deadline']), ('open', t['created'] + 21 * DAY))
        self.s.tick()
        self.assertEqual(self.drain(), ['card', 'extended'])       # the last call for the old date is not repeated
        self.now += 6 * DAY
        self.s.tick()
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), ['closing', 'closing'])
        self.assertEqual(self.staff_events(t['id']), [])           # the old end date passed unremarked
        self.now += 5 * DAY
        self.s.tick()
        self.assertEqual(self.staff_events(t['id']), ['deadline'])

    def test_extending_an_overdue_trial_counts_from_now_and_staff_are_asked_again(self):
        members = self.with_members()
        self.ready()
        t = self.trial()
        self.s.vouch(t['id'], 10, 'more_time', 'Only managed one raid so far.')   # no reminders about missing help
        self.now += 20 * DAY
        self.s.tick()
        self.drain()
        extended = self.result('extend', self.staff, number=t['id'], days=3)
        self.assertEqual(extended['deadline'], self.now + 3 * DAY)
        self.s.tick()
        # Already inside the last-call window: the extension message has just given the date.
        self.assertEqual(self.drain(), ['card', 'extended'])
        self.now += 3 * DAY
        self.s.tick()
        self.assertEqual(self.staff_events(t['id']), ['deadline', 'deadline'])
        self.result('extend', self.staff, number=t['id'], days=10)
        self.result('close', self.staff, number=t['id'], outcome='accepted')
        self.assertEqual(members.calls, [])                        # promoted at the new date, not the old one
        self.now += 10 * DAY
        self.s.tick()
        self.assertEqual(members.calls, [('promote', 1)])

    def test_extending_drops_unsent_messages_about_the_old_date(self):
        t = self.trial()
        self.drain()
        self.now += 14 * DAY
        self.s.tick()                                              # staff notice queued, not sent
        self.s.extend(t['id'], 99, 7)
        self.s.extend(t['id'], 99, 7)
        self.assertEqual(self.drain(), ['card', 'extended'])       # one message, with the final date

    def test_only_staff_extend_and_only_open_trials_within_limits(self):
        self.ready()
        t = self.trial()
        for actor in (self.user, self.voucher):
            self.assertEqual(self.call('extend', actor, number=t['id'], days=7).status_code, 409)
        for days in (0, -1, 61, '7', 7.5, True, None, 50):         # 50: past the furthest allowed end
            self.assertEqual(self.call('extend', self.staff, number=t['id'], days=days).status_code, 409, days)
        self.assertEqual(self.s.get(t['id'])['deadline'], t['deadline'])
        self.s.close(t['id'], 99, 'accepted')
        self.assertEqual(self.call('extend', self.staff, number=t['id'], days=7).status_code, 409)

    def test_reminders_survive_later_changes_but_not_closing(self):
        self.ready()
        t = self.trial()
        self.now += 7 * DAY
        self.s.tick()
        self.s.join(t['id'], 10)   # bumps the revision; reminders must still go out
        sent = self.drain()
        self.assertIn('nudge', sent)
        self.assertEqual(sent.count('card'), 1)   # only the newest card is posted
        other = self.trial(2)
        self.now += 7 * DAY
        self.s.tick()
        self.s.close(other['id'], 99, 'withdrawn')
        self.assertNotIn('nudge', self.drain())

    def test_paused_board_sends_nothing(self):
        self.ready()
        t = self.trial()
        self.s.pause(True, 99)
        self.now += 8 * DAY
        self.s.tick()
        self.assertEqual(self.nudges(t['id']), [])
        self.s.acquire_worker('one')
        self.assertIsNone(self.s.next_job('one'))

    # ---- board membership follows the Discord role

    def test_discord_role_drives_board_membership(self):
        self.assertTrue(self.result('role', user=10, present=True)['changed'])
        self.assertFalse(self.result('role', user=10, present=True)['changed'])
        self.assertTrue(self.s.volunteer(10)['approved'])
        self.result('role', user=10, present=False)
        self.assertFalse(self.s.volunteer(10)['approved'])
        self.result('role', user=10, present=True)
        self.assertTrue(self.s.volunteer(10)['approved'])

    def test_full_role_sync_adds_and_removes_members(self):
        for user in (10, 11):
            self.s.sync_role(user, True)
        self.assertEqual(self.result('roles', users=[11, 12])['changed'], 2)
        self.assertFalse(self.s.volunteer(10)['approved'])
        self.assertTrue(self.s.volunteer(11)['approved'])
        self.assertTrue(self.s.volunteer(12)['approved'])
        self.assertEqual(self.result('roles', users=[11, 12])['changed'], 0)

    def test_transport_signals_are_bot_only_and_validated(self):
        self.assertEqual(self.call('role', self.staff, user=10, present=True).status_code, 409)
        self.assertEqual(self.call('roles', self.staff, users=[10]).status_code, 409)
        self.assertEqual(self.call('activity', self.staff, channel=151).status_code, 409)
        self.assertEqual(self.call('role', user=10, present='yes').status_code, 409)
        self.assertEqual(self.call('roles', users='10').status_code, 409)
        self.assertEqual(self.call('roles', users=[True]).status_code, 409)
        self.assertIsNone(self.s.volunteer(10))
        for gone in ('approve', 'disable', 'capacity', 'availability', 'propose', 'confirm', 'reopen'):
            self.assertEqual(self.call(gone, self.staff, user=11, number=1).status_code, 409)

    # ---- keys, pause, idempotency

    def test_disabled_or_missing_dedicated_key_fails_closed(self):
        os.environ.pop('TRIAL_BOARD_API_KEY')
        self.assertEqual(self.call('bootstrap').status_code, 401)
        os.environ['TRIAL_BOARD_API_KEY'] = 'test-only-key'
        os.environ['TRIAL_BOARD_ENABLED'] = 'false'
        self.assertEqual(self.call('bootstrap').status_code, 503)

    def test_wrong_guild_bad_actor_and_bool_ids_rejected(self):
        payload = dict(guild_id=2, action='bootstrap', data={}, actor=None)
        self.assertEqual(self.client.post('/trial-board/actions', json=payload, headers={'X-Trial-Board-Key': 'test-only-key'}).status_code, 403)
        self.assertEqual(self.call('health', {'id': True, 'role_ids': [300]}).status_code, 409)
        self.assertEqual(self.call('health', self.user).status_code, 409)
        self.assertEqual(self.call('dispatch', self.user, worker='test').status_code, 409)

    def test_board_runs_until_staff_pause_it(self):
        self.assertFalse(self.result('bootstrap')['paused'])
        self.result('create', self.staff, applicant=1, channel=151, request_id='a')
        self.assertEqual(self.call('pause', self.user).status_code, 409)
        self.result('pause', self.staff)
        self.assertEqual(self.call('create', self.staff, applicant=2, channel=152, request_id='b').status_code, 409)
        self.assertIsNone(self.result('dispatch', worker='test'))
        self.result('resume', self.staff)
        self.assertEqual(self.result('dispatch', worker='test')['job']['kind'], 'card')

    def test_bot_reports_a_problem_without_pausing_and_clears_it(self):
        self.assertIsNone(self.s.problem())
        self.result('problem', message='Trial board channel: visible to @everyone.')
        self.assertEqual(self.s.problem(), 'Trial board channel: visible to @everyone.')
        self.assertFalse(self.s.paused())
        self.result('problem', message=None)
        self.assertIsNone(self.s.problem())
        # Older bots asked for a pause here; that is now only a recorded problem.
        self.result('suspend')
        self.assertFalse(self.s.paused())
        self.assertIsNotNone(self.s.problem())
        self.assertEqual(self.call('problem', self.staff, message='x').status_code, 409)
        self.assertEqual(self.call('problem', message='x' * 301).status_code, 409)
        self.assertEqual(self.call('problem', message=5).status_code, 409)

    def test_bootstrap_lists_the_channels_to_watch(self):
        self.ready()
        self.trial(1)
        closed = self.trial(2)
        self.s.close(closed['id'], 99, 'withdrawn')
        self.s.create(3, None, 14, 99)
        boot = self.result('bootstrap')
        self.assertEqual(boot['channels'], [151])
        self.assertEqual(self.result('channels'), [151])
        self.assertEqual(boot['config']['quiet_days'], 3)

    def test_board_reads_trial_channels_until_they_are_archived(self):
        self.with_members()
        t, withdrawn = self.trial(1), self.trial(2)
        self.s.close(withdrawn['id'], 99, 'withdrawn')
        self.s.close(t['id'], 99, 'accepted')
        self.assertEqual(self.result('bootstrap')['board_channels'], [151])   # waiting for the promotion
        self.now += 14 * DAY
        self.s.tick()
        self.assertEqual(self.result('bootstrap')['board_channels'], [151])   # its day of closing words
        self.now += DAY
        self.s.tick()
        self.assertEqual(self.result('bootstrap')['board_channels'], [])

    def test_migration_frees_board_members_who_only_vouched(self):
        self.ready()
        t = self.trial()
        self.s.join(t['id'], 10)
        self.s.vouch(t['id'], 10, 'recommend', 'Joined, then vouched.')
        self.s.vouch(t['id'], 11, 'recommend', 'Only ever vouched.')
        with self.engine.begin() as c:   # what vouching used to do
            c.execute(S.insert().values(trial=t['id'], user_id=11, created=self.now))
        path = Path(__file__).parents[1] / 'migrations/versions/034_trial_vouch_is_not_joining.py'
        spec = importlib.util.spec_from_file_location('migration_034', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with self.base.begin() as c, patch.object(migration, 'op') as op:
            op.execute.side_effect = lambda sql: c.execute(sa.text(sql.replace('new_stability', self.schema)))
            migration.upgrade()
        after = self.s.get(t['id'])
        self.assertEqual((after['volunteers'], after['vouches']), ([10], [10, 11]))

    def test_request_id_replays_even_after_close_or_pause(self):
        self.ready()
        t = self.s.create(1, 151, 14, 99, 'app:123')
        self.s.close(t['id'], 99, 'withdrawn')
        self.s.pause(True, 99)
        replay = self.s.create(1, 151, 14, 99, 'app:123')
        self.assertEqual(replay['id'], t['id'])
        self.assertTrue(replay['replayed'])
        with self.assertRaises(RuleError):
            self.s.create(2, 151, 14, 99, 'app:123')

    def test_intake_trial_can_start_paused_without_a_channel(self):
        self.s.pause(True, 99)
        with self.assertRaises(RuleError):
            self.s.create(1, 151, 14, 99)
        t = self.s.create(1, None, 14, None, external_key='application:a:1', allow_paused=True)
        self.assertIsNone(t['channel'])
        self.assertEqual(t['deadline'], self.now + 14 * DAY)
        self.assertTrue(self.s.create(1, None, 14, None, external_key='application:a:1', allow_paused=True)['replayed'])

    def test_concurrent_start_requests_create_one_trial(self):
        self.ready()
        barrier = threading.Barrier(2)
        def start(_):
            barrier.wait()
            return self.s.create(1, 151, 14, 99, 'app:123')
        with ThreadPoolExecutor(2) as pool:
            rows = list(pool.map(start, range(2)))
        self.assertEqual(len({t['id'] for t in rows}), 1)
        self.assertEqual(sorted(t['replayed'] for t in rows), [False, True])

    def test_concurrent_joins_record_each_volunteer_once(self):
        self.ready()
        t = self.trial()
        barrier = threading.Barrier(2)
        def join(_):
            barrier.wait()
            try:
                self.s.join(t['id'], 10)
                return True
            except RuleError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(join, range(2))), [False, True])
        self.assertEqual(self.s.get(t['id'])['volunteers'], [10])

    # ---- delivery

    def test_worker_takeover_does_not_resend_ambiguous_message(self):
        self.ready()
        self.trial()
        self.assertTrue(self.s.acquire_worker('one'))
        job = self.s.next_job('one')
        self.assertFalse(self.s.acquire_worker('two'))
        self.now += 301
        self.assertTrue(self.s.acquire_worker('two'))
        self.assertEqual(self.s.job(job['id'])['status'], 'uncertain')
        self.assertIsNone(self.s.next_job('two'))
        with self.assertRaises(RuleError):
            self.s.finish_job(job, 'sent', 999, 100)

    def test_lost_claim_response_expires_even_if_same_worker_stays_alive(self):
        self.ready()
        self.trial()
        self.s.acquire_worker('one')
        job = self.s.next_job('one')
        self.now += 241
        self.s.acquire_worker('one')
        self.s.tick()
        self.assertEqual(self.s.job(job['id'])['status'], 'uncertain')
        self.assertIsNone(self.s.next_job('one'))

    def test_receipt_retry_is_idempotent_and_wrong_destination_rejected(self):
        self.ready()
        self.trial()
        context = self.result('dispatch', worker='one')
        job = context['job']
        self.assertEqual(job['kind'], 'card')
        self.assertEqual(self.call('ack', worker='one', delivery=job['id'], claim_token=job['claim_token'], status='sent', message=999, channel=200).status_code, 409)
        for _ in range(2):
            self.result('ack', worker='one', delivery=job['id'], claim_token=job['claim_token'], status='sent', message=999, channel=100)
        self.assertEqual(self.s.get(job['trial'])['card'], 999)

    def test_each_message_must_land_where_it_was_meant_to(self):
        self.ready()
        t = self.trial()                       # channel 151
        self.s.join(t['id'], 10)
        self.s.vouch(t['id'], 10, 'concern', 'Left mid-raid without a word.')
        self.now += 9 * DAY
        expected = {'card': 100, 'welcome': 151, 'assigned': 151, 'vouch': 200, 'nudge': 151}
        seen = {}
        while context := self.result('dispatch', worker='one'):
            job = context['job']
            if job['kind'] == 'vouch':
                self.assertEqual(context['feedback']['notes'], 'Left mid-raid without a word.')
            else:
                self.assertNotIn('feedback', context)
            wrong = 100 if expected[job['kind']] != 100 else 200
            ack = dict(worker='one', delivery=job['id'], claim_token=job['claim_token'], status='sent', message=5000 + job['id'])
            self.assertEqual(self.call('ack', channel=wrong, **ack).status_code, 409)
            self.result('ack', channel=expected[job['kind']], **ack)
            seen[job['kind']] = seen.get(job['kind'], 0) + 1
        self.assertEqual(set(seen), set(expected))

    def test_bot_can_drop_a_reminder_that_is_no_longer_needed(self):
        self.ready()
        t = self.trial()
        self.drain()
        self.now += 3 * DAY
        context = self.result('dispatch', worker='one')
        self.assertEqual(context['job']['kind'], 'nudge')
        job = context['job']
        self.result('ack', worker='one', delivery=job['id'], claim_token=job['claim_token'], status='cancelled')
        self.assertEqual(self.s.job(job['id'])['status'], 'cancelled')
        self.assertEqual(self.s.issues(), [])
        self.assertEqual(t['id'], job['trial'])

    def test_reconciliation_requires_staff_and_matching_destination(self):
        self.ready()
        self.trial()
        context = self.result('dispatch', worker='one')
        job = context['job']
        self.result('ack', worker='one', delivery=job['id'], claim_token=job['claim_token'], status='uncertain')
        self.assertEqual(self.call('recover', self.user, delivery=job['id'], status='pending').status_code, 409)
        self.assertEqual(self.call('recover', self.staff, delivery=job['id'], status='sent', message=999, channel=200).status_code, 409)
        self.assertEqual([(i['id'], i['applicant']) for i in self.s.issues()], [(job['id'], 1)])
        self.result('recover', self.staff, delivery=job['id'], status='sent', message=999, channel=100)
        self.assertEqual(self.s.issues(), [])

    def test_staff_can_resend_or_drop_a_message_that_did_not_send(self):
        self.ready()
        self.trial()

        def fail_next():
            job = self.result('dispatch', worker='one')['job']
            self.result('ack', worker='one', delivery=job['id'], claim_token=job['claim_token'], status='failed')
            return job
        job = fail_next()
        self.assertIsNone(self.result('dispatch', worker='one'))      # the trial waits on it
        self.result('recover', self.staff, delivery=job['id'], status='pending')
        again = fail_next()
        self.assertEqual(again['id'], job['id'])
        self.result('recover', self.staff, delivery=job['id'], status='cancelled')
        self.assertEqual(self.s.job(job['id'])['status'], 'cancelled')
        self.assertEqual(self.s.issues(), [])
        self.assertNotEqual(self.result('dispatch', worker='one')['job']['id'], job['id'])
        # Only something unresolved can be settled.
        self.assertEqual(self.call('recover', self.staff, delivery=job['id'], status='cancelled').status_code, 409)

    # ---- settings live in the database

    def test_settings_seed_once_from_the_old_variables_then_the_database_wins(self):
        names = dict(TRIAL_BOARD_GUILD_ID='1', TRIAL_BOARD_QUEUE_CHANNEL_ID='100', TRIAL_BOARD_STAFF_CHANNEL_ID='200',
                     TRIAL_BOARD_STAFF_ROLE_IDS='300', TRIAL_BOARD_VOLUNTEER_ROLE_IDS='400,401', TRIAL_BOARD_QUIET_DAYS='4')
        with patch.dict(os.environ, names):
            self.assertIsNone(Settings.stored(self.engine))
            seeded = Settings.load(self.engine)
            self.assertEqual((seeded.queue_channel_id, seeded.volunteer_role_ids, seeded.quiet_days), (100, [400, 401], 4))
            # Changing the variables afterwards changes nothing: staff edit the database copy.
            with patch.dict(os.environ, {'TRIAL_BOARD_QUEUE_CHANNEL_ID': '999'}):
                self.assertEqual(Settings.load(self.engine).queue_channel_id, 100)
            Settings(1, 110, 200, [300], [400], 21, 3, 7, 5, 2).save(self.engine, 99)
            saved = Settings.load(self.engine)
            self.assertEqual((saved.queue_channel_id, saved.trial_days, saved.volunteer_role_ids), (110, 21, [400]))

    def test_unset_board_says_so_and_bad_settings_are_refused(self):
        clear = {name: '' for name in ('TRIAL_BOARD_QUEUE_CHANNEL_ID', 'TRIAL_BOARD_STAFF_CHANNEL_ID',
                                       'TRIAL_BOARD_STAFF_ROLE_IDS', 'TRIAL_BOARD_VOLUNTEER_ROLE_IDS')}
        with patch.dict(os.environ, {'TRIAL_BOARD_GUILD_ID': '1', **clear}):
            with self.assertRaisesRegex(RuleError, 'has not been set up'):
                Settings.load(self.engine)
            for bad in (Settings(1, 100, 100, [300], [400]),        # same channel twice
                        Settings(1, 100, 200, [300], [300]),        # one role doing both jobs
                        Settings(1, 100, 200, [], [400]),
                        Settings(1, 0, 200, [300], [400]),
                        Settings(1, 100, 200, [300], [400], trial_days=61)):
                with self.assertRaises(RuleError):
                    bad.save(self.engine, 99)
            self.assertIsNone(Settings.stored(self.engine))
        with patch.dict(os.environ, {'TRIAL_BOARD_GUILD_ID': ''}):
            with self.assertRaisesRegex(RuleError, 'TRIAL_BOARD_GUILD_ID'):
                Settings.load(self.engine)

    # ---- schema

    def test_migrations_build_the_model_schema_and_reverse(self):
        metadata.drop_all(self.engine)
        versions = Path(__file__).resolve().parents[1] / 'migrations/versions'

        def load(name):
            spec = importlib.util.spec_from_file_location(name.replace('.', '_'), versions / name)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
        created, simplified = load('024_add_trial_board.py'), load('026_simplify_trial_board.py')
        running, settings = load('027_trial_board_runs_by_default.py'), load('029_trial_board_settings.py')
        verdicts = load('033_trial_verdicts.py')
        # Alembic's column operations ignore the schema translation these tests
        # isolate themselves with, so point those migrations at the test schema.
        simplified.SCHEMA = running.SCHEMA = settings.SCHEMA = verdicts.SCHEMA = self.schema

        def columns():
            inspector = sa.inspect(self.base)
            return {table: {c['name']: c['nullable'] for c in inspector.get_columns(table, schema=self.schema)}
                    for table in inspector.get_table_names(schema=self.schema)}
        with self.engine.begin() as c:
            with Operations.context(MigrationContext.configure(c)):
                created.upgrade()
                simplified.upgrade()
                self.assertTrue(c.execute(sa.select(state.c.paused)).scalar_one())
                running.upgrade()
                settings.upgrade()
                verdicts.upgrade()
            self.assertFalse(c.execute(sa.select(state.c.paused)).scalar_one())
        migrated = columns()
        expected = {t.name: {c.name: c.nullable for c in t.columns} for t in metadata.sorted_tables}
        self.assertEqual(migrated, expected)
        with self.engine.begin() as c:
            with Operations.context(MigrationContext.configure(c)):
                verdicts.downgrade()
                settings.downgrade()
                running.downgrade()
                simplified.downgrade()
            c.execute(sa.select(sa.column('owner'), sa.column('windows'), sa.column('duration'))
                      .select_from(sa.table('trial_board_trials', schema=self.schema)))
            with Operations.context(MigrationContext.configure(c)):
                created.downgrade()
        self.assertEqual(columns(), {})
