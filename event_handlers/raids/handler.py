"""Raid Forever: scoring raid clears and raid uniques for teams.

KC — one raid clear, however many of the party report it.
    Every party member running Dink sends their own KILL_COUNT within seconds,
    each with the full party list. The first one creates a RaidClear; the rest
    fold into it (same KC trigger, overlapping party, inside
    CLEAR_DEDUPE_WINDOW). Each rostered player named in the merged party list
    is credited once, Dink or not, and earns the mode's base points plus a party
    bonus tiered on how many of THEIR team were in the party. A mixed party is
    therefore scored once per team, each at its own tier.

    Only Dink submissions score: they always carry `party` (a list, possibly
    empty). Manual KC submissions through the bot arrive with party None and
    are ignored, per the event rules.

LOOT / PET — a raid unique scores for the recipient's team.
    It also claims the featured raid's bounty when it is the team's first
    scoring drop in the current window, it came from the featured raid, and at
    least BOUNTY_MIN_TEAMMATES of the team were in the party.

Point values are read from the rule rows at read time (services/raids_service),
so this handler records facts and never stores a total.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import text

from app import db
from event_handlers.event_handler import (
    EventSubmission, NotificationAuthor, NotificationField, NotificationResponse
)
from helper.user_lookup import resolve_user
from models.new_events import (
    Action, Event, RaidClear, RaidClearCredit, RaidClearSubmission, RaidDrop, RaidDropRule,
    RaidKcRule, Team, TeamMember, Trigger,
)
from services import raids_rules as rules
from services import raids_service

DROP_TYPES = ('LOOT', 'DROP', 'PET')


def raids_handler(submission: EventSubmission) -> list[NotificationResponse]:
    if submission.type != 'KC' and submission.type not in DROP_TYPES:
        return []

    now = datetime.now(timezone.utc)
    events = Event.query.filter(
        Event.start_date <= now,
        Event.end_date >= now,
        Event.type == 'raids',
    ).all()
    if not events:
        return []

    notifications: list[NotificationResponse] = []
    for event in events:
        try:
            if submission.type == 'KC':
                notifications.extend(_score_clear(event, submission, now))
            else:
                notifications.extend(_score_drop(event, submission, now))
        except Exception:
            logging.exception(f"[RAIDS] scoring failed for event {event.id}")
            db.session.rollback()
    return notifications


# ── Shared ────────────────────────────────────────────────────────────────────

def _lock(key: str) -> None:
    """Serialise concurrent submissions for one key until this transaction ends.

    Party members' KCs land within the same second, on different worker
    threads; without this, two of them could each fail to see the other's clear
    and create two.
    """
    db.session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})


def _get_or_create_action(submission, user, now):
    """The Action row for this submission; reused when another handler made it."""
    if submission.request_id:
        existing = Action.query.filter_by(request_id=submission.request_id).first()
        if existing:
            return existing
    action = Action(
        player_id=user.id, type=submission.type, name=submission.trigger,
        source=submission.source, quantity=submission.quantity or 1,
        value=submission.totalValue, date=now, request_id=submission.request_id,
        party=submission.party,
    )
    db.session.add(action)
    db.session.flush()
    return action


def _match_rule(model, event_id, trigger_name):
    return (
        model.query
        .join(Trigger, Trigger.id == model.trigger_id)
        .filter(model.event_id == event_id,
                db.func.lower(Trigger.name) == (trigger_name or '').lower())
        .first()
    )


# ── Clears ────────────────────────────────────────────────────────────────────

def _score_clear(event, submission, now) -> list[NotificationResponse]:
    if submission.party is None:
        logging.info(f"[RAIDS] ignoring KC without a party list (manual?) from {submission.rsn}")
        return []

    rule = _match_rule(RaidKcRule, event.id, submission.trigger)
    if not rule:
        return []

    _lock(f"raids:{event.id}:{rule.id}")

    user = resolve_user(submission.rsn, submission.id)
    action = _get_or_create_action(submission, user, now) if user else None
    if action and RaidClearSubmission.query.filter_by(action_id=action.id).first():
        logging.warning(f"[RAIDS] duplicate KC request_id={submission.request_id!r}, skipping")
        db.session.rollback()
        return []

    party = rules.party_names(submission.party, submission.rsn)

    recent = (
        RaidClear.query
        .filter(RaidClear.event_id == event.id,
                RaidClear.kc_rule_id == rule.id,
                RaidClear.completed_at >= now - rules.CLEAR_DEDUPE_WINDOW)
        .order_by(RaidClear.completed_at.desc())
        .all()
    )
    # Every recent clear this party touches is the same raid. Members whose
    # Dink sends no party list land first as one-person clears; the submission
    # that carries the full list must absorb all of them, not just the first.
    overlapping = [c for c in recent if set(c.party) & set(party)]
    index = raids_service.roster_index(event.id)
    if user:
        _learn_alt(index, user, submission.rsn)
    if len(party) == 1:
        # No party list (common in CoX). If a teammate's clear of this same mode
        # landed seconds ago, it's the same raid: join it.
        team_id = index.get(party[0], (None, None))[1]
        cutoff = now - rules.PARTYLESS_GROUP_WINDOW
        if team_id:
            overlapping += [
                c for c in recent
                if c not in overlapping and c.completed_at >= cutoff
                and any(index.get(n, (None, None))[1] == team_id for n in c.party)
            ]
    clear = _merge_clears(overlapping) if overlapping else None

    if clear:
        merged = sorted(set(clear.party) | set(party))
        if merged != sorted(clear.party):
            clear.party = merged
    else:
        clear = RaidClear(event_id=event.id, kc_rule_id=rule.id, raid=rule.raid,
                          party=party, completed_at=now)
        db.session.add(clear)
        db.session.flush()

    if action:
        db.session.add(RaidClearSubmission(clear_id=clear.id, action_id=action.id))

    credited = {c.user_id for c in RaidClearCredit.query.filter_by(clear_id=clear.id).all()}
    added = 0
    for name in clear.party:
        member = index.get(name)
        if not member or member[0] in credited:
            continue
        user_id, team_id = member
        db.session.add(RaidClearCredit(clear_id=clear.id, team_id=team_id, user_id=user_id))
        credited.add(user_id)
        added += 1

    _award_late_bounties(event, clear, now)
    db.session.commit()
    logging.info(f"[RAIDS] clear {clear.id} ({rule.mode} {rule.raid}) from {submission.rsn}: "
                 f"+{added} credits, party={clear.party}")
    # Clears are deliberately silent: a busy evening is hundreds of them, and the
    # page's activity feed shows every one. Only drops are announced.
    return []


def _merge_clears(clears: list[RaidClear]) -> RaidClear:
    """Fold several clears of one raid into the earliest, moving their
    submissions and credits across, and return it."""
    keep = min(clears, key=lambda c: c.completed_at)
    credited = {c.user_id for c in RaidClearCredit.query.filter_by(clear_id=keep.id).all()}
    for other in clears:
        if other.id == keep.id:
            continue
        RaidClearSubmission.query.filter_by(clear_id=other.id).update({'clear_id': keep.id})
        for credit in RaidClearCredit.query.filter_by(clear_id=other.id).all():
            if credit.user_id in credited:
                db.session.delete(credit)
            else:
                credit.clear_id = keep.id
                credited.add(credit.user_id)
        keep.party = sorted(set(keep.party) | set(other.party))
        db.session.flush()
        db.session.delete(other)
    db.session.flush()
    return keep


def _learn_alt(index: dict, user, rsn: str | None) -> None:
    """Remember the name a rostered player is submitting from.

    Dink identifies the player by Discord id as well as by name, so a player on
    an alt still resolves to their account. Party lists only carry names,
    though, so an alt nobody saved would never be credited. When the submitter
    is rostered and this name is unknown, save it as their alt and add it to
    this call's index.
    """
    key = rules.normalize_rsn(rsn)
    if not key or key in index:
        return
    team_id = next((t for uid, t in index.values() if uid == user.id), None)
    if team_id is None:
        return
    index[key] = (user.id, team_id)
    if rsn not in (user.alt_names or []):
        user.alt_names = [*(user.alt_names or []), rsn]
        logging.info(f"[RAIDS] learned alt {rsn!r} for {user.runescape_name!r}")


def _award_late_bounties(event, clear, now) -> None:
    """Give the bounty to a drop that arrived before its clear showed 3+ teammates.

    A purple can land while the recipient's clear still holds only them (their
    own party-less KC); the full party arrives with a teammate's KC. Bounties
    found this way are recorded without a second Discord post.
    """
    window = raids_service.current_window(event.id, now)
    if not window or window.raid != clear.raid:
        return
    by_team: dict = {}
    for credit in RaidClearCredit.query.filter_by(clear_id=clear.id).all():
        by_team.setdefault(credit.team_id, []).append(credit.user_id)
    for team_id, user_ids in by_team.items():
        if len(user_ids) < rules.BOUNTY_MIN_TEAMMATES:
            continue
        _lock(f"raids:{event.id}:team:{team_id}")
        if RaidDrop.query.filter_by(bounty_window_id=window.id, team_id=team_id).first():
            continue
        drop = (
            RaidDrop.query
            .join(RaidDropRule, RaidDropRule.id == RaidDrop.drop_rule_id)
            .filter(RaidDrop.event_id == event.id,
                    RaidDrop.team_id == team_id,
                    RaidDrop.user_id.in_(user_ids),
                    RaidDrop.bounty_window_id.is_(None),
                    RaidDropRule.raid == clear.raid,
                    RaidDrop.created_at >= max(window.starts_at, now - rules.CLEAR_DEDUPE_WINDOW))
            .order_by(RaidDrop.created_at)
            .first()
        )
        if drop:
            drop.bounty_window_id = window.id
            drop.teammates_in_party = max(drop.teammates_in_party, len(user_ids))
            logging.info(f"[RAIDS] late bounty for team {team_id} on drop {drop.id}")


def _clear_teammates(event_id, raid, user_id, team_id, now) -> int:
    """Own-team players on the recipient's most recent clear of this raid."""
    clear = (
        RaidClear.query
        .join(RaidClearCredit, RaidClearCredit.clear_id == RaidClear.id)
        .filter(RaidClear.event_id == event_id,
                RaidClear.raid == raid,
                RaidClearCredit.user_id == user_id,
                RaidClear.completed_at >= now - rules.CLEAR_DEDUPE_WINDOW)
        .order_by(RaidClear.completed_at.desc())
        .first()
    )
    if not clear:
        return 0
    return RaidClearCredit.query.filter_by(clear_id=clear.id, team_id=team_id).count()


# ── Drops ─────────────────────────────────────────────────────────────────────

def _score_drop(event, submission, now) -> list[NotificationResponse]:
    rule = _match_rule(RaidDropRule, event.id, submission.trigger)
    if not rule:
        return []

    user = resolve_user(submission.rsn, submission.id)
    if not user:
        logging.warning(f"[RAIDS] user not found: rsn={submission.rsn}, discord_id={submission.id}")
        return []

    team = (
        Team.query.join(TeamMember, TeamMember.team_id == Team.id)
        .filter(Team.event_id == event.id, TeamMember.user_id == user.id)
        .first()
    )
    if not team:
        return []

    # One lock per team covers both the duplicate check and the bounty claim.
    _lock(f"raids:{event.id}:team:{team.id}")

    action = _get_or_create_action(submission, user, now)
    if RaidDrop.query.filter_by(action_id=action.id, drop_rule_id=rule.id).first():
        logging.warning(f"[RAIDS] duplicate drop request_id={submission.request_id!r}, skipping")
        db.session.rollback()
        return []

    # A pet can arrive as both a LOOT item and a PET notification.
    if RaidDrop.query.filter(
        RaidDrop.user_id == user.id,
        RaidDrop.drop_rule_id == rule.id,
        RaidDrop.created_at >= now - rules.DROP_DEDUPE_WINDOW,
    ).first():
        logging.info(f"[RAIDS] {submission.rsn} {submission.trigger!r} already scored moments ago, skipping")
        db.session.rollback()
        return []

    index = raids_service.roster_index(event.id)
    _learn_alt(index, user, submission.rsn)
    teammates = sum(
        1 for name in rules.party_names(submission.party, submission.rsn)
        if index.get(name, (None, None))[1] == team.id
    )
    # Dink often sends loot with an empty party list (most CoX members do), so
    # the recipient's clear is the better record of who was there.
    teammates = max(teammates, _clear_teammates(event.id, rule.raid, user.id, team.id, now))

    window = raids_service.current_window(event.id, now)
    bounty_window_id = None
    if (window and window.raid == rule.raid and teammates >= rules.BOUNTY_MIN_TEAMMATES
            and not RaidDrop.query.filter_by(bounty_window_id=window.id, team_id=team.id).first()):
        bounty_window_id = window.id

    db.session.add(RaidDrop(
        event_id=event.id, drop_rule_id=rule.id, team_id=team.id, user_id=user.id,
        action_id=action.id, bounty_window_id=bounty_window_id,
        teammates_in_party=max(teammates, 1), img_path=submission.img_path, created_at=now,
    ))
    db.session.commit()

    return _drop_notification(event, team, user, submission, rule, bounty_window_id is not None)


def _drop_notification(event, team, user, submission, rule, bounty) -> list[NotificationResponse]:
    # stabiliserver builds its webhook URL from thread_id; None would be dropped.
    if not event.thread_id:
        return []

    earned = rule.points + (rules.BOUNTY_POINTS if bounty else 0)
    row = next((s for s in raids_service.standings(event.id)['standings']
                if s['team_id'] == str(team.id)), None)
    description = f"Worth **{earned}** points for **{team.name}**."
    if bounty:
        description += f" Includes the **+{rules.BOUNTY_POINTS}** featured raid bounty!"

    return [NotificationResponse(
        threadId=event.thread_id,
        title=f"{submission.rsn} received {submission.trigger}!",
        color=0xA855F7 if bounty else 0xFF981F,
        description=description,
        author=NotificationAuthor(name=submission.rsn, icon_url=user.discord_avatar_url),
        fields=[NotificationField(name="Team Points", value=str(row['points'] if row else earned), inline=True)],
        thumbnailImage=submission.img_path,
    )]
