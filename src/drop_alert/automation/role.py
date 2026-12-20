"""Deterministic multi-signal UI element role detection.

No model, no network, no runtime learning: every decision is a weighted sum of
observable signals. Only a score >= THRESHOLD becomes a concrete role; ties stay
unknown. All emitted text is redacted through base.redact_text.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .base import Node, UIDump, redact_text

THRESHOLD = 0.90
_AMBIGUITY_MARGIN = 0.05

_ROLES = (
    "username_field",
    "password_field",
    "otp_field",
    "amount_field",
    "recipient_field",
    "search_box",
    "login_button",
    "next_button",
    "confirm_button",
    "back_button",
    "skip_link",
    "checkbox_terms",
    "list_item",
    "view",
    "unknown",
)

_WORDS: dict[str, str] = {
    "username_field": (
        r"(?:user(?:name| ?id)?|login[_\s-]?id|e-?mail|phone|telephone|mobile|account|"
        r"usuario|correo|tel[eé]fono|celular|cuenta|utilisateur|t[eé]l[eé]phone|compte|"
        r"benutzername|telefon|konto|用户名|用户|邮箱|手机号|账号|ユーザー|メール|"
        r"電話番号|アカウント|логин|почта|телефон|аккаунт|اسم المستخدم|البريد|هاتف)"
    ),
    "password_field": (
        r"(?:pass(?:word|wd|phrase|code)?|pwd|contrase[nñ]a|senha|mot de passe|passwort|"
        r"密码|パスワード|пароль|كلمة المرور)"
    ),
    "otp_field": (
        r"(?:otp|2fa|mfa|one[ -]?time|verification[ _-]?code|verify[ _-]?code|"
        r"c[oó]digo de verificaci[oó]n|c[oó]digo|验证码|ワンタイム|確認コード|"
        r"код подтверждения|رمز التحقق)"
    ),
    "amount_field": (
        r"(?:amount|token|quantity|qty|value|monto|valor|cantidad|montant|betrag|"
        r"金额|数量|額|сумма|المبلغ)"
    ),
    "recipient_field": (
        r"(?:recipient|beneficiary|wallet|destination|address|to[ _-]?field|"
        r"destinatario|beneficiario|carteira|endere[çc]o|empf[aä]nger|destinataire|"
        r"收款人|受取人|получатель|المستلم)"
    ),
    "search_box": r"(?:search|buscar|pesquisa|recherche|suche|搜索|検索|поиск|بحث)",
    "login_button": (
        r"(?:log[ _-]?in|sign[ _-]?in|iniciar sesi[oó]n|entrar|acceder|connexion|"
        r"se connecter|anmelden|ログイン|登录|войти|تسجيل الدخول)"
    ),
    "next_button": (
        r"(?:next|continue|siguiente|pr[oó]ximo|continuar|suivant|continuer|weiter|"
        r"次へ|下一步|далее|التالي)"
    ),
    "confirm_button": (
        r"(?:confirm|submit|send|transfer|ok|aceptar|confirmar|enviar|confirmer|"
        r"best[aä]tigen|确认|送信|подтвердить|تأكيد)"
    ),
    "back_button": r"(?:back|return|volver|voltar|retour|zur[uü]ck|戻る|返回|назад|رجوع)",
    "skip_link": r"(?:skip|omitir|pular|passer|[uü]berspringen|スキップ|跳过|пропустить|تخطي)",
    "checkbox_terms": (
        r"(?:checkbox|terms|conditions|agree|t[eé]rminos|aceitar|accepter|zustimmung|"
        r"利用規約|同意|согласен|موافق)"
    ),
}
_PATTERNS = {role: re.compile(expr, re.IGNORECASE) for role, expr in _WORDS.items()}

_CLASS = {
    "field": re.compile(r"edittext|autocomplete|textinput", re.IGNORECASE),
    "button": re.compile(r"button", re.IGNORECASE),
    "check": re.compile(r"checkbox|switch|toggle", re.IGNORECASE),
    "link": re.compile(r"textview", re.IGNORECASE),
    "list_container": re.compile(r"listview|recyclerview|gridview|adapterview|layout", re.IGNORECASE),
    "view": re.compile(r"textview|imageview|(?:^|\.)view\b|layout", re.IGNORECASE),
}
_INPUT = re.compile(r"hint|placeholder", re.IGNORECASE)

# kind -> (discriminating input types, structural class key)
_RULES: dict[str, tuple[str, tuple[str, ...], str]] = {
    "username_field": ("field", ("email",), "field"),
    "password_field": ("field", ("password",), "field"),
    "otp_field": ("field", ("number",), "field"),
    "amount_field": ("field", ("number",), "field"),
    "recipient_field": ("field", (), "field"),
    "search_box": ("field", (), "field"),
    "login_button": ("button", (), "button"),
    "next_button": ("button", (), "button"),
    "confirm_button": ("button", (), "button"),
    "back_button": ("button", (), "button"),
    "skip_link": ("link", (), "link"),
    "checkbox_terms": ("check", (), "check"),
}


@dataclass(frozen=True)
class RoleResult:
    role: str
    confidence: float
    signals: dict[str, Any]


def correction_tokens(node: Node) -> tuple[str, ...]:
    """Stable, app-independent cues used by operator role corrections."""
    tokens: list[str] = []
    for value in (node.resource_id, node.text, node.description, node.class_name):
        text = redact_text(value).casefold().strip()
        if not text:
            continue
        if value == node.resource_id and "/" in text:
            text = text.rsplit("/", 1)[-1]
        text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
        if 2 <= len(text) <= 80:
            tokens.append(text)
    return tuple(dict.fromkeys(tokens))


class RoleCorrections:
    """Operator-confirmed role cues; keyed by cue, never by app package."""

    def __init__(self, entries: Mapping[str, str] | None = None) -> None:
        self.entries: dict[str, str] = {
            str(key): str(value)
            for key, value in (entries or {}).items()
            if str(value) in _ROLES and str(value) != "unknown"
        }

    @classmethod
    def load(cls, path: str | Path) -> RoleCorrections:
        target = Path(path)
        if not target.is_file():
            return cls()
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(payload, dict) or not isinstance(payload.get("entries"), dict):
            return cls()
        return cls(payload["entries"])

    def save(self, path: str | Path) -> str:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "entries": dict(sorted(self.entries.items()))}
        target.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return str(target)

    def add_token(self, token: str, role: str) -> None:
        if role not in _ROLES or role == "unknown":
            raise ValueError("role must be a concrete role name")
        normalized = re.sub(r"[^a-z0-9]+", "_", redact_text(token).casefold()).strip("_")
        if not 2 <= len(normalized) <= 80:
            raise ValueError("correction token must be 2-80 characters")
        self.entries[normalized] = role

    def add(self, node: Node, role: str) -> None:
        tokens = correction_tokens(node)
        if not tokens:
            raise ValueError("node has no usable correction cue")
        for token in tokens:
            self.add_token(token, role)

    def role_for(self, node: Node) -> str | None:
        for token in correction_tokens(node):
            role = self.entries.get(token)
            if role:
                return role
        return None


def resolve_role(dump: UIDump, role: str, index: int | None = None, classifier: RoleClassifier | None = None) -> Node | None:
    engine = classifier or RoleClassifier()
    position = index or 0
    matches = [node for node in dump.nodes if node.visible and engine.classify(node, dump).role == role]
    if position < 0 or position >= len(matches):
        return None
    return matches[position]


def suggest_role_steps(dump: UIDump, classifier: RoleClassifier | None = None) -> list[dict[str, Any]]:
    """Derive role-only workflow steps; no selector, id or coordinate escapes."""
    engine = classifier or RoleClassifier()
    actions = {
        "username_field": "type",
        "password_field": "type",
        "otp_field": "await_otp_via_telegram",
        "amount_field": "type",
        "recipient_field": "type",
        "search_box": "type",
        "login_button": "click",
        "next_button": "click",
        "confirm_button": "click",
        "back_button": "click",
        "skip_link": "click",
        "checkbox_terms": "click",
    }
    counts: dict[str, int] = {}
    steps: list[dict[str, Any]] = []
    for node in dump.nodes:
        if not node.visible:
            continue
        result = engine.classify(node, dump)
        action = actions.get(result.role)
        if action is None:
            continue
        index = counts.get(result.role, 0)
        counts[result.role] = index + 1
        step: dict[str, Any] = {"type": action, "role": result.role}
        if index:
            step["index"] = index
        if result.role == "username_field":
            step["value"] = "{{username}}"
            step["secret"] = True
        elif result.role == "password_field":
            step["value"] = "{{password}}"
            step["secret"] = True
        steps.append(step)
    return steps



def _redact_node(node: Node) -> Node:
    return replace(
        node,
        text=redact_text(node.text),
        description=redact_text(node.description),
        resource_id=redact_text(node.resource_id),
    )


def _contains(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int]) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _near(a: tuple[int, int, int, int], b: tuple[int, int, int, int], gap: int = 200) -> bool:
    return (
        a[0] <= b[2] + gap
        and b[0] <= a[2] + gap
        and a[1] <= b[3] + gap
        and b[1] <= a[3] + gap
    )


def _keyword(pattern: re.Pattern[str], text: str) -> bool:
    """Regex hit with ASCII word boundaries; CJK terms stay substring matches."""
    for match in pattern.finditer(text):
        token = match.group(0)
        if not token or not token[0].isascii():
            return True
        start, end = match.span()
        before = text[start - 1] if start else ""
        after = text[end] if end < len(text) else ""
        if (not before or not before.isalnum()) and (not after or not after.isalnum()):
            return True
    return False


def _input_type(node: Node, haystack: str) -> str:
    if node.password or _keyword(_PATTERNS["password_field"], haystack):
        return "password"
    if "email" in haystack.casefold() or re.search(r"e-?mail", haystack, re.IGNORECASE):
        return "email"
    if (
        _PATTERNS["otp_field"].search(haystack)
        or _PATTERNS["amount_field"].search(haystack)
        or re.search(r"number|numeric|digit|phone|tel|pin", haystack, re.IGNORECASE)
    ):
        return "number"
    return "text"


def extract_features(node: Node, dump: UIDump) -> dict[str, Any]:
    """Observable, redacted cues for one node plus its spatial UIDump context."""
    rid = redact_text(node.resource_id)
    text = redact_text(node.text)
    description = redact_text(node.description)
    class_name = redact_text(node.class_name)
    haystack = " ".join((rid, text, description, class_name))
    x1, y1, x2, y2 = node.bounds
    index = next(
        (i for i, other in enumerate(dump.nodes) if other is node or other == node),
        -1,
    )
    parents = [
        _redact_node(other)
        for other in dump.nodes
        if other is not node
        and other.bounds != node.bounds
        and _contains(other.bounds, node.bounds)
    ]
    siblings = [
        _redact_node(other)
        for other in dump.nodes
        if other is not node
        and other.bounds != node.bounds
        and abs(index - dump.nodes.index(other)) <= 3
        and _near(other.bounds, node.bounds)
    ]
    context = redact_text(
        " ".join(
            part
            for other in parents + siblings
            for part in (other.text, other.description)
            if part
        )
    )
    return {
        "resource_id": rid,
        "text": text,
        "description": description,
        "class_name": class_name,
        "hint_available": bool(text or description or _INPUT.search(rid)),
        "input_type": _input_type(node, haystack),
        "clickable": bool(node.clickable),
        "focusable": bool(node.focused or _CLASS["field"].search(class_name)),
        "scrollable": bool(re.search(r"scroll|recycler|listview|gridview", class_name, re.IGNORECASE)),
        "password": bool(node.password),
        "enabled": bool(node.enabled),
        "bounds": [x1, y1, x2, y2],
        "size": [x2 - x1, y2 - y1],
        "center": [node.center[0], node.center[1]],
        "siblings": siblings,
        "parents": parents,
        "context": context,
        "index": index,
    }


def _rule_score(role: str, features: dict[str, Any]) -> tuple[float, dict[str, bool]]:
    kind, input_types, class_key = _RULES[role]
    if kind == "button" and not features["clickable"]:
        return 0.0, {}
    pattern = _PATTERNS[role]
    score = 0.0
    matched: dict[str, bool] = {}
    for key, weight in (("text", 0.60), ("resource_id", 0.60), ("description", 0.55)):
        if _keyword(pattern, features[key]):
            score += weight
            matched[key + "_keyword"] = True
    if _keyword(pattern, features["context"]):
        score += 0.25
        matched["context_keyword"] = True
    if features["input_type"] in input_types:
        score += 0.25
        matched["input_type"] = True
    if _CLASS[class_key].search(features["class_name"]):
        score += 0.20
        matched["class"] = True
    if kind in {"button", "link", "check"} and features["clickable"]:
        score += 0.20
        matched["clickable"] = True
    if role == "password_field" and features["password"]:
        score += 0.30
        matched["password_flag"] = True
    if kind == "field" and not features["clickable"]:
        score += 0.10
        matched["editable_shape"] = True
    if kind == "field" and features["clickable"] and _CLASS["button"].search(features["class_name"]):
        score *= 0.5
        matched["button_penalty"] = True
    return round(min(1.0, score), 4), matched


def _list_score(features: dict[str, Any]) -> tuple[float, dict[str, bool]]:
    siblings = features["siblings"]
    score = 0.0
    matched: dict[str, bool] = {}
    if len(siblings) >= 2:
        score += 0.35
        matched["list_siblings"] = True
    height = features["size"][1]
    aligned = [
        other
        for other in siblings
        if other.bounds[1] == features["bounds"][1] or abs(other.bounds[3] - other.bounds[1] - height) <= 8
    ]
    if len(aligned) >= 2:
        score += 0.25
        matched["list_alignment"] = True
    if any(_CLASS["list_container"].search(other.class_name) for other in features["parents"]):
        score += 0.20
        matched["list_container"] = True
    if features["clickable"]:
        score += 0.10
        matched["clickable"] = True
    if features["size"][0] >= 200:
        score += 0.10
        matched["wide_item"] = True
    return round(min(1.0, score), 4), matched


def _view_score(features: dict[str, Any]) -> tuple[float, dict[str, bool]]:
    if not _CLASS["view"].search(features["class_name"]):
        return 0.0, {}
    matched = {"class": True}
    score = 0.45
    if not features["clickable"]:
        score += 0.20
        matched["static"] = True
    if features["size"][0] > 0 and features["size"][1] > 0:
        score += 0.20
        matched["visible"] = True
    if not _CLASS["field"].search(features["class_name"]):
        score += 0.15
        matched["non_editable"] = True
    return round(min(1.0, score), 4), matched


class RoleClassifier:
    """Rule-based role detector; identical input always yields identical output."""

    def __init__(self, corrections: RoleCorrections | None = None) -> None:
        self.corrections = corrections

    def extract_features(self, node: Node, dump: UIDump) -> dict[str, Any]:
        return extract_features(node, dump)

    def classify(self, node: Node, dump: UIDump) -> RoleResult:
        features = self.extract_features(node, dump)
        if self.corrections is not None:
            corrected = self.corrections.role_for(node)
            if corrected is not None:
                return RoleResult(corrected, 1.0, {"correction": True, "scores": {corrected: 1.0}})
        scores: dict[str, float] = {}
        matched: dict[str, dict[str, bool]] = {}
        for role in _RULES:
            scores[role], matched[role] = _rule_score(role, features)
        scores["list_item"], matched["list_item"] = _list_score(features)
        scores["view"], matched["view"] = _view_score(features)

        ordered = sorted(
            scores.items(), key=lambda item: (-item[1], -len(matched[item[0]]), item[0])
        )
        best_role, best = ordered[0]
        runner_up = ordered[1] if len(ordered) > 1 else ("", 0.0)
        signals: dict[str, Any] = {
            "scores": {role: score for role, score in ordered if score > 0.0},
            "threshold": THRESHOLD,
        }
        if best < THRESHOLD:
            return RoleResult("unknown", best, signals)
        if (
            runner_up[1] >= THRESHOLD - _AMBIGUITY_MARGIN
            and len(matched[runner_up[0]]) == len(matched[best_role])
        ):
            signals["ambiguous"] = True
            return RoleResult("unknown", round(THRESHOLD - 0.01, 4), signals)
        signals["ambiguous"] = False
        signals["matched"] = matched[best_role]
        return RoleResult(best_role, best, signals)

    def evaluate(self, dataset: Sequence[Mapping[str, Any]] | str | Path) -> dict[str, Any]:
        """Precision/recall per role and auto-label rate over labeled cases."""
        cases = list(_cases(dataset))
        stats = {
            role: {"tp": 0, "fp": 0, "fn": 0}
            for role in _ROLES
            if role != "unknown"
        }
        auto_labeled = 0
        for case in cases:
            label = str(case.get("label", case.get("expected", "unknown")))
            node, dump = _case_node(case)
            predicted = self.classify(node, dump).role
            if predicted != "unknown":
                auto_labeled += 1
            if label not in stats:
                continue
            for role in stats:
                counts = stats[role]
                if predicted == role and label == role:
                    counts["tp"] += 1
                elif predicted == role and label != role:
                    counts["fp"] += 1
                elif label == role and predicted != role:
                    counts["fn"] += 1
        per_role: dict[str, dict[str, float]] = {}
        for role, counts in stats.items():
            tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
            per_role[role] = {
                "precision": round(tp / (tp + fp), 4) if tp + fp else 0.0,
                "recall": round(tp / (tp + fn), 4) if tp + fn else 0.0,
                "support": tp + fn,
            }
        total = len(cases)
        return {
            "per_role": per_role,
            "auto_label_rate": round(auto_labeled / total, 4) if total else 0.0,
            "auto_labeled": auto_labeled,
            "total": total,
        }


def _case_node(case: Mapping[str, Any]) -> tuple[Node, UIDump]:
    dump = case.get("dump")
    if dump is None:
        dump = UIDump.parse(str(case["xml"]))
    elif isinstance(dump, str):
        dump = UIDump.parse(dump)
    node = case.get("node")
    if node is None:
        node = dump.nodes[int(case.get("index", 0))]
    return node, dump


def _cases(dataset: Sequence[Mapping[str, Any]] | str | Path):
    if isinstance(dataset, (str, Path)):
        path = Path(dataset)
        files = sorted(path.glob("*.json")) if path.is_dir() else [path]
        for file in files:
            payload = json.loads(file.read_text(encoding="utf-8"))
            yield from payload.get("cases", [])
    else:
        yield from dataset


__all__ = [
    "RoleClassifier",
    "RoleCorrections",
    "RoleResult",
    "THRESHOLD",
    "correction_tokens",
    "resolve_role",
    "suggest_role_steps",
]
