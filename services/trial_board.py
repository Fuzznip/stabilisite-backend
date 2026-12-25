"""Trial rules and durable outbox, using the backend's PostgreSQL engine.

A trial opens when an application is accepted. Board members attach themselves
to it, arrange things with the trialist in the trial's Discord channel, and
leave vouches for staff, who give the verdict. There is no scheduling here;
the only clockwork is a few reminders and what follows a verdict.

A verdict ends the trial at once and then plays out by itself:

- declined: the trialist is told why in their channel and leaves the clan
  straight away; a day later the channel is saved as a transcript and deleted.
- accepted: the trialist is told they become a Quester when the trial period
  ends. At the deadline (or at once, if it has passed) they are promoted, staff
  are pinged to set the in-game rank, and a day after that the channel is
  saved and deleted.
- withdrawn: recorded and nothing more.

Staff can undo an approval until the promotion happens, and a withdrawal at
any time; the trial is open again and anyone already told is told it was a
mistake. A failed trial cannot be undone: the trialist has left the clan.

Every write locks one state row. This serializes checks across backend
processes, rather than relying on a bot's in-memory lock.
"""
from contextlib import contextmanager
import json
import logging
import re
import time
import uuid
import sqlalchemy as sa
from models.trial_board import (
    state, volunteers as V, trials as T, assignments as S, feedback as F, jobs as J, audit as A, requests as R)

log = logging.getLogger(__name__)

DAY = 86400
OPEN = T.c.status.not_in(['closed', 'cancelled'])
# Where each kind of message is delivered unless the job says otherwise.
# `transcript` is the bot's own transcripts channel: `archive` saves the trial
# channel there and then deletes it.
DESTINATIONS = {'card': 'queue', 'welcome': 'trial', 'assigned': 'trial', 'left': 'trial', 'extended': 'trial',
                'vouch': 'staff', 'staff': 'staff', 'verdict': 'trial', 'promoted': 'trial', 'undone': 'trial',
                'archive': 'transcript'}
# How long a trial channel stays open for closing words once its verdict has played out.
CLOSING_WORDS = DAY
# The longest a trial can be started for, and the furthest away an extension can put its end.
MAX_DAYS = 60


class RuleError(ValueError):
    pass


class TrialBoard:
    def __init__(self, engine, clock=time.time, quiet_days=3, vouch_days=7, closing_days=5, unclaimed_days=2,
                 members=None):
        """`members` carries out a verdict's rank changes (see
        services.trial_board_members). Without it verdicts are recorded and
        announced but nobody's rank or channel record changes."""
        self.engine, self.clock, self.members = engine, clock, members
        self.unclaimed = unclaimed_days * DAY
        self.quiet, self.vouch_after, self.closing = quiet_days * DAY, vouch_days * DAY, closing_days * DAY

    def now(self):
        return int(self.clock())

    @contextmanager
    def tx(self):
        with self.engine.begin() as c:
            settings = c.execute(sa.select(state).where(state.c.id == 1).with_for_update()).mappings().first()
            if not settings:
                raise RuleError('Trial tables are not initialized. Apply the backend migration.')
            yield c

    @staticmethod
    def one(c, table, condition, required=True):
        row = c.execute(sa.select(table).where(condition)).mappings().first()
        if row is None and required:
            raise RuleError('Trial, board member or delivery not found.')
        return dict(row) if row else None

    def row(self, c, trial):
        """A trial with the board members attached to it and who has vouched."""
        t = self.one(c, T, T.c.id == trial)
        t['volunteers'] = list(c.execute(
            sa.select(S.c.user_id).where(S.c.trial == trial).order_by(S.c.created, S.c.user_id)).scalars())
        t['vouches'] = list(c.execute(sa.select(F.c.author).where(F.c.trial == trial).order_by(F.c.id)).scalars())
        return t

    def audit(self, c, actor, action, trial=None):
        c.execute(A.insert().values(actor=actor, action=action, trial=trial, created=self.now()))

    def require_running(self, c):
        if c.execute(sa.select(state.c.paused).where(state.c.id == 1)).scalar_one():
            raise RuleError('The trial board is paused. Ask staff to resume it.')

    def paused(self):
        with self.engine.connect() as c:
            return c.execute(sa.select(state.c.paused).where(state.c.id == 1)).scalar_one()

    def pause(self, value, actor):
        with self.tx() as c:
            c.execute(state.update().where(state.c.id == 1).values(paused=value))
            self.audit(c, actor, 'pause' if value else 'resume')

    def problem(self):
        """What the bot last said is stopping it from sending, or None."""
        with self.engine.connect() as c:
            return c.execute(sa.select(state.c.problem).where(state.c.id == 1)).scalar_one()

    def report_problem(self, text):
        """The bot found (or, with None, no longer has) a channel or configuration problem."""
        if text is not None and (not isinstance(text, str) or not 1 <= len(text.strip()) <= 300):
            raise RuleError('Describe the problem in 1–300 characters, or clear it.')
        with self.tx() as c:
            c.execute(state.update().where(state.c.id == 1).values(problem=text.strip() if text else None))

    # ---- board membership: the Discord role is the source of truth

    def volunteer(self, user):
        with self.engine.connect() as c:
            return self.one(c, V, V.c.user_id == user, False)

    def _apply_role(self, c, user, present):
        v = self.one(c, V, V.c.user_id == user, False)
        if present and v is None:
            c.execute(V.insert().values(user_id=user, approved=True))
        elif (v is not None) and v['approved'] != present:
            c.execute(V.update().where(V.c.user_id == user).values(approved=present))
        else:
            return False
        self.audit(c, None, 'role_granted' if present else 'role_removed')
        return True

    def sync_role(self, user, present):
        """One member gained or lost the trial board role."""
        with self.tx() as c:
            return self._apply_role(c, user, present)

    def sync_roles(self, users):
        """Replace board membership with the full set of current role holders."""
        holders = set(users)
        with self.tx() as c:
            known = set(c.execute(sa.select(V.c.user_id).where(V.c.approved)).scalars())
            changed = [self._apply_role(c, user, True) for user in sorted(holders)]
            changed += [self._apply_role(c, user, False) for user in sorted(known - holders)]
            return sum(changed)

    def _board_member(self, c, t, user):
        v = self.one(c, V, V.c.user_id == user, False)
        if user == t['applicant'] or not v or not v['approved']:
            raise RuleError('Only trial board members can do that, and not on their own trial.')

    # ---- trials

    def enqueue(self, c, t, kind, data=None, suffix='', once=False):
        """Queue a Discord message. `once` jobs survive later changes to the trial."""
        key = f"{t['id']}:{kind}:{suffix}" if once else f"{t['id']}:{t['revision']}:{kind}:{suffix}"
        if c.execute(sa.select(J.c.id).where(J.c.dedupe == key)).first() is None:
            c.execute(J.insert().values(dedupe=key, trial=t['id'], revision=t['revision'],
                                        kind=kind, data=json.dumps(data or {}), created=self.now()))

    def get(self, trial):
        with self.engine.connect() as c:
            return self.row(c, trial)

    def list(self, active=True):
        with self.engine.connect() as c:
            query = sa.select(T.c.id).order_by(T.c.deadline, T.c.id)
            if active:
                query = query.where(OPEN)
            return [self.row(c, ident) for ident in c.execute(query).scalars().all()]

    def open_trial_for(self, applicant):
        with self.engine.connect() as c:
            found = c.execute(sa.select(T.c.id).where(T.c.applicant == applicant, OPEN)).scalar()
        if found is None:
            raise RuleError('They have no open trial. Ask staff to start one.')
        return found

    def last_closed_for(self, applicant):
        with self.engine.connect() as c:
            found = c.execute(sa.select(T.c.id).where(T.c.applicant == applicant, T.c.status == 'closed')
                              .order_by(T.c.id.desc())).scalar()
        if found is None:
            raise RuleError('They have no closed trial.')
        return found

    def changed(self, c, trial):
        c.execute(T.update().where(T.c.id == trial).values(revision=T.c.revision + 1))
        t = self.row(c, trial)
        self.enqueue(c, t, 'card')
        return t

    def create(self, applicant, channel, days, actor, external_key=None, allow_paused=False):
        if type(days) is not int or not 1 <= days <= MAX_DAYS:
            raise RuleError('Use a trial length of 1–60 days.')
        with self.tx() as c:
            if external_key is not None:
                if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,100}', external_key):
                    raise RuleError('Use a stable request ID (1–100 simple characters).')
                previous = self.one(c, R, R.c.request_key == external_key, False)
                if previous:
                    if (previous['applicant'], previous['channel']) != (applicant, channel):
                        raise RuleError('This request ID was already used with different details.')
                    return dict(self.row(c, previous['trial']), replayed=True)
            if not allow_paused:
                self.require_running(c)
            if c.execute(sa.select(T.c.id).where(T.c.applicant == applicant, OPEN)).first():
                raise RuleError('This member already has an open trial.')
            ident = c.execute(T.insert().values(applicant=applicant, channel=channel, created=self.now(),
                                               deadline=self.now() + days * DAY).returning(T.c.id)).scalar_one()
            t = self.row(c, ident)
            if external_key:
                c.execute(R.insert().values(request_key=external_key, applicant=applicant, channel=channel, trial=ident))
            self.enqueue(c, t, 'card')
            self.enqueue(c, t, 'welcome', once=True)
            self.audit(c, actor, 'start', ident)
            return dict(t, replayed=False)

    def _open(self, c, trial):
        t = self.row(c, trial)
        if t['status'] in ('closed', 'cancelled'):
            raise RuleError('This trial is already closed.')
        return t

    def join(self, trial, user):
        """A board member says they will help; the trialist is told in their channel."""
        with self.tx() as c:
            self.require_running(c)
            t = self._open(c, trial)
            self._board_member(c, t, user)
            if user in t['volunteers']:
                raise RuleError('You are already on this trial.')
            c.execute(S.insert().values(trial=trial, user_id=user, created=self.now()))
            # A new volunteer restarts the quiet clock: they have a few days to say hello.
            c.execute(T.update().where(T.c.id == trial).values(last_activity=self.now()))
            t = self.changed(c, trial)
            self.enqueue(c, t, 'assigned', {'user': user}, str(user))
            self.audit(c, user, 'join', trial)
            return t

    def leave(self, trial, user):
        with self.tx() as c:
            self.require_running(c)
            t = self._open(c, trial)
            if user not in t['volunteers']:
                raise RuleError('You are not on this trial.')
            c.execute(S.delete().where(S.c.trial == trial, S.c.user_id == user))
            t = self.changed(c, trial)
            self.enqueue(c, t, 'left', {'user': user}, str(user))
            self.audit(c, user, 'leave', trial)
            return t

    @staticmethod
    def _check_vouch(recommendation, notes):
        if recommendation not in ('recommend', 'more_time', 'concern') or not isinstance(notes, str) or not 5 <= len(notes.strip()) <= 1800:
            raise RuleError('Choose recommend/more_time/concern and write 5–1800 characters.')

    def vouch(self, trial, user, recommendation, notes):
        """A board member's private note to staff. It does not put them on the trial:
        the trialist can see who is, and must never learn that or when someone vouched."""
        self._check_vouch(recommendation, notes)
        with self.tx() as c:
            self.require_running(c)
            t = self._open(c, trial)
            self._board_member(c, t, user)
            if user in t['vouches']:
                raise RuleError('You already vouched on this trial. Edit it on the website instead.')
            ident = c.execute(F.insert().values(trial=trial, author=user, recommendation=recommendation,
                notes=notes.strip(), created=self.now()).returning(F.c.id)).scalar_one()
            t = self.changed(c, trial)
            self.enqueue(c, t, 'vouch', {'feedback': ident}, str(ident), once=True)
            self.audit(c, user, 'vouch', trial)
            return t

    def edit_vouch(self, trial, user, recommendation, notes):
        """A board member changes their own vouch while the trial is open. Staff are shown
        the new version, unless the original has not been posted yet (it is read at send time)."""
        self._check_vouch(recommendation, notes)
        with self.tx() as c:
            self.require_running(c)
            t = self._open(c, trial)
            self._board_member(c, t, user)
            ident = c.execute(sa.select(F.c.id).where(F.c.trial == trial, F.c.author == user)).scalar()
            if ident is None:
                raise RuleError('You have not vouched on this trial yet.')
            c.execute(F.update().where(F.c.id == ident).values(recommendation=recommendation, notes=notes.strip()))
            t = self.changed(c, trial)
            waiting = c.execute(sa.select(J.c.data).where(
                J.c.trial == trial, J.c.kind == 'vouch', J.c.status == 'pending')).scalars()
            if not any(json.loads(data)['feedback'] == ident for data in waiting):
                self.enqueue(c, t, 'vouch', {'feedback': ident, 'edited': True}, f"{ident}:{t['revision']}", once=True)
            self.audit(c, user, 'edit_vouch', trial)
            return t

    def vouches(self, trial, author=None):
        """Vouches on a trial with their notes; pass `author` for just that member's own."""
        query = sa.select(F).where(F.c.trial == trial)
        if author is not None:
            query = query.where(F.c.author == author)
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(query.order_by(F.c.id)).mappings()]

    def extend(self, trial, actor, days):
        """Staff give an open trial more time, before or after its end date has passed.

        Days count from the end date, or from now if that is already behind us, so
        an overdue trial gets all of them. The end-of-trial reminders come round
        again for the new date.
        """
        if type(days) is not int or not 1 <= days <= MAX_DAYS:
            raise RuleError(f'Extend by 1 to {MAX_DAYS} days.')
        with self.tx() as c:
            self.require_running(c)
            t = self._open(c, trial)
            now = self.now()
            deadline = max(now, t['deadline']) + days * DAY
            if deadline > now + MAX_DAYS * DAY:
                raise RuleError(f'A trial cannot end more than {MAX_DAYS} days from now.')
            # Messages about the old end date: drop what has not gone out.
            stale = [f'{trial}:staff:deadline', f'{trial}:nudge:closing']
            c.execute(J.update().where(J.c.trial == trial, J.c.status == 'pending', sa.or_(
                J.c.dedupe.in_(stale), J.c.kind == 'extended')).values(status='cancelled'))
            # Free their keys so they are sent again for the new date.
            c.execute(J.update().where(J.c.dedupe.in_(stale)).values(
                dedupe=J.c.dedupe + f":before:{t['revision']}"))
            c.execute(T.update().where(T.c.id == trial).values(deadline=deadline))
            t = self.changed(c, trial)
            self.enqueue(c, t, 'extended')
            if deadline - now <= self.closing:
                # The closing reminder is due already, but the extension message says
                # when the trial ends: count the reminder as dealt with.
                self.enqueue(c, t, 'nudge', {'event': 'closing'}, 'closing', once=True)
                c.execute(J.update().where(J.c.dedupe == stale[1]).values(status='cancelled'))
            self.audit(c, actor, f'extend:{days}', trial)
            return t

    def close(self, trial, actor, outcome, reason=None):
        """Staff's verdict. Ends the trial now; see the module docstring for what follows."""
        if outcome not in ('accepted', 'declined', 'withdrawn'):
            raise RuleError('Choose accepted, declined or withdrawn.')
        if reason is not None and not isinstance(reason, str):
            raise RuleError('The reason must be text.')
        reason = (reason or '').strip()
        if len(reason) > 1000 or (outcome == 'declined' and len(reason) < 5):
            raise RuleError('Say why the trial failed in 5–1000 characters. The trialist is shown this.')
        with self.tx() as c:
            self.require_running(c)
            self._open(c, trial)
            now = self.now()
            values = dict(status='closed', outcome=outcome, reason=reason or None, closed_at=now)
            if outcome == 'declined':
                values.update(membership='remove', archive_at=now + CLOSING_WORDS)
            elif outcome == 'accepted':
                # The channel's last day starts once they have been promoted.
                values.update(membership='promote')
            c.execute(T.update().where(T.c.id == trial).values(**values))
            t = self.changed(c, trial)
            # Keyed by revision: a verdict that was taken back can be given again.
            if outcome != 'withdrawn':
                self.enqueue(c, t, 'verdict', suffix=f"verdict:{t['revision']}", once=True)
            self.enqueue(c, t, 'staff', {'event': 'closed'}, f"closed:{t['revision']}", once=True)
            self.audit(c, actor, 'close:' + outcome, trial)
        self.settle()
        return self.get(trial)

    @staticmethod
    def undoable(t):
        """A verdict can be taken back only while nothing it set in motion has happened:
        approved but not yet promoted, or withdrawn. A failed trialist is already out of the clan."""
        return t['status'] == 'closed' and (
            t['outcome'] == 'withdrawn' or (t['outcome'] == 'accepted' and t['membership'] == 'promote'))

    def undo(self, trial, actor):
        """Staff gave a verdict by mistake. The trial is open again as if it had not been given."""
        with self.tx() as c:
            self.require_running(c)
            t = self.row(c, trial)
            if not self.undoable(t):
                raise RuleError('Only an approval whose promotion has not happened yet, or a withdrawal, can be undone.')
            if c.execute(sa.select(T.c.id).where(T.c.applicant == t['applicant'], OPEN)).first():
                raise RuleError('This member already has another open trial.')
            # What the verdict queued: drop what has not gone out, correct what has.
            told = {'verdict': False, 'staff': False}
            for job in c.execute(sa.select(J.c.id, J.c.kind, J.c.status).where(
                    J.c.trial == trial, J.c.kind.in_(list(told)), J.c.created >= t['closed_at'])).all():
                if job.status == 'pending':
                    c.execute(J.update().where(J.c.id == job.id).values(status='cancelled'))
                elif job.status != 'cancelled':
                    told[job.kind] = True
            c.execute(T.update().where(T.c.id == trial).values(
                status='open', outcome=None, reason=None, closed_at=None, membership=None))
            t = self.changed(c, trial)
            if told['verdict']:
                self.enqueue(c, t, 'undone', suffix=f"undone:{t['revision']}", once=True)
            if told['staff']:
                self.enqueue(c, t, 'staff', {'event': 'undone'}, f"undone:{t['revision']}", once=True)
            self.audit(c, actor, 'undo', trial)
            return t

    # ---- what a verdict still owes

    def settle(self):
        """Carry out the rank changes that have come due. Safe to call as often as you like.

        Each change is made under the state lock, so two callers (the bot's
        poll and someone loading the Trials page) cannot both act on one trial.
        A failure is logged and tried again on the next call; both changes are
        idempotent.
        """
        if self.members is None:
            return
        now = self.now()
        with self.engine.connect() as c:
            if c.execute(sa.select(state.c.paused).where(state.c.id == 1)).scalar_one():
                return
            due = c.execute(sa.select(T.c.id, T.c.applicant, T.c.membership).where(
                T.c.status == 'closed', T.c.membership.is_not(None),
                sa.or_(T.c.membership == 'remove', T.c.deadline <= now)).order_by(T.c.id)).all()
        for trial, applicant, change in due:
            try:
                self._settle(trial, applicant, change)
            except Exception as error:
                log.error('Rank change after trial %s failed (%s); it will be tried again', trial, type(error).__name__)

    def _settle(self, trial, applicant, change):
        with self.tx() as c:
            t = self.row(c, trial)
            if t['membership'] != change:
                return   # another caller got there first
            done = bool(self.members.remove(applicant) if change == 'remove' else self.members.promote(applicant))
            values = dict(membership=None)
            if change == 'promote':
                values['archive_at'] = self.now() + CLOSING_WORDS
            c.execute(T.update().where(T.c.id == trial).values(**values))
            if change == 'promote':
                if done:
                    self.enqueue(c, t, 'promoted', suffix='promoted', once=True)
                # Not done: they left or changed rank since the verdict. Staff are told either way.
                self.enqueue(c, t, 'staff', {'event': 'promoted' if done else 'not_promoted'}, 'promoted', once=True)
            self.audit(c, None, f"{change}:{'done' if done else 'skipped'}", trial)

    # ---- activity and reminders

    def channels(self):
        """Trial channels the bot should watch for conversation."""
        with self.engine.connect() as c:
            return list(c.execute(sa.select(T.c.channel).where(OPEN, T.c.channel.is_not(None))).scalars())

    def board_channels(self):
        """Every trial channel the board can read: open trials, and closed ones until they are archived."""
        with self.engine.connect() as c:
            return list(c.execute(sa.select(T.c.channel).where(T.c.channel.is_not(None), sa.or_(
                OPEN, T.c.membership.is_not(None), T.c.archive_at.is_not(None))).distinct()).scalars())

    def activity(self, channel):
        """Someone wrote in a trial channel. Returns False for channels with no open trial."""
        with self.engine.begin() as c:
            return c.execute(T.update().where(T.c.channel == channel, OPEN)
                             .values(last_activity=self.now())).rowcount > 0

    def tick(self):
        """Queue the reminders that have come due. Safe to call as often as you like."""
        with self.tx() as c:
            if c.execute(sa.select(state.c.paused).where(state.c.id == 1)).scalar_one():
                return
            now = self.now()
            c.execute(J.update().where(J.c.status == 'sending', J.c.claimed_at < now - 240).values(
                status='uncertain', error='Delivery lease expired; inspect Discord before retrying'))
            for ident in c.execute(sa.select(T.c.id).where(OPEN)).scalars().all():
                t = self.row(c, ident)
                in_channel = 'trial' if t['channel'] else 'queue'
                if now >= t['deadline']:
                    self.enqueue(c, t, 'staff', {'event': 'deadline'}, 'deadline', once=True)
                    continue
                if now >= t['deadline'] - self.closing:
                    self.enqueue(c, t, 'nudge', {'event': 'closing', 'dest': in_channel}, 'closing', once=True)
                if t['vouches']:
                    continue  # the board has done its part; staff decide from here
                if now >= t['created'] + self.vouch_after:
                    # To the board only: the trialist must not learn whether anyone has vouched.
                    self.enqueue(c, t, 'nudge', {'event': 'week', 'dest': 'queue'}, 'week', once=True)
                if not t['volunteers']:
                    # Nobody has picked it up: ping the board, once per time it sits unclaimed.
                    left = c.execute(sa.select(sa.func.max(A.c.created)).where(
                        A.c.trial == ident, A.c.action == 'leave')).scalar()
                    since = max(t['created'], left or 0)
                    if now - since >= self.unclaimed:
                        self.enqueue(c, t, 'nudge', {'event': 'unclaimed', 'dest': 'queue'},
                                     f'unclaimed:{since}', once=True)
                    continue
                # Quiet: nobody has written since a volunteer joined or the last message.
                # One reminder per silence; it re-arms once someone talks again.
                since = max(t['created'], t['last_activity'] or 0)
                if now - since >= self.quiet and (t['nudged'] or 0) < since:
                    self.enqueue(c, t, 'nudge', {'event': 'quiet', 'dest': in_channel}, f'quiet:{since}', once=True)
                    c.execute(T.update().where(T.c.id == ident).values(nudged=now))
            # Closed trials whose day for closing words is over: save and delete the channel.
            for ident in c.execute(sa.select(T.c.id).where(T.c.status == 'closed', T.c.archive_at <= now)).scalars().all():
                t = self.row(c, ident)
                if t['channel']:
                    self.enqueue(c, t, 'archive', suffix='archive', once=True)
                c.execute(T.update().where(T.c.id == ident).values(archive_at=None))
        self.settle()

    # ---- delivery worker

    def acquire_worker(self, owner):
        with self.tx() as c:
            current = c.execute(sa.select(state).where(state.c.id == 1)).mappings().one()
            if current['worker'] != owner and (current['expires'] or 0) > self.now():
                return False
            if current['worker'] != owner:
                c.execute(J.update().where(J.c.status == 'sending').values(status='uncertain', error='Worker stopped during delivery'))
            c.execute(state.update().where(state.c.id == 1).values(worker=owner, expires=self.now() + 300))
            return True

    def next_job(self, worker):
        with self.tx() as c:
            current = c.execute(sa.select(state).where(state.c.id == 1)).mappings().one()
            if current['paused'] or current['worker'] != worker or (current['expires'] or 0) <= self.now():
                return None
            blocked = sa.select(J.c.trial).where(J.c.status.in_(['sending', 'uncertain', 'failed']))
            for row in c.execute(sa.select(J).where(J.c.status == 'pending', J.c.trial.not_in(blocked)).order_by(J.c.id)).mappings().all():
                job = dict(row)
                t = self.one(c, T, T.c.id == job['trial'])
                closed = t['status'] in ('closed', 'cancelled')
                stale_card = job['kind'] == 'card' and job['revision'] != t['revision']
                pointless = closed and job['kind'] in ('welcome', 'assigned', 'nudge', 'extended')
                if stale_card or pointless:
                    c.execute(J.update().where(J.c.id == job['id']).values(status='cancelled'))
                    continue
                token = str(uuid.uuid4())
                c.execute(J.update().where(J.c.id == job['id']).values(status='sending', claim_token=token, claimed_at=self.now()))
                return dict(job, claim_token=token)
            return None

    def finish_job(self, job, status, message=None, channel=None, error=None, reconciliation=False):
        if status not in ('sent', 'failed', 'uncertain', 'pending', 'cancelled'):
            raise RuleError('Invalid delivery result.')
        with self.tx() as c:
            current = self.one(c, J, J.c.id == job['id'])
            if reconciliation:
                # Staff settle it: send again, record where it landed, or drop it.
                if current['status'] not in ('failed', 'uncertain') or status not in ('pending', 'sent', 'cancelled'):
                    raise RuleError('Only unresolved deliveries can be reconciled.')
            elif current['status'] != 'sending' or not job.get('claim_token') or job['claim_token'] != current['claim_token']:
                # Idempotent acknowledgement after a lost HTTP response.
                if current['status'] == status and current['message'] == message and current['channel'] == channel and job.get('claim_token') == current['claim_token']:
                    return
                raise RuleError('Delivery claim expired or changed. Inspect current status.')
            c.execute(J.update().where(J.c.id == job['id']).values(status=status, message=message, channel=channel, error=error))
            if status == 'sent' and current['kind'] == 'card':
                c.execute(T.update().where(T.c.id == current['trial']).values(card=message))
            archived = None
            # Sent: saved and deleted. Cancelled by the bot: it found the channel already deleted.
            if current['kind'] == 'archive' and (status == 'sent' or (status == 'cancelled' and not reconciliation)):
                archived = c.execute(sa.select(T.c.channel).where(T.c.id == current['trial'])).scalar()
        if archived and self.members is not None:
            # The channel is gone; a later application must be given a new one.
            try:
                self.members.channel_closed(archived)
            except Exception as error:
                log.error('Could not forget a deleted trial channel (%s)', type(error).__name__)

    def job(self, ident):
        with self.engine.connect() as c:
            return self.one(c, J, J.c.id == ident)

    def issues(self):
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(
                sa.select(J.c.id, J.c.trial, J.c.kind, J.c.status, T.c.applicant)
                .join(T, T.c.id == J.c.trial)
                .where(J.c.status.in_(['uncertain', 'failed'])).order_by(J.c.id)).mappings()]

    def feedback_record(self, ident):
        with self.engine.connect() as c:
            return self.one(c, F, F.c.id == ident)
