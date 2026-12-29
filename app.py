import hmac
import os

import logging
import json
from logging.config import dictConfig

from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from flask import Flask, render_template, request, jsonify
from flask_compress import Compress
from dotenv import load_dotenv
from flask_swagger_ui import get_swaggerui_blueprint
import firebase_admin
from firebase_admin import credentials
from firebase_admin import firestore
from scripts.combine_swagger import combine_swagger_files

load_dotenv()

# Configure logging before creating the Flask app
LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO').upper()

# Define logging configuration dictionary
dictConfig({
    'version': 1,
    'formatters': {
        'default': {
            'format': '[%(asctime)s] %(levelname)s in %(module)s: %(message)s',
        },
        'detailed': {
            'format': '%(asctime)s - %(name)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s'
        }
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'detailed',
            'level': LOG_LEVEL
        },
        'file': {
            'class': 'logging.handlers.RotatingFileHandler',
            'formatter': 'detailed',
            'filename': 'stability-backend.log',
            'maxBytes': 10485760,  # 10MB
            'backupCount': 5,
            'level': LOG_LEVEL
        }
    },
    'root': {
        'level': LOG_LEVEL,
        'handlers': ['console', 'file']
    },
    # You can also set levels for specific modules/packages
    'loggers': {
        'event_handlers': {
            'level': LOG_LEVEL,
            'handlers': ['console', 'file'],
            'propagate': False
        },
        'endpoints': {
            'level': LOG_LEVEL,
            'handlers': ['console', 'file'],
            'propagate': False
        },
        # Set SQLAlchemy to be less verbose (only show warnings and errors)
        'sqlalchemy.engine': {
            'level': 'WARNING',
            'handlers': ['console', 'file'],
            'propagate': False
        },
        # Flask's internal logger - Control its verbosity
        'werkzeug': {
            'level': 'WARNING',
            'handlers': ['console'],
            'propagate': False
        }
    }
})

DATABASE_USERNAME = os.getenv("DATABASE_USERNAME")
DATABASE_PASSWORD = os.getenv("DATABASE_PASSWORD")
DATABASE_URL = os.getenv("DATABASE_URL")
FIREBASE_CREDENTIALS = os.getenv("FIREBASE_CREDENTIALS")

app = Flask(__name__)
app.config['SQLALCHEMY_DATABASE_URI']=f"postgresql://{DATABASE_USERNAME}:{DATABASE_PASSWORD}@{DATABASE_URL}"
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_size': 10,
    'max_overflow': 10,
    'pool_timeout': 30,
    'pool_pre_ping': True,
}
# Compress JSON (and other text) responses. SSE (text/event-stream) is not in
# the default mimetype allowlist, so streaming responses are left uncompressed.
# Restrict to br+gzip (drop the default zstd): zstd isn't supported by Safari and
# some HTTP clients, which makes them render the raw bytes instead of the body.
app.config['COMPRESS_ALGORITHM'] = ['br', 'gzip']
Compress(app)

app_context = app.app_context()
db = SQLAlchemy(app)

# Initialize Firebase only if credentials are available
if FIREBASE_CREDENTIALS:
    cred = credentials.Certificate(json.loads(FIREBASE_CREDENTIALS))
    # Initialize Firebase only if not already initialized (important for pytest)
    try:
        firebase_admin.get_app()
    except ValueError:
        firebase_admin.initialize_app(cred)
    firestore_db = firestore.client()
else:
    # No Firebase credentials available (e.g., in CI/CD or local testing)
    firestore_db = None

migrate = Migrate(app, db)

# Ensure swagger.json is generated at app startup
project_root = os.path.dirname(os.path.abspath(__file__))
swagger_input_dir = os.path.join(project_root, "static/swagger")
swagger_output_file = os.path.join(project_root, "static/swagger.json")

# Ensure the static directory exists
if not os.path.exists(os.path.join(project_root, "static")):
    os.makedirs(os.path.join(project_root, "static"))

# Generate the combined swagger file
combine_swagger_files(swagger_input_dir, swagger_output_file)

# Configure Swagger UI
SWAGGER_URL = '/docs'  # URL for exposing Swagger UI
API_URL = '/static/swagger.json'  # Path to the Swagger JSON file

# Register Swagger UI blueprint
swaggerui_blueprint = get_swaggerui_blueprint(SWAGGER_URL, API_URL)
app.register_blueprint(swaggerui_blueprint, url_prefix=SWAGGER_URL)

# Every request must carry one of these keys in the X-API-Key header.
# Comma-separated so each client (site, bot, server) can have its own key and
# keys can be rotated without downtime. Unset disables the check (local dev, CI).
API_KEYS = [key.strip() for key in os.getenv("API_KEYS", "").split(",") if key.strip()]
API_KEY_EXEMPT_PREFIXES = (SWAGGER_URL, "/static/")

if not API_KEYS:
    logging.getLogger(__name__).warning("API_KEYS is not set; API key checks are disabled")

@app.before_request
def require_api_key():
    if not API_KEYS or request.method == "OPTIONS" or request.path.startswith(API_KEY_EXEMPT_PREFIXES):
        return None
    provided = request.headers.get("X-API-Key", "")
    if not any(hmac.compare_digest(provided, key) for key in API_KEYS):
        return jsonify({"error": "Invalid or missing API key"}), 401
    return None

# Needed to auto generate tables using SQLAlchemy
from models import models, stability_party_3, bingo, new_events, calendar_entries, clan_roster
from models import clan_activity
from models.trial_board import metadata as trial_board_metadata
for table in trial_board_metadata.sorted_tables:
    table.to_metadata(db.metadata)

# make app aware of all endpoints
from endpoints import users, announcements, splits, applications, diary, ranks, raid_tier, discord_management, collection_log
from endpoints import trial_board, trial_board_site, clan_departures, verification
from endpoints import clan_activity as clan_activity_endpoints
from endpoints import clan_roster as clan_roster_endpoints
from endpoints.events import item_whitelist, submit, sp3_moderation, sp3_game, events, items, bingo
from endpoints.v2 import events as v2_events, teams, triggers, tiles, tasks, challenges, actions, statuses, conquest, botw, clog, raids, calendar_entries

# Initialize event handlers
from event_handlers import event_handler_init

if __name__ == '__main__':
    app.run(debug=False)

