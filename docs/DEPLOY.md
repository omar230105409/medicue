# Put the MediCue server online

Two programs run on **Railway**, and the database stays on **Supabase**:

| Program | What it does | Command |
|---|---|---|
| `api` | answers the app and the bottle | the one in the `Dockerfile` |
| `worker` | plans doses, finds missed doses, sends alerts, reads bottle photos | `python -m app.worker` |

Both use the same `Dockerfile`. Run **exactly one** of each.

> **Nobody has deployed this yet.** What was tested is at the end of this page. Do it a few days before the
> discussion, not on the day. Prices and buttons were read on 31 December 2026 and can change.

## 1. Cost

| Railway plan | Price | Good for us? |
|---|---|---|
| Trial | $5 once, lasts up to 30 days, 1 GB memory | yes, to try it and for a discussion inside the 30 days |
| Free | small monthly credit, 0.5 GB memory, services sleep | no |
| **Hobby** | **$5 a month, with $5 of use included** | **yes** |

Hobby charges for use above the $5: memory $10 per GB a month, CPU $20 per vCPU a month, traffic $0.05 per GB.

- Without the chat: 2 programs x about 0.25 GB = about $5 for memory, and less than $1 for CPU.
  **Expect about $6 a month.**
- With the chat: maybe **$11 a month**. This is a guess (0.5 GB more). Nobody has measured it.
- Supabase stays on its free plan: $0.

Sources: [plans](https://docs.railway.com/reference/pricing/plans),
[trial](https://docs.railway.com/reference/pricing/free-trial). Railway's
[usage limit](https://docs.railway.com/reference/usage-limits) can stop a surprise bill, but when it is reached
**everything goes offline**. Set an email alert too, and don't set the limit close to the real cost.

**Memory.** Measured on Windows, without the chat: `api` about 100 MB, `worker` about 80 MB, and each about
240 MB while it reads a photo. So 512 MB for each program is enough without the chat.

## 2. Before you start

1. **Decide which branch goes online** and check that its tests are green on GitHub. `main` is only an example here.
2. **Make a copy of the database.** The first deploy updates the tables of the real database, and the free
   Supabase plan has [no automatic backups](https://supabase.com/docs/guides/platform/backups). With PostgreSQL 18
   on the laptop, in PowerShell:

   ```powershell
   pg_dump --schema=public --format=custom --file=medicue-backup.dump "<address>"
   ```

   `<address>` is in Supabase under **Connect > Session pooler** (port **5432**). It contains the database
   password and the file contains health data: don't share them, and don't put them in the project folder.
3. **Make the photo bucket.** Supabase > **Storage** > **New bucket** > name `bottle-snapshots`, leave
   **Public bucket** off > **Create**.
4. Get the values of section 4 ready. Type them only into Railway. Never put them in a file in the
   repository, a chat or a screenshot.

## 3. Create the two services

1. Sign in on [railway.com](https://railway.com) with GitHub and choose the plan.
2. **New Project** > **Deploy from GitHub repo** > `omar230105409/medicue_backend`. If it isn't in the list, the
   owner of the repository must allow the Railway GitHub App for it.
3. The first deploy fails because the settings are missing. That is normal.
4. Click the service, open **Settings**, and set:

   | Setting | `api` |
   |---|---|
   | Name | `api` |
   | Branch | the branch from section 2 |
   | Region | EU West (closest to our database) |
   | Pre-deploy command | `python -m scripts.migrate` |
   | Healthcheck path | `/health` |
   | Serverless (sleeping) | **off** |
   | Replicas | 1 |
   | Start command | leave empty |

5. **Create** (or **New**) > **GitHub Repo** > the same repository again. This is the second service:

   | Setting | `worker` |
   |---|---|
   | Name | `worker` |
   | Branch, region | the same |
   | Start command | `python -m app.worker` |
   | Pre-deploy command, healthcheck | leave empty |
   | Serverless (sleeping) | **off** |
   | Replicas | **1** (two workers do the same work twice) |
   | Public domain | none |

6. Add the settings of section 4, then press **Deploy** (Railway waits for this after every change).
7. In `api`: **Settings > Networking > Public Networking > Generate Domain**. That is the server's address.

Only `api` updates the tables (the [pre-deploy command](https://docs.railway.com/deployments/pre-deploy-command)),
before the new version starts. If that fails, the old version keeps running. On the very first deploy, press
**Restart** on `worker` if it started before `api` was ready.

`.railway/railway.ts` holds the same setup as code, for people who use the Railway command line. You don't need it.
There is no `railway.json`, because Railway [stops using that file](https://docs.railway.com/reference/config-as-code)
on 1 January 2027.

## 4. Settings to enter by hand

Put them in **Project Settings > Shared Variables** and share them with both services, or in **Variables** of each
service. Use **Seal** (three-dot menu) on the secret ones: then nobody can read them again, not even you.

**Secret, in both services** (names only here, never write a value in this file):

| Name | Where it comes from |
|---|---|
| `DATABASE_URL` | Supabase > Connect > **Transaction pooler** (port **6543**). Start it with `postgresql+psycopg://` and end it with `?sslmode=require` |
| `JWT_SECRET` | make a new one: `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Changing it later logs everybody out |
| `SUPABASE_URL` | Supabase > Project Settings > API |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase > Project Settings > API keys. It opens everything: server only |
| `FCM_SERVICE_ACCOUNT_JSON` | the whole Firebase file as one value (`docs/PUSH.md`) |

**Secret, only in `api`:** `BREVO_API_KEY` (emails with the password code).

**Not secret, in both services:**

| Name | Value |
|---|---|
| `ENVIRONMENT` | `production` |
| `CAMERA_MODE` | `shadow` (the camera looks but never changes a dose; keep it) |
| `VISION_COUNTER` | `onnx` |
| `VISION_MODEL_PATH` | `computer_vision/models/model.onnx` |
| `STORAGE_BACKEND` | `supabase` (the two programs don't share a disk) |
| `SNAPSHOT_BUCKET` | `bottle-snapshots` |
| `PUSH_PROVIDER` | `fcm`, or `log` to send no pushes |

**Not secret, only in `api`:** `APP_MODULE` = `app.behind_proxy:app` (section 6), `EMAIL_FROM` (your checked Brevo
sender), `GOOGLE_CLIENT_IDS` (the same ID as in the app).

Don't set `PORT` (Railway does), `DEBUG` or `FORWARDED_ALLOW_IPS`.

**The chat** needs `requirements-chat.txt` in the branch; the image then installs it by itself. Without that file, or
with `CHAT_ENABLED=false`, only the chat answers "not available" and the rest works. There is no Ollama on
Railway, so ask the chat a few questions after the deploy. If `api` runs out of memory, set `CHAT_ENABLED` to `false`.

## 5. Check that it works

1. `https://<your-domain>/health` in a browser shows `{"status":"ok"}`. This only proves that `api` runs. It does
   **not** check the database.
2. Log in with the app (point 5) or on `https://<your-domain>/docs`. This checks the database.
3. Railway > `worker` > **Logs**: jobs run, and no error comes back again and again.
4. Do the address check in section 6.
5. **App:** build it with the new address, and install that file on the phones:

   ```
   flutter build apk --release --dart-define=API_BASE_URL=https://<your-domain>/api/v1
   ```

6. **Bottle:** change `SERVER` in `settings.h` of **both** boards to `https://<your-domain>` (no `:8000`, no `/` at
   the end) and upload both again. **The boards have never been tried with `https://`**, and the code doesn't check
   the server's certificate. Test this early. If it fails, use the laptop (section 9) for the bottle.
7. Close the drawer once and look for the photo in `worker`'s logs.

**Invented data for the demo:** run this on the laptop with `DATABASE_URL` set to the database you want to fill. It
shows the database's host first and does nothing without `--yes`:

```
python -m scripts.demo_data                  # which database would it use?
python -m scripts.demo_data --yes            # makes a demo patient, caregiver, bottle and two weeks of doses
python -m scripts.demo_data --yes --remove   # deletes them again
```

It prints the passwords once. Everything in it is invented, also the "checked by the camera" marks: **don't show them
as proof that the camera works.** On the Reports page choose "Last 30 days", because "This month" is short in early
January.

## 6. Login limit: can a visitor fake their address?

The server allows 5 logins a minute for each internet address. On Railway every request comes through Railway's own
proxy, so the server must read the visitor's address from a header.

**What we found.** The usual way (`FORWARDED_ALLOW_IPS=*`) is not safe. The installed uvicorn (0.38.0) then believes
the **first** address in `X-Forwarded-For`, and a visitor can send that one. On a running server, 6 wrong logins with
6 fake addresses were all let through when the proxy adds to the header.

**What we do.** `app/behind_proxy.py` reads only `X-Real-IP`. The same 6 logins now stop at number 6.

| | |
|---|---|
| Tested on the laptop | fake `X-Forwarded-For`; missing, repeated and wrong `X-Real-IP`: the limit always holds |
| Written in Railway's docs | `X-Real-IP` is [the client's address](https://docs.railway.com/networking/public-networking/specs-and-limits) |
| Only said by Railway staff in the forum | the proxy [replaces a header that a visitor sends](https://station.railway.com/questions/fastapi-uvicorn-trusted-proxy-configura-9c06fa12). They don't promise it for ever |
| One user reported a problem | the address of Railway's own network [instead of the visitor's](https://station.railway.com/questions/edge-cdn-layer-leaking-its-own-ip-as-cli-1ce29b05) |
| **Not checked** | the real Railway server |

**Check it after the deploy.** In PowerShell, with your domain:

```powershell
$api = "https://<your-domain>/api/v1"
foreach ($n in 1..6) {
  $fake = @{ "X-Forwarded-For" = "198.51.100.$n"; "X-Real-IP" = "198.51.100.$n" }
  try { Invoke-RestMethod "$api/auth/login" -Method Post -Headers $fake -ContentType "application/json" -Body '{"email":"nobody@example.com","password":"wrong"}' }
  catch { [int]$_.Exception.Response.StatusCode }
}
```

- `401` five times, then `429`: good. Now try a wrong password **at once** on a phone with mobile data.
  "Wrong email or password" is good. "Too many attempts" means that all visitors share one limit: safe, but annoying.
- `401` six times: addresses can be faked. Delete `APP_MODULE` and deploy. Then all visitors share one limit, which
  is safe. Tell the team.

People on the same Wi-Fi often share one address, so **5 logins a minute can be all that the whole room gets.** Log in
on every phone before the discussion.

## 7. Go back to the version before

1. Railway > the service > **Deployments** > the last good one > three-dot menu > **Rollback**. Do it for `api`
   **and** `worker`.
2. This brings back the program and its settings, [not the database](https://docs.railway.com/deployments/deployment-actions).
   The tables stay as the newer version left them. The older version still starts, but a part that needs an old
   table can fail, so do the checks of section 5 again.
3. Only if data was damaged: restore the copy from section 2 with `pg_restore`. Everything that was added since is
   then lost. Ask someone before you do this.

## 8. If the internet drops or the server sleeps

| What happens | What you see |
|---|---|
| **Railway puts a program to sleep** | Doesn't happen with Serverless off. With it on, [the first request is slow or fails](https://docs.railway.com/reference/app-sleeping) |
| **The server restarts** | About 4 seconds on a laptop (Railway not measured). The app shows an error; tap "Try again" |
| **Supabase paused the database** | Free projects [pause after about 7 quiet days](https://supabase.com/docs/guides/platform/free-project-pausing). A daily GitHub job prevents that, but check on the day before. To wake it: Supabase dashboard > **Resume**, then wait a few minutes |
| **The server can't reach the database** | `/health` still says ok! A login fails after about 21 seconds (measured), but the app already gives up after 15 and shows its error |
| **The phone has no internet** | The app waits up to 15 seconds (chat: 60), then shows "Try again". It doesn't try again by itself, and it doesn't save a dose you tap for later. Reminders still ring: they are on the phone for the next 7 days |
| **The bottle has no Wi-Fi or server** | It rings from the saved pill times, keeps up to 200 events, also without power, and sends them later. The server accepts events up to 7 days old |
| **The camera board has no server** | It tries to send a photo 10 times, 5 seconds apart, then drops it. Photos aren't saved on the board |
| **Pushes** | Sent when the worker is back, but not if they are more than 60 minutes old |

**On the day of the discussion**

- 30 minutes before: open `/health`, log in on every phone, open every page once.
- Bring a phone with mobile data as a second internet connection. The bottle only uses 2.4 GHz Wi-Fi.
- Have the laptop of section 9 running already, and keep a video or screenshots of the demo.

## 9. Backup: run it on the laptop

This needs no internet, only a Wi-Fi that the laptop, phone and bottle share (your own router or a phone hotspot;
university Wi-Fi often blocks this). **Try it at home first.** The laptop has its own empty database, not the one on
Supabase.

**With Docker** (build it at home; that needs internet). Put `JWT_SECRET` in `.env`, then:

```
docker compose up --build
docker compose run --rm api python -m scripts.demo_data --yes
```

**Without Docker**, with PostgreSQL on the laptop and its address as `DATABASE_URL`:

```
python -m scripts.migrate
uvicorn app.main:app --host 0.0.0.0 --port 8000     # window 1
python -m app.worker                                # window 2
python -m scripts.demo_data --yes                   # once
```

Then:

1. Find the laptop's address with `ipconfig` (IPv4, for example `192.168.1.20`). Let port 8000 through the Windows
   firewall on private networks.
2. On the phone's browser open `http://<laptop-address>:8000/health`.
3. The normal app only accepts `https://`. Install a **debug** build on one phone beforehand:
   `flutter build apk --debug --dart-define=API_BASE_URL=http://<laptop-address>:8000/api/v1`
4. For the bottle, set `SERVER` to `http://<laptop-address>:8000` and upload both boards again.

If the laptop's address changes, points 3 and 4 must be done again, so give it a fixed address in the router.
Without internet there are no pushes, no emails and no Google login. Log in with email and password.

## 10. What was tested

- **Tested on a laptop:** updating the tables twice at the same time; both programs with only the files that go into the
  image; login limits (section 6); starting on a database that a newer version updated; the demo data on a local
  test database; `docker-compose.yml` is valid.
- **Not tested:** building the Docker image (Docker wasn't running), Railway itself, the bottle with `https://`, the
  memory the chat needs, restoring a database copy, and the demo data on Supabase.
