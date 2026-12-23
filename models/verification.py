from app import db


class Attempt(db.Model):
    __tablename__ = "verification_attempts"
    id = db.Column(db.Integer, primary_key=True)
    created = db.Column(db.DateTime(timezone=True), server_default=db.func.now(), nullable=False, index=True)
    discord_id = db.Column(db.String, nullable=False, index=True)
    network = db.Column(db.String, index=True)
    rsn = db.Column(db.String)
    status = db.Column(db.String, nullable=False)
    source = db.Column(db.String)
    referrer = db.Column(db.String)
    channel = db.Column(db.String, unique=True)
    expires = db.Column(db.DateTime(timezone=True))
    searches = db.Column(db.Integer, server_default="0", nullable=False)
    lookups = db.Column(db.Integer, server_default="0", nullable=False)
    # One-time code a flagged applicant sends from RuneLite through Dink.
    code = db.Column(db.String, unique=True)
    # Last ::stabverify that didn't verify (wrong code, or sent from another RSN).
    tried_code = db.Column(db.String)
    tried_rsn = db.Column(db.String)
