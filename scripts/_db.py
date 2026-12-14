"""Database connection settings for one-off scripts.

Scripts read the same variables as the app (see app.py and .example.env):

    DATABASE_USERNAME   e.g. postgres
    DATABASE_PASSWORD
    DATABASE_URL        host:port/dbname, without scheme or credentials

They are taken from the environment or from a local .env file. Never put
credentials in a script; this repository is public.
"""

import os
import sys
from urllib.parse import quote

from dotenv import load_dotenv

_REQUIRED = ("DATABASE_USERNAME", "DATABASE_PASSWORD", "DATABASE_URL")


def database_dsn() -> str:
    """Return a postgresql:// DSN built from the environment, or exit if unset."""
    load_dotenv()
    missing = [name for name in _REQUIRED if not os.getenv(name)]
    if missing:
        sys.exit(
            "Missing environment variable(s): {}. Set them in the environment or "
            "in .env (see .example.env).".format(", ".join(missing))
        )
    return "postgresql://{}:{}@{}".format(
        quote(os.environ["DATABASE_USERNAME"], safe=""),
        quote(os.environ["DATABASE_PASSWORD"], safe=""),
        os.environ["DATABASE_URL"],
    )
