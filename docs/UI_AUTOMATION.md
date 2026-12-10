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

## Extended UI profile schema

The extended profile (one that contains `send_flow`) is validated strictly before
use. A profile that fails any rule is refused; the checks are never relaxed.
See `config/example_ui_profile.json` for a documented, obviously-fake example.

| Field | Meaning |
| --- | --- |
| `package` | exact Android package (required) |
| `tos_acknowledged` | must be `true`; automating a seller account may breach the app's terms |
| `version_name` / `min_version` | pinned tested version (D8); differs at runtime → check-only |
| `apk_sha256`, `signing_sha256` | pinned APK / certificate digests for the install chain |
| `permissions[]` | only these are granted with `pm grant` |
| `known_dialogs[]` | selectors of dialogs the engine may dismiss; any other unknown screen aborts |
| `screens{name}` | `required[]`, `forbidden[]`, `sensitive`, `challenge` (``/`otp`/`captcha`/`device_verification`) |
| `login_flow[]` | steps; secret steps use `{{username}}`/`{{password}}` placeholders only |
| `logged_in_check` | selector proving the persisted `/data` session is still valid |
| `balance_selector` + `balance_parser` | readable balance and integer regex (or `history_check`) |
| `history_check` | newest transaction row selector matching recipient and amount |
| `recipient_id_regex` | must compile; order recipient is validated against it |
| `min_amount`, `max_amount` | positive integers, `min <= max` |
| `send_flow[]` | steps; exactly one step carries `"point_of_no_return": true` |

Validation rejects: coordinate-only steps (raw `x`/`y` with no selector),
literal credentials, `send_flow` with zero or more than one point-of-no-return
step, profiles with neither a balance nor a history check, a missing
`tos_acknowledged`, an invalid `recipient_id_regex`/`balance_parser`, and
`min_amount > max_amount`.

## Operator notes

**O1.** The engine is generic but every app needs its own profile. Resource IDs
and button text differ per app and change with updates. Capture real screens with
`adb shell uiautomator dump` and write the profile from them. Pin the tested
version and re-verify after any update.

**O2.** Provide the APK yourself in `apk_dir` with its SHA-256 recorded in the
profile. Treat the Play Store path as a convenience that may not work in your
environment.

**O3.** Expect to answer an OTP or device-verification prompt through Telegram the
first time an account logs in from the VPS, and occasionally after.

**O4.** If an app has no readable balance or history screen it is unsupported. Do
not ask anyone to relax the verification checks.

**O5.** Check each app's terms of service before automating a seller account.
