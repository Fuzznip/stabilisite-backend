"""Website join gate. Only the authenticated site supplies the Discord identity."""
import hmac
import os
import re
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address

import requests
from flask import request
from sqlalchemy import func, text

from app import API_KEYS, app, db
from helper.clan_requirements import fetch_skill_levels, clan_requirements, TOTAL_LEVEL
from helper.discord_helper import verify_discord_member
from models.models import Users
from models.verification import Attempt


def check_turnstile(token, discord_id):
    secret = os.getenv("TURNSTILE_SECRET_KEY")
    host = os.getenv("TURNSTILE_HOSTNAME")
    if not secret or not host:
        return False
    try:
        response = requests.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                                 data={"secret": secret, "response": token}, timeout=5)
        response.raise_for_status()
        result = response.json()
        return (isinstance(result, dict) and result.get("success") is True
                and result.get("hostname") == host and result.get("action") == "verify"
                and result.get("cdata") == discord_id)
    except (requests.RequestException, ValueError):
        return False


def lock(key):
    db.session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})


def reserve(discord_id, address):
    # Serialize count + insert across workers, release before external lookups.
    network = None
    if address:
        network = hmac.digest(os.environ["TURNSTILE_SECRET_KEY"].encode(),
                              ip_address(address).packed, "sha256").hex()
        lock("network:" + network)
    lock("user:" + discord_id)
    now = datetime.now(timezone.utc)
    recent = Attempt.query.filter(Attempt.created > now - timedelta(hours=1))
    if recent.filter_by(discord_id=discord_id).count() >= 5 or (
            network and recent.filter_by(network=network).count() >= 30):
        db.session.rollback()
        return None
    # Retain successful links. Discard old failures and short-lived rate-limit keys.
    Attempt.query.filter(Attempt.created < now - timedelta(days=7),
                         Attempt.status != "verified",
                         db.or_(Attempt.expires.is_(None), Attempt.expires < now)).delete(synchronize_session=False)
    Attempt.query.filter(Attempt.created < now - timedelta(hours=1), Attempt.network.isnot(None)).update(
        {"network": None}, synchronize_session=False)
    attempt = Attempt(discord_id=discord_id, network=network, status="pending")
    db.session.add(attempt)
    db.session.commit()
    return attempt


def taken(rsn, discord_id):
    # OSRS treats spaces, underscores and hyphens as equivalent.
    key = re.sub("[-_]", " ", rsn.lower())
    lock("rsn:" + key)
    previous = Attempt.query.filter(Attempt.discord_id != discord_id, Attempt.status == "verified",
                                    func.translate(func.lower(Attempt.rsn), "_-", "  ") == key).first()
    if previous:
        return True
    return db.session.execute(text("""
        SELECT 1 FROM users u, unnest(array_prepend(u.runescape_name, u.alt_names)) AS n(name)
        WHERE u.discord_id <> :uid AND u.is_active
          AND translate(lower(n.name), '_-', '  ') = :key LIMIT 1
    """), {"uid": discord_id, "key": key}).first() is not None


@app.post("/verification")
def verify_join():
    data = request.get_json(silent=True)
    if not API_KEYS or not os.getenv("TURNSTILE_SECRET_KEY"):
        return {"error": "Verification is unavailable."}, 503
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        return {"error": "Invalid request."}, 400
    uid = data.get("discord_id", "")
    if not re.fullmatch("[0-9]{15,20}", uid):
        return {"error": "Sign in with Discord again."}, 400
    try:
        attempt = reserve(uid, data.get("ip"))
    except ValueError:
        return {"error": "Invalid network address."}, 400
    if attempt is None:
        return {"error": "Too many attempts. Try again in an hour."}, 429

    def fail(status, message, code=400):
        attempt.status = status
        db.session.commit()
        return {"error": message}, code

    token = data.get("token", "")
    if not 0 < len(token) <= 2048 or not check_turnstile(token, uid):
        return fail("challenge failed", "The security check failed or expired. Please try again.")
    rsn = data.get("rsn", "").strip()
    if not re.fullmatch("[a-zA-Z0-9 _-]{1,12}", rsn):
        return fail("invalid name", "Check your RuneScape name.")
    levels = fetch_skill_levels(rsn)
    attempt.rsn = rsn
    if not levels or not levels.get("Overall"):
        return fail("hiscores", "Couldn’t find that name on the OSRS Hiscores. Check it or try again later.")
    attempt.status = "checked"
    db.session.commit()
    return {"attempt": attempt.id, "total": levels["Overall"], "minimum": clan_requirements()[TOTAL_LEVEL]}


@app.post("/verification/finish")
def finish():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("referrer", ""), str):
        return {"error": "Invalid request."}, 400
    uid = data.get("discord_id")
    if not API_KEYS or not uid or type(data.get("attempt")) is not int:
        return {"error": "Invalid request."}, 400
    lock("user:" + uid)
    now = datetime.now(timezone.utc)
    attempt = Attempt.query.filter_by(id=data["attempt"], discord_id=uid, status="checked").first()
    if not attempt or attempt.created < now - timedelta(minutes=10):
        return {"error": "Verification expired. Refresh the page to restart."}, 409
    if Attempt.query.filter_by(discord_id=uid, status="waiting").filter(Attempt.expires > now).first():
        return {"error": "You already have a referral waiting in Discord."}, 409
    rsn = attempt.rsn
    if taken(rsn, uid):
        attempt.status = "duplicate"
        db.session.commit()
        return {"error": "That name is already linked. If it’s yours, please open a ticket."}, 409
    source = data.get("source")
    friend = None
    if source == "Friend":
        name = re.sub("[-_]", " ", data.get("referrer", "").lower().strip())
        matches = Users.query.filter_by(is_active=True, is_member=True).filter(
            func.translate(func.lower(Users.runescape_name), "_-", "  ") == name,
            Users.discord_id != uid).limit(2).all()
        if len(matches) != 1:
            return {"error": "Enter the current RSN of the clan member who invited you."}, 400
        friend = matches[0].discord_id
        lock("friend:" + friend)
        recent = Attempt.query.filter(Attempt.channel.isnot(None), Attempt.created > now - timedelta(hours=24))
        if recent.filter_by(discord_id=uid).first() or recent.filter_by(referrer=friend).count() >= 3:
            return {"error": "Referral limit reached. Please wait 24 hours."}, 429
    elif source not in ("Discord", "Reddit", "In game", "Other"):
        return {"error": "Select how you found us."}, 400
    result = verify_discord_member(uid, rsn, "request" if friend else "applicant", friend)
    status = result.get("status")
    if status != ("waiting" if friend else "verified"):
        attempt.status = status or "discord unavailable"
        db.session.commit()
        return {"error": "Check your Discord membership, roles and pending referrals before trying again."}, 409
    attempt.status = status
    attempt.source = source
    attempt.referrer = friend
    attempt.channel = result.get("channel")
    if friend:
        attempt.expires = datetime.fromisoformat(result["expires"])
    db.session.commit()
    return result


@app.post("/verification/answer")
def answer():
    data = request.get_json()
    if not isinstance(data, dict):
        return {"error": "Invalid request."}, 400
    uid = data.get("discord_id")
    if not API_KEYS or not uid or not data.get("channel") or type(data.get("accept")) is not bool:
        return {"error": "Invalid request."}, 400
    lock("user:" + uid)
    attempt = Attempt.query.filter_by(discord_id=uid, channel=data["channel"], referrer=data.get("friend"),
                                      status="waiting").first()
    if not attempt or attempt.expires <= datetime.now(timezone.utc):
        return {"error": "Expired or invalid referral."}, 409
    if data["accept"]:
        if taken(attempt.rsn, uid):
            return {"error": "Duplicate name."}, 409
        if verify_discord_member(uid, attempt.rsn, "guest").get("status") != "verified":
            return {"error": "Discord unavailable."}, 503
        attempt.status = "verified"
    else:
        attempt.status = "declined"
    db.session.commit()
    return {"status": attempt.status}


@app.get("/verification/attempts")
def verification_attempts():
    if not API_KEYS or not Users.query.filter_by(discord_id=request.args.get("viewer"), is_admin=True).first():
        return {"error": "Forbidden"}, 403
    now = datetime.now(timezone.utc)
    return [{"created": a.created.isoformat(), "discord": a.discord_id, "rsn": a.rsn,
             "status": "expired" if a.status == "waiting" and a.expires <= now else a.status,
             "source": a.source, "referrer": a.referrer}
            for a in Attempt.query.order_by(Attempt.id.desc()).limit(100)]
