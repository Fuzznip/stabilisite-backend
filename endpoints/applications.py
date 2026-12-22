from app import app, db
from helper.helpers import ModelEncoder
from helper.time_utils import parse_time_to_seconds
from helper.set_discord_role import *
from helper.discord_helper import create_discord_text_channel, set_discord_nickname, send_discord_dm, discord_sync_enabled, is_discord_server_member
from flask import request
from models.models import ClanApplications, Users, RaidTierApplication, RaidTiers, RaidTierLog, ClanRanks, RankApplications
from models.models import DiaryApplications, DiaryTasks, ClanPointsLog, DiaryCompletionLog
from helper.clan_points_helper import increment_clan_points, PointTag
from helper.application_notifications import (
    notify_clan_application, queue_application_ping, send_application_digest, send_below_requirements_message,
    send_clan_invitation, send_rejection_message,
)
from helper.clan_requirements import check_clan_requirements, clan_requirements, TOTAL_LEVEL, COMBAT_LEVEL
import json, datetime
import logging
from services.trial_board_intake import start_trial_for_application


def _notify_application_result(application_type, application_id, result, user_id, reason=None):
    if application_type == "diary":
        app = DiaryApplications.query.filter_by(id=application_id).first()
        name = app.diary_name if app else "diary"
    elif application_type == "raidTier":
        app = RaidTierApplication.query.filter_by(id=application_id).first()
        if app:
            tier = RaidTiers.query.filter_by(id=app.target_raid_tier_id).first()
            name = f"{tier.tier_name} Tier {tier.tier_order}" if tier else "raid tier"
        else:
            name = "raid tier"
    elif application_type == "rank":
        app = RankApplications.query.filter_by(id=application_id).first()
        name = f"{app.desired_rank} rank" if app else "rank"
    else:
        name = application_type

    if result == "Accepted":
        message = (
            f"Good news! Your {name} has been approved 🎉\n\n"
        )
    else:
        message = (
            f"Unfortunately, your {name} was not approved at this time for the following reason:\n\n"
            f"{reason}\n\n"
            f"If you have any questions, please reach out to a staff member!"
        )
    send_discord_dm(user_id, message)

@app.route("/applications", methods=['GET'])
def get_applications():
    params = request.args
    filter = params.get('filter')
    if filter is not None:
        applications = ClanApplications.query.filter_by(status=filter).all()
    else:
        applications = ClanApplications.query.all()
    data = []
    for row in applications:
        data.append(row.serialize())
    return data

# Clan application lifecycle:
#   Pending  -> staff accept  -> Invited  (applicant added to their channel, invitation sent)
#   Invited  -> start trial   -> Accepted (applicant becomes a Trialist)
#   Pending or Invited -> reject/cancel -> Rejected
# An application whose account is below the minimum requirements stays Pending
# but can only be rejected.
CLAN_APPLICATION_ANSWERS = ("runescape_name", "referral", "reason", "goals")
REAPPLY_COOLDOWN_DAYS = 30


def _days_since(timestamp):
    if timestamp is None:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=datetime.timezone.utc)
    return (datetime.datetime.now(datetime.timezone.utc) - timestamp).days


def _record_requirements_check(application, results):
    """Stores the hiscores check on the application. `results` is None when the lookup failed."""
    if results is None:
        application.meets_requirements = None
        application.total_level = None
        application.combat_level = None
        return
    actual = {result.name: result.actual for result in results}
    application.meets_requirements = all(result.met for result in results)
    application.total_level = actual.get(TOTAL_LEVEL)
    application.combat_level = actual.get(COMBAT_LEVEL)


def _clan_application_json(application):
    minimums = clan_requirements()
    return json.dumps({
        **application.serialize(),
        "minimum_total_level": minimums[TOTAL_LEVEL],
        "minimum_combat_level": minimums[COMBAT_LEVEL],
    }, cls=ModelEncoder)


@app.route("/applications", methods=['POST'])
def create_application():
    body = request.get_json()
    if not body or not body.get("user_id") or not body.get("runescape_name"):
        return "user_id and runescape_name are required", 400
    user_id = str(body["user_id"])

    user = Users.query.filter_by(discord_id=user_id).first()
    if user and user.is_member and user.is_active:
        return "User is already a member", 400

    application = ClanApplications.query.filter_by(user_id=user_id).order_by(ClanApplications.timestamp.desc()).first()
    reuse = False
    if application is not None:
        if application.status == "Pending" and application.meets_requirements is False:
            # Below the minimums last time: applying again re-runs the check.
            reuse = True
        elif application.status in ("Pending", "Invited"):
            return "Application already exists and is pending", 400
        elif application.status == "Accepted":
            # A former member applying again.
            reuse = True
        elif application.status == "Rejected":
            # No cooldown after a requirements rejection: they were told to come back once they qualify.
            days = _days_since(application.verdict_timestamp)
            if application.meets_requirements is not False and days is not None and days < REAPPLY_COOLDOWN_DAYS:
                return "User has been rejected less than 30 days ago", 400

    # Applicants must already be in the Discord server: review happens in an
    # application channel there. Where no bot is deployed there is nothing to ask.
    if discord_sync_enabled():
        in_server = is_discord_server_member(user_id)
        if in_server is None:
            return "Could not check Discord server membership", 503
        if not in_server:
            return "User is not in the Discord server", 400

    if not reuse:
        application = ClanApplications(user_id=user_id)
        db.session.add(application)
    for field in CLAN_APPLICATION_ANSWERS:
        setattr(application, field, body.get(field))
    application.status = "Pending"
    application.verdict_reason = None
    application.verdict_timestamp = None
    application.timestamp = datetime.datetime.now(datetime.timezone.utc)

    results = check_clan_requirements(application.runescape_name)
    _record_requirements_check(application, results)
    below_requirements = application.meets_requirements is False

    if user is None:
        user = Users()
        user.discord_id = user_id
        user.rank_points = 0
        user.is_admin = False
        user.diary_points = 0
        user.event_points = 0
        db.session.add(user)

    user.runescape_name = application.runescape_name
    user.is_member = False
    user.is_active = True
    user.time_points = 0
    if not below_requirements:
        user.rank = "Applied"

    db.session.commit()

    # An applicant below the minimums stays a guest in Discord.
    if not below_requirements:
        add_discord_role(user, "Applied")
        remove_discord_roles(user, ["Guest", "Applicant"])
        set_discord_nickname(user.discord_id, application.runescape_name)

    # Created staff-only; notify_clan_application adds the applicant unless they're below the requirements.
    if not application.discord_channel_id:
        channel_id = create_discord_text_channel(channel_name=f"{application.runescape_name}-application", category="Applications", role_name_list=["Staff"])
        if channel_id:
            application.discord_channel_id = channel_id
            db.session.commit()

    notify_clan_application(application, results)
    db.session.commit()  # a cleared legacy staff ping
    if below_requirements:
        send_below_requirements_message(application)
    return _clan_application_json(application)

@app.route("/applications/<id>", methods=['GET'])
def get_application(id):
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    return json.dumps(application.serialize(), cls=ModelEncoder)

@app.route("/applications/<id>", methods=['PUT'])
def update_application(id):
    data = ClanApplications(**request.get_json())
    if data is None:
        return "No JSON received", 400
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    application.runescape_name = data.runescape_name
    application.referral = data.referral
    application.reason = data.reason
    application.goals = data.goals

    db.session.commit()
    return json.dumps(application.serialize(), cls=ModelEncoder)

@app.route("/applications/<id>", methods=['DELETE'])
def delete_application(id):
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    db.session.delete(application)
    db.session.commit()
    return "Application deleted", 200

@app.route("/applications/<id>/invite", methods=['PUT'])
def invite_application(id):
    """Staff accept a pending application: the applicant is sent the invitation in
    their application channel (and added to it, if they aren't already). The trial
    starts with /accept."""
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    if application.status != "Pending":
        return "Application is not pending", 400
    if application.meets_requirements is False:
        return "Applicant does not meet the minimum requirements", 400

    # Outside production the bot calls are no-ops, so there is nothing to wait on.
    if discord_sync_enabled() and not send_clan_invitation(application):
        return "Could not add the applicant to their application channel and send the invitation in Discord", 502

    application.status = "Invited"
    db.session.commit()
    return _clan_application_json(application)

@app.route("/applications/<id>/accept", methods=['PUT'])
def accept_application(id):
    """Starts the applicant's trial. Only possible once they have been invited."""
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    if application.status != "Invited":
        return "Applicant has not been sent the invitation yet", 400
    user = Users.query.filter_by(discord_id=application.user_id).first()
    if user is None:
        return "Could not find User", 404

    application.status = "Accepted"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)

    user.rank = "Trialist"
    add_discord_roles(user, ["Trialist", "Member"])
    remove_discord_roles(user, ["Guest", "Applied", "Applicant"])
    user.is_member = True
    user.join_date = datetime.datetime.now(datetime.timezone.utc)

    db.session.commit()
    start_trial_for_application(db.engine, application)
    return "Application accepted", 200

@app.route("/applications/<id>/reject", methods=['PUT'])
def reject_application(id):
    application = ClanApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    application.status = "Rejected"
    body = request.get_json()
    verdict_reason = body.get("verdict_reason") if body else None
    application.verdict_reason = verdict_reason or "No reason provided"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)

    user = Users.query.filter_by(discord_id=application.user_id).first()
    user.rank = "Guest"
    add_discord_role(user, "Guest")
    remove_discord_roles(user, ["Applied", "Applicant"])

    db.session.commit()
    # Tell the applicant in their channel and by DM, with the reason staff gave (if any).
    send_rejection_message(application, verdict_reason)
    return "Application rejected", 200

@app.route("/applications/diary", methods=['GET'])
def get_applications_diary():
    params = request.args
    filter = params.get('filter')
    discord_id = params.get('discord_id')
    page = params.get('page', type=int)
    per_page = params.get('per_page', 50, type=int)

    # Clamp per_page to reasonable bounds
    per_page = max(1, min(per_page, 100))

    query = DiaryApplications.query

    if filter is not None:
        query = query.filter_by(status=filter)
    elif discord_id is not None:
        query = query.filter_by(user_id=discord_id)

    # Order by timestamp descending for consistent results
    query = query.order_by(DiaryApplications.timestamp.desc())

    # If page is provided, use pagination; otherwise return all results
    if page is not None:
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        return {
            "items": [row.serialize() for row in pagination.items],
            "page": pagination.page,
            "per_page": pagination.per_page,
            "total": pagination.total,
            "pages": pagination.pages,
            "has_next": pagination.has_next,
            "has_prev": pagination.has_prev
        }

    return [row.serialize() for row in query.all()]

@app.route("/applications/diary", methods=['POST'])
def create_application_diary():
    data = DiaryApplications(**request.get_json())
    if data is None:
        return "No JSON received", 400
    user = Users.query.filter_by(discord_id=data.user_id).first()
    if user is None or not user.is_active:
        return "Could not find User", 404
    diary = DiaryTasks.query.filter_by(diary_shorthand=data.diary_shorthand).all()
    if diary is None or len(diary) == 0:
        return "Could not find Diary", 404

    data.user_id = user.discord_id
    data.runescape_name = user.runescape_name
    data.diary_name = diary[0].diary_name # All diaries with the same shorthand have the same name
    data.timestamp = datetime.datetime.now(datetime.timezone.utc)

    if diary[0].scale is not None:
        try:
            if len(data.party) != int(diary[0].scale):
                return "Party size does not match diary group scale", 400
        except TypeError:
            return "Party was not provided", 400
    if diary[0].diary_time is not None:
        # Find the fastest diary time that the application beats
        fastest_time = None
        succeeded_task = None

        # Parse application time
        data_time_seconds = parse_time_to_seconds(data.time_split)
        if not data_time_seconds:
            return "No time split provided for timed diary task", 400
          
        for task in diary:
            # Parse task time
            task_time_seconds = parse_time_to_seconds(task.diary_time)

            # Compare times in seconds
            if data_time_seconds <= task_time_seconds:
                if fastest_time is None or task_time_seconds < fastest_time:
                    fastest_time = task_time_seconds
                    succeeded_task = task

        if succeeded_task is None:
            return "Diary time is not fast enough", 400

        data.target_diary_id = succeeded_task.id
        data.party_ids = []
        for member in data.party:
            # search case insensitive
            member = member.lower()
            # find user by runescape name
            user = Users.query.filter(Users.runescape_name.ilike(member)).first()
            if user is None or not user.is_active:
                data.party_ids.append("")
            else:
                data.party_ids.append(user.discord_id)

        db.session.add(data)
        db.session.commit()
        queue_application_ping("diary", data, f"{data.diary_name} ({data.diary_shorthand}, {data.time_split})")

        return json.dumps(data.serialize(), cls=ModelEncoder), 201
    else: # If the diary is not timed, it is a one-off task

        # Check if the user has already completed the diary
        diary_completion = DiaryCompletionLog.query.filter_by(user_id=user.discord_id, diary_id=diary[0].id).first()
        if diary_completion is not None:
            return "Diary already completed", 400
        
        # CA special case
        if diary[0].diary_shorthand in ["elite", "master", "gm"]:
            # Check if the user has already completed a higher tier diary
            # Get the highest tier diary for the user

            diaries_completed = DiaryCompletionLog.query.filter_by(user_id=user.discord_id).all()
            # Get the current highest ca diary tier for the user
            ca_tasks = DiaryTasks.query.filter_by(diary_name="Combat Achievements").all()
            if ca_tasks is None or len(ca_tasks) == 0:
                return "Could not find Combat Achievements diary", 404
            
            # check the diaries_completed for any id that matches in ca_tasks
            highest_ca_progress = None
            highest_points = 0
            tasks = [task.id for task in ca_tasks]
            for completed_diary in diaries_completed:
                if completed_diary.diary_id in tasks and completed_diary.points > highest_points:
                    highest_ca_progress = completed_diary
                    highest_points = completed_diary.points

            # make sure the target diary is higher than the highest ca diary
            if highest_ca_progress is not None:
                if diary[0].diary_points <= highest_ca_progress.points:
                    return "Diary is not higher than current diary", 400
        
        # Check if the user has already applied for the diary
        diary_application = DiaryApplications.query.filter_by(user_id=user.discord_id, target_diary_id=diary[0].id).first()
        if diary_application is not None and diary_application.status == "Pending":
            return "Diary application already pending", 432
        
        data.target_diary_id = diary[0].id
        data.party_ids = []
        for member in data.party:
            # search case insensitive
            member = member.lower()
            # find user by runescape name
            user = Users.query.filter(Users.runescape_name.ilike(member)).first()
            if user is None or not user.is_active:
                data.party_ids.append("")
            else:
                data.party_ids.append(user.discord_id)
        db.session.add(data)
        db.session.commit()
        queue_application_ping("diary", data, f"{data.diary_name} ({data.diary_shorthand})")

        return json.dumps(data.serialize(), cls=ModelEncoder), 201

@app.route("/applications/diary/<id>", methods=['GET'])
def get_application_diary(id):
    application = DiaryApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    return json.dumps(application.serialize(), cls=ModelEncoder)

@app.route("/applications/diary/<id>", methods=['DELETE'])
def delete_application_diary(id):
    application = DiaryApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    if application.status == "Accepted":
        # Remove diary completion log if application was accepted
        diary_completion = DiaryCompletionLog.query.filter_by(user_id=application.user_id, diary_id=application.target_diary_id).first()
        if diary_completion is not None:
            increment_clan_points(
                user_id=application.user_id,
                points=-diary_completion.points,
                tag=PointTag.DIARY,
                message=f"Diary: {application.diary_shorthand}"
            )
            db.session.delete(diary_completion)
    db.session.delete(application)
    db.session.commit()
    return "Application removed", 200

@app.route("/applications/diary/<id>/accept", methods=['PUT'])
def accept_application_diary(id):
    application = DiaryApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404

    if application.status != "Pending":
        return "Application is not pending", 400

    target_diary = DiaryTasks.query.filter_by(id=application.target_diary_id).first()
    if target_diary is None:
        return "Could not find Diary", 404
    application.status = "Accepted"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)

    update_successful = []
    update_failed = []

    # Grab all of the users in the party
    users = application.party_ids
    if users is None or len(users) == 0:
        users = [application.user_id]

    if len(users) == 1:
        # Check if this is a combat achievement
        ca_shorthands = ["elite", "master", "gm"]
        if target_diary.diary_shorthand in ca_shorthands:
            # Check if the user has already completed the diary
            if DiaryCompletionLog.query.filter_by(user_id=users[0], diary_id=target_diary.id).first() is not None:
                return "Diary already completed", 400

            diaries_completed = DiaryCompletionLog.query.filter_by(user_id=users[0]).all()
            # Get the current highest ca diary tier for the user
            ca_tasks = DiaryTasks.query.filter_by(diary_name="Combat Achievements").all()
            if ca_tasks is None or len(ca_tasks) == 0:
                return "Could not find Combat Achievements diary", 404
            
            # check the diaries_completed for any id that matches in ca_tasks
            highest_ca_progress = None
            highest_points = 0
            tasks = [task.id for task in ca_tasks]
            for diary in diaries_completed:
                if diary.diary_id in tasks and diary.points > highest_points:
                    highest_ca_progress = diary
                    highest_points = diary.points

            # make sure the target diary is higher than the highest ca diary
            if highest_ca_progress is not None:
                if target_diary.diary_points <= highest_ca_progress.points:
                    return "Diary is not higher than current diary", 400
                
            increment_clan_points(
                user_id=users[0],
                points=target_diary.diary_points - highest_points,
                tag=PointTag.DIARY,
                message=f"Diary: {application.diary_shorthand}"
            )

            # approve the application
            new_diary_progress = DiaryCompletionLog()
            new_diary_progress.user_id = users[0]
            new_diary_progress.diary_id = application.target_diary_id
            new_diary_progress.diary_category_shorthand = target_diary.diary_shorthand
            new_diary_progress.party = application.party
            new_diary_progress.party_ids = users
            new_diary_progress.proof = application.proof
            new_diary_progress.points = target_diary.diary_points
            new_diary_progress.time_split = None
            new_diary_progress.timestamp = datetime.datetime.now(datetime.timezone.utc)
            db.session.add(new_diary_progress)
            db.session.commit()
            _notify_application_result("diary", id, "Accepted", application.user_id)
            return "Diary application accepted", 200

    for i, user_id in enumerate(users):
        user = Users.query.filter_by(discord_id=user_id).first()
        if user is None:
            update_failed.append(application.party[i])
            continue

        # Grab the fastest diary progress for the user
        # This will be the diary with the fastest time.
        current_diary_progress = DiaryCompletionLog.query.filter_by(user_id=user.discord_id, diary_category_shorthand=application.diary_shorthand).all()
        if current_diary_progress is not None and len(current_diary_progress) > 0:
            current_diary_progress = sorted(current_diary_progress, key=lambda x: parse_time_to_seconds(x.time_split))[0]
        else:
            current_diary_progress = None

        if current_diary_progress is None:
            new_diary_progress = DiaryCompletionLog()
            new_diary_progress.user_id = user_id
            new_diary_progress.diary_id = application.target_diary_id
            new_diary_progress.diary_category_shorthand = target_diary.diary_shorthand
            if application.party is not None:
                new_diary_progress.party = application.party
                new_diary_progress.party_ids = users
            new_diary_progress.proof = application.proof
            new_diary_progress.points = target_diary.diary_points
            new_diary_progress.time_split = application.time_split
            db.session.add(new_diary_progress)

            increment_clan_points(
                user_id=user.discord_id,
                points=target_diary.diary_points,
                tag=PointTag.DIARY,
                message=f"Diary: {application.diary_shorthand}"
            )

            update_successful.append(user_id)
        else:
            # Check to see if the application is faster than the current diary time
            # and faster than the applied diary time
            current_time_seconds = parse_time_to_seconds(current_diary_progress.time_split)
            application_time_seconds = parse_time_to_seconds(application.time_split)
            target_time_seconds = parse_time_to_seconds(target_diary.diary_time)
            if current_time_seconds is None or application_time_seconds is None:
                update_failed.append(user_id)
                continue
            
            if application_time_seconds < current_time_seconds and application_time_seconds < target_time_seconds:
                new_diary_progress = DiaryCompletionLog()
                new_diary_progress.user_id = user_id
                new_diary_progress.diary_id = application.target_diary_id
                new_diary_progress.diary_category_shorthand = target_diary.diary_shorthand
                if application.party is not None:
                    new_diary_progress.party = application.party
                    new_diary_progress.party_ids = users
                new_diary_progress.proof = application.proof
                new_diary_progress.points = target_diary.diary_points
                new_diary_progress.time_split = application.time_split
                db.session.add(new_diary_progress)

                # Get the difference in points between the new diary and the old diary
                current_diary = DiaryTasks.query.filter_by(id=current_diary_progress.diary_id).first()

                if current_diary is not None:
                    points_difference = target_diary.diary_points - current_diary.diary_points
                else:
                    points_difference = 0
                    logging.warning("Could not find current diary for id: " + str(current_diary_progress.diary_id))

                increment_clan_points(
                    user_id=user.discord_id,
                    points=points_difference,
                    tag=PointTag.DIARY,
                    message=f"Diary: {application.diary_shorthand}"
                )

                update_successful.append(user_id)
            else:
                update_failed.append(user_id)
                continue

    db.session.commit()
    _notify_application_result("diary", id, "Accepted", application.user_id)

    return_json = {
        "successful": update_successful,
        "failed": update_failed
    }
    return json.dumps(return_json), 200

@app.route("/applications/diary/<id>/reject", methods=['PUT'])
def reject_application_diary(id):
    application = DiaryApplications.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404

    if application.status != "Pending":
        return "Application is not pending", 400

    application.status = "Rejected"
    body = request.get_json()
    verdict_reason = body.get("verdict_reason") if body else None
    application.verdict_reason = verdict_reason or "No reason provided"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)

    db.session.commit()
    _notify_application_result("diary", id, "Rejected", application.user_id, application.verdict_reason)
    return "Application rejected", 200


@app.route("/applications/raidTier", methods=['GET'])
def get_applications_raid_tier():
    params = request.args
    filter = params.get('filter')
    discord_id = params.get('discord_id')

    if filter is not None:
        applications = RaidTierApplication.query.filter_by(status=filter).all()
    elif discord_id is not None:
        applications = RaidTierApplication.query.filter_by(user_id=discord_id).all()
    else:
        applications = RaidTierApplication.query.all()

    data = []
    for row in applications:
        data.append(row.serialize())
    return data


@app.route("/applications/raidTier", methods=['POST'])
def create_application_raid_tier():
    data = RaidTierApplication(**request.get_json())
    if data is None:
        return "No JSON received", 400
    user = Users.query.filter_by(discord_id=data.user_id).first()
    if user is None or not user.is_active:
        return "Could not find User", 404
    raid_tier = RaidTiers.query.filter_by(id=data.target_raid_tier_id).first()
    if raid_tier is None:
        return "Could not find Raid Tier", 404

    diary_completion = RaidTierLog.query.filter_by(user_id=user.discord_id,
                                                   target_raid_tier_id=str(raid_tier.id)).first()
    if diary_completion is not None:
        return "Raid Tier already Achieved", 400

    current_raid_tier_progress = RaidTierLog.query.filter_by(user_id=user.discord_id,
                                                                tier_name=raid_tier.tier_name).order_by(RaidTierLog.tier_order.desc()).all()
    if len(current_raid_tier_progress) > 0:
        if current_raid_tier_progress[0].tier_order > raid_tier.tier_order:
            return "Already achieved higher raid tier", 400

    # Check if the user has already applied for the Raid Tier
    raid_tier_application = RaidTierApplication.query.filter_by(user_id=user.discord_id,
                                                                target_raid_tier_id=raid_tier.id).first()
    if raid_tier_application is not None and raid_tier_application.status == "Pending":
        return "Diary application already pending", 400

    data.user_id = user.discord_id
    data.runescape_name = user.runescape_name
    data.timestamp = datetime.datetime.now(datetime.timezone.utc)
    data.target_raid_tier_id = raid_tier.id
    db.session.add(data)
    db.session.commit()
    queue_application_ping("raid tier", data, f"{raid_tier.tier_name} Tier {raid_tier.tier_order}")

    return json.dumps(data.serialize(), cls=ModelEncoder), 201


@app.route("/applications/raidTier/<id>", methods=['GET'])
def get_application_raid_tier(id):
    application = RaidTierApplication.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404
    return json.dumps(application.serialize(), cls=ModelEncoder)


@app.route("/applications/raidTier/<id>/accept", methods=['PUT'])
def accept_application_raid_tier(id):
    application = RaidTierApplication.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404

    if application.status != "Pending":
        return "Application is not pending", 400

    target_raid_tier = RaidTiers.query.filter_by(id=application.target_raid_tier_id).first()
    if target_raid_tier is None:
        return "Could not find Raid Tier", 404
    user = Users.query.filter_by(discord_id=application.user_id).first()
    if user is None:
        return "Could not find User", 400
    current_raid_tier_progress = RaidTierLog.query.filter_by(user_id=user.discord_id,
                                                                tier_name=target_raid_tier.tier_name).order_by(RaidTierLog.tier_order.desc()).all()
    new_raid_log = RaidTierLog()
    new_raid_log.tier_order = target_raid_tier.tier_order
    new_raid_log.tier_name = target_raid_tier.tier_name
    new_raid_log.tier_points = target_raid_tier.tier_points
    new_raid_log.user_id = user.discord_id
    new_raid_log.target_raid_tier_id = target_raid_tier.id


    if len(current_raid_tier_progress) > 0:
        if current_raid_tier_progress[0].tier_order > target_raid_tier.tier_order:
            reject_application_raid_tier(id)
            return "Already completed higher tier", 400
        application.status = "Accepted"
        application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)
        # for each raid tier between the current completed and the target tier, add each tier points to the user
        total_points = 0
        for i in range(current_raid_tier_progress[0].tier_order + 1, target_raid_tier.tier_order + 1):
            tier = RaidTiers.query.filter_by(tier_order=i, tier_name=target_raid_tier.tier_name).first()
            if tier is not None:
                total_points += tier.tier_points

        new_raid_log.tier_points = total_points
        db.session.add(new_raid_log)
        increment_clan_points(
            user_id=user.discord_id,
            points=total_points,
            tag=PointTag.RAID_TIER,
            message=f"Raid Tier: {target_raid_tier.tier_name} {target_raid_tier.tier_order}"
        )
    else:
        application.status = "Accepted"
        application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)
        # add every raid tier points up to the target tier
        total_points = 0
        for i in range(0, target_raid_tier.tier_order + 1):
            tier = RaidTiers.query.filter_by(tier_order=i, tier_name=target_raid_tier.tier_name).first()
            if tier is not None:
                total_points += tier.tier_points
        new_raid_log.tier_points = total_points
        db.session.add(new_raid_log)
        increment_clan_points(
            user_id=user.discord_id,
            points=total_points,
            tag=PointTag.RAID_TIER,
            message=f"Raid Tier: {target_raid_tier.tier_name} {target_raid_tier.tier_order}"
        )

    db.session.commit()
    _notify_application_result("raidTier", id, "Accepted", application.user_id)
    return "Application accepted", 200


@app.route("/applications/raidTier/<id>/reject", methods=['PUT'])
def reject_application_raid_tier(id):
    application = RaidTierApplication.query.filter_by(id=id).first()
    if application is None:
        return "Could not find Application", 404

    if application.status != "Pending":
        print(application.status)
        return "Application is not pending", 400
    application.status = "Rejected"
    body = request.get_json()
    verdict_reason = body.get("verdict_reason") if body else None
    application.verdict_reason = verdict_reason or "No reason provided"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)
    db.session.commit()
    _notify_application_result("raidTier", id, "Rejected", application.user_id, application.verdict_reason)
    return "Application rejected", 200

@app.route("/applications/rank", methods=['GET'])
def get_rank_applications():
    params = request.args
    filter = params.get('filter')
    discord_id = params.get('discord_id')

    if filter is not None:
        applications = RankApplications.query.filter_by(status=filter).all()
    elif discord_id is not None:
        applications = RankApplications.query.filter_by(user_id=discord_id).all()
    else:
        applications = RankApplications.query.all()

    data = []
    for row in applications:
        data.append(row.serialize())
    return data

@app.route("/applications/rank", methods=['POST'])
def create_rank_application():
    body = request.get_json()
    if body is None:
        return "Invalid request", 400

    # Check to see if user currently has a rank application for this rank
    existing_application: RankApplications = RankApplications.query.filter_by(user_id=body.get("user_id"), desired_rank=body.get("rank")).first()
    if existing_application is not None and existing_application.status == "Pending":
        return "User already has a pending application for this rank", 400

    # Check to see if user is already a member of this rank or higher
    user: Users = Users.query.filter_by(discord_id=body.get("user_id")).first()
    if user is None:
        return "User not found", 404
    
    user_rank: ClanRanks = ClanRanks.query.filter_by(rank_name=user.rank).first()
    if user_rank is None:
        return "User Rank not found", 404
    
    if user_rank.rank_name == body.get("rank") or user_rank.rank_order >= body.get("rank_order"):
        return "User is already a member of this rank or higher", 400
    
    # Check to see if the rank exists
    rank: ClanRanks = ClanRanks.query.filter_by(rank_name=body.get("rank")).first()
    if rank is None:
        return "Rank not found", 404
    if rank.rank_order <= user_rank.rank_order:
        return "Rank is lower than current rank", 400
    
    # Check to see if they have the minimum points for the rank
    if user.rank_points < rank.rank_minimum_points:
        return "User does not have enough points for this rank", 400 
    
    # Check to see if the user has been in the clan for the minimum time
    if user.join_date is None:
        return "User has not joined the clan", 400
    
    tz_aware_join_date = user.join_date.replace(tzinfo=datetime.timezone.utc)
    if (datetime.datetime.now(datetime.timezone.utc) - tz_aware_join_date).days < rank.rank_minimum_days:
        return f"Rank requires a minimum of {rank.rank_minimum_days} days in the clan, user has {(datetime.datetime.now(datetime.timezone.utc) - tz_aware_join_date).days} days", 400

    application = RankApplications()
    application.user_id = body.get("user_id")
    application.runescape_name = user.runescape_name
    application.desired_rank = body.get("rank")
    application.proof = body.get("proof")
    application.status = "Pending"
    application.timestamp = datetime.datetime.now(datetime.timezone.utc)
    db.session.add(application)
    db.session.commit()
    queue_application_ping("rank", application, f"{application.desired_rank} rank")

    return json.dumps(application.serialize(), cls=ModelEncoder), 201

@app.route("/applications/rank/<id>", methods=['GET'])
def get_rank_application(id):
    application = RankApplications.query.filter_by(id=id).first()
    if application is None:
        return "Application not found", 404
    return json.dumps(application.serialize(), cls=ModelEncoder)

@app.route("/applications/rank/<id>/accept", methods=['PUT'])
def accept_rank_application(id):
    # Check if application exists
    application: RankApplications = RankApplications.query.filter_by(id=id).first()
    if application is None:
        return "Application not found", 404
    
    # Check if application is pending
    if application.status != "Pending":
        return "Application is not pending", 400
    
    # Check if user exists
    user: Users = Users.query.filter_by(discord_id=application.user_id).first()
    if user is None:
        return "User not found", 404
    # Check if user is already a member of this rank or higher
    user_rank: ClanRanks = ClanRanks.query.filter_by(rank_name=user.rank).first()
    desired_rank: ClanRanks = ClanRanks.query.filter_by(rank_name=application.desired_rank).first()
    if user.rank == application.desired_rank or (user_rank is not None and desired_rank is not None and user_rank.rank_order >= desired_rank.rank_order):
        return "User is already a member of this rank or higher", 400

    # Update application status
    application.status = "Accepted"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)
    # Set user rank
    old_rank = user.rank
    user.rank = application.desired_rank

    # Remove old rank discord role
    remove_discord_roles(user, [old_rank])
    # Add new rank discord role
    add_discord_roles(user, [user.rank])

    db.session.commit()
    _notify_application_result("rank", id, "Accepted", application.user_id)
    return "Application accepted", 200

@app.route("/applications/rank/<id>/reject", methods=['PUT'])
def reject_rank_application(id):
    # Check if application exists
    application = RankApplications.query.filter_by(id=id).first()
    if application is None:
        return "Application not found", 404

    # Check if application is pending
    if application.status != "Pending":
        return "Application is not pending", 400

    # Update application status
    application.status = "Rejected"
    body = request.get_json()
    verdict_reason = body.get("verdict_reason") if body else None
    application.verdict_reason = verdict_reason or "No reason provided"
    application.verdict_timestamp = datetime.datetime.now(datetime.timezone.utc)
    db.session.commit()
    _notify_application_result("rank", id, "Rejected", application.user_id, application.verdict_reason)
    return "Application rejected", 200


@app.route("/applications/staff-digest", methods=['POST'])
def post_application_staff_digest():
    """Sends the batched staff ping for queued diary / raid tier / rank applications.
    The bot calls this at the top of every hour."""
    return {"result": send_application_digest()}
