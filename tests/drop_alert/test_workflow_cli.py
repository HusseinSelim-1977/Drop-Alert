from __future__ import annotations

import json
from pathlib import Path

from drop_alert.cli import main


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "data_dir": str(tmp_path / "data"),
                "log_dir": str(tmp_path / "logs"),
                "applications": [
                    {
                        "app_id": "demo",
                        "name": "Demo",
                        "package": "com.demo.wallet",
                        "automation": "demo",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_workflow_cli_build_add_edit_view_role_only(tmp_path: Path, capsys) -> None:
    config = _config(tmp_path)
    root = ["--config", str(config), "workflow"]
    assert main(root + ["build", "--app", "demo"]) == 0
    assert main(root + ["add", "--app", "demo", "--role", "login_button", "--action", "click"]) == 0
    assert main(root + ["add", "--app", "demo", "--role", "otp_field", "--action", "otp"]) == 0
    assert main(root + ["edit", "--app", "demo", "--reorder", "0", "1"]) == 0
    assert main(root + ["view", "--app", "demo"]) == 0
    path = tmp_path / "data" / "workflows" / "demo.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["package"] == "com.demo.wallet"
    assert [step["type"] for step in payload["steps"]] == [
        "await_otp_via_telegram",
        "click",
    ]
    assert all(
        "resource_id" not in step and "selector" not in step and "bounds" not in step
        for step in payload["steps"]
    )
    output = capsys.readouterr().out
    assert "otp_field" in output
    assert "<html" not in output.lower()


def test_automation_correct_cli_persists_cross_app_cue(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert (
        main(
            [
                "--config",
                str(config),
                "automation",
                "correct",
                "--role",
                "confirm_button",
                "--token",
                "Continue",
            ]
        )
        == 0
    )
    stored = json.loads(
        (tmp_path / "data" / "profiles" / "role_corrections.json").read_text(encoding="utf-8")
    )
    assert stored["entries"]["continue"] == "confirm_button"
