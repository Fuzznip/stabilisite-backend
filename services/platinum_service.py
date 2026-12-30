"""Bingo platinum challenges: one per line plus an optional board-wide blackout.

A platinum tracks progress from the start of the event. It unlocks when every
tile it covers is silver, and is awarded once it is both unlocked and complete.
"""
from sqlalchemy import text
from sqlalchemy.orm import joinedload

from app import db
from models.new_events import BingoPlatinum, BingoPlatinumAward, Challenge, ChallengeStatus, Team, Tile, TileStatus
from services.event_test import event_teams
from services.triggers import get_or_create_trigger

SILVER = 2
KINDS = ('row', 'column', 'board')
MAX_DEPTH = 5


def event_platinums(event_ids: list) -> list[BingoPlatinum]:
    """Rows, then columns, then the blackout."""
    platinums = BingoPlatinum.query.filter(BingoPlatinum.event_id.in_(event_ids)).all()
    return sorted(platinums, key=lambda p: (KINDS.index(p.kind), p.line_index))


def load_trees(platinums: list[BingoPlatinum]) -> dict:
    """platinum id -> every challenge under it, root first, parents before children."""
    root_owner = {p.challenge_id: p.id for p in platinums}
    trees = {p.id: [] for p in platinums}
    if not root_owner:
        return trees

    owner = dict(root_owner)
    level = Challenge.query.options(joinedload(Challenge.trigger)).filter(Challenge.id.in_(owner)).all()
    while level:
        for c in level:
            trees[owner[c.id]].append(c)
        children = (Challenge.query.options(joinedload(Challenge.trigger))
                    .filter(Challenge.parent_challenge_id.in_([c.id for c in level]))
                    .order_by(Challenge.created_at).all())
        for c in children:
            owner[c.id] = owner[c.parent_challenge_id]
        level = children
    return trees


def tile_grid(event_id, team_id) -> list[list[int]]:
    """5x5 of tasks completed per tile (0 none, 1 bronze, 2 silver, 3 gold)."""
    grid = [[0] * 5 for _ in range(5)]
    rows = (db.session.query(Tile.index, TileStatus.tasks_completed)
            .join(TileStatus, TileStatus.tile_id == Tile.id)
            .filter(Tile.event_id == event_id, TileStatus.team_id == team_id).all())
    for index, done in rows:
        if 0 <= index < 25:
            grid[index // 5][index % 5] = done
    return grid


def is_unlocked(platinum: BingoPlatinum, grid: list[list[int]]) -> bool:
    return all(grid[i // 5][i % 5] >= SILVER for i in platinum.tile_indices())


def award_completed(platinums: list[BingoPlatinum], team: Team, grid: list[list[int]]) -> list[BingoPlatinum]:
    """Pay out every platinum that is unlocked and complete but not awarded yet."""
    candidates = [p for p in platinums if is_unlocked(p, grid)]
    if not candidates:
        return []
    complete = {
        r[0] for r in db.session.query(ChallengeStatus.challenge_id).filter(
            ChallengeStatus.team_id == team.id, ChallengeStatus.completed.is_(True),
            ChallengeStatus.challenge_id.in_([p.challenge_id for p in candidates]),
        ).all()
    }
    awarded = []
    for p in candidates:
        if p.challenge_id not in complete:
            continue
        # The insert decides who pays, so two submissions landing together pay once.
        inserted = db.session.execute(text("""
            INSERT INTO new_stability.bingo_platinum_awards (platinum_id, team_id)
            VALUES (:platinum_id, :team_id) ON CONFLICT DO NOTHING RETURNING id
        """), {"platinum_id": str(p.id), "team_id": str(team.id)}).first()
        if inserted:
            db.session.execute(
                text("UPDATE new_stability.teams SET points = points + :pts, updated_at = NOW() WHERE id = :team_id"),
                {"pts": p.points, "team_id": str(team.id)},
            )
            awarded.append(p)
    db.session.commit()
    return awarded


def validate(data: dict) -> str | None:
    kind, line = data.get('kind'), data.get('line_index', 0)
    if kind not in KINDS:
        return f"kind must be one of {', '.join(KINDS)}"
    if not _is_int(line) or not 0 <= line <= (0 if kind == 'board' else 4):
        return 'line_index must be 0 to 4, or 0 for the board'
    if not data.get('name'):
        return 'Missing required field: name'
    if not _is_int(data.get('points')) or data['points'] < 0:
        return 'points must be a non-negative integer'
    return _validate_node(data.get('challenge'), root=True)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_node(node, root=False, depth=1) -> str | None:
    if not isinstance(node, dict):
        return 'challenge must be an object'
    if depth > MAX_DEPTH:
        return f'challenge is nested more than {MAX_DEPTH} deep'
    children, trigger, quantity = node.get('children'), node.get('trigger'), node.get('quantity')
    if bool(children) == bool(trigger):
        return 'a challenge needs either children or a trigger'
    # A repeatable leaf (quantity null) never completes by itself, so it needs a parent to count it.
    if quantity is None and (root or children):
        return 'the top challenge and every group need a quantity'
    if quantity is not None and (not _is_int(quantity) or quantity < 1):
        return 'quantity must be a positive integer'
    if not _is_int(node.get('value', 1)) or node.get('value', 1) < 1:
        return 'value must be a positive integer'
    if trigger and (not isinstance(trigger, dict) or not trigger.get('name')):
        return 'trigger needs a name'
    for child in children or []:
        if error := _validate_node(child, depth=depth + 1):
            return error
    return None


def create(event_id, data: dict) -> BingoPlatinum:
    """Create a platinum and its challenge tree. `data` must have passed validate()."""
    root = _create_challenge(data['challenge'], None)
    platinum = BingoPlatinum(event_id=event_id, kind=data['kind'], line_index=data.get('line_index', 0),
                             name=data['name'], points=data['points'], challenge_id=root.id)
    db.session.add(platinum)
    db.session.commit()
    return platinum


def _create_challenge(node: dict, parent_id) -> Challenge:
    trigger_id = None
    if node.get('trigger'):
        t = node['trigger']
        trigger_id = get_or_create_trigger(t['name'], t.get('source'), t.get('type', 'DROP'), img_path=t.get('img_path')).id
    quantity = node.get('quantity')
    challenge = Challenge(task_id=None, parent_challenge_id=parent_id, trigger_id=trigger_id,
                          # The ORM skips a plain None on insert, and the column default would make it 1
                          quantity=db.null() if quantity is None else quantity,
                          value=node.get('value', 1))
    db.session.add(challenge)
    db.session.flush()
    for child in node.get('children') or []:
        _create_challenge(child, challenge.id)
    return challenge


def overview(event_id) -> list[dict]:
    """Every platinum with its challenge tree and each team's standing, in one read."""
    platinums = event_platinums([event_id])
    trees = load_trees(platinums)
    teams = event_teams(event_id).all()
    grids = {t.id: tile_grid(event_id, t.id) for t in teams}
    challenge_ids = [c.id for tree in trees.values() for c in tree]
    statuses = {
        (s.team_id, s.challenge_id): s for s in ChallengeStatus.query.filter(
            ChallengeStatus.challenge_id.in_(challenge_ids), ChallengeStatus.team_id.isnot(None)).all()
    }
    awarded_at = {
        (a.team_id, a.platinum_id): a.created_at for a in BingoPlatinumAward.query.filter(
            BingoPlatinumAward.platinum_id.in_([p.id for p in platinums])).all()
    }

    result = []
    for p in platinums:
        by_parent = {}
        for c in trees[p.id]:
            by_parent.setdefault(c.parent_challenge_id, []).append(c)

        def node(c):
            data = {'id': str(c.id), 'quantity': c.quantity, 'value': c.value,
                    'children': [node(child) for child in by_parent.get(c.id, [])]}
            if c.trigger:
                data['trigger'] = {k: getattr(c.trigger, k) for k in ('name', 'source', 'type', 'img_path')}
            return data

        tiles = p.tile_indices()
        team_data = {}
        for t in teams:
            grid, award = grids[t.id], awarded_at.get((t.id, p.id))
            team_data[str(t.id)] = {
                'unlocked': is_unlocked(p, grid),
                'silver_tiles': sum(grid[i // 5][i % 5] >= SILVER for i in tiles),
                'awarded': award is not None,
                'awarded_at': award.isoformat() if award else None,
                'progress': {
                    str(c.id): {'quantity': s.quantity, 'completed': s.completed}
                    for c in trees[p.id] if (s := statuses.get((t.id, c.id)))
                },
            }
        result.append({
            'id': str(p.id), 'kind': p.kind, 'line_index': p.line_index, 'name': p.name, 'points': p.points,
            'tile_indices': tiles, 'challenge': node(trees[p.id][0]), 'teams': team_data,
        })
    return result
