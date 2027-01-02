from datetime import datetime, timedelta, timezone
from app import db
from event_handlers.event_handler import EventSubmission, NotificationField, NotificationResponse, NotificationAuthor
from helper.user_lookup import resolve_user
from models.models import Users
from services import platinum_service
from services.actions import resolve_action
from services.event_test import event_teams, running_bingo
from models.new_events import (
    Event, Team, TeamMember, Action, Trigger, Tile, Task, Challenge,
    TileStatus, TaskStatus, ChallengeStatus, ChallengeProof
)

import logging
from sqlalchemy import func, text

# Dink can report one pet twice, as loot and as a pet, seconds apart and in either order.
# Two minutes also covers a report the Dink server had to send again.
PET_REPORTS = {"LOOT": "PET", "PET": "LOOT"}
PET_REPORT_WINDOW = timedelta(minutes=2)


def trigger_matches(trigger: Trigger | None, submission: EventSubmission) -> bool:
    """Same name, and the same source unless the trigger has none or is a chat message."""
    if not trigger or trigger.name.lower() != submission.trigger.lower():
        return False
    if trigger.type == "CHAT" or not trigger.source:
        return True
    return trigger.source.lower() == (submission.source or "").lower()


def process_submission_for_team(event: Event, submission: EventSubmission, team: Team, action: Action) -> list[int]:
    """
    Process a submission for a team and return list of tile indices where tasks were completed.

    Batch-loads all tiles, tasks, challenges, and triggers for the event upfront
    to avoid N+1 query patterns.
    """
    completed_task_tile_indices = []

    # Batch load all data for this event in 4 queries
    tiles = Tile.query.filter_by(event_id=event.id).all()
    if not tiles:
        logging.error(f"No tiles found for event {event.id}")
        return []

    tile_ids = [t.id for t in tiles]
    all_tasks = Task.query.filter(Task.tile_id.in_(tile_ids)).all()
    task_ids = [t.id for t in all_tasks]
    all_challenges = Challenge.query.filter(Challenge.task_id.in_(task_ids)).all() if task_ids else []

    trigger_ids = list(set(c.trigger_id for c in all_challenges if c.trigger_id))
    all_triggers = Trigger.query.filter(Trigger.id.in_(trigger_ids)).all() if trigger_ids else []

    # Build lookup dicts
    triggers_by_id = {t.id: t for t in all_triggers}
    tasks_by_tile = {}
    for task in all_tasks:
        tasks_by_tile.setdefault(task.tile_id, []).append(task)
    challenges_by_task = {}
    for challenge in all_challenges:
        challenges_by_task.setdefault(challenge.task_id, []).append(challenge)

    for tile in tiles:
        for task in tasks_by_tile.get(tile.id, []):
            for challenge in challenges_by_task.get(task.id, []):
                if trigger_matches(triggers_by_id.get(challenge.trigger_id), submission):
                    task_completed = update_challenge_progress(
                        team, task, challenge, action, submission
                    )

                    if task_completed and tile.index not in completed_task_tile_indices:
                        completed_task_tile_indices.append(tile.index)

    return completed_task_tile_indices


def _pet_already_counted(challenge_status: ChallengeStatus, action: Action) -> bool:
    """Whether this challenge counted the same pet from Dink's other report of it."""
    other_type = PET_REPORTS.get(action.type)
    if not other_type:
        return False
    return db.session.query(
        ChallengeProof.query.join(Action, Action.id == ChallengeProof.action_id).filter(
            ChallengeProof.challenge_status_id == challenge_status.id,
            Action.player_id == action.player_id,
            Action.type == other_type,
            func.lower(Action.name) == action.name.lower(),
            Action.date >= action.date - PET_REPORT_WINDOW,
        ).exists()
    ).scalar()


def update_challenge_progress(team: Team, task: Task | None, challenge: Challenge, action: Action, submission: EventSubmission) -> bool:
    """
    Update progress for a challenge and return True if the task was completed as a result.

    Returns:
        bool: True if this update caused the task to be completed, False otherwise
    """
    # Get or create challenge status
    challenge_status = ChallengeStatus.query.filter_by(
        team_id=team.id,
        challenge_id=challenge.id
    ).first()

    if not challenge_status:
        challenge_status = ChallengeStatus(
            team_id=team.id,
            challenge_id=challenge.id,
            quantity=0,
            completed=False
        )
        db.session.add(challenge_status)
        db.session.flush()  # Flush to get the ID for the proof

    if _pet_already_counted(challenge_status, action):
        logging.info(f"[BINGO] {action.name!r} already counted from its other report, skipping challenge {challenge.id}")
        return False

    # Add proof (link to action)
    proof = ChallengeProof(
        challenge_status_id=challenge_status.id,
        action_id=action.id,
        img_path=submission.img_path
    )
    db.session.add(proof)

    # Update quantity atomically to avoid race conditions under concurrent submissions
    effective_quantity = challenge.count_per_action if challenge.count_per_action is not None else submission.quantity
    db.session.execute(
        text("UPDATE new_stability.challenge_statuses SET quantity = quantity + :qty, updated_at = NOW() WHERE id = :cs_id"),
        {"qty": effective_quantity, "cs_id": str(challenge_status.id)}
    )
    db.session.flush()
    db.session.refresh(challenge_status)

    # Check if challenge is now complete
    # If quantity is NULL, challenge is repeatable and never completes
    if challenge.quantity is not None and challenge_status.quantity >= challenge.quantity and not challenge_status.completed:
        challenge_status.completed = True

        # If this challenge has a parent, update parent progress
        if challenge.parent_challenge_id:
            return update_parent_challenge_progress(team, task, challenge)
        else:
            # Check if this completes the task
            return check_and_update_task_completion(team, task)
    elif challenge.quantity is None and challenge.parent_challenge_id:
        # Repeatable challenge (quantity=NULL) with a parent
        # Update parent on every submission since this child never "completes"
        return update_parent_challenge_progress(team, task, challenge)

    db.session.flush()
    return False


def update_parent_challenge_progress(team: Team, task: Task | None, child_challenge: Challenge) -> bool:
    """
    Update parent challenge progress when a child challenge is completed.

    Returns:
        bool: True if this caused the task to be completed, False otherwise
    """
    parent_challenge = Challenge.query.get(child_challenge.parent_challenge_id)
    if not parent_challenge:
        return False

    # Batch load all child challenges and their statuses
    child_challenges = Challenge.query.filter_by(
        parent_challenge_id=parent_challenge.id
    ).all()

    child_ids = [c.id for c in child_challenges]
    child_statuses = ChallengeStatus.query.filter(
        ChallengeStatus.team_id == team.id,
        ChallengeStatus.challenge_id.in_(child_ids)
    ).all() if child_ids else []
    status_by_challenge = {s.challenge_id: s for s in child_statuses}

    total_children_value = 0
    for child in child_challenges:
        child_status = status_by_challenge.get(child.id)

        if child_status:
            if child.quantity is None:
                # Repeatable child: multiply status quantity by child's value
                total_children_value += child_status.quantity * (child.value or 1)
            elif child_status.completed:
                # Completable child: add the child's value when completed
                total_children_value += (child.value or 1)

    # Get or create parent challenge status
    parent_status = ChallengeStatus.query.filter_by(
        team_id=team.id,
        challenge_id=parent_challenge.id
    ).first()

    if not parent_status:
        parent_status = ChallengeStatus(
            team_id=team.id,
            challenge_id=parent_challenge.id,
            quantity=0,
            completed=False
        )
        db.session.add(parent_status)
        db.session.flush()

    # Update parent quantity to reflect sum of children progress
    parent_status.quantity = total_children_value

    # Check if parent challenge is now complete
    if total_children_value >= parent_challenge.quantity and not parent_status.completed:
        parent_status.completed = True
        db.session.flush()

        # Check if parent has a parent (grandparent structure)
        if parent_challenge.parent_challenge_id:
            # Recursively update grandparent
            return update_parent_challenge_progress(team, task, parent_challenge)
        else:
            # No grandparent, check if this completes the task
            return check_and_update_task_completion(team, task)

    db.session.flush()
    return False


def check_and_update_task_completion(team: Team, task: Task | None) -> bool:
    """
    Check if all required challenges for a task are complete and update task status.

    Returns:
        bool: True if the task was completed as a result of this check, False otherwise
    """
    # Platinum challenges hang off a line, not a task; platinum_service awards them
    if task is None:
        db.session.flush()
        return False

    # Get task status
    task_status = TaskStatus.query.filter_by(
        team_id=team.id,
        task_id=task.id
    ).first()

    if not task_status:
        task_status = TaskStatus(
            team_id=team.id,
            task_id=task.id,
            completed=False
        )
        db.session.add(task_status)

    # If already completed, return False
    if task_status.completed:
        return False

    # Get all TOP-LEVEL challenges for this task (exclude children of parent challenges)
    all_challenges = Challenge.query.filter_by(task_id=task.id).all()
    challenges = [c for c in all_challenges if c.parent_challenge_id is None]

    # Batch load all challenge statuses in one query
    challenge_ids = [c.id for c in challenges]
    statuses = ChallengeStatus.query.filter(
        ChallengeStatus.team_id == team.id,
        ChallengeStatus.challenge_id.in_(challenge_ids)
    ).all() if challenge_ids else []
    status_by_id = {s.challenge_id: s for s in statuses}

    # Check if challenges are complete
    if task.require_all:
        # AND logic: all top-level challenges must be complete
        all_complete = all(
            (s := status_by_id.get(c.id)) and s.completed
            for c in challenges
        )

        if all_complete:
            task_status.completed = True
            update_tile_status(team, task.tile_id)
            db.session.flush()
            return True
    else:
        # OR logic: any top-level challenge can complete the task
        for challenge in challenges:
            s = status_by_id.get(challenge.id)
            if s and s.completed:
                task_status.completed = True
                update_tile_status(team, task.tile_id)
                db.session.flush()
                return True

    db.session.flush()
    return False


def update_tile_status(team: Team, tile_id: str):
    """Update tile status based on completed tasks"""
    # Get or create tile status
    tile_status = TileStatus.query.filter_by(
        team_id=team.id,
        tile_id=tile_id
    ).first()

    if not tile_status:
        tile_status = TileStatus(
            team_id=team.id,
            tile_id=tile_id,
            tasks_completed=0
        )
        db.session.add(tile_status)

    # Batch count completed tasks in one query instead of N+1
    task_ids = [t.id for t in Task.query.filter_by(tile_id=tile_id).all()]
    completed_count = TaskStatus.query.filter(
        TaskStatus.team_id == team.id,
        TaskStatus.task_id.in_(task_ids),
        TaskStatus.completed == True
    ).count() if task_ids else 0

    # Update tile status (cap at 3)
    tile_status.tasks_completed = min(completed_count, 3)

    # Award 3 points using atomic SQL UPDATE to prevent race conditions
    db.session.flush()
    db.session.execute(
        text("UPDATE new_stability.teams SET points = points + 3, updated_at = NOW() WHERE id = :team_id"),
        {"team_id": str(team.id)}
    )

    db.session.flush()


def count_lines(grid: list[list[int]]) -> int:
    """Completed lines on a board, counting each medal level of a line separately."""
    return sum(min(row) for row in grid) + sum(min(column) for column in zip(*grid))


def _lock_team(team: Team, event: Event, testing: bool) -> bool:
    """Score one submission per team at a time, until this one commits.

    Two at once would each work out a shared goal without seeing the other's
    drop. False when the test this submission belongs to ended while waiting:
    ending one takes the same locks before it wipes.
    """
    locked = db.session.query(Team.id).filter_by(id=team.id).with_for_update().first()
    if not testing:
        return locked is not None
    db.session.refresh(event)
    return locked is not None and event.test_started_at is not None


def _event_challenge_ids(event: Event) -> list:
    tasks = (db.session.query(Challenge.id).join(Task, Task.id == Challenge.task_id)
             .join(Tile, Tile.id == Task.tile_id).filter(Tile.event_id == event.id))
    trees = platinum_service.load_trees(platinum_service.event_platinums([event.id]))
    return [row[0] for row in tasks] + [c.id for tree in trees.values() for c in tree]


def bingo_handler(submission: EventSubmission) -> list[NotificationResponse]:
    """Main handler for bingo event submissions"""
    event = running_bingo()

    if not event:
        logging.info("[BINGO] No active event, skipping")
        return []

    testing = event.test_started_at is not None
    logging.info(f"[BINGO] Matched — event={event.name!r} ({event.id})")

    user = resolve_user(submission.rsn, submission.id)
    if not user:
        logging.warning(f"User not found for submission: rsn={submission.rsn}, discord_id={submission.id}")
        return []

    team = event_teams(event.id).join(TeamMember).filter(TeamMember.user_id == user.id).first()
    if team and not _lock_team(team, event, testing):
        logging.info(f"[BINGO] The test ended before {submission.trigger!r} was scored, skipping")
        db.session.rollback()
        return []

    # Other events see the same submission first and may have saved it already.
    action, already_scored = resolve_action(submission, user, datetime.now(timezone.utc), _event_challenge_ids(event))
    if already_scored:
        logging.warning(f"[BINGO] duplicate request_id={submission.request_id!r}, skipping")
        db.session.rollback()
        return []

    if not team:
        logging.info(f"User {submission.rsn} (ID: {submission.id}) is not a participant in the Bingo event.")
        db.session.commit()
        return []

    # Process the submission for this team
    grid_before = platinum_service.tile_grid(event.id, team.id)
    completed_task_tile_indices = process_submission_for_team(event, submission, team, action)
    platinums = platinum_service.event_platinums([event.id])
    trees = platinum_service.load_trees(platinums)
    for tree in trees.values():
        for challenge in tree:
            if trigger_matches(challenge.trigger, submission):
                update_challenge_progress(team, None, challenge, action, submission)
    grid = platinum_service.tile_grid(event.id, team.id)
    awarded = platinum_service.award_completed(platinums, team, grid)
    unlocked = [p for p in platinums
                if platinum_service.is_unlocked(p, grid) and not platinum_service.is_unlocked(p, grid_before)]

    notifications = (
        _task_notifications(event, team, completed_task_tile_indices, count_lines(grid) - count_lines(grid_before))
        + _platinum_notifications(event, team, unlocked, awarded)
    )
    # Everything above is saved together or not at all.
    db.session.commit()
    if not testing:
        return notifications

    # A test only posts to its own thread, never to the event's.
    thread_id = event.test_thread_id
    for notification in notifications:
        notification.threadId = thread_id
    return notifications if thread_id else []


def _platinum_notifications(event: Event, team: Team, unlocked: list, awarded: list) -> list[NotificationResponse]:
    db.session.refresh(team)

    def notification(title: str, description: str) -> NotificationResponse:
        return NotificationResponse(
            threadId=event.thread_id, title=title, color=0xB8E3F5, description=description,
            author=NotificationAuthor(name=team.name, icon_url=team.image_url),
            fields=[NotificationField(name="Total Points", value=str(team.points), inline=True)],
        )

    # A platinum finished before its line went silver unlocks and completes at once; say it once.
    return [
        notification("Platinum Unlocked!", f"The **{team.name}** have unlocked **{p.name}**!")
        for p in unlocked if p not in awarded
    ] + [
        notification("Platinum Complete!", f"The **{team.name}** have completed **{p.name}** for {p.points} points!")
        for p in awarded
    ]


def _task_notifications(event: Event, team: Team, completed_task_tile_indices: list[int], bingo_count: int) -> list[NotificationResponse]:
    # If no tasks were completed, return early
    if not completed_task_tile_indices:
        return []

    # Award bonus points for bingos using atomic SQL UPDATE
    if bingo_count > 0:
        db.session.execute(
            text("UPDATE new_stability.teams SET points = points + :pts, updated_at = NOW() WHERE id = :team_id"),
            {"pts": bingo_count * 15, "team_id": str(team.id)}
        )

    # Refresh team to get accurate points after atomic updates
    db.session.refresh(team)

    # Construct notification response
    if bingo_count < 1:
        # Get the first tile that was completed
        first_completed_tile_index = completed_task_tile_indices[0]
        tile = Tile.query.filter_by(event_id=event.id, index=first_completed_tile_index).first()
        if not tile:
            logging.error(f"Tile with index {first_completed_tile_index} not found for Bingo event {event.id}.")
            return []

        response = NotificationResponse(
            threadId=event.thread_id,
            title=f"{tile.name} Task Completed!",
            color=0xFFD700,  # Gold color
            description=f"The **{team.name}** have completed a task!",
            author=NotificationAuthor(
                name=team.name,
                icon_url=team.image_url
            ),
            fields=[
                NotificationField(
                    name="Total Points",
                    value=str(team.points),
                    inline=True
                )
            ]
        )
        return [response]

    elif bingo_count == 1:
        response = NotificationResponse(
            threadId=event.thread_id,
            title="Bingo!",
            color=0x00FF00,  # Green color
            description=f"The **{team.name}** have completed a row or column and scored a Bingo!",
            author=NotificationAuthor(
                name=team.name,
                icon_url=team.image_url
            ),
            fields=[
                NotificationField(
                    name="Total Points",
                    value=str(team.points),
                    inline=True
                )
            ]
        )
        return [response]

    else:
        response = NotificationResponse(
            threadId=event.thread_id,
            title="Multiple Bingos!",
            color=0xFF4500,  # OrangeRed color
            description=f"The **{team.name}** have scored {bingo_count} bingos at once!",
            author=NotificationAuthor(
                name=team.name,
                icon_url=team.image_url
            ),
            fields=[
                NotificationField(
                    name="Total Points",
                    value=str(team.points),
                    inline=True
                )
            ]
        )
        return [response]
