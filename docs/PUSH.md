# Phone push notifications (FCM)

Alerts already go to the notification feed (`GET /notifications`). Push sends the same alerts to the
user's phones through Firebase Cloud Messaging, so a caregiver hears about a missed dose even when the
app is closed.

- The feed stays the source of truth. Push is a copy: if a push is lost, the alert is still in the feed.
- The worker job `push_notifications` runs every 5 seconds. It picks new alerts (`pushed_at IS NULL`)
  and sends each one to every phone the user registered.
- An alert is sent once. It is skipped (feed only) when it was already read, or when it is older than
  `PUSH_MAX_AGE_MINUTES` (default 60), e.g. after the worker was down.
- When Firebase is busy (429/5xx) or unreachable, the alert waits for the next run.
- When Firebase says a phone token is dead (app uninstalled, token rotated), the backend deletes it.
- Alerts that existed before migration 0008 are marked as already pushed, so nobody gets a flood of old
  alerts on the first run.
- A user keeps at most 10 phones; the oldest is dropped when an 11th registers.
- Quiet hours silence only the bottle buzzer (BACKEND_PLAN section 4.3). They do not hold back pushes.

## API (Flutter)

All three need the normal `Authorization: Bearer <access token>` header.

| Call | When | Result |
|---|---|---|
| `POST /api/v1/users/me/push-tokens` `{"token": "<fcm token>", "platform": "android" \| "ios" \| "web"}` | After every login, on app start while logged in, and in `onTokenRefresh` | 204. Safe to repeat. If the same phone was registered by another account, it moves to this one. |
| `DELETE /api/v1/users/me/push-tokens/{token}` | **Before** calling logout (the logout call cannot know the phone's token) | 204, also when the token was not registered |
| `POST /api/v1/users/me/push-test` | A "Send test notification" button in settings | 200 `{"phones", "sent", "removed", "failed"}`. 503 `PUSH_NOT_CONFIGURED` when the server has no Firebase settings. Limited to 5 per minute. Nothing is added to the feed. |

Tokens must match `^[A-Za-z0-9_:\-.]{20,4096}$` (real FCM tokens do); anything else is 422.

### What a push contains

```json
{
  "notification": {"title": "Rana Ali: Missed dose", "body": "Rana Ali missed Glucophage."},
  "data": {
    "notification_id": "caregiver_missed:...",
    "type": "caregiver_missed",
    "patient_id": "8c0f...",
    "scheduled_at": "2026-12-08T09:00:00+00:00"
  }
}
```

- `title`/`body` are what the phone shows. The body is the same text as the feed item; for a caregiver,
  "Your patient" is replaced by the patient's name, and the title starts with the name.
- `data` values are always strings. `patient_id` is present only on caregiver alerts, `scheduled_at`
  only on dose alerts. Use `notification_id` to open the right feed item and to mark it read
  (`POST /notifications/{id}/read`).
- Android: high priority, channel `medicue_alerts`. iOS: APNs priority 10 with the default sound.

### Flutter steps

1. Add Firebase to the app (`flutterfire configure`) and the `firebase_messaging` package.
2. Android 13+: ask for the notification permission (`FirebaseMessaging.instance.requestPermission()`).
   iOS: enable Push Notifications and Background Modes > Remote notifications in Xcode, and upload an
   APNs key in the Firebase console.
3. Create the Android channel `medicue_alerts` (importance high) with `flutter_local_notifications`,
   which the app already uses for local reminders.
4. After login: `getToken()` then `POST /users/me/push-tokens`. Also listen to `onTokenRefresh` and post
   the new token.
5. Before logout: `DELETE /users/me/push-tokens/{token}`, then `deleteToken()`, then logout.
6. Tapping a push (`onMessageOpenedApp`, `getInitialMessage`): open the notifications page (or the
   patient's page when `patient_id` is set) and refresh the feed.
7. While the app is open (`onMessage`) Android shows nothing by itself: refresh the feed and show an
   in-app banner or a local notification.

## Server setup

1. Firebase console: create (or reuse) the project the app uses.
2. Project settings > Service accounts > **Generate new private key**. This downloads a JSON file.
   It is a secret: never commit it, never paste it in chat or tickets.
3. Store it outside the repo (or in the host's secret store) and set:

```
PUSH_PROVIDER=fcm
FCM_SERVICE_ACCOUNT_FILE=/secure/path/firebase-service-account.json
# or, where files are awkward (e.g. a hosting dashboard), the whole JSON in one variable:
# FCM_SERVICE_ACCOUNT_JSON={"type": "service_account", ...}
```

4. Restart the API and the worker. Check with `POST /users/me/push-test` from a logged-in phone.

With `PUSH_PROVIDER=log` (the default) nothing is sent: the worker log records each push by type and
notification id only (no title or body, which name medicines and patients) and the last 8 characters of
the phone token. Tests always use fakes and never reach Google.

| Setting | Default | Meaning |
|---|---|---|
| `PUSH_PROVIDER` | `log` | `log` or `fcm` |
| `FCM_SERVICE_ACCOUNT_FILE` | none | Path to the service-account JSON |
| `FCM_SERVICE_ACCOUNT_JSON` | none | The JSON itself (wins over the file) |
| `PUSH_MAX_AGE_MINUTES` | 60 | Older alerts stay in the feed only |
| `PUSH_BATCH_SIZE` | 100 | Alerts handled per run |

If Firebase refuses the credentials (wrong key, Cloud Messaging API disabled), the job logs an error
containing "fix the Firebase settings" and keeps the alerts waiting; they go out once the settings are
fixed, unless they are older than `PUSH_MAX_AGE_MINUTES` by then.

## Code

- `app/services/push_sender.py`: the FCM HTTP v1 client (service-account JWT, cached access token,
  error classification) and the log sender.
- `app/services/push_service.py`: phone registration, message text, `dispatch_pending`.
- `app/jobs.py`: the `push_notifications` job. `app/routers/users.py`: the three endpoints.
- Migration `0008`: table `push_tokens`, column `notifications.pushed_at`.
- Tests: `tests/test_push.py`.
