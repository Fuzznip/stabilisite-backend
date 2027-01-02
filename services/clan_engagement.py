"""Member-level rolling windows and calendar comparisons over activity facts."""

from calendar import isleap
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

from app import db
from models.clan_activity import ClanActivityInterval, ClanActivityMonthEvidence, ClanActivityReport

FRESHNESS = timedelta(hours=36)
CATEGORIES = ("skills", "raids", "bosses", "activities")
RAIDS = {
    "chambers_of_xeric",
    "chambers_of_xeric_challenge_mode",
    "the_fractured_archive",
    "theatre_of_blood",
    "theatre_of_blood_hard_mode",
    "tombs_of_amascut",
    "tombs_of_amascut_expert",
}
COMPARISONS = {"month", "quarter", "year", "annual", "ytd"}


def metric_category(key):
    category, metric = key.split(":", 1)
    return "raids" if category == "bosses" and metric in RAIDS else category


def midnight(day):
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


def shift_month(day, months):
    year, number = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, number + 1, 1)


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str

    @property
    def length(self):
        return self.end - self.start


def calendar_period(start, months):
    if months == 1:
        label = start.strftime("%b %Y")
    elif months == 3:
        label = f"Q{(start.month - 1) // 3 + 1} {start.year}"
    else:
        label = str(start.year)
    return Period(start, shift_month(start, months), label)


def comparison_periods(today, mode):
    """The selected period, its comparator, and a preceding period for each retention rate."""
    if mode == "ytd":
        def year_to_date(year):
            if today.month == 2 and today.day == 29 and not isleap(year):
                cutoff = date(year, 3, 1)
            else:
                cutoff = today.replace(year=year)
            return Period(date(year, 1, 1), cutoff, f"{year} YTD")

        current, prior, earlier = [year_to_date(today.year - offset) for offset in range(3)]
        return current, prior, prior, earlier

    months = 1 if mode == "month" else 12 if mode == "annual" else 3
    current_boundary = date(today.year, ((today.month - 1) // months) * months + 1, 1)
    current = calendar_period(shift_month(current_boundary, -months), months)
    previous = calendar_period(shift_month(current.start, -months), months)
    prior = calendar_period(shift_month(current.start, -12), months) if mode == "year" else previous
    return current, prior, previous, calendar_period(shift_month(prior.start, -months), months)


@dataclass
class Evidence:
    first_at: datetime
    last_at: datetime
    last_gain_at: datetime | None = None
    weeks: set = field(default_factory=set)
    months: set = field(default_factory=set)
    gains: Counter = field(default_factory=Counter)

    def covers(self, start, end, tolerance):
        return self.first_at <= start + tolerance and self.last_at >= end - tolerance


def interval_query(start, end):
    return db.session.query(
        ClanActivityInterval.member_id, ClanActivityInterval.previous_at,
        ClanActivityInterval.observed_at, ClanActivityInterval.gains,
    ).filter(
        ClanActivityInterval.observed_at >= start,
        ClanActivityInterval.observed_at < end,
        ClanActivityInterval.previous_at >= start,
    )


def member_evidence(intervals, members):
    evidence = {}
    for member_id, before, after, gains in intervals:
        if member_id not in members:
            continue
        after = after.astimezone(timezone.utc)
        if member_id not in evidence:
            evidence[member_id] = Evidence(before, after)
        item = evidence[member_id]
        item.first_at = min(item.first_at, before)
        item.last_at = max(item.last_at, after)
        if gains:
            item.gains.update(gains)
            item.last_gain_at = max(item.last_gain_at or after, after)
            item.weeks.add(after.date() - timedelta(days=after.weekday()))
            # A delayed update straddling two months cannot prove either month had play.
            before = before.astimezone(timezone.utc)
            if (before.year, before.month) == (after.year, after.month):
                item.months.add((after.year, after.month))
    return evidence


def top_gains(gains, counts=None):
    by_category = {category: [] for category in CATEGORIES}
    ranked = sorted(gains, key=lambda key: (-(counts[key] if counts else gains[key]), key))
    for key in ranked:
        line = {"metric": key.split(":", 1)[1], "gain": gains[key]}
        if counts is not None:
            line["members"] = counts[key]
        by_category[metric_category(key)].append(line)
    return by_category


def rolling_window(members, evidence, start, end):
    observed = len(evidence)
    active = {member_id: item for member_id, item in evidence.items() if item.gains}
    metric_gains = Counter()
    metric_members = Counter()
    rows = []
    for member_id, item in active.items():
        metric_gains.update(item.gains)
        metric_members.update(item.gains.keys())
        rows.append({
            "member_id": member_id,
            "rsn": members[member_id]["rsn"],
            "gains": {category: gains[:3] for category, gains in top_gains(item.gains).items()},
        })
    return {
        "active_members": len(active) if observed else None,
        "observed_members": observed,
        "covered_members": sum(item.covers(start, end, FRESHNESS) for item in evidence.values()),
        "activity": top_gains(metric_gains, metric_members),
        "members": sorted(rows, key=lambda row: (row["rsn"].casefold(), row["member_id"])),
    }


@dataclass
class PeriodData:
    period: Period
    members: dict
    evidence: dict
    unlinked_accounts: int | None
    complete: bool
    last_roster_day: date | None

    @property
    def active(self):
        return {member_id for member_id, item in self.evidence.items() if item.gains}

    def covers(self, member_id):
        item = self.evidence.get(member_id)
        if item is None:
            return False
        # For a person who joined or left mid-period, use their recorded roster dates.
        _, first, last = self.members[member_id]
        tolerance = min(timedelta(days=7), self.period.length / 4)
        return item.covers(midnight(first), midnight(last + timedelta(days=1)), tolerance)


def load_period(period, first_day, last_day):
    members = {}
    unlinked = None
    first_roster_day = last_roster_day = None
    if first_day and first_day < period.end and last_day >= period.start:
        reports = db.session.query(ClanActivityReport.report_date, ClanActivityReport.member_roster).filter(
            ClanActivityReport.report_date >= period.start,
            ClanActivityReport.report_date < period.end,
            ClanActivityReport.member_roster.is_not(None),
        ).order_by(ClanActivityReport.report_date).yield_per(14)
        for day, roster in reports:
            first_roster_day = first_roster_day or day
            last_roster_day = day
            unlinked = roster["unlinked_accounts"]
            for member_id, profile in roster["members"].items():
                first = members[member_id][1] if member_id in members else day
                members[member_id] = (profile, first, day)
    start, end = midnight(period.start), midnight(period.end)
    evidence = member_evidence(interval_query(start, end).yield_per(1000), members) if members else {}
    final_day = period.end - timedelta(days=1)
    tolerance = min(timedelta(days=2), period.length / 4)
    complete = bool(
        first_day and first_day <= period.start and last_day >= final_day and first_roster_day
        and first_roster_day <= period.start + tolerance and last_roster_day >= final_day - tolerance
    )
    return PeriodData(period, members, evidence, unlinked, complete, last_roster_day)


def retention(current, previous):
    if not (current.complete and previous.complete):
        return None, set()
    eligible = {
        member_id for member_id in previous.active
        if member_id in current.members and current.members[member_id][2] == current.last_roster_day
        and current.covers(member_id)
    }
    return (None if not eligible else {
        "retained": len(eligible & current.active),
        "eligible": len(eligible),
    }), eligible


def period_metrics(current, retained):
    category_totals = Counter()
    for member_id in current.active:
        # A member contributes at most once per category regardless of alt or metric count.
        category_totals.update({metric_category(metric) for metric in current.evidence[member_id].gains})
    return {
        "label": current.period.label,
        "start": current.period.start.isoformat(),
        "end": current.period.end.isoformat(),
        "complete": current.complete,
        "linked_members": len(current.members),
        "observed_members": len(current.evidence),
        "active_members": len(current.active) if current.evidence else None,
        "retention": retained,
        "unlinked_accounts": current.unlinked_accounts,
        "categories": {category: category_totals[category] if current.evidence else None for category in CATEGORIES},
    }


def reconstructed_period(period, cache):
    """Union linked owners across disjoint months. Never count a partial year as complete."""
    members = {}
    pairs = []
    cursor = period.start
    unlinked = None
    while cursor < period.end:
        stop = min(shift_month(cursor, 1), period.end)
        row = cache.get((midnight(cursor), midnight(stop)))
        if row is None or not row.data["pairs"]:
            return None
        last = stop - timedelta(days=1)
        unlinked = row.data["unlinked"]
        for owner, profile in row.data["members"].items():
            first = members[owner][1] if owner in members else date.fromisoformat(profile["first"])
            members[owner] = (profile, first, last)
        for owner, before, after, gains in row.data["pairs"]:
            pairs.append((owner, datetime.fromisoformat(before), datetime.fromisoformat(after), gains))
        cursor = stop
    if not members:
        return None
    return PeriodData(period, members, member_evidence(pairs, members), unlinked, True, last)


def build_comparison(mode, today, first_day, last_day):
    periods = comparison_periods(today, mode)
    loaded = {p: load_period(p, first_day, last_day) for p in dict.fromkeys(periods)}
    reconstructed = False
    # Keep both sides on one basis, including the periods used for retention.
    # Use recorded membership as soon as both selected periods are covered.
    if not all(loaded[p].complete and loaded[p].evidence for p in periods[:2]):
        cache = {
            (row.start_at, row.end_at): row
            for row in ClanActivityMonthEvidence.query.filter(
                ClanActivityMonthEvidence.month >= min(p.start for p in periods),
                ClanActivityMonthEvidence.month < periods[0].end,
            )
        }
        history = {p: reconstructed_period(p, cache) for p in loaded}
        if history[periods[0]]:
            reconstructed = True
            for period, data in history.items():
                loaded[period] = data or PeriodData(period, {}, {}, None, False, None)
    current, prior, preceding, prior_preceding = [loaded[period] for period in periods]
    current_retention, eligible = retention(current, preceding)
    prior_retention, _ = retention(prior, prior_preceding)
    active, preceding_active = current.active, preceding.active

    candidates = {member_id for member_id in active - preceding_active if preceding.complete and preceding.covers(member_id)}
    previously_active = set()
    if candidates and reconstructed:
        # Earlier complete monthly pairs can establish a return, never a specific week.
        for (pairs,) in db.session.query(ClanActivityMonthEvidence.data["pairs"]).filter(
            ClanActivityMonthEvidence.aligned_ytd.is_(False),
            ClanActivityMonthEvidence.end_at <= midnight(preceding.period.start),
        ).yield_per(6):
            previously_active.update(owner for owner, _, _, gains in pairs if gains and owner in candidates)
    elif candidates:
        previously_active = {
            row[0] for row in db.session.query(ClanActivityInterval.member_id).filter(
                ClanActivityInterval.member_id.in_(candidates),
                ClanActivityInterval.observed_at < midnight(preceding.period.start),
                ClanActivityInterval.gains != {},
            ).distinct()
        }

    movement = dict.fromkeys(("stayed", "joined", "returned", "other", "cooled_off"), 0)
    active_months = [0, 0, 0]
    rows = []
    for member_id, (profile, _, _) in current.members.items():
        item = current.evidence.get(member_id)
        joined_on = date.fromisoformat(profile["joined_on"]) if profile["joined_on"] else None
        if member_id in active:
            if member_id in preceding_active and preceding.complete:
                status = "stayed"
            elif joined_on and current.period.start <= joined_on < current.period.end:
                status = "joined"
            else:
                status = "returned" if member_id in previously_active else "other"
            if mode in ("quarter", "year") and item.months:
                active_months[len(item.months) - 1] += 1
        elif member_id in eligible:
            status = "cooled_off"
        else:
            status = "quiet" if current.covers(member_id) else "limited"
        if status in movement:
            movement[status] += 1
        rows.append({
            "member_id": member_id,
            "rsn": profile["rsn"],
            "status": status,
            "weeks": len(item.weeks) if item and not reconstructed else None,
            "last_gain_at": item.last_gain_at.isoformat() if item and item.last_gain_at and not reconstructed else None,
            "gains": {category: gains[:3] for category, gains in top_gains(item.gains if item else {}).items()},
        })
    cohort = {
        member_id for member_id, (profile, _, _) in current.members.items()
        if not reconstructed and profile["joined_on"]
        and current.period.start <= date.fromisoformat(profile["joined_on"]) < current.period.end
        and date.fromisoformat(profile["joined_on"]) + timedelta(days=29) <= last_day
        and first_day <= date.fromisoformat(profile["joined_on"])
    }
    # First-30-day activation uses intervals within each member's join window.
    comparable_joiners = set()
    activated = set()
    if cohort:
        join_days = {member_id: date.fromisoformat(current.members[member_id][0]["joined_on"]) for member_id in cohort}
        for member_id, before, after, gains in interval_query(
            midnight(min(join_days.values())), midnight(max(join_days.values()) + timedelta(days=30))
        ).filter(ClanActivityInterval.member_id.in_(cohort)).yield_per(1000):
            lower = midnight(join_days[member_id])
            if before >= lower and after < lower + timedelta(days=30):
                comparable_joiners.add(member_id)
                if gains:
                    activated.add(member_id)

    return {
        "source": "wom" if reconstructed else "daily",
        "current": period_metrics(current, current_retention),
        "prior": period_metrics(prior, prior_retention),
        "history_started": first_day.isoformat() if first_day else None,
        "movement_available": preceding.complete and bool(preceding.evidence),
        "movement": movement,
        "active_months": active_months if mode in ("quarter", "year") and current.evidence else None,
        "new_member_activation": {"activated": len(activated), "eligible": len(comparable_joiners)}
        if comparable_joiners else None,
        "members": sorted(rows, key=lambda row: (row["rsn"].casefold(), row["member_id"])),
    }
