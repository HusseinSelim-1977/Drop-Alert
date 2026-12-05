"""SSH deployment tooling for Drop-Alert.

The public entry point is :func:`drop_alert.deploy.cli.add_deploy_subcommands`.
Deployment is outbound-only and pins the SSH host key on first use.
"""

from __future__ import annotations

from .cli import add_deploy_subcommands
from .ssh import DeployProfile

__all__ = ["DeployProfile", "add_deploy_subcommands"]
