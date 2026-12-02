from __future__ import annotations

from fiction.models.applications import Application


def find_application(apps: tuple[Application, ...] | list[Application], app_id: str) -> Application | None:
    for app in apps:
        if app.id == app_id:
            return app
    return None


def running_applications(apps: tuple[Application, ...] | list[Application]) -> tuple[Application, ...]:
    return tuple(app for app in apps if app.running)
