# Security

Fiction is designed around least privilege and explicit authorization.

## Non-negotiable rules

1. **No secret storage.** Passwords, OTPs, session cookies and tokens are never
   written to the database, logs, or audit trail. There are no schema columns
   for them.
2. **No OTP extraction.** Fiction may detect that an authentication challenge
   exists and ask the user to act. It must not read a code from a screen via
   OCR, screenshots, notifications, Telegram, or SSH, and must not bypass MFA.
3. **No arbitrary remote execution.** The SSH gateway sends fixed, validated
   notification payloads to a configured host. It exposes no `run_command` API
   and refuses unknown host keys under the default `strict` policy.
4. **No root.** Drivers run as the invoking user. No `sudo`, no setuid helpers.
5. **No `shell=True`.** Subprocesses use argument lists with explicit timeouts.
6. **Default deny.** `PermissionPolicy` starts with no permissions; callers must
   be granted `READ_STATE`, `CONTROL_APPLICATION`, `CAPTURE_SCREEN`, `NETWORK`,
   `EXECUTE_WORKFLOW`, or `MANAGE_PLUGINS` explicitly.

## Redaction

`Redaction` masks bearer tokens, API keys, passwords, OTP-like codes, email
addresses, and sensitive key names in nested mappings. It is applied to audit
entries and notification payloads. Redaction is a safety net, not a license to
pass secrets around.

## Secrets

`SecretStore` reads only from the process environment or an injected mapping.
`require()` raises `SecurityError` when a value is absent. `repr` and string
conversion never reveal values.

## Audit

`AuditLog` writes JSONL records `{timestamp, action, actor, outcome, detail}`
with the detail passed through redaction. Audit failures never crash the
runtime; they are reported through logging.

## Authentication challenges

`AuthenticationManager` emits `session.authentication_required` with
`requires_user_action=true`, then waits for an injected resolver callback with a
timeout. It does not capture credentials. If the user does not act in time, the
workflow fails into recovery rather than guessing.

## Reporting

If you find a vulnerability, do not open a public issue with exploit details.
Contact the maintainers privately.
