from __future__ import annotations

import os

from .config import load_config
from .local_api import create_app


config_path = os.environ.get("FRESHAPPLY_CONFIG_PATH", "config.json")
session_token = os.environ.get("FRESHAPPLY_SESSION_TOKEN", "")
if not session_token:
    raise RuntimeError("FRESHAPPLY_SESSION_TOKEN is required in hosted mode")

app = create_app(load_config(config_path), session_token)
