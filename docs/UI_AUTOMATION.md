# UI automation profiles

Drop-Alert never guesses. Each application has a **versioned JSON profile** under
`src/drop_alert/automation/profiles/<name>.json` (or
`/var/lib/drop-alert/profiles/<name>.json`). The `automation` field in the app
config is the profile name.

The only automation interface is ADB + Android UI Automator:

```bash
adb -s 127.0.0.1:5555 shell monkey -p <package> -c android.intent.category.LAUNCHER 1
adb -s 127.0.0.1:5555 shell uiautomator dump /sdcard/drop_alert_window.xml
adb -s 127.0.0.1:5555 exec-out cat /sdcard/drop_alert_window.xml
adb -s 127.0.0.1:5555 shell input tap <x> <y>
adb -s 127.0.0.1:5555 shell input text <encoded>
```

The parser verifies the foreground package and every required selector before
acting. Node bounds are re-read from a fresh dump before each tap. There is no
vision model, OCR guessing, coordinate memory, or private API call.

Rendering is strict headless software rendering. Do not attach a physical
monitor, start an X server/desktop, pass a VGA/GPU/virtual display adapter to
Redroid, or enable hardware acceleration in the container, host or automation
layer. ADB and UI Automator are the only automation interfaces.

## Required fields

| Field | Meaning |
| --- | --- |
| `profile_id`, `version` | immutable identity; bump version on any UI change |
| `package` | exact Android package verified before delivery |
| `transfer_entry` | selector(s) to open the transfer screen |
| `user_field` | buyer UserID input |
| `amount_field` | token amount input |
| `review_button` | opens review screen |
| `confirm_button` | final irreversible send |
| `success_texts` | exact visible success markers |
| `failure_patterns` | keyword list, error number, plain detail |
| `challenge_keywords` | OTP/captcha/verification words |
| `otp_field`, `captcha_field` | human challenge input |
| `challenge_submit` | submit/verify button |
| `result_timeout_seconds` | <= remaining 30-second budget |

A selector is a JSON object with one or more of:

```json
{"resource_id": "com.example:id/recipient"}
{"resource_id_suffix": ":id/send"}
{"text": "Send"}
{"text_contains": "Send tokens"}
{"description": "Recipient"}
{"description_contains": "recipient"}
{"class_contains": "EditText"}
{"clickable": true}
```

Suffix matching is used because resource IDs are often prefixed by the package.
Prefer stable `resource-id` over localised text. Version and test every app build;
a mismatch is a safe stop, not a reason to loosen selectors blindly.

## Failure mapping

The profile maps visible failure text to stable error numbers:

- buyer not found → 1004
- insufficient balance → 1005
- expired session → 1002
- app rejection → 1029

If the screen is not one of the known states the result is `UNKNOWN` → needs human
review. If a required selector disappears the result is `APPLICATION_UI_CHANGED`,
the application is paused, and no tokens are sent.

## Redaction

- Passwords and OTP/captcha answers are typed with `adb shell input text` and then
  dropped from memory. They are never logged.
- No screenshots are captured by default. If an operator enables debugging
  screenshots later, they must be fully pixelated before leaving the host and
  must never include OTPs, balances, card numbers, or credentials.
- Telegram never receives raw UI dumps, only stable error numbers and
  one-sentence reasons.

## Human challenges

When a challenge appears, the engine stores only its kind, prompt, order ID and
expiry. The Redroid UI stays on the challenge screen. An owner/admin selects the
challenge in Telegram and sends the answer as the next message; the bot deletes
that message immediately, passes the value once, and clears the pending state.
Telegram is not end-to-end encrypted, and the bot warns about that before the
first secret entry.
