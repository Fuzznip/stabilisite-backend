"""Register the backend trial API without changing existing application decisions."""
from app import app, db
from services.trial_board_api import Settings, build_board, make_blueprint

app.register_blueprint(make_blueprint(
    lambda settings: build_board(db.engine, settings), lambda: Settings.load(db.engine)))
