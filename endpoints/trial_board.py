"""Register the backend trial API. Verdicts given through it change clan rank and membership."""
from app import app, db
from services.trial_board_api import Settings, build_board, make_blueprint
from services.trial_board_members import ClanMembers

app.register_blueprint(make_blueprint(
    lambda settings: build_board(db.engine, settings, ClanMembers()), lambda: Settings.load(db.engine)))
