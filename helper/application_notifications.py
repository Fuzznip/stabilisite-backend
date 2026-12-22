"""Discord messages around applications: staff pings on submission, and the
messages a clan applicant gets as their application moves along.

Clan applications ping staff straight away, in the trial board channel. Diary, raid tier and rank
applications are queued and go out together in an hourly digest."""
import datetime
import logging
import os
from typing import List, Optional

from app import db
from models.models import ApplicationStaffPing, DiaryApplications, RaidTierApplication, RankApplications
from helper import application_messages
from helper.clan_requirements import (
    COMBAT_LEVEL, TOTAL_LEVEL, RequirementResult, clan_requirements,
)
from helper.discord_helper import (
    add_discord_channel_member, delete_discord_channel_message, discord_sync_enabled,
    post_discord_channel_message, send_discord_channel_message, send_discord_dm,
)

STAFF_ROLE = "Staff"
APPLICATIONS_CATEGORY = "Applications"
# Shared staff-only channel for submissions that don't get a channel of their own.
NEW_APPLICATIONS_CHANNEL = "new-applications"

# Applications batched into the digest: kind -> (model, applications page tab, heading).
BATCHED_KINDS = {
    "diary": (DiaryApplications, "diary", "Diary"),
    "raid tier": (RaidTierApplication, "raids", "Raid tier"),
    "rank": (RankApplications, "ranks", "Rank"),
}
# The digest waits until no application has been queued for this long.
DIGEST_QUIET_PERIOD = datetime.timedelta(minutes=15)
# Discord allows 2000 characters; the bot adds the role mention on top.
DIGEST_MESSAGE_LIMIT = 1900


def applications_url(tab: str) -> str:
    """Link to the site's applications page, opened on the given tab."""
    site = os.getenv("SITE_URL", "https://stabilityosrs.com").rstrip("/")
    return f"{site}/applications?tab={tab}"


def format_requirements_check(runescape_name: str, results: Optional[List[RequirementResult]]) -> str:
    if results is None:
        return (f"Couldn't look up **{runescape_name}** on the OSRS hiscores, "
                f"so the minimum requirements need a manual check.")
    verdict = "Meets the minimum requirements" if all(r.met for r in results) \
        else "**Does not meet the minimum requirements**"
    lines = [f"{r.name}: {r.actual} (minimum {r.required})" + ("" if r.met else " - **below minimum**")
             for r in results]
    return "\n".join([verdict] + lines)


def clan_application_channel(application) -> dict:
    """How to address the applicant's application channel: by its stored ID, or by
    name for applications made before the ID was stored."""
    if application.discord_channel_id:
        return {"channel_id": application.discord_channel_id}
    return {"channel_name": f"{application.runescape_name}-application", "category": APPLICATIONS_CATEGORY}


def _send_to_shared_channel(message: str) -> bool:
    return send_discord_channel_message(
        message,
        channel_name=NEW_APPLICATIONS_CHANNEL,
        category=APPLICATIONS_CATEGORY,
        mention_roles=[STAFF_ROLE],
        create_roles=[STAFF_ROLE],
    )


def _delete_staff_ping(application) -> None:
    """Removes a staff ping left in the application's channel, if one is on record.

    Staff used to be pinged in the application channel itself, before the applicant
    could see it. Pings now go to the trial board channel, so this only cleans up
    after applications made before that change."""
    if application.discord_channel_id and application.staff_ping_message_id:
        if delete_discord_channel_message(application.discord_channel_id, application.staff_ping_message_id):
            application.staff_ping_message_id = None


def trial_board_channel_id() -> Optional[str]:
    """The trial board channel, where staff hear about new clan applications.
    None when the trial board is off or not set up yet."""
    if os.getenv("TRIAL_BOARD_ENABLED", "false").lower() != "true":
        return None
    # Imported here: the trial board service pulls in Flask blueprints and models.
    from services.trial_board import RuleError
    from services.trial_board_api import Settings
    try:
        return str(Settings.load(db.engine).queue_channel_id)
    except RuleError as error:
        logging.warning(f"Trial board channel unavailable for application pings: {error}")
        return None


def notify_clan_application(application, results: Optional[List[RequirementResult]]) -> None:
    """Lets the applicant into their application channel and tells staff in the
    trial board channel.

    In the application channel: the applicant's answers, then, if they meet the
    requirements, they are added to the channel and pinged so they know their
    application arrived. Applicants below the requirements are told by DM instead
    and are not added.

    Staff are pinged in the trial board channel with the requirements check and a
    link to the application channel, so the applicant never sees that ping. When
    the trial board isn't set up, the ping goes to the shared channel instead.
    Never raises: a notification problem must not fail the submission.
    """
    if not discord_sync_enabled():
        return
    try:
        channel_id = application.discord_channel_id
        below_requirements = application.meets_requirements is False
        applicant_added = False
        if channel_id:
            # Applying again reuses the channel: drop any staff ping an older submission left there.
            _delete_staff_ping(application)
            for answers in application_messages.application_answers(application):
                send_discord_channel_message(answers, channel_id=channel_id)
            if not below_requirements and add_discord_channel_member(application.user_id, channel_id=channel_id):
                applicant_added = send_discord_channel_message(
                    application_messages.received(application.user_id),
                    channel_id=channel_id,
                    mention_users=[application.user_id],
                )

        if below_requirements:
            next_step = ("The applicant has been told they don't meet the requirements and to apply again once "
                         "they do. On the site this application can only be rejected.")
        elif applicant_added:
            next_step = ("They've been added to their application channel and told staff will reply there. "
                         "Accepting the application on the site sends them the invitation.")
        else:
            next_step = ("They couldn't be added to an application channel. Accepting the application on the site "
                         "tries again and sends them the invitation.")
        where = f" in <#{channel_id}>" if channel_id else ""
        message = "\n".join([
            f"New clan application from **{application.runescape_name}** (<@{application.user_id}>){where}",
            "",
            format_requirements_check(application.runescape_name, results),
            "",
            next_step,
            f"View the application: {applications_url('clan')}",
        ])

        board_channel = trial_board_channel_id()
        if board_channel and send_discord_channel_message(message, channel_id=board_channel,
                                                          mention_roles=[STAFF_ROLE]):
            return
        _send_to_shared_channel(message)
    except Exception:
        logging.exception("Failed to notify staff of clan application")


def send_below_requirements_message(application) -> bool:
    """DMs the applicant that their account is below the minimum requirements. Never raises."""
    try:
        minimums = clan_requirements()
        return send_discord_dm(application.user_id, application_messages.below_requirements(
            application.user_id, application.runescape_name,
            application.total_level, application.combat_level,
            minimums[TOTAL_LEVEL], minimums[COMBAT_LEVEL],
        ))
    except Exception:
        logging.exception("Failed to send below-requirements message")
        return False


def send_rejection_message(application, reason: Optional[str]) -> bool:
    """Tells the applicant their clan application was rejected, with staff's reason:
    posted in their application channel (pinging them) and sent by DM, since an
    applicant below the requirements was never let into the channel.

    Only a channel on record is posted in: addressing one by name would create it
    if it is gone. True if either got through. Never raises."""
    message = application_messages.rejected(application.user_id, reason)
    posted = False
    try:
        if application.discord_channel_id:
            posted = send_discord_channel_message(
                message, channel_id=application.discord_channel_id, mention_users=[application.user_id])
    except Exception:
        logging.exception("Failed to post rejection in the application channel")
    try:
        sent = send_discord_dm(application.user_id, message)
    except Exception:
        logging.exception("Failed to send rejection message")
        sent = False
    return bool(posted or sent)


def send_clan_invitation(application) -> bool:
    """Adds the applicant to their application channel and posts the invitation there,
    pinging them. True only if both happened. Never raises.

    Applicants are normally added when they apply; adding again is harmless and
    covers older applications and a failed add at submission. Any staff ping an
    older submission left in the channel is deleted first."""
    try:
        _delete_staff_ping(application)
        channel = clan_application_channel(application)
        if not add_discord_channel_member(application.user_id, **channel):
            return False
        return send_discord_channel_message(
            application_messages.invitation(application.user_id),
            mention_users=[application.user_id],
            **channel,
        )
    except Exception:
        logging.exception("Failed to send clan invitation")
        return False


def queue_application_ping(kind: str, application, detail: str) -> None:
    """Queues a diary / raid tier / rank application for the next staff digest.

    `kind` is a key of BATCHED_KINDS. Never raises.
    """
    if not discord_sync_enabled():
        return
    try:
        db.session.add(ApplicationStaffPing(
            kind=kind, application_id=str(application.id),
            runescape_name=application.runescape_name, detail=detail,
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        logging.exception(f"Failed to queue staff ping for {kind} application")


def _digest_messages(pings) -> List[str]:
    """The digest text, split so each message fits Discord's 2000 character limit."""
    count = len(pings)
    blocks = [f"{count} applications are waiting for review." if count != 1
              else "1 application is waiting for review."]
    for kind, (_, tab, label) in BATCHED_KINDS.items():
        lines = [f"- **{p.runescape_name}**: {p.detail}" for p in pings if p.kind == kind]
        if lines:
            # Angle brackets stop Discord from adding a link preview per section.
            blocks += ["", f"{label} ({len(lines)}): <{applications_url(tab)}>"] + lines

    messages, current = [], ""
    for line in blocks:
        if current and len(current) + len(line) + 1 > DIGEST_MESSAGE_LIMIT:
            messages.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    return messages + [current]


def send_application_digest(now: Optional[datetime.datetime] = None) -> str:
    """Pings staff once with every queued application that is still pending.

    Called at the top of each hour (by the bot). Holds off while submissions are
    still arriving: nothing is sent until the queue has been quiet for
    DIGEST_QUIET_PERIOD, so a wave of applications lands in one digest.

    Returns "empty", "waiting", "sent", or "failed" (the queue is kept for the next hour).
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    queued = ApplicationStaffPing.query.order_by(ApplicationStaffPing.queued_at).all()
    if not queued:
        return "empty"
    if now - queued[-1].queued_at < DIGEST_QUIET_PERIOD:
        return "waiting"

    # Staff may have already dealt with some of these on the site.
    pending = [p for p in queued if p.kind in BATCHED_KINDS and db.session.query(
        BATCHED_KINDS[p.kind][0].query.filter_by(id=p.application_id, status="Pending").exists()).scalar()]
    for index, message in enumerate(_digest_messages(pending) if pending else []):
        sent = send_discord_channel_message(
            message, channel_name=NEW_APPLICATIONS_CHANNEL, category=APPLICATIONS_CATEGORY,
            mention_roles=[STAFF_ROLE] if index == 0 else [], create_roles=[STAFF_ROLE],
        )
        if not sent:
            return "failed"

    for ping in queued:
        db.session.delete(ping)
    db.session.commit()
    return "sent" if pending else "empty"
