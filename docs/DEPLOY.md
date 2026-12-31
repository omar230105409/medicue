# Put the MediCue server online

Two programs run on **Heroku**, and the database stays on **Supabase**:

| Program | What it does |
|---|---|
| `web` | answers the app and the bottle |
| `worker` | plans doses, finds missed doses, sends alerts, reads bottle photos |

Both come from the same `Dockerfile`. `heroku.yml` tells Heroku how to start them.

> **Nobody has deployed this yet.** Section 13 says what was tested. Do it a few days before the discussion, not on
> the day. Prices and pages were read on 31 December 2026 and can change.

Words in `<...>` are for you to replace, without the `<` and `>`.

## 1. What it costs

| | A month |
|---|---|
| 2 Basic dynos (a dyno is one running program), [$7 each](https://devcenter.heroku.com/articles/dyno-sizes) | $14 |
| Student credit from the GitHub Student Developer Pack | -$13 |
| **You pay** | **about $1** |

- The [student offer](https://www.heroku.com/github-students/) gives $13 a month for 24 months. You must be **18 or
  older** and have a **credit or debit card**. Everything above $13 is charged to that card. Unused credit is lost at the
  end of each month, and the credit doesn't pay for add-ons of other companies.
- Heroku also [holds $1 on the card for up to 7 days](https://devcenter.heroku.com/articles/account-verification) to check
  it. It is not a payment.
- Dynos are [paid by the second](https://devcenter.heroku.com/articles/usage-and-billing), so two weeks cost about half.
  They cost money until you turn them off, even if nobody uses them (section 8).
- The $5 Eco plan is not enough: its dynos sleep, and its 1000 hours are less than two programs need in a month (about 1460).
- Supabase stays on its free plan: $0. Don't add Heroku's own database.
- Heroku [gets no big new features any more](https://www.heroku.com/blog/an-update-on-heroku/), but it says that nothing
  changes for people who pay by card. Fine for this project; think again before real patients use it.

No card, or under 18? See section 12.

## 2. Before you start

1. **Decide which branch goes online** and check that its tests are green on GitHub.
2. **Make a copy of the database.** The first deploy updates the tables of the real database, and the free Supabase
   plan has [no automatic backups](https://supabase.com/docs/guides/platform/backups). With PostgreSQL 18 on the laptop,
   in PowerShell:

   ```powershell
   pg_dump --schema=public --format=custom --file=medicue-backup.dump "<database-address>"
   ```

   `<database-address>` is in Supabase under **Connect > Session pooler** (port **5432**). It contains the database password, and
   the file contains health data: don't share them, and don't put them in the project folder.
3. **Make the photo bucket.** Supabase > **Storage** > **New bucket** > name `bottle-snapshots`, leave
   **Public bucket** off > **Create**.
4. On the laptop you need Git, the project, and the
   [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli) (Heroku's commands; use the 64-bit installer).

**Who needs which rights?** With the steps below, nobody needs special rights on GitHub: your laptop sends the code
straight to Heroku. Letting Heroku deploy by itself after each push to GitHub needs
[**admin** rights on the repository](https://devcenter.heroku.com/articles/github-integration). Only the owner
(`omar230105409`) has them, because GitHub doesn't give them to members of a personal repository. You don't need this.

## 3. Create the app

1. Ask for the student credit on the [offer page](https://www.heroku.com/github-students/): log in with GitHub, create
   the Heroku account and add the card. **Wait until the credit is visible** under Account Settings > Billing.
2. In PowerShell, in the project folder, log in and create the app. `<app-name>` is your choice, for example
   `medicue-demo`:

   ```
   heroku login
   heroku create <app-name> --region eu --stack container
   ```

   `eu` is closest to our database, and [you can't change it later](https://devcenter.heroku.com/articles/regions).
   `container` means that Heroku uses our `Dockerfile`.
3. Enter the settings that are **not secret** (one line):

   ```
   heroku config:set ENVIRONMENT=production CAMERA_MODE=shadow VISION_COUNTER=onnx VISION_MODEL_PATH=computer_vision/models/model.onnx STORAGE_BACKEND=supabase SNAPSHOT_BUCKET=bottle-snapshots PUSH_PROVIDER=fcm
   ```

   Keep `CAMERA_MODE=shadow`: the camera looks but never changes a dose. Without the Firebase file, use
   `PUSH_PROVIDER=log`: then no pushes are sent.
4. Enter the others in the browser: [dashboard.heroku.com](https://dashboard.heroku.com) > your app > **Settings** >
   **Config Vars**. Never put a secret value in a file of the project, a chat or a screenshot.

   | Name | Where it comes from |
   |---|---|
   | `DATABASE_URL` | Supabase > Connect > **Transaction pooler** (port **6543**). Start it with `postgresql+psycopg://` and end it with `?sslmode=require` |
   | `JWT_SECRET` | make a new one: `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it later logs everybody out |
   | `SUPABASE_URL` | Supabase > Project Settings > API |
   | `SUPABASE_SERVICE_ROLE_KEY` | Supabase > Project Settings > API keys. It opens everything: server only |
   | `FCM_SERVICE_ACCOUNT_JSON` | everything in the Firebase file (`docs/PUSH.md`) |
   | `BREVO_API_KEY` | Brevo, for the emails with the password code |
   | `EMAIL_FROM` | not secret: your checked sender at Brevo |
   | `GOOGLE_CLIENT_IDS` | not secret: the same ID as in the app |

Don't set `PORT` (Heroku does), `DEBUG` or `FORWARDED_ALLOW_IPS`.

## 4. Send the code

```
git push heroku <branch>:main
heroku ps:scale web=1:basic worker=1:basic
heroku ps
```

- `<branch>` is the branch from section 2. `:main` stays as it is, also for other branches: that is
  [the name on Heroku's side](https://devcenter.heroku.com/articles/git).
- The first push takes some minutes. It builds the image, then updates the tables
  ([release phase](https://devcenter.heroku.com/articles/release-phase)), then starts the new version. **If the tables
  can't be updated, the new version doesn't start** and an older one keeps running. `heroku logs` says why.
- `heroku ps` must show `web.1` and `worker.1` as `up`.
- For a new version, do only the `git push` again. Every change of a Config Var also restarts both programs.

## 5. Check that it works

1. `heroku info` shows the address (**Web URL**), for example `https://medicue-demo-1234.herokuapp.com/`. Below,
   `<address>` is only the middle part: `medicue-demo-1234.herokuapp.com`. Open `https://<address>/health` in a browser:
   `{"status":"ok"}`. This only proves that `web` runs, **not** that the database works.
2. Log in on `https://<address>/docs` or with the app (point 5). This checks the database.
3. `heroku logs --tail` shows what both programs do. No error should come back again and again. `Ctrl+C` stops it.
   `R14` or `R15` means too little memory (section 6).
4. Do the login check in section 7.
5. **App:** build it with the new address and install that file on the phones:

   ```
   flutter build apk --release --dart-define=API_BASE_URL=https://<address>/api/v1
   ```

6. **Bottle:** in `settings.h` of **both** boards change only `SERVER` to `https://<address>` (no `:8000`, no `/` at the
   end), and upload both. The serial and the secret stay the same if the bottle was already in the Supabase database.
   **Test this early, the boards have never been tried with `https://`.** Look for:
   - Serial Monitor of the main board: no "Can't reach the server".
   - The app shows the bottle as online, and a dose taken from the bottle appears.
   - A test photo (hold BOOT for 3 seconds) arrives on the Camera test page.
   - Both boards still work after an hour, and the buttons and the buzzer don't get stuck while data is sent.
7. Ask the chat one question, for example "What are the side effects of Concor?".

**Always write `https://`, never `http://`.** Heroku [doesn't send http visitors to https](https://help.heroku.com/J2R1S4T8/can-heroku-force-an-application-to-use-ssl-tls).
It answers both, and with `http://` passwords and the bottle's secret travel in the open.

What we know about the bottle and `https://` from reading the code: the ESP32 library accepts an `https://` address, but
then it **doesn't check who the server is** (our code gives it no certificate). The data is encrypted, but somebody who
controls the Wi-Fi could pretend to be our server. It also doesn't follow a redirect, so the address must be exactly
right. Good enough for a demo, not for real patients.

**Invented data for the demo.** Run it on the server, because it has the right settings there:

```
heroku run -- python -m scripts.demo_data                  # which database would it use?
heroku run -- python -m scripts.demo_data --yes            # makes a demo patient, caregiver, bottle, two weeks of doses
heroku run -- python -m scripts.demo_data --yes --remove   # deletes them again
```

It prints the passwords once. Everything in it is invented, also the "checked by the camera" marks: **don't show them as
proof that the camera works.** On the Reports page choose "Last 30 days", because "This month" is short in early January.

If you run it on the laptop against the online database, it needs `DATABASE_URL`, `STORAGE_BACKEND`, `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY` and `SNAPSHOT_BUCKET` exactly as on Heroku. With `STORAGE_BACKEND` on `local` it refuses to
remove a demo that has photos, because the photos would stay online for ever.

## 6. Heroku's limits, and what they mean for us

| Limit | What it means for us |
|---|---|
| **512 MB memory** for each Basic dyno. Above it Heroku writes [`R14`](https://devcenter.heroku.com/articles/error-codes) and the program gets slow. At [1 GB](https://devcenter.heroku.com/articles/dyno-memory-behavior) it is killed and started again (`R15`) | Enough. Highest values, **measured on Windows, not on Heroku**: `web` 253 MB (with the camera model, a photo and the chat), `worker` 224 MB (with the model and a photo) |
| An answer must start [within 30 seconds](https://devcenter.heroku.com/articles/limits) | Our slowest case is about 21 seconds (database can't be reached) |
| `web` must be ready [within 60 seconds](https://devcenter.heroku.com/articles/limits) | About 5 seconds on a laptop |
| Every dyno [restarts about once a day](https://devcenter.heroku.com/articles/dyno-restarts), 24 to 28 hours after the last start or change | The app shows an error for some seconds. **Run `heroku restart` on the morning of the discussion**: then the next restart is a day later |
| After repeated crashes Heroku [waits up to 20 minutes](https://devcenter.heroku.com/articles/dyno-restarts) before it tries again, then longer | Fix the reason, then run `heroku restart` |
| [Files are lost](https://devcenter.heroku.com/articles/dynos#ephemeral-filesystem) at every restart, and the two dynos don't share a disk | Photos must go to Supabase: `STORAGE_BACKEND=supabase`. Nothing else is written to disk |
| The image may have [at most 5 GB](https://devcenter.heroku.com/articles/limits) | Ours was about 0.8 GB when it was last built |
| [Heroku runs the image as a user of its own](https://devcenter.heroku.com/articles/container-registry-and-runtime), not as the one in the `Dockerfile` | Fine: online the server writes no files |
| [One Basic dyno](https://devcenter.heroku.com/articles/scaling) for each program | We want exactly one. During a restart two workers can overlap for up to 30 seconds; a lock in the database stops double work |

**If `web` ever gets R14:** set `CHAT_ENABLED` to `false`. That saves about 30 MB. If it isn't enough, the camera model is
the big part: with `requirements.txt` instead of `requirements-vision.txt` (first `ARG` in the `Dockerfile`) the photos
are not read, and everything else works.

## 7. Login limit: can a visitor invent an address?

The server allows 5 logins a minute for each internet address. On Heroku every request comes through Heroku's own router,
so the server must read the visitor's address from a header. A visitor can send such headers too.

- Heroku's router [adds the real address at the **right end**](https://devcenter.heroku.com/articles/http-routing#heroku-headers)
  of `X-Forwarded-For`. Everything to the left of it can be invented. The page doesn't mention `X-Real-IP`, so a visitor
  can probably send that as well.
- `heroku.yml` starts `app.behind_proxy:heroku`, which reads only that last entry. If the header is missing, wrong or there
  twice, the login counts for one limit that all such logins share. The limit is never skipped.
- Tested on the laptop: invented entries in front, an invented `X-Real-IP`, the header twice, missing and wrong headers.
  **Not tested on Heroku.** The page doesn't say what the router does when a visitor sends the header twice.

**Check it after the deploy.** In PowerShell, with your address:

```powershell
$api = "https://<address>/api/v1"
foreach ($n in 1..6) {
  $fake = @{ "X-Forwarded-For" = "198.51.100.$n"; "X-Real-IP" = "198.51.100.$n" }
  try { Invoke-RestMethod "$api/auth/login" -Method Post -Headers $fake -ContentType "application/json" -Body '{"email":"nobody@example.com","password":"wrong"}' }
  catch { [int]$_.Exception.Response.StatusCode }
}
```

- `401` five times, then `429`: good. Now try a wrong password **at once** on a phone with mobile data. "Wrong email or
  password" is good. "Too many attempts" means that all visitors share one limit: safe, but annoying. Tell the team.
- `401` six times: addresses can be invented. Tell the team before you show the address to anybody.

People on the same Wi-Fi often share one address, so **5 logins a minute can be all that the whole room gets.** Log in on
every phone before the discussion.

## 8. Turn it off after the discussion

- **Pause** (you can turn it on again): `heroku ps:scale web=0 worker=0`. Then no dyno runs and none is paid. To start
  again: `heroku ps:scale web=1:basic worker=1:basic`.
- **Delete for ever:** dashboard > your app > **Settings** > **Delete app...** ([help](https://help.heroku.com/LGKL6LTN/how-do-i-delete-destroy-a-heroku-application)).
  The data stays in Supabase.
- Maintenance mode is **not** enough: [the dynos still cost money](https://devcenter.heroku.com/articles/maintenance-mode).
- Look at Account Settings > **Billing** the day after. The number there is always one day old, and the last bill comes in
  the next month.
- After 24 months the credit ends, and then the card pays everything that still runs.

## 9. Go back to the version before

```
heroku releases            # the list, newest first
heroku rollback v<number>  # for example v12
```

- This brings back the program **and its Config Vars**, [not the database](https://devcenter.heroku.com/articles/releases).
- The tables stay as the newer version left them. The older version still starts, but a part that needs an old table can
  fail. Do the checks of section 5 again.
- Only if data was damaged: restore the copy from section 2 with `pg_restore`. Everything that was added since is then
  lost. Ask someone before you do this.

## 10. If the internet drops or the server sleeps

| What happens | What you see |
|---|---|
| **Heroku puts a program to sleep** | Doesn't happen: only [Eco dynos](https://devcenter.heroku.com/articles/dyno-sizes) sleep, we use Basic |
| **The server restarts** | About 5 seconds on a laptop (Heroku not measured). The app shows an error; tap "Try again" |
| **Supabase paused the database** | Free projects [pause after about 7 quiet days](https://supabase.com/docs/guides/platform/free-project-pausing). A daily GitHub job prevents that, but check on the day before. To wake it: Supabase dashboard > **Resume**, then wait a few minutes |
| **The server can't reach the database** | `/health` still says ok! A login fails after about 21 seconds (measured), but the app already gives up after 15 and shows its error |
| **The phone has no internet** | The app waits up to 15 seconds (chat: 60), then shows "Try again". It doesn't try again by itself, and it doesn't save a dose you tap for later. Reminders still ring: they are on the phone for the next 7 days |
| **The bottle has no Wi-Fi or server** | It rings from the saved pill times, keeps up to 200 events, also without power, and sends them later. The server accepts events up to 7 days old |
| **The camera board has no server** | It tries to send a photo 10 times, 5 seconds apart, then drops it. Photos aren't saved on the board |
| **Pushes** | Sent when the worker is back, but not if they are more than 60 minutes old |

**On the day of the discussion**

- In the morning: `heroku restart`, so the daily restart doesn't come during the demo.
- 30 minutes before: open `/health`, log in on every phone, open every page once.
- Bring a phone with mobile data as a second internet connection. The bottle only uses 2.4 GHz Wi-Fi.
- Have the laptop of section 11 running already, and keep a video or screenshots of the demo.

## 11. Backup: run it on the laptop

This needs no internet, only a Wi-Fi that the laptop, phone and bottle share. University Wi-Fi often blocks this, so use
the laptop's own **Mobile hotspot** (Windows settings, 2.4 GHz). **Try it at home first.** The laptop has its own database. It knows nobody
from the online one: no accounts, and **not your bottle either**.

1. **Start the server.** With Docker (build it at home; that needs internet), put `JWT_SECRET` in `.env`, then:

   ```
   docker compose up --build
   docker compose run --rm api python -m scripts.demo_data --yes
   ```

   Without Docker, with PostgreSQL on the laptop and its address as `DATABASE_URL`:

   ```
   python -m scripts.migrate
   uvicorn app.main:app --host 0.0.0.0 --port 8000     # window 1
   python -m app.worker                                # window 2
   python -m scripts.demo_data --yes                   # once
   ```

2. **Copy what `demo_data` prints:** two logins, and the secret of the bottle `DEMO-0001`. It is shown only once. Lost it?
   `python -m scripts.seed --devices 0 --reset-secret DEMO-0001` makes a new one (with Docker, put
   `docker compose run --rm api` in front).
3. Find the laptop's address with `ipconfig` (IPv4). With the Windows hotspot it is normally `192.168.137.1` every time.
   Let port 8000 through the Windows firewall on private networks only. On the phone's browser
   `http://<laptop-address>:8000/health` must work.
4. **App:** the normal app only accepts `https://`. Build the laptop version at home and install it on a second phone
   (`frontend/docs/LAPTOP_SERVER.md` explains it), then log in as the demo patient:

   ```
   flutter build apk --profile --target-platform android-arm64 --dart-define=API_BASE_URL=http://<laptop-address>:8000/api/v1
   ```

5. **Bottle:** first keep a copy of both `settings.h` files, you need them to go back online. Then change these lines in
   `settings.h` of **both** boards, and upload both:

   | Line | Value |
   |---|---|
   | `WIFI_NAME`, `WIFI_PASSWORD` | the Wi-Fi from above |
   | `SERVER` | `http://<laptop-address>:8000` |
   | `BOTTLE_SERIAL` | `DEMO-0001` |
   | `BOTTLE_SECRET` | the secret from point 2 |

   This bottle already belongs to the demo patient, so you don't pair it. If you only change `SERVER`, the laptop answers
   "The server refused the bottle", because it doesn't know the old serial and secret.
6. **Camera:** the laptop doesn't know where the slots are. Take a test photo (hold BOOT for 3 seconds) and set the slot
   positions once on the Camera test page.

Want your own account instead of the demo? Run `python -m scripts.seed`, use the serial `MC-0001` and its secret from the
table it prints, and pair the bottle in the app with the printed code (`firmware/START_HERE.md`).

If the laptop's address changes, do points 4 and 5 again. Without internet there
are no pushes, no emails and no Google login. Log in with email and password.

## 12. Second choice: Railway

Use it if Heroku doesn't take your card or you are under 18. The
[trial](https://docs.railway.com/reference/pricing/free-trial) needs **no card**: $5 once, for up to 30 days. After that
the Hobby plan costs [$5 a month plus use above $5](https://docs.railway.com/reference/pricing/plans), about $6 for us (an
estimate).

Create a project with **two services** from the GitHub repository. The owner of the repository must allow Railway's GitHub
App. Give both the settings of section 3 and set:

| Setting | `web` | `worker` |
|---|---|---|
| Start command | `sh -c "exec uvicorn app.behind_proxy:railway --host 0.0.0.0 --port $PORT"` | `python -m app.worker` |
| Pre-deploy command | `python -m scripts.migrate` | empty |
| Healthcheck path | `/health` | empty |
| Serverless (sleeping) | off | off |
| Replicas | 1 | 1 |
| Public domain | Settings > Networking > Generate Domain | none |

`app.behind_proxy:railway` is important: Railway writes the visitor's address in
[another header](https://docs.railway.com/networking/public-networking/specs-and-limits) than Heroku. Never use one host's
name on the other. Then do the checks of sections 5 and 7. To stop paying, delete the project.

## 13. What was tested

- **Tested on a laptop:** `web` and `worker` with only the folders that go into the image, on a local test database: login,
  pages, photo upload, reading a drawn photo, chat, login limit (section 7), and which files are written; memory (Windows);
  updating the tables twice at the same time; starting on a database that a newer version updated; the demo data.
- **Not tested:** building the Docker image (Docker wasn't running), Heroku and Railway themselves, the bottle with
  `https://`, real photos of the printed drawer, restoring a database copy, and the demo data on Supabase.
