"""What each player has done for their bingo team, and their share of its task points."""
from collections import defaultdict

from app import db
from models.models import Users
from models.new_events import Action, Challenge, ChallengeProof, ChallengeStatus, Task, TaskStatus, Tile
from services import platinum_service
from services.event_test import event_teams

TASK_POINTS = 3


def event_players(event_id) -> list[dict]:
    """Every player with something that counted, most points first.

    A finished task's points are split by how much of it each player did. Line
    and platinum points belong to the whole team, so they are not split.
    """
    team_ids = [team.id for team in event_teams(event_id)]
    tasks = Task.query.join(Tile, Tile.id == Task.tile_id).filter(Tile.event_id == event_id).all()
    tile_names = {tile.id: tile.name for tile in Tile.query.filter_by(event_id=event_id)}
    challenges = Challenge.query.filter(Challenge.task_id.in_([task.id for task in tasks])).all()

    # What a challenge counts towards: the name of its tile or its platinum.
    task_tile = {task.id: tile_names[task.tile_id] for task in tasks}
    counts_for = {c.id: task_tile[c.task_id] for c in challenges}
    platinums = platinum_service.event_platinums([event_id])
    trees = platinum_service.load_trees(platinums)
    for platinum in platinums:
        counts_for.update({c.id: platinum.name for c in trees[platinum.id]})

    rows = (
        db.session.query(
            ChallengeStatus.team_id, ChallengeStatus.challenge_id,
            Action.id, Action.player_id, Action.type, Action.name, Action.quantity, Action.date,
        )
        .join(ChallengeProof, ChallengeProof.challenge_status_id == ChallengeStatus.id)
        .join(Action, Action.id == ChallengeProof.action_id)
        .filter(ChallengeStatus.team_id.in_(team_ids), ChallengeStatus.challenge_id.in_(list(counts_for)))
        .order_by(Action.date, Action.id)
        .all()
    )

    players = defaultdict(lambda: {'points': 0.0, 'items': {}})
    proofs = defaultdict(list)
    seen = set()
    for team_id, challenge_id, action_id, player_id, type_, name, quantity, date in rows:
        proofs[team_id, challenge_id].append((date, player_id, quantity))
        item = players[team_id, player_id]['items'].setdefault(
            (type_, name.lower()), {'name': name, 'type': type_, 'quantity': 0, 'counts_for': []})
        # One action can count towards several challenges, but the player only did it once.
        if action_id not in seen:
            seen.add(action_id)
            item['quantity'] += quantity
        item['date'] = date.isoformat()
        if counts_for[challenge_id] not in item['counts_for']:
            item['counts_for'].append(counts_for[challenge_id])

    for (team_id, player_id), share in _task_shares(team_ids, tasks, challenges, proofs).items():
        players[team_id, player_id]['points'] += share * TASK_POINTS

    names = dict(db.session.query(Users.id, Users.runescape_name).filter(Users.id.in_({p for _, p in players})))
    result = [
        {
            'team_id': str(team_id),
            'player': names[player_id],
            'points': round(player['points'], 1),
            'items': sorted(player['items'].values(), key=lambda i: i['date'], reverse=True),
        }
        for (team_id, player_id), player in players.items() if player_id in names
    ]
    return sorted(result, key=lambda p: (-p['points'], p['player'].lower()))


def _task_shares(team_ids, tasks, challenges, proofs) -> dict:
    """(team, player) -> how many tasks' worth of work they did, over the team's finished tasks."""
    completed = {
        tuple(row) for row in db.session.query(ChallengeStatus.team_id, ChallengeStatus.challenge_id)
        .filter(ChallengeStatus.team_id.in_(team_ids), ChallengeStatus.completed.is_(True))
    }
    children, roots = defaultdict(list), defaultdict(list)
    for challenge in challenges:
        if challenge.parent_challenge_id:
            children[challenge.parent_challenge_id].append(challenge)
        else:
            roots[challenge.task_id].append(challenge)

    def credit(team_id, challenge):
        """({player: fraction of the challenge}, when it was finished)."""
        done = []  # (date, player, how far it moved the challenge)
        for child in children[challenge.id]:
            value = child.value or 1
            if child.quantity is None:
                done += [(date, player, amount * value) for date, player, amount in _amounts(child, proofs[team_id, child.id])]
            elif (team_id, child.id) in completed:
                shares, finished = credit(team_id, child)
                done += [(finished, player, share * value) for player, share in shares.items()]
        if not children[challenge.id]:
            done = _amounts(challenge, proofs[team_id, challenge.id])

        # Only what was needed counts: extra drops after the goal earn nothing.
        need = left = challenge.quantity or 1
        shares, finished = defaultdict(float), None
        for date, player, amount in sorted(done, key=lambda d: d[0]):
            if left <= 1e-9:
                break
            used = min(amount, left)
            shares[player] += used / need
            left -= used
            finished = date
        return shares, finished

    tasks_by_id = {task.id: task for task in tasks}
    result = defaultdict(float)
    finished_tasks = TaskStatus.query.filter(
        TaskStatus.team_id.in_(team_ids), TaskStatus.task_id.in_(list(tasks_by_id)), TaskStatus.completed.is_(True))
    for status in finished_tasks:
        credits = [credit(status.team_id, root) for root in roots[status.task_id]
                   if (status.team_id, root.id) in completed]
        credits = [c for c in credits if c[0]]
        if not credits:
            continue
        # Without require_all, the first goal reached is the one that finished the task.
        if not tasks_by_id[status.task_id].require_all:
            credits = [min(credits, key=lambda c: c[1])]
        for shares, _ in credits:
            for player, share in shares.items():
                result[status.team_id, player] += share / len(credits)
    return result


def _amounts(challenge, proofs) -> list:
    """What each proof added to a challenge, as the bingo handler counted it."""
    fixed = challenge.count_per_action
    return [(date, player, quantity if fixed is None else fixed) for date, player, quantity in proofs]
