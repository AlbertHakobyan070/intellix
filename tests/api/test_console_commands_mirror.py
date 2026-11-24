"""engine.console_commands keeps copies of api.models.SettableKey and Appearance (the engine never imports the api package,
tests/api/test_models.py). These tests keep the copies equal to the originals, so a key or field added on one side fails here."""
from typing import get_args

from ds_agents.api import models
from ds_agents.engine import console_commands


def test_the_settable_keys_equal_the_apis() -> None:
    assert get_args(console_commands.SettableKey) == get_args(models.SettableKey)


def test_the_appearance_copy_has_the_apis_schema() -> None:
    assert console_commands.Appearance.model_json_schema() == models.Appearance.model_json_schema()
