"""Staff pings in Discord when an application is submitted."""
import logging
import os
from typing import List, Optional

from helper.clan_requirements import RequirementResult, check_clan_requirements
from helper.discord_helper import discord_sync_enabled, send_discord_channel_message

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


def _send_to_shared_channel(message: str) -> bool:
    return send_discord_channel_message(
        message,
        channel_name=NEW_APPLICATIONS_CHANNEL,
        category=APPLICATIONS_CATEGORY,
        mention_roles=[STAFF_ROLE],
        create_roles=[STAFF_ROLE],
    )


def notify_clan_application(application, channel_id: Optional[str] = None) -> None:
    """Pings staff about a clan joining application, with the applicant's requirements check.

    Goes to the applicant's own application channel, or to the shared channel when
    there isn't one (creation failed, or a returning member re-applied).
    Never raises: a notification problem must not fail the submission.
    """
    if not discord_sync_enabled():
        return
    try:
        results = check_clan_requirements(application.runescape_name)
        message = "\n".join([
            f"New clan application from **{application.runescape_name}** (<@{application.user_id}>)",
            "",
            format_requirements_check(application.runescape_name, results),
            "",
            f"View the application: {applications_url('clan')}",
        ])
        if channel_id:
            sent = send_discord_channel_message(message, channel_id=channel_id, mention_roles=[STAFF_ROLE])
            if sent:
                return
        _send_to_shared_channel(message)
    except Exception:
        logging.exception("Failed to notify staff of clan application")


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
