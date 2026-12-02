"""Recognise authentication challenges without handling secrets."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Challenge:
    """A human-action challenge discovered in page text or a URL.

    The object intentionally contains no code, token or credential fields.
    """

    kind: str
    requires_user_action: bool = True


# Ordered by specificity.  The first matching family wins.
_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("captcha", ("captcha", "recaptcha", "hcaptcha")),
    ("otp", ("one-time", "one time", "otp", "passcode", "security code")),
    ("2fa", ("2fa", "two-factor", "two factor", "authenticator", "mfa")),
    ("verification", ("verify", "verification", "confirm your identity")),
    (
        "login",
        (
            "sign in",
            "sign-in",
            "signin",
            "log in",
            "login",
            "authentication required",
        ),
    ),
)


def detect_challenge(text: str = "", url: str = "") -> Challenge | None:
    """Return the challenge present in ``text`` / ``url``, if any.

    Detection only classifies markers.  It never extracts digits, codes or
    tokens from the input.
    """

    haystack = f"{text or ''} {url or ''}".lower()
    if not haystack.strip():
        return None

    for kind, markers in _MARKERS:
        if any(marker in haystack for marker in markers):
            return Challenge(kind=kind)
    return None


class ChallengeDetector:
    """Object wrapper for callers that prefer an injectable detector."""

    @staticmethod
    def detect(text: str = "", url: str = "") -> Challenge | None:
        return detect_challenge(text, url)

    def __call__(self, text: str = "", url: str = "") -> Challenge | None:
        return detect_challenge(text, url)


# Short alias for callers that treat detection as a pure function.
detect = detect_challenge


__all__ = ["Challenge", "ChallengeDetector", "detect", "detect_challenge"]
