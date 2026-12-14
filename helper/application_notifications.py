"""Discord messages around applications: staff pings on submission, and the
messages a clan applicant gets as their application moves along."""
import logging
import os
from typing import List, Optional

from helper import application_messages
from helper.clan_requirements import (
    COMBAT_LEVEL, TOTAL_LEVEL, RequirementResult, clan_requirements,
)
from helper.discord_helper import (
    add_discord_channel_member, discord_sync_enabled, send_discord_channel_message, send_discord_dm,
)

STAFF_ROLE = "Staff"
APPLICATIONS_CATEGORY = "Applications"
# Shared staff-only channel for submissions that don't get a channel of their own.
NEW_APPLICATIONS_CHANNEL = "new-applications"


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


def notify_clan_application(application, results: Optional[List[RequirementResult]]) -> None:
    """Pings staff about a clan joining application, with the applicant's requirements check.

    Goes to the application's staff-only channel, or to the shared channel when
    that channel couldn't be created.
    Never raises: a notification problem must not fail the submission.
    """
    if not discord_sync_enabled():
        return
    try:
        if application.meets_requirements is False:
            next_step = ("The applicant has been told they don't meet the requirements and to apply again once "
                         "they do. On the site this application can only be rejected.")
        else:
            next_step = ("The applicant can't see this channel yet. Accepting the application on the site adds "
                         "them here and sends them the invitation.")
        message = "\n".join([
            f"New clan application from **{application.runescape_name}** (<@{application.user_id}>)",
            "",
            format_requirements_check(application.runescape_name, results),
            "",
            next_step,
            f"View the application: {applications_url('clan')}",
        ])
        if application.discord_channel_id:
            sent = send_discord_channel_message(message, channel_id=application.discord_channel_id,
                                                mention_roles=[STAFF_ROLE])
            if sent:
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


def send_clan_invitation(application) -> bool:
    """Adds the applicant to their application channel and posts the invitation there,
    pinging them. True only if both happened. Never raises."""
    try:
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


def notify_application_submitted(kind: str, tab: str, runescape_name: str, detail: str) -> None:
    """Pings staff in the shared channel about a diary / raid tier / rank application.

    `kind` is the label shown ("diary"), `tab` the applications page tab to link to.
    Never raises.
    """
    if not discord_sync_enabled():
        return
    try:
        _send_to_shared_channel(
            f"New {kind} application from **{runescape_name}**: {detail}\n"
            f"View the application: {applications_url(tab)}"
        )
    except Exception:
        logging.exception(f"Failed to notify staff of {kind} application")
