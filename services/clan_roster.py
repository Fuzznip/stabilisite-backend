"""Keeps the backend's picture of the clan in step with the in-game clan.

sync_roster() reads the member list from Wise Old Man, compares it with
clan_accounts and records what changed: joins, leaves, name changes, and
accounts gaining or losing the alt (Miner) rank. Staff are told in Discord.

What a sync changes on its own:
- Name changes are applied to the owner: a main's old name moves to
  previous_names, an alt's name is swapped in alt_names.
- A main with no owner is linked to the site user of the same name.
Leaving the clan is only reported; membership, rank and Discord roles are left
to staff. Alts are linked to their owner by staff, on the site's clan page
(link_account).
"""
import datetime
import logging
import os
import uuid
from typing import Dict, List, Optional

from sqlalchemy import text

from app import db
from helper import wise_old_man
from helper.discord_helper import discord_sync_enabled, send_discord_channel_message
from models.clan_roster import (
    EVENT_BECAME_ALT, EVENT_JOINED, EVENT_LEFT, EVENT_NAME_CHANGED, EVENT_NO_LONGER_ALT,
    ClanAccount, ClanRosterEvent,
)
from models.models import EventTeamMemberMappings, EventTeams, Users

STAFF_ROLE = "Staff"
# Used when CLAN_ROSTER_CHANNEL_ID isn't set; created staff-only if missing.
ROSTER_CHANNEL = "clan-roster"
ROSTER_CATEGORY = "Applications"
# Discord allows 2000 characters.
MESSAGE_LIMIT = 1900
# A sync that would mark more than this share of the clan as gone is refused:
# far likelier a bad Wise Old Man sync than a real exodus.
MAX_LEAVING_SHARE = 0.5
# Postgres advisory lock so two syncs can't record the same changes twice.
SYNC_LOCK = 5932_0001


class RosterRejected(Exception):
    """The fetched roster looks wrong; nothing was changed."""


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def normalize(name: Optional[str]) -> str:
    """Names compare equal across Wise Old Man, Dink and the game regardless of
    case, underscores and dashes."""
    return (name or "").replace("_", " ").replace("-", " ").strip().lower()


def _dedupe(names) -> List[str]:
    seen, kept = set(), []
    for name in names:
        key = normalize(name)
        if key and key not in seen:
            seen.add(key)
            kept.append(name)
    return kept


# --- Sync ---------------------------------------------------------------------

def sync_roster(now: Optional[datetime.datetime] = None) -> dict:
    """Pull the roster from Wise Old Man, record the changes and tell staff.

    Returns {"result": ...}: "disabled" (no WOM_GROUP_ID), "failed" (with a
    reason; nothing changed), "busy" (another sync is running), "baseline"
    (first run: the roster was stored without reporting 300 joins) or "synced".
    """
    now = now or _now()
    try:
        members = wise_old_man.fetch_group_members()
    except wise_old_man.WomError as error:
        logging.error(str(error))
        return {"result": "failed", "reason": str(error)}
    if members is None:
        return {"result": "disabled"}

    try:
        # Held until the commit or rollback below.
        if not db.session.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": SYNC_LOCK}).scalar():
            db.session.rollback()
            return {"result": "busy"}
        baseline, events = _apply_roster(members, now)
        if baseline:
            _send(_baseline_message())
            notified = "skipped"
        else:
            notified = notify_pending(now)
        db.session.commit()
    except RosterRejected as error:
        db.session.rollback()
        logging.error(f"Clan roster sync refused: {error}")
        return {"result": "failed", "reason": str(error)}
    except Exception:
        db.session.rollback()
        raise
    return {"result": "baseline" if baseline else "synced", "events": len(events), "notified": notified}


def _apply_roster(members, now):
    """Bring clan_accounts in line with `members`. Returns (baseline, new events)."""
    current = {member["player_id"]: member for member in members}
    if not current:
        raise RosterRejected("Wise Old Man returned an empty member list")

    accounts: Dict[int, ClanAccount] = {a.wom_player_id: a for a in ClanAccount.query.all()}
    baseline = not accounts
    tracked = [a for a in accounts.values() if a.in_clan]
    leaving = {normalize(a.rsn): a for a in tracked if a.wom_player_id not in current}
    if tracked and len(leaving) > len(tracked) * MAX_LEAVING_SHARE:
        raise RosterRejected(f"{len(leaving)} of {len(tracked)} accounts would be marked as having left")

    users = Users.query.filter_by(is_active=True).all()
    events: List[ClanRosterEvent] = []

    def record(event_type, account, old_rsn=None, note=None):
        if baseline:
            return
        event = ClanRosterEvent(
            account_id=account.id, type=event_type, rsn=account.rsn, old_rsn=old_rsn,
            is_alt=account.is_alt, user_id=account.user_id, note=note, created_at=now,
        )
        db.session.add(event)
        events.append(event)

    joined = []
    for player_id, member in current.items():
        account = accounts.get(player_id)
        if account is None:
            account = ClanAccount(id=uuid.uuid4(), wom_player_id=player_id, rsn=member["rsn"],
                                  role=member["role"], in_clan=True, first_seen_at=now)
            db.session.add(account)
            accounts[player_id] = account
            joined.append(account)
            continue

        old_rsn, was_alt, was_in_clan = account.rsn, account.is_alt, account.in_clan
        account.rsn, account.role = member["rsn"], member["role"]
        account.in_clan, account.left_at = True, None
        renamed = normalize(old_rsn) != normalize(account.rsn)

        # Wise Old Man sometimes sees a name change as "old name left, new name
        # joined" and merges the two players later. The stand-in for the new
        # name then disappears as this account returns under that name.
        stand_in = leaving.pop(normalize(account.rsn), None) if renamed else None
        if stand_in is not None:
            account.user_id = account.user_id or stand_in.user_id
            db.session.delete(stand_in)
            del accounts[stand_in.wom_player_id]

        if renamed:
            record(EVENT_NAME_CHANGED, account, old_rsn=old_rsn, note=_apply_name_change(account, old_rsn, users))
        if not was_in_clan and stand_in is None:
            joined.append(account)
        if was_alt != account.is_alt:
            record(EVENT_BECAME_ALT if account.is_alt else EVENT_NO_LONGER_ALT, account)

    for account in leaving.values():
        account.in_clan, account.left_at = False, now
        record(EVENT_LEFT, account)

    # New accounts need their rows in place before events can point at them.
    db.session.flush()

    # Mains belong to the site user of the same name. Alts wait for staff.
    users_by_name = {normalize(user.runescape_name): user for user in users}
    for account in accounts.values():
        if account.in_clan and not account.is_alt and account.user_id is None:
            user = users_by_name.get(normalize(account.rsn))
            if user:
                account.user_id = user.id

    for account in joined:
        record(EVENT_JOINED, account)
    db.session.flush()
    return baseline, events


def _apply_name_change(account: ClanAccount, old_rsn: str, users) -> Optional[str]:
    """Carry an account's new name over to its owner. Returns a note for staff
    when the owner's site name couldn't be updated."""
    owner = next((user for user in users if user.id == account.user_id), None)
    if owner is None:
        return None

    if account.is_alt:
        owner.alt_names = _dedupe(
            account.rsn if normalize(name) == normalize(old_rsn) else name for name in owner.alt_names or [])
        EventTeamMemberMappings.query.filter_by(discord_id=owner.discord_id, username=old_rsn).update(
            {"username": account.rsn})
        return None

    if normalize(owner.runescape_name) == normalize(account.rsn):
        return None  # they already changed it themselves with /namechange
    if normalize(owner.runescape_name) != normalize(old_rsn):
        return f"Their site name is {owner.runescape_name}, which matches neither, so it was left alone."
    taken_by = next((user for user in users
                     if user.id != owner.id and normalize(user.runescape_name) == normalize(account.rsn)), None)
    if taken_by:
        return f"Site name not updated: {account.rsn} is already the site name of <@{taken_by.discord_id}>."

    previous = _dedupe(list(owner.previous_names or []) + [owner.runescape_name])
    owner.previous_names = [name for name in previous if normalize(name) != normalize(account.rsn)]
    owner.runescape_name = account.rsn
    return None


# --- Telling staff ------------------------------------------------------------

def _send(message: str, ping_staff: bool = False) -> bool:
    if not discord_sync_enabled():
        return False
    target = {"channel_id": os.getenv("CLAN_ROSTER_CHANNEL_ID")} if os.getenv("CLAN_ROSTER_CHANNEL_ID") \
        else {"channel_name": ROSTER_CHANNEL, "category": ROSTER_CATEGORY, "create_roles": [STAFF_ROLE]}
    return send_discord_channel_message(message, mention_roles=[STAFF_ROLE] if ping_staff else [], **target)


def roster_url() -> str:
    """The site page where staff manage the roster. Angle brackets stop Discord previewing it."""
    return f"<{os.getenv('SITE_URL', 'https://stabilityosrs.com').rstrip('/')}/clan>"


def _owner_text(user: Optional[Users]) -> Optional[str]:
    # The mention shows who it is without pinging them: the bot only pings users it is told to.
    return f"<@{user.discord_id}> ({user.runescape_name})" if user else None


def describe_event(event: ClanRosterEvent) -> str:
    owner = db.session.get(Users, event.user_id) if event.user_id else None
    who = _owner_text(owner)
    name = f"**{event.rsn}**"

    if event.type == EVENT_NAME_CHANGED:
        if event.is_alt:
            whose = f"alt of {who}" if who else "alt, no owner linked"
        else:
            whose = who or "no site account linked"
        line = f"**{event.old_rsn}** changed name to {name} ({whose})."
    elif event.type == EVENT_JOINED:
        if event.is_alt:
            line = f"{name} joined as an alt (Miner). " + (
                f"Alt of {who}." if who else "No owner linked yet.")
        else:
            line = f"{name} joined the clan. " + (
                f"Site account: {who}." if who else "No site account has this name.")
    elif event.type == EVENT_LEFT:
        if event.is_alt:
            line = f"{name} left the clan (" + (f"alt of {who}" if who else "alt, no owner linked") + ")."
        elif owner:
            line = f"{name} left the clan. {who}" + (
                " is still a member on the site." if owner.is_member else " is not a member on the site.")
        else:
            line = f"{name} left the clan. No site account was linked."
    elif event.type == EVENT_BECAME_ALT:
        line = f"{name} was given the Miner rank and now counts as an alt. " + (
            f"Linked to {who}." if who else "No owner linked yet.")
    elif event.type == EVENT_NO_LONGER_ALT:
        account = db.session.get(ClanAccount, event.account_id)
        line = f"{name} no longer has the Miner rank (now {account.role.replace('_', ' ')}), so it counts as a main" + (
            f". Linked to {who}." if who else ", with no site account linked.")
    else:
        line = f"{name}: {event.type}"
    return f"- {line} {event.note}" if event.note else f"- {line}"


def notify_pending(now: Optional[datetime.datetime] = None) -> str:
    """Post every roster event staff haven't been told about. Events that
    couldn't be posted stay pending for the next sync.

    Returns "empty", "skipped" (no bot in this environment), "sent" or "failed".
    The caller commits.
    """
    now = now or _now()
    pending = ClanRosterEvent.query.filter(ClanRosterEvent.notified_at.is_(None)) \
        .order_by(ClanRosterEvent.created_at).all()
    if not pending:
        return "empty"
    if not discord_sync_enabled():
        return "skipped"

    # Group lines into messages that fit Discord's limit, remembering which events each carries.
    batches, text_so_far, batch = [], f"Clan roster changes (in game, from Wise Old Man): {roster_url()}", []
    for event in pending:
        line = describe_event(event)
        if batch and len(text_so_far) + len(line) + 1 > MESSAGE_LIMIT:
            batches.append((text_so_far, batch))
            text_so_far, batch = line, [event]
        else:
            text_so_far, batch = f"{text_so_far}\n{line}", batch + [event]
    batches.append((text_so_far, batch))

    for message, events in batches:
        if not _send(message):
            return "failed"
        for event in events:
            event.notified_at = now
    return "sent"


def _baseline_message() -> str:
    summary = roster_summary()
    return "\n".join([
        f"Clan roster tracking started: {summary['accounts']} accounts in the clan "
        f"({summary['mains']} mains, {summary['alts']} alts with the Miner rank).",
        f"{len(summary['unlinked_mains'])} mains match no site account and "
        f"{len(summary['unlinked_alts'])} alts have no owner linked.",
        f"Link them to their owners on the site: {roster_url()}",
        "From now on joins, leaves and name changes are posted here.",
    ])


# --- Reading the roster ---------------------------------------------------------

def serialize_account(account: ClanAccount, owners: Optional[dict] = None) -> dict:
    """`owners` maps user id to user, to save a query per account when listing."""
    if owners is not None:
        owner = owners.get(account.user_id)
    else:
        owner = db.session.get(Users, account.user_id) if account.user_id else None
    data = account.serialize()
    data["is_alt"] = account.is_alt
    data["owner"] = {"discord_id": owner.discord_id, "runescape_name": owner.runescape_name} if owner else None
    return data


def list_events(limit: int) -> List[dict]:
    """The newest roster events, each with the owner the account had at the time."""
    events = ClanRosterEvent.query.order_by(ClanRosterEvent.created_at.desc()).limit(limit).all()
    owner_ids = {e.user_id for e in events if e.user_id}
    owners = {u.id: u for u in Users.query.filter(Users.id.in_(owner_ids)).all()} if owner_ids else {}
    data = []
    for event in events:
        owner = owners.get(event.user_id)
        data.append({**event.serialize(), "owner": {
            "discord_id": owner.discord_id, "runescape_name": owner.runescape_name} if owner else None})
    return data


def list_accounts(include_left: bool = False) -> List[dict]:
    query = ClanAccount.query
    if not include_left:
        query = query.filter(ClanAccount.in_clan.is_(True))
    accounts = query.order_by(db.func.lower(ClanAccount.rsn)).all()
    owner_ids = {a.user_id for a in accounts if a.user_id}
    owners = {u.id: u for u in Users.query.filter(Users.id.in_(owner_ids)).all()} if owner_ids else {}
    return [serialize_account(account, owners) for account in accounts]


def roster_summary() -> dict:
    """Where the in-game clan and the site disagree."""
    accounts = ClanAccount.query.filter(ClanAccount.in_clan.is_(True)).order_by(db.func.lower(ClanAccount.rsn)).all()
    owners_of_mains = {a.user_id for a in accounts if not a.is_alt and a.user_id}
    members = Users.query.filter_by(is_member=True, is_active=True).order_by(db.func.lower(Users.runescape_name)).all()
    return {
        "accounts": len(accounts),
        "mains": sum(1 for a in accounts if not a.is_alt),
        "alts": sum(1 for a in accounts if a.is_alt),
        # In the clan in game, but tied to nobody on the site.
        "unlinked_mains": [a.rsn for a in accounts if not a.is_alt and not a.user_id],
        "unlinked_alts": [a.rsn for a in accounts if a.is_alt and not a.user_id],
        # Members on the site with no main in the clan in game.
        "members_not_in_clan": [{"discord_id": u.discord_id, "runescape_name": u.runescape_name}
                                for u in members if u.id not in owners_of_mains],
    }


# --- Linking accounts to their owners ---------------------------------------------

def find_account(rsn: str) -> Optional[ClanAccount]:
    """The roster account with this name, preferring one that is still in the clan."""
    normalized = db.func.lower(db.func.replace(db.func.replace(ClanAccount.rsn, "_", " "), "-", " "))
    return ClanAccount.query.filter(normalized == normalize(rsn)).order_by(ClanAccount.in_clan.desc()).first()


def link_account(account: ClanAccount, user: Users) -> Optional[str]:
    """Make `user` the owner of `account`. An alt's name is added to the owner's
    alt_names so its drops count for them. Returns an error message, or None.
    The caller commits."""
    if account.is_alt:
        clash = Users.query.filter(Users.is_active.is_(True), Users.id != user.id).all()
        clash = next((u for u in clash if normalize(u.runescape_name) == normalize(account.rsn)), None)
        if clash:
            return f"{account.rsn} is the site name of another user ({clash.runescape_name})"
        if account.user_id and account.user_id != user.id:
            unlink_account(account)
        if normalize(account.rsn) not in {normalize(name) for name in user.alt_names or []}:
            user.alt_names = list(user.alt_names or []) + [account.rsn]
            # Same as /users/<id>/add_alt: the alt joins the teams its owner is on.
            for (team_id,) in db.session.query(EventTeamMemberMappings.team_id) \
                    .filter_by(discord_id=user.discord_id).distinct().all():
                team = db.session.query(EventTeams.event_id).filter_by(id=team_id).first()
                if team:
                    db.session.add(EventTeamMemberMappings(
                        event_id=team[0], team_id=team_id, username=account.rsn, discord_id=user.discord_id))
    account.user_id = user.id
    return None


def unlink_account(account: ClanAccount) -> None:
    """Clear an account's owner; an alt's name leaves the owner's alt_names. The caller commits."""
    owner = db.session.get(Users, account.user_id) if account.user_id else None
    if owner and account.is_alt:
        owner.alt_names = [name for name in owner.alt_names or [] if normalize(name) != normalize(account.rsn)]
        EventTeamMemberMappings.query.filter_by(discord_id=owner.discord_id, username=account.rsn).delete()
    account.user_id = None
