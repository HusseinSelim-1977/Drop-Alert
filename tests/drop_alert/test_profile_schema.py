from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from drop_alert.automation.base import AutomationProfile
from drop_alert.automation.schema import ProfileValidationError, validate_profile

EXAMPLE = Path(__file__).parents[2] / "config" / "example_ui_profile.json"


def load_valid() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_example_profile_validates_and_loads():
    data = load_valid()
    validate_profile(data)
    profile = AutomationProfile.from_mapping(data)
    assert profile.package == "com.example.tokens"
    assert profile.tos_acknowledged is True
    assert profile.version_name == "1.2.3"
    assert profile.screens["otp"].challenge == "otp"
    assert profile.screens["home"].sensitive is False
    assert profile.raw["send_flow"][-1]["point_of_no_return"] is True


def test_missing_tos_is_rejected():
    data = load_valid()
    del data["tos_acknowledged"]
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_coordinate_only_step_is_rejected():
    data = load_valid()
    data["send_flow"].append({"action": "tap", "x": 10, "y": 20})
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_literal_password_is_rejected():
    data = load_valid()
    data["login_flow"][1]["value"] = "hunter2"
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_two_points_of_no_return_is_rejected():
    data = load_valid()
    data["send_flow"].append(
        {"action": "tap", "selector": {"resource_id_suffix": ":id/confirm"}, "point_of_no_return": True}
    )
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_zero_points_of_no_return_is_rejected():
    data = load_valid()
    data["send_flow"][-1].pop("point_of_no_return")
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_neither_balance_nor_history_is_rejected():
    data = load_valid()
    for key in ("balance_selector", "balance_parser", "history_check"):
        data.pop(key, None)
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_history_only_passes():
    data = load_valid()
    data.pop("balance_selector", None)
    data.pop("balance_parser", None)
    assert data.get("history_check")
    validate_profile(data)


def test_bad_recipient_regex_is_rejected():
    data = copy.deepcopy(load_valid())
    data["recipient_id_regex"] = "["
    with pytest.raises(ProfileValidationError):
        validate_profile(data)


def test_min_greater_than_max_is_rejected():
    data = copy.deepcopy(load_valid())
    data["min_amount"] = 100
    data["max_amount"] = 1
    with pytest.raises(ProfileValidationError):
        validate_profile(data)
