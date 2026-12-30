"""The Dink server only forwards drops on its item list, which it reads from us when asked."""
import logging
import os

import requests

PRODUCTION_URL = "https://stabilidink.up.railway.app"


def reload_item_list() -> bool:
    default = PRODUCTION_URL if os.getenv("RAILWAY_ENVIRONMENT_NAME") == "production" else ""
    url = os.getenv("DINK_SERVER_URL", default)
    if not url:
        return False
    try:
        response = requests.post(f"{url}/items", json={}, timeout=10)
        response.raise_for_status()
        # It answers 200 with an "error" when it couldn't fetch the list.
        return "message" in response.json()
    except (requests.RequestException, ValueError) as error:
        logging.error(f"Could not reload the Dink item list: {error}")
        return False
