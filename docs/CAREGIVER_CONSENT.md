# Caregiver consent: API change for the backend team

Requested by the mobile team (app `features-v4`, 16 Dec 2026). Small and backwards compatible for
existing data: every link that exists today stays working.

## Why

Today `POST /caregivers` links any account found by email at once. The caregiver never agrees, yet
they start receiving the patient's alerts and can read their doses. Now the caregiver must accept.

## Database: migration `0012_caregiver_consent`

| Change | Detail |
|---|---|
| `caregivers.status` | `text NOT NULL DEFAULT 'accepted'`, check `pending` / `accepted`. Existing rows become `accepted`. |
| `caregivers.created_at` | `timestamptz DEFAULT now()`, when the invite was sent. |
| `caregivers.accepted_at` | `timestamptz NULL`. |
| `notifications_type_check` | adds `caregiver_invite` and `caregiver_accepted`. |

Downgrade deletes pending invites (so they are not turned into links nobody accepted) and the two new
notification types. RLS is already on `caregivers` (0004), nothing to add.

## Endpoints

| Endpoint | Change |
|---|---|
| `POST /caregivers` | **Behaviour change:** creates the link with `status: "pending"` and writes a `caregiver_invite` notification to the caregiver. Same request body, same errors (`ALREADY_LINKED` also covers a pending invite). |
| `GET /caregivers` | Unchanged list for the patient, now includes pending invites. |
| `GET /caregivers/patients` | Only **accepted** links. |
| `GET /caregivers/invites` | **New.** Pending invites sent to the caller, as `PatientLinkOut`, ordered by patient name. |
| `POST /caregivers/{link_id}/accept` | **New.** Only the invited caregiver; anyone else gets `404 LINK_NOT_FOUND`. Sets `status: "accepted"` and `accepted_at`, marks the invite notification read, writes `caregiver_accepted` to the patient. Accepting twice changes nothing. Returns `PatientLinkOut`. |
| `POST /caregivers/accept` (invite code, migration 0011) | The caregiver typed the patient's code, which is their consent, so the link is created **already accepted** and the patient gets `caregiver_accepted`. No `caregiver_invite` is sent. |
| `DELETE /caregivers/{link_id}` | Unchanged. On a pending link it is the caregiver's **decline** or the patient's **cancel**. The row is deleted, so the patient may invite again. |
| `PATCH /caregivers/{link_id}` | Unchanged (works on pending links too). |
| `GET /caregivers/patients/{id}/doses`, `/doses/today`, `/adherence` | A pending link gets `404 PATIENT_NOT_FOUND`, the same as no link. |

`CaregiverOut` and `PatientLinkOut` gain three fields: `status`, `created_at`, `accepted_at`.

## Alerts

`caregiver_missed` and the caregiver copy of `possible_double_dose` go only to **accepted**
caregivers (`notification_service._caregivers_to_alert`).

## Notifications

| Type | To | Fields |
|---|---|---|
| `caregiver_invite` | the invited caregiver | id `caregiver_invite:<link_id>`, `patient_id`, `details.patient_name` |
| `caregiver_accepted` | the patient | id `caregiver_accepted:<link_id>`, `details.caregiver_name` |

## Files

`alembic/versions/0012_caregiver_consent.py`, `app/models.py`, `app/constants.py`,
`app/services/caregiver_service.py`, `app/services/notification_service.py`,
`app/routers/caregivers.py`, `app/schemas/caregiver.py`, `app/schemas/notification.py`,
`docs/openapi.json` (regenerated). Tests: `tests/test_caregiver_consent.py` (new),
`tests/test_caregivers.py` (3 assertions now ignore the new fields).

## Not done (open questions)

* No email to the caregiver; the invite reaches them as an in-app notification.
* Invites do not expire. A patient can cancel one with `DELETE`.
* `POST /caregivers` still answers `404 USER_NOT_FOUND` for an unknown email, as before.
