# Put the MediCue server online

Two programs run on **Railway**, and the database stays on **Supabase**:

| Program | What it does |
|---|---|
| `web` | answers the app and the bottle |
| `worker` | plans doses, finds missed doses, sends alerts, reads bottle photos |

Both are built from the same `Dockerfile`; only their start command is different. Railway needs **no bank card**. If you
have one, Heroku is the other way (section 12).

> **Online on Railway since 31 December 2026.** Its trial ends **30 January 2027 at the latest**. With the
> camera in use all the time, the free $5 end about **22 January** (section 1). Section 13 says what was tested.
> Prices and pages were read on 31 December 2026 and can change.

Words in `<...>` are for you to replace, without the `<` and `>`.

## 1. What it costs, and when to start

| | [Trial](https://docs.railway.com/pricing/free-plan) (new accounts) | [Free plan](https://docs.railway.com/pricing/free-plan) (after it) |
|---|---|---|
| Bank card | no | no |
| Money for running | $5 once | $5 every month, the rest is not kept |
| Ends | after **30 days**, or when the $5 is used | when the month's $5 is used; starts again next month |
| Memory for each program | 1 GB | 0.5 GB |
| Sleeps when nobody uses it | no | yes (section 6) |
| Choose the region | yes | no |

**When to start: two to three weeks before the discussion.** The 30 days begin when you create the account, not when you
deploy, so be ready to continue on the same day. That leaves time to fix problems, and the discussion is still inside the 30
days. Railway allows [one account for each person](https://docs.railway.com/access/accounts), so a second trial is not a
plan B.

**Are $5 enough for a month? Yes without the camera, about three weeks with it.** Railway takes
[$10 a month for 1 GB of memory and $20 for one processor](https://docs.railway.com/pricing/plans), by the minute:

| Both programs, running all month | Memory `web` + `worker` | A month |
|---|---|---|
| Nobody uses it | 93 + 68 MB | $1.60 |
| One bottle calls every minute | 95 + 69 MB | $1.65 |
| The same, after both have read photos and the chat was used | 149 + 117 MB | $2.67 |

Measured in Linux on a laptop with a local database, one to two minutes each. **On Railway they use more**, because it also
counts the files a program has read. The camera's libraries are big, and they count until the program starts again:

| On Railway, 1 January 2027 | `web` + `worker` | A day | $5 last |
|---|---|---|---|
| Pages and chat only, steady for 20 minutes | 187 + 148 MB | about $0.12 | over 40 days (the trial ends after 30) |
| After the Camera test page was opened and a photo was read | 353 + 308 MB | about $0.22 | about 22 days |

**So start both programs again after a day of camera tests**, then they are small again. Nothing is lost, and it takes about a
minute: `railway restart --service web --yes` and `railway restart --service worker --yes`. Look at the real number every
week: `railway usage`, or the Usage page in the browser. If it runs out before you are done, somebody must choose a paid plan. Building is free. Supabase stays on its free plan: $0.

## 2. Before you start

1. **Check that `main` is green** on GitHub (Actions). That run also builds the same image that Railway will build.
2. **Make a copy of the database.** With PostgreSQL 18 on the laptop, in PowerShell:

   ```powershell
   pg_dump --schema=public --format=custom --file=medicue-backup.dump "<database-address>"
   ```

   `<database-address>` is in Supabase under **Connect > Session pooler** (port **5432**). It contains the database password, and
   the file contains health data: don't share them, and don't put them in the project folder. The free Supabase plan has
   [no automatic backups](https://supabase.com/docs/guides/platform/backups).
3. **Make the photo bucket.** Supabase > **Storage** > **New bucket** > name `bottle-snapshots`, leave
   **Public bucket** off > **Create**.
4. **Get a clean copy of the code** in a new folder:

   ```powershell
   git clone -c core.autocrlf=false --branch main https://github.com/omar230105409/medicue.git G:\medicue-railway
   cd G:\medicue-railway
   ```

   Always send the code from this folder, not from the one you work in. Railway's command uploads **every file that
   `.gitignore` doesn't name**, also files you never committed. This folder only has what is on GitHub.
5. **Install [Railway's command](https://docs.railway.com/cli)** (needs [Node.js](https://nodejs.org)):

   ```powershell
   npm install -g "@railway/cli"
   railway --version
   ```

   If PowerShell says that running scripts is disabled, write `railway.cmd` instead of `railway` everywhere.

**Who needs which rights?** Nobody needs special rights on GitHub: your laptop sends the code straight to Railway. (Railway
can also deploy by itself after each push, but then the owner of the repository must allow Railway's GitHub App.)

## 3. Create the project

1. **Log in. This creates the account and starts the 30 days.**

   ```powershell
   railway login
   ```

   In the browser choose **GitHub**: Railway uses the GitHub account to check you.
2. The menu at the top left of the Railway page [shows your plan](https://docs.railway.com/pricing/faqs). If it says **Limited**
   trial, open [railway.com/verify](https://railway.com/verify) once. The check is automatic, and Railway doesn't answer
   requests about it. A Limited trial should be enough too: a Railway employee wrote in October 2026 that
   [ports 443, 5432 and 6543 are open](https://station.railway.com/questions/limited-trial-outbound-connectivity-b0b9dc11)
   there and on the Free plan, and we need only these. The official pages don't list the ports, so section 5 checks it.
3. Make the project and the two empty programs (Railway calls them *services*):

   ```powershell
   railway init --name medicue
   railway add --service web
   railway add --service worker
   ```

   If it asks for variables, leave that empty.
4. Open the project on [railway.com](https://railway.com), click each service and set this under **Settings**. Copy the commands exactly:

   | Setting | `web` | `worker` |
   |---|---|---|
   | Region | EU West (Amsterdam) | EU West (Amsterdam) |
   | Custom start command | `sh -c "exec uvicorn app.behind_proxy:railway --host 0.0.0.0 --port $PORT"` | `python -m app.worker` |
   | Pre-deploy command | `python -m scripts.migrate` | empty |
   | Healthcheck path | `/health` | empty |
   | Serverless | off | off |
   | Replicas | 1 | 1 |
   | Networking > Public Networking | **Generate Domain** | nothing |

   - Without `sh -c`, [`$PORT` isn't filled in](https://docs.railway.com/deployments/start-command) and `web` doesn't start.
   - `python -m scripts.migrate` updates the tables [before the new version starts](https://docs.railway.com/deployments/pre-deploy-command).
     If it fails, the old version keeps running. Our database is up to date (0013), so the first time it changes nothing.
   - Do this in the browser. New services [can't use a `railway.json` file](https://docs.railway.com/config-as-code) any more.

## 4. Enter the settings and send the code

1. **Not secret:** in `web` open **Variables > RAW Editor**, paste this, and do the same in `worker`:

   ```
   ENVIRONMENT=production
   CAMERA_MODE=shadow
   VISION_COUNTER=onnx
   VISION_MODEL_PATH=computer_vision/models/model.onnx
   STORAGE_BACKEND=supabase
   SNAPSHOT_BUCKET=bottle-snapshots
   PUSH_PROVIDER=fcm
   ```

   Keep `CAMERA_MODE=shadow`: the camera looks but never changes a dose. Without the Firebase file, use
   `PUSH_PROVIDER=log`: then no pushes are sent.
2. **The others, once for both services:** [**Project Settings > Shared Variables**](https://docs.railway.com/variables). Enter
   each name and value, then click **Share** and choose `web` and `worker`.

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

   **Enter secrets only in the browser.** A secret in a command stays in the history of PowerShell. Never put one in a file
   of the project, a chat or a screenshot, and don't run `railway variable list`: it prints them all.
   Don't set `PORT` (Railway does), `DEBUG` or `FORWARDED_ALLOW_IPS`.
3. Click **Deploy** at the top of the project. Railway only keeps settings that were [deployed](https://docs.railway.com/deployments/staged-changes).
4. **Send the code,** `web` first:

   ```powershell
   $env:RAILWAY_HTTP_TIMEOUT = "600"
   railway up --service web --ci
   railway up --service worker --ci
   ```

   The upload is about 23 MB each time. The first line gives a slow connection 10 minutes instead of 90 seconds. `--ci` stops
   when the image is built; after that, wait until both services are green in the browser.

**A new version later:** `git pull` in this folder, then the three lines above.

## 5. Check that it works

1. **Settings > Networking** of `web` shows the address, for example `web-production-1a2b.up.railway.app`. Below, that is
   `<address>`, without `https://`. Open `https://<address>/health` in a browser: `{"status":"ok"}`. This only proves
   that `web` runs, **not** that the database works.
2. **Database:** log in on `https://<address>/docs` or with the app (point 5). If that takes long and fails, look at the
   logs. If they say that the connection to the database timed out, Railway may block the port: see point 2 of section 3.
3. **Logs:** no error should come back again and again. `Ctrl+C` stops them.

   ```powershell
   railway logs --service web
   railway logs --service worker
   ```

   The worker must write "job push_notifications finished" every 5 seconds.
4. Do the login check in section 7.
5. **App:** build it with the new address and install that file on the phones:

   ```
   flutter build apk --release --dart-define=API_BASE_URL=https://<address>/api/v1
   ```

6. **Bottle:** upload the newest code from `firmware/`. Older code can't use the online server with the newest ESP32 package.
   In `settings.h` of **both** boards change only `SERVER` to `https://<address>` (no `:8000`, no `/` at the end). The serial
   and the secret stay the same if the bottle was already in the Supabase database. Secret lost? See step 3 in
   `firmware/START_HERE.md`.
   **Test this early, the boards have never been tried with `https://`.** The list "Test with the online server" in
   `firmware/START_HERE.md` takes 15 minutes and says what to do if it fails. After it:
   - Serial Monitor of the main board: "Server OK", and no "Can't reach the server".
   - The app shows the bottle as online, and a dose taken from the bottle appears.
   - A test photo (hold BOOT for 3 seconds) arrives on the Camera test page.
   - Both boards still work after an hour, and the buttons and the buzzer don't get stuck while data is sent.
7. **Chat:** ask one question, for example "What are the side effects of Concor?".
8. **Pushes:** in the app, Notifications page > menu > **Send test notification**. It must arrive on the phone. That one is sent
   by `web`; real alerts are sent by `worker`, so check one of them too, for example a missed dose.

**Always write `https://`, never `http://`.** Railway [redirects http to https](https://docs.railway.com/networking/public-networking/specs-and-limits),
but it turns a login or a message of the bottle into a different request, which fails, and the first request already
sent its password in the open.

What we know about the bottle and `https://` from reading the code: our code tells the ESP32 library **not to check who the
server is**, so a new certificate on Railway can't stop the bottle. The data is encrypted, but somebody who controls the
Wi-Fi could pretend to be our server. It also doesn't follow a redirect, so the address must be exactly right. Good enough
for a demo, not for real patients.

**Invented data for the demo.** Run it on the server, because it has the right settings there. The first time,
[`railway ssh`](https://docs.railway.com/cli/ssh) asks to register an SSH key (if you have none: `ssh-keygen -t ed25519`).

```powershell
railway ssh --service web -- python -m scripts.demo_data                  # which database would it use?
railway ssh --service web -- python -m scripts.demo_data --yes            # makes a demo patient, caregiver, bottle, two weeks of doses
railway ssh --service web -- python -m scripts.demo_data --yes --remove   # deletes them again
```

Without an SSH key: `railway run --service web -- python -m scripts.demo_data --yes` runs it on your laptop with Railway's
settings. This is how it was done on 31 December.

It prints the passwords once. Everything in it is invented, also the "checked by the camera" marks: **don't show them as
proof that the camera works.** On the Reports page choose "Last 30 days", because "This month" is short in early January.

If you run it on the laptop against the online database, it needs `DATABASE_URL`, `STORAGE_BACKEND`, `SUPABASE_URL`,
`SUPABASE_SERVICE_ROLE_KEY` and `SNAPSHOT_BUCKET` exactly as on Railway. With `STORAGE_BACKEND` on `local` it refuses to
remove a demo that has photos, because the photos would stay online for ever.

## 6. Railway's limits, and what they mean for us

| Limit | What it means for us |
|---|---|
| **The $5 are used up:** [everything stops](https://docs.railway.com/pricing/free-plan) until the next month (Free) or for good (Trial) | Look at `railway usage` once a week and on the day before the discussion |
| **The 30 days are over:** the services stop, also with money left | Choose **Free** on the [Plans page](https://railway.com/workspace/plans), then **Redeploy** both services. Check that the address is still the same. If not, the app and the bottle need the new one |
| **Memory:** 1 GB (Trial) or [0.5 GB (Free)](https://docs.railway.com/pricing/plans) for each program | Enough. The highest steady values on Railway were 353 MB for `web` and 323 MB for `worker` (1 January 2027) |
| **Sleeping, only on the Free plan:** after [5 to 10 minutes without sending anything](https://docs.railway.com/deployments/serverless). The next request wakes it; that first one can be slow or fail | `worker` never sleeps, it asks the database every 5 seconds. `web` stays awake while a bottle is on, because it answers it every minute. With no bottle and no phone it can sleep, and that saves money. So **open the app 10 minutes before you show it** |
| Free plan: [1 project, 3 services](https://docs.railway.com/pricing/free-plan), no choice of region | We have 1 project and 2 services. The server may move farther from the database and get slower |
| A crashed program is started again [at most 10 times](https://docs.railway.com/deployments/restart-policy) | Read the log, fix the reason, then **Restart** in the three-dot menu of the deployment |
| Files are lost at every restart | Photos must go to Supabase: `STORAGE_BACKEND=supabase`. Nothing else is written to disk |
| [No SMTP email](https://docs.railway.com/networking/outbound-networking) | Doesn't matter: our emails go through Brevo's web address |

**If the server hangs although both services are green,** restart both. One user
[reported in August](https://station.railway.com/questions/established-egress-tcp-connections-silen-7280cb38) that open
database connections went dead without an error, and a restart fixed it.

## 7. Login limit: can a visitor invent an address?

The server allows 5 logins a minute for each internet address. On Railway every request comes through Railway's own proxy,
so the server must read the visitor's address from a header. A visitor can send such headers too.

- Railway [writes the visitor's address in `X-Real-IP`](https://docs.railway.com/networking/public-networking/specs-and-limits).
  Its staff says that a value sent by the visitor is replaced.
- The start command `app.behind_proxy:railway` reads only that header. If it is missing, wrong or there twice, the login
  counts for one limit that all such logins share. The limit is never skipped.
- In spring 2026 the header sometimes held [the address of Railway's own network](https://station.railway.com/questions/which-header-should-i-rely-on-for-real-c-d78a6f96)
  instead of the visitor's. Staff called it a mistake and says now that the header is right. If it comes back, many visitors
  share one limit: safe, but annoying.
- Never use `:heroku` on Railway or `:railway` on Heroku. Tested on Railway on 31 December 2026: with invented addresses
  in both headers the sixth login still got `429`, and the log showed the real visitor's address.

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
  password" is good. "Too many attempts" means that all visitors share one limit. Tell the team.
- `401` six times: addresses can be invented. Tell the team before you show the address to anybody.

People on the same Wi-Fi often share one address, so **5 logins a minute can be all that the whole room gets.** Log in on
every phone before the discussion.

## 8. Turn it off after the discussion

- **Pause** (saves the $5): in each service **Deployments** > three dots of the active one > **Remove**. To start again:
  three dots > **Redeploy**, or send the code again (section 4).
- **Delete for ever:** project **Settings** > **Danger** > **Delete Project**. The data stays in Supabase.
- Without a card nothing can be charged. If you never turn it off, it stops when the $5 are used.

## 9. Go back to the version before

- **Within 24 hours:** in each service **Deployments** > three dots of the older one > **Rollback**. This brings back the
  program [**and its variables**](https://docs.railway.com/deployments/deployment-actions). Trial and Free keep old images
  [only 24 hours](https://docs.railway.com/pricing/plans).
- **Later:** send the older code again. `git log --oneline` shows the `<commit>`; `git switch main` brings you back.

  ```powershell
  git switch --detach <commit>
  railway up --service web --ci
  railway up --service worker --ci
  ```

- Always do both services. The database is **not** changed back: the older version still starts, but a part that needs an old
  table can fail. Do the checks of section 5 again.
- Only if data was damaged: restore the copy from section 2. **This deletes all tables and puts the old ones back**, so
  everything that was added since is lost. Ask someone before you do this, make a fresh copy first, and stop both programs
  (`railway down --service web`, `railway down --service worker`). Then, with PostgreSQL 18 on the laptop:

  ```powershell
  pg_restore --clean --if-exists --no-owner --dbname="<database-address>" medicue-backup.dump
  ```

  Errors about `schema public` and about `supabase_admin` are normal. Any other error is not: read it before you go on.
  Send both programs again afterwards. Tried on 1 January 2027 with a copy of the real database, on a local PostgreSQL 16.16,
  into an empty and into a damaged database: all 19 tables, their rows, links and row security came back. Not tried on
  Supabase itself. A local PostgreSQL that is too old (16.6) refuses the copy **after** deleting the tables.

## 10. If the internet drops or the server sleeps

| What happens | What you see |
|---|---|
| **Railway puts `web` to sleep** | Only on the Free plan, when no bottle and no phone uses it (section 6). The first request is slow or shows an error; tap "Try again" |
| **Railway stopped everything** | The $5 or the 30 days are over (section 6). `/health` doesn't answer |
| **The server restarts** | About 6 seconds on a laptop (Railway not measured). The app shows an error; tap "Try again" |
| **Supabase paused the database** | Free projects [pause after about 7 quiet days](https://supabase.com/docs/guides/platform/free-project-pausing). A daily GitHub job prevents that, but check on the day before. To wake it: Supabase dashboard > **Resume**, then wait a few minutes |
| **The server can't reach the database** | `/health` still says ok! A login fails after about 21 seconds (measured), but the app already gives up after 15 and shows its error |
| **The phone has no internet** | The app waits up to 15 seconds (chat: 60), then shows "Try again". It doesn't try again by itself, and it doesn't save a dose you tap for later. Reminders still ring: they are on the phone for the next 7 days |
| **The bottle has no Wi-Fi or server** | It rings from the saved pill times, keeps up to 200 events, also without power, and sends them later. The server accepts events up to 7 days old |
| **The camera board has no server** | It tries to send a photo 10 times, 5 seconds apart, then drops it. Photos aren't saved on the board |
| **Pushes** | Sent when the worker is back, but not if they are more than 60 minutes old |

**On the day of the discussion**

- The day before: `railway usage`. Is there money left, and are the 30 days not over tomorrow? Don't send new code any more.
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

## 12. With a card: Heroku

About **$1 a month**: two Basic dynos cost [$14](https://devcenter.heroku.com/articles/dyno-sizes), and the
[student offer](https://www.heroku.com/github-students/) pays $13 of it for 24 months. You must be 18 or older and have a credit or
debit card, which pays everything above that. It doesn't sleep and has no 30-day end. `heroku.yml` is ready.

1. Do section 2 (without Railway's command), ask for the student offer, and wait until the credit is visible under Account Settings > Billing.
2. Install the [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli), then in the clean folder:

   ```
   heroku login
   heroku create <app-name> --region eu --stack container
   ```

3. In the browser, your app > **Settings** > **Config Vars**: enter all the names of section 4, with the same values.
4. Send the code. It also updates the tables; if that fails, the new version doesn't start.

   ```
   git push heroku main
   heroku ps:scale web=1:basic worker=1:basic
   heroku logs --tail
   ```

5. `heroku info` shows the address. Do the checks of sections 5 and 7. For the demo data write `heroku run --` instead of
   `railway ssh --service web --`.

Good to know:

- Dynos [restart about once a day](https://devcenter.heroku.com/articles/dyno-restarts). Run `heroku restart` on the morning of the
  discussion, then the next one comes a day later.
- The limit is [512 MB for each dyno](https://devcenter.heroku.com/articles/dyno-memory-behavior). `R14` in the log means that it was passed.
- Heroku [doesn't send http to https](https://help.heroku.com/J2R1S4T8/can-heroku-force-an-application-to-use-ssl-tls), it answers
  both. Always write `https://`.
- Heroku puts the real address at the [right end of `X-Forwarded-For`](https://devcenter.heroku.com/articles/http-routing#heroku-headers);
  `heroku.yml` starts `app.behind_proxy:heroku`, which reads only that.
- Go back: `heroku releases`, then `heroku rollback v<number>`.
- **Turn it off, or the card pays:** `heroku ps:scale web=0 worker=0`. Delete for ever: Settings > **Delete app...**.

## 13. What was tested

- **Tested on a laptop:** `web` and `worker` with only the folders that go into the image, on a local test database: login,
  pages, photo upload, reading a drawn photo, chat, login limit (section 7), and which files are written; memory and
  processor use of both together in Linux (section 1); updating the tables twice at the same time; starting on a database
  that a newer version updated; the demo data.
- **Tested on GitHub:** the Docker image builds, and the parts of both programs load in it.
- **Tested online on Railway (31 December 2026):** both programs with the Supabase database, http to https, the login limit,
  the demo data, the pages of the demo patient, the chat in English and Arabic, and a simulated bottle over `https://`. Its
  drawn photo was stored privately, and its link doesn't open without the signature.
- **Tested on one Android phone over Wi-Fi with the online server:** login as the demo patient, the main pages, the chat, a test
  notification, the camera test page and marking the slots.
- **Not tested:** the real boards with `https://`, real photos of the printed drawer, emails and Google sign-in online, a
  phone on mobile data, restoring a database copy on Supabase itself (locally it works, section 9), and Heroku.
