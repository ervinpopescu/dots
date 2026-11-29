import json
import os

from modules.settings import config_path, settings

with open(os.path.join(config_path, "json", "matches.json"), "r") as f:
    _data: dict[str, list[str]] = json.load(f)

matches = {g.name: _data.get(g.name, []) for g in settings.groups}
