"""Website join gate. Only the authenticated site supplies the Discord identity."""
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address

import requests
from flask import request
from sqlalchemy import func, text

from app import API_KEYS, app, db
from helper.clan_requirements import fetch_skill_levels, clan_requirements, TOTAL_LEVEL
from helper.discord_helper import search_discord_inviters, verify_discord_member
from models.models import Users
from models.verification import Attempt

MAX_RSN_LOOKUPS = 5

# Bots join through the server's vanity link and enter short words that exist on
# the Hiscores. Such applicants prove they own the RSN from RuneLite through Dink.
DINK_COMMAND = "::stabverify"
DINK_MINUTES = 30
DINK_RSN_LENGTHS = range(3, 5)
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


def same_name(a, b):
    # RuneLite reports spaces in names as non-breaking spaces.
    def key(name):
        return re.sub("[-_\N{NO-BREAK SPACE}]", " ", name.lower()).strip()
    return key(a) == key(b)


def dink_config():
    """Settings an applicant pastes into Dink with ::dinkimport. None while the check is off."""
    url = os.getenv("DINK_VERIFY_WEBHOOK", "").strip()
    if not url:
        return None
    return {"notifyChat": True, "chatMessageTypes": ["GAME", "COMMAND"],
            "chatPatterns": DINK_COMMAND + " *", "chatSendImage": False, "chatWebhook": url}


def needs_dink(uid, rsn):
    """Flag short RSNs from applicants who didn't join through a member's own invite."""
    if len(rsn) not in DINK_RSN_LENGTHS or not dink_config():
        return False
    # The bot reports "vanity", "invite" or "unknown"; anything but "invite" is flagged.
    return verify_discord_member(uid, None, "status").get("join") != "invite"


def dink_state(attempt):
    state = {"status": "dink", "rsn": attempt.rsn, "command": f"{DINK_COMMAND} {attempt.code}",
             "config": dink_config(), "expires": attempt.expires.isoformat()}
    if attempt.tried_code:
        # The last ::stabverify that didn't verify, so the page can say what went wrong.
        state["tried"] = {"code": attempt.tried_code, "rsn": attempt.tried_rsn,
                          "match": attempt.tried_code == attempt.code}
    return state


def pending_dink(uid):
    return Attempt.query.filter_by(discord_id=uid, status="dink").filter(
        Attempt.expires > datetime.now(timezone.utc)).order_by(Attempt.id.desc()).first()


def record_try(attempt, code, rsn):
    attempt.tried_code = code[:16]
    attempt.tried_rsn = rsn[:12]
    db.session.commit()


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

    token = data.get("token", "")
    if not 0 < len(token) <= 2048 or not check_turnstile(token, uid):
        attempt.status = "challenge failed"
        db.session.commit()
        return {"error": "The security check failed or expired. Please try again."}, 400
    # Keep the previous site's first-step input during the rolling deployment.
    attempt.rsn = data.get("rsn", "").strip()[:12] or None
    attempt.status = "checked"
    db.session.commit()
    return {"attempt": attempt.id}


def checked_attempt(data):
    if not API_KEYS or not isinstance(data, dict) or type(data.get("attempt")) is not int:
        return None
    uid = data.get("discord_id")
    if not isinstance(uid, str) or not re.fullmatch("[0-9]{15,20}", uid):
        return None
    lock("user:" + uid)
    return Attempt.query.filter_by(id=data["attempt"], discord_id=uid, status="checked").filter(
        Attempt.created > datetime.now(timezone.utc) - timedelta(minutes=10)).first()


@app.post("/verification/status")
def verification_status():
    data = request.get_json()
    uid = data.get("discord_id") if isinstance(data, dict) else None
    if not API_KEYS or not isinstance(uid, str) or not re.fullmatch("[0-9]{15,20}", uid):
        return {"error": "Invalid request."}, 400
    status = verify_discord_member(uid, None, "status").get("status")
    if status in ("verified", "ineligible"):
        return {"status": status, "checked": False}
    if status != "unverified":
        return {"error": "Couldn’t check your Discord roles. Please try again shortly."}, 503
    pending = Attempt.query.filter_by(discord_id=uid, status="waiting").filter(
        Attempt.expires > datetime.now(timezone.utc)).first()
    if pending:
        return {"status": "waiting", "channel": pending.channel, "checked": False}
    dink = pending_dink(uid)
    if dink and dink_config():
        return {**dink_state(dink), "checked": False}
    return {"status": status, "checked": checked_attempt(data) is not None}


@app.post("/verification/inviters")
def inviters():
    data = request.get_json()
    attempt = checked_attempt(data)
    if not attempt:
        return {"error": "Verification expired. Refresh the page to restart."}, 409
    query = data.get("query")
    if not isinstance(query, str) or not 2 <= len(query.strip().removeprefix("@")) <= 32:
        return {"members": []}
    if attempt.searches >= 30:
        return {"error": "Search limit reached. Refresh the page to verify again."}, 429
    attempt.searches += 1
    uid = attempt.discord_id
    db.session.commit()
    members = search_discord_inviters(uid, query.strip())
    if members is None:
        return {"error": "Discord search is unavailable. Try again shortly."}, 503
    return {"members": members}


@app.post("/verification/finish")
def finish():
    data = request.get_json()
    attempt = checked_attempt(data)
    if not attempt:
        return {"error": "Verification expired. Refresh the page to restart."}, 409
    uid = attempt.discord_id
    now = datetime.now(timezone.utc)
    if Attempt.query.filter_by(discord_id=uid, status="waiting").filter(Attempt.expires > now).first():
        return {"error": "You already have a referral waiting in Discord."}, 409
    source = data.get("source")
    friend = None
    rsn = None
    if source == "Friend":
        friend = data.get("friend_id")
        # Previous clients supplied an inviter RSN instead of a Discord ID.
        if friend is None and attempt.rsn and isinstance(data.get("referrer"), str):
            name = re.sub("[-_]", " ", data["referrer"].lower().strip())
            matches = Users.query.filter_by(is_active=True, is_member=True).filter(
                func.translate(func.lower(Users.runescape_name), "_-", "  ") == name).limit(2).all()
            if len(matches) == 1:
                friend = matches[0].discord_id
        if not isinstance(friend, str) or not re.fullmatch("[0-9]{15,20}", friend) or friend == uid:
            return {"error": "Select the Discord member who invited you."}, 400
        lock("friend:" + friend)
        recent = Attempt.query.filter(Attempt.channel.isnot(None), Attempt.created > now - timedelta(hours=24))
        if recent.filter_by(discord_id=uid).first() or recent.filter_by(referrer=friend).count() >= 3:
            return {"error": "Referral limit reached. Please wait 24 hours."}, 429
    elif source in ("Applicant", "Discord", "Reddit", "In game", "Other"):
        name = data.get("rsn", attempt.rsn)
        if not isinstance(name, str) or not re.fullmatch("[a-zA-Z0-9 _-]{1,12}", name.strip()):
            return {"error": "Enter your RuneScape name."}, 400
        rsn = name.strip()
        if attempt.lookups >= MAX_RSN_LOOKUPS:
            return {"error": "RSN lookup limit reached. Try again after your 10-minute verification expires."}, 429
        attempt.lookups += 1
        remaining = MAX_RSN_LOOKUPS - attempt.lookups
        db.session.commit()
        levels = fetch_skill_levels(rsn)
        if not levels or not levels.get("Overall"):
            retry = (f"Check the spelling and try again. {remaining} "
                     f"{'attempt' if remaining == 1 else 'attempts'} left." if remaining else
                     "Verify again after this 10-minute session expires.")
            return {"error": f"Couldn’t find that name on the OSRS Hiscores. {retry}"}, 400
        # Recheck after the external lookup: another tab could have finished.
        attempt = checked_attempt(data)
        if not attempt or Attempt.query.filter_by(discord_id=uid, status="waiting").filter(
                Attempt.expires > datetime.now(timezone.utc)).first():
            return {"error": "Verification expired or already submitted. Check Discord."}, 409
        if taken(rsn, uid):
            return {"error": "That name is already linked. If it’s yours, please open a ticket."}, 409
        if needs_dink(uid, rsn):
            attempt.status = "dink"
            attempt.rsn = rsn
            attempt.source = source
            attempt.code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
            attempt.expires = datetime.now(timezone.utc) + timedelta(minutes=DINK_MINUTES)
            db.session.commit()
            return dink_state(attempt)
    else:
        return {"error": "Choose how to join."}, 400
    result = verify_discord_member(uid, rsn, "request" if friend else "applicant", friend)
    if result.get("status") == "invalid_friend":
        return {"error": "That member can’t confirm a referral. Choose another member."}, 400
    status = result.get("status")
    if status != ("waiting" if friend else "verified"):
        attempt.status = status or "discord unavailable"
        db.session.commit()
        return {"error": "Check your Discord membership, roles and pending referrals before trying again."}, 409
    attempt.status = status
    attempt.rsn = rsn
    attempt.source = source
    attempt.referrer = friend
    attempt.channel = result.get("channel")
    if friend:
        attempt.expires = datetime.fromisoformat(result["expires"])
    else:
        result.update(total=levels["Overall"], minimum=clan_requirements()[TOTAL_LEVEL])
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
        if verify_discord_member(uid, None, "guest").get("status") != "verified":
            return {"error": "Discord unavailable."}, 503
        attempt.rsn = None
        attempt.status = "verified"
    else:
        result = verify_discord_member(uid, None, "decline", attempt.referrer, attempt.channel)
        if result.get("status") not in ("kicked", "ineligible"):
            return {"error": "Couldn’t remove the newcomer. Please retry."}, 503
        attempt.status = "declined"
    db.session.commit()
    return {"status": attempt.status}


@app.post("/verification/dink")
def dink_confirm():
    """stabiliserver forwards a flagged applicant's ::stabverify command from Dink."""
    data = request.get_json(silent=True)
    if not API_KEYS or not isinstance(data, dict):
        return {"error": "Invalid request."}, 400
    rsn, code = data.get("rsn"), data.get("code")
    if not isinstance(rsn, str) or not isinstance(code, str):
        return {"error": "Invalid request."}, 400
    code = code.strip().upper()
    found = None
    if re.fullmatch(f"[{CODE_ALPHABET}]{{{CODE_LENGTH}}}", code):
        found = Attempt.query.filter_by(code=code, status="dink").first()
    if not found:
        # Wrong code: if the account that sent it is waiting to verify, show them the typo.
        now = datetime.now(timezone.utc)
        pending = Attempt.query.filter_by(status="dink").filter(Attempt.expires > now).order_by(Attempt.id.desc())
        mine = next((a for a in pending if same_name(rsn, a.rsn)), None)
        if mine:
            lock("user:" + mine.discord_id)
            mine = Attempt.query.filter_by(id=mine.id, status="dink").populate_existing().first()
            if mine:
                record_try(mine, code, rsn)
        return {"error": "Unknown code."}, 404
    uid = found.discord_id
    lock("user:" + uid)
    attempt = Attempt.query.filter_by(id=found.id, status="dink").populate_existing().first()
    if not attempt or attempt.expires <= datetime.now(timezone.utc):
        return {"error": "Code expired."}, 409
    if not same_name(rsn, attempt.rsn):
        # Logged in on another account. Keep the code so they can retry on the right one.
        record_try(attempt, code, rsn)
        return {"error": "Code was sent from a different RSN."}, 409
    if taken(attempt.rsn, uid):
        attempt.status = "taken"
        db.session.commit()
        return {"error": "That name is already linked."}, 409
    status = verify_discord_member(uid, attempt.rsn, "applicant").get("status")
    if not status:
        # Discord hiccup: keep the code valid so the applicant can type the command again.
        db.session.rollback()
        return {"error": "Discord unavailable."}, 503
    attempt.status = status
    db.session.commit()
    if status != "verified":
        return {"error": "Couldn’t give Applicant access.", "status": status}, 409
    return {"status": status}


@app.post("/verification/dink/cancel")
def dink_cancel():
    data = request.get_json(silent=True)
    uid = data.get("discord_id") if isinstance(data, dict) else None
    if not API_KEYS or not isinstance(uid, str) or not re.fullmatch("[0-9]{15,20}", uid):
        return {"error": "Invalid request."}, 400
    lock("user:" + uid)
    Attempt.query.filter_by(discord_id=uid, status="dink").update({"status": "cancelled"}, synchronize_session=False)
    db.session.commit()
    return {"status": "cancelled"}


@app.get("/verification/attempts")
def verification_attempts():
    if not API_KEYS or not Users.query.filter_by(discord_id=request.args.get("viewer"), is_admin=True).first():
        return {"error": "Forbidden"}, 403
    now = datetime.now(timezone.utc)
    return [{"created": a.created.isoformat(), "discord": a.discord_id, "rsn": a.rsn,
             "status": "expired" if a.status == "waiting" and a.expires <= now else a.status,
             "source": a.source, "referrer": a.referrer}
            for a in Attempt.query.order_by(Attempt.id.desc()).limit(100)]
