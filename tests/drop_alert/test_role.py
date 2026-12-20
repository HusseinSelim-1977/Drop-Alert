from __future__ import annotations

import json
from pathlib import Path

import pytest

from drop_alert.automation.base import Node, UIDump
from drop_alert.automation.role import (
    THRESHOLD,
    RoleClassifier,
    RoleCorrections,
    resolve_role,
    suggest_role_steps,
)

FIXTURES = Path(__file__).parents[1] / "role-validation"
FIELD = "android.widget.EditText"
BUTTON = "android.widget.Button"


def xml(*nodes: str) -> str:
    return "<hierarchy>" + "".join(nodes) + "</hierarchy>"


def node(
    text: str = "",
    resource_id: str = "",
    description: str = "",
    class_name: str = "android.widget.TextView",
    clickable: bool = False,
    password: bool = False,
    bounds: str = "[0,0][400,60]",
) -> str:
    return (
        f'<node text="{text}" resource-id="{resource_id}" content-desc="{description}" '
        f'class="{class_name}" clickable="{str(clickable).lower()}" '
        f'password="{str(password).lower()}" bounds="{bounds}" />'
    )


@pytest.mark.parametrize(
    ("expected", "element"),
    [
        ("username_field", node(resource_id="com.app:id/username", class_name=FIELD)),
        ("password_field", node(resource_id="com.app:id/password", class_name=FIELD, password=True)),
        ("otp_field", node(resource_id="com.app:id/otp", class_name=FIELD)),
        ("amount_field", node(resource_id="com.app:id/amount", class_name=FIELD)),
        ("recipient_field", node(resource_id="com.app:id/recipient_address", class_name=FIELD)),
        ("search_box", node(resource_id="com.app:id/search", class_name=FIELD)),
        ("login_button", node(text="Sign In", class_name=BUTTON, clickable=True)),
        ("next_button", node(text="Continue", class_name=BUTTON, clickable=True)),
        ("confirm_button", node(text="Confirm", class_name=BUTTON, clickable=True)),
        ("back_button", node(text="Back", class_name=BUTTON, clickable=True)),
        ("skip_link", node(text="Skip", class_name="android.widget.TextView", clickable=True)),
        (
            "checkbox_terms",
            node(text="I agree to the terms", class_name="android.widget.CheckBox", clickable=True),
        ),
        ("view", node(text="Welcome to the app", class_name="android.widget.TextView")),
    ],
)
def test_each_role_above_threshold(expected: str, element: str) -> None:
    dump = UIDump.parse(xml(element))
    result = RoleClassifier().classify(dump.nodes[0], dump)
    assert result.role == expected
    assert THRESHOLD <= result.confidence <= 1.0
    assert result.signals["scores"][expected] >= THRESHOLD
    assert result.signals["ambiguous"] is False


@pytest.mark.parametrize(
    ("expected", "element"),
    [
        ("username_field", node(resource_id="com.app:id/usuario", class_name=FIELD)),
        ("username_field", node(text="メールアドレス", class_name=FIELD)),
        ("password_field", node(text="Contraseña", class_name=FIELD)),
        ("password_field", node(text="パスワード", class_name=FIELD)),
        ("otp_field", node(resource_id="com.app:id/验证码", class_name=FIELD)),
        ("amount_field", node(text="Monto", class_name=FIELD)),
        ("recipient_field", node(text="получатель", class_name=FIELD)),
        ("search_box", node(text="搜索", class_name=FIELD)),
        ("login_button", node(text="登录", class_name=BUTTON, clickable=True)),
        ("next_button", node(text="次へ", class_name=BUTTON, clickable=True)),
        ("confirm_button", node(text="确认", class_name=BUTTON, clickable=True)),
        ("back_button", node(text="返回", class_name=BUTTON, clickable=True)),
        ("skip_link", node(text="スキップ", class_name="android.widget.TextView", clickable=True)),
        (
            "checkbox_terms",
            node(text="Согласен с условиями", class_name="android.widget.CheckBox", clickable=True),
        ),
    ],
)
def test_multilingual_rules(expected: str, element: str) -> None:
    dump = UIDump.parse(xml(element))
    assert RoleClassifier().classify(dump.nodes[0], dump).role == expected


def test_list_item_uses_sibling_and_parent_signals() -> None:
    elements = [
        node(class_name="android.widget.LinearLayout", bounds="[0,0][480,600]"),
        node(text="Token A", resource_id="com.app:id/row", class_name="android.widget.LinearLayout", clickable=True, bounds="[10,100][470,160]"),
        node(text="Token B", resource_id="com.app:id/row", class_name="android.widget.LinearLayout", clickable=True, bounds="[10,170][470,230]"),
        node(text="Token C", resource_id="com.app:id/row", class_name="android.widget.LinearLayout", clickable=True, bounds="[10,240][470,300]"),
    ]
    dump = UIDump.parse(xml(*elements))
    classifier = RoleClassifier()
    for index in (1, 2, 3):
        result = classifier.classify(dump.nodes[index], dump)
        assert result.role == "list_item"
        assert result.confidence >= THRESHOLD
        assert result.signals["matched"]["list_siblings"] is True


def test_extract_features_returns_expected_cues() -> None:
    dump = UIDump.parse(
        xml(
            node(class_name="android.widget.LinearLayout", bounds="[0,0][480,600]"),
            node(resource_id="com.app:id/password", class_name=FIELD, password=True, bounds="[10,10][400,70]"),
        )
    )
    features = RoleClassifier().extract_features(dump.nodes[1], dump)
    assert features["resource_id"] == "com.app:id/password"
    assert features["input_type"] == "password"
    assert features["clickable"] is False
    assert features["focusable"] is True
    assert features["scrollable"] is False
    assert features["bounds"] == [10, 10, 400, 70]
    assert features["size"] == [390, 60]
    assert isinstance(features["siblings"], list)
    assert isinstance(features["parents"], list)
    assert all(isinstance(item, Node) for item in features["siblings"] + features["parents"])
    assert "hint_available" in features


def test_ambiguous_labels_stay_unknown_below_threshold() -> None:
    dump = UIDump.parse(
        xml(node(text="Continue / Confirm", resource_id="com.app:id/confirm_next", class_name=BUTTON, clickable=True))
    )
    result = RoleClassifier().classify(dump.nodes[0], dump)
    assert result.role == "unknown"
    assert result.confidence < THRESHOLD
    assert result.signals["ambiguous"] is True


def test_unrecognized_node_stays_unknown_below_threshold() -> None:
    dump = UIDump.parse(xml(node(resource_id="com.app:id/field_1", class_name=FIELD)))
    result = RoleClassifier().classify(dump.nodes[0], dump)
    assert result.role == "unknown"
    assert 0.0 <= result.confidence < THRESHOLD


def test_no_secrets_in_features_or_signals() -> None:
    dump = UIDump.parse(
        xml(
            node(text="123456", class_name="android.widget.TextView", bounds="[0,0][400,60]"),
            node(resource_id="com.app:id/password", text="abcdefghijklmnopqrstuvwxyz", class_name=FIELD, password=True, bounds="[0,70][400,130]"),
        )
    )
    classifier = RoleClassifier()
    features = classifier.extract_features(dump.nodes[1], dump)
    result = classifier.classify(dump.nodes[1], dump)
    assert "123456" not in features["context"]
    assert "abcdefghijklmnopqrstuvwxyz" not in features["text"]
    assert "123456" not in json.dumps(result.signals)
    assert "abcdefghijklmnopqrstuvwxyz" not in json.dumps(result.signals)


def test_classification_is_deterministic() -> None:
    dump = UIDump.parse(xml(node(text="Sign In", class_name=BUTTON, clickable=True)))
    classifier = RoleClassifier()
    assert classifier.classify(dump.nodes[0], dump) == classifier.classify(dump.nodes[0], dump)


def test_evaluate_measures_labeled_fixtures() -> None:
    metrics = RoleClassifier().evaluate(FIXTURES)
    assert metrics["total"] >= 20
    assert metrics["auto_label_rate"] >= 0.85
    assert metrics["auto_labeled"] <= metrics["total"]
    for role, score in metrics["per_role"].items():
        assert score["support"] >= 1, role
        assert score["precision"] >= 0.90, role
        assert score["recall"] >= 0.90, role


def test_evaluate_accepts_in_memory_dataset() -> None:
    cases = [
        {"label": "login_button", "xml": xml(node(text="Sign In", class_name=BUTTON, clickable=True))},
        {"label": "otp_field", "xml": xml(node(resource_id="com.app:id/otp", class_name=FIELD))},
        {"label": "unknown", "xml": xml(node(resource_id="com.app:id/field_1", class_name=FIELD))},
    ]
    metrics = RoleClassifier().evaluate(cases)
    assert metrics["total"] == 3
    assert metrics["auto_labeled"] == 2
    assert metrics["auto_label_rate"] == 0.6667
    assert metrics["per_role"]["login_button"]["precision"] == 1.0
    assert metrics["per_role"]["otp_field"]["recall"] == 1.0


def test_corrections_override_rules_and_carry_across_apps(tmp_path: Path) -> None:
    source = UIDump.parse(
        xml(node(text="Mystery", resource_id="com.one:id/mystery", class_name=BUTTON, clickable=True))
    )
    corrections = RoleCorrections()
    corrections.add(source.nodes[0], "confirm_button")
    path = tmp_path / "role_corrections.json"
    corrections.save(str(path))
    loaded = RoleCorrections.load(str(path))
    second = UIDump.parse(
        xml(node(text="Other", resource_id="com.two:id/mystery", class_name=BUTTON, clickable=True))
    )
    result = RoleClassifier(loaded).classify(second.nodes[0], second)
    assert result.role == "confirm_button"
    assert result.signals["correction"] is True

def test_resolve_role_uses_index_not_raw_id() -> None:
    dump = UIDump.parse(
        xml(
            node(text="Sign In", class_name=BUTTON, clickable=True, bounds="[0,0][10,10]"),
            node(text="Sign In", class_name=BUTTON, clickable=True, bounds="[20,30][40,50]"),
        )
    )
    resolved = resolve_role(dump, "login_button", 1)
    assert resolved is not None
    assert resolved.bounds == (20, 30, 40, 50)
    assert resolve_role(dump, "login_button", 9) is None

def test_suggested_steps_are_role_only() -> None:
    dump = UIDump.parse(
        xml(
            node(text="Email", resource_id="com.app:id/email", class_name=FIELD),
            node(text="Password", resource_id="com.app:id/pass", class_name=FIELD, password=True),
            node(text="Sign In", resource_id="com.app:id/btn", class_name=BUTTON, clickable=True),
        )
    )
    steps = suggest_role_steps(dump)
    assert {"type": "type", "role": "username_field", "value": "{{username}}", "secret": True} in steps
    assert {"type": "type", "role": "password_field", "value": "{{password}}", "secret": True} in steps
    assert {"type": "click", "role": "login_button"} in steps
    assert all("resource_id" not in step and "selector" not in step for step in steps)
