"""Authentication challenge detection and user-action coordination."""

from __future__ import annotations

from .challenge_detector import Challenge, ChallengeDetector, detect, detect_challenge
from .manager import AuthenticationManager

__all__ = [
    "AuthenticationManager",
    "Challenge",
    "ChallengeDetector",
    "detect",
    "detect_challenge",
]
