# Connect the bottle to the app

Same wiring as now: LEDs D33, D25, D26, D27 (slots 1-4), buzzer D23, camera D13 → 1 kΩ → IO13.
Two new buttons, no resistors: **CONFIRM** D19 → button → GND, **SNOOZE** D18 → button → GND. Use two legs in opposite
corners of each button.

There are two ways to use the bottle. The code is the same, only `settings.h` is different:

- **Online server (normal):** the boards need a 2.4 GHz Wi-Fi with internet. Do steps 3, 4 and 5, then
  [Test with the online server](#test-with-the-online-server-15-minutes). Skip steps 1 and 2, and point 1
  of step 6: the phone uses the normal app.
- **Laptop as server (backup):** do all steps. The laptop, the phone and both boards must use the **same 2.4 GHz Wi-Fi**.

Run the server commands in the `medicue_backend` folder, in PowerShell:

    cd path\to\medicue_backend

## Step 1: prepare the server (one time)

1. Install the photo-reading packages:

       .venv\Scripts\python -m pip install -r requirements-vision.txt

2. Create the bottles:

       .venv\Scripts\python -m scripts.seed

   It prints a table. For **MC-0001**, copy the **pairing code** and the **device secret** now: they are shown only
   once. Lost them? Run this to get new ones:

       .venv\Scripts\python -m scripts.seed --reset-secret MC-0001 --reset-pairing MC-0001

## Step 2: start the server (every time)

Use two windows and keep both open.

Window 1, the server. If Windows asks about the firewall, allow it:

    .venv\Scripts\python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

Window 2, the worker. It counts the pills and marks missed doses:

    .venv\Scripts\python -m app.worker

## Step 3: make your own settings.h

**Is there already a `settings.h` in both folders?** Don't run the two commands below, they would delete your values without
asking. Keep a copy of both files outside the project, then change only the `SERVER` line (and the secret, if the other
server has a different one).

No `settings.h` yet: each folder has a `settings_example.h`. Copy it to `settings.h` **in the same folder** and change your
copy:

    copy firmware\bottle_main\settings_example.h firmware\bottle_main\settings.h
    copy firmware\bottle_camera\settings_example.h firmware\bottle_camera\settings.h

`settings.h` is ignored by git, so your Wi-Fi password and the bottle secret stay on your PC and are never
pushed. Never type real values into `settings_example.h`: that one is in the repository.

1. The server address, `SERVER`:
   - **Online:** `https://` and the name the team gave you. Nothing after it: no `:8000`, no `/`, no `/api/v1`.
   - **Laptop:** run `ipconfig` and look for **IPv4 Address** under **Wireless LAN adapter Wi-Fi**. Write
     `http://` (no s), that address and `:8000`.
2. Open `bottle_main.ino`, click the `settings.h` tab, and fill in the Wi-Fi name, Wi-Fi password, server address and
   bottle secret.
3. Do the same in `bottle_camera.ino`, with the **same values**.

The laptop and the online server can have a **different secret** for the same bottle. Use the secret of the server you
connect to:

- **Laptop:** step 1 prints it.
- **Online:** keep the secret you have if this bottle was already in the Supabase database. Is it lost? Somebody with access to
  our Railway project can make a new one (`docs/DEPLOY.md`, section 5, explains `railway ssh`):

      railway ssh --service web -- python -m scripts.seed --devices 0 --reset-secret MC-0001

  It is shown only once. **The old secret stops working at once**, so both boards need the new one and a new upload. If it says
  `No bottle with serial MC-0001`, the online server doesn't know this bottle yet. Then use `--devices 1` and no
  `--reset-secret`: it makes MC-0001 and prints its secret and pairing code.

If the address changes later, change it here and upload both codes again.

## Step 4: upload the camera code

1. Unplug the USB. Add the 4 upload wires:
   - EN → GND (both on the main ESP32)
   - TX0 → camera U0T
   - RX0 → camera U0R
   - Camera IO0 → GND (not GND/R)
2. Plug in the USB. Open `bottle_camera.ino`, board **AI Thinker ESP32-CAM**. Press RST on the camera, then Upload.
3. Unplug the USB and **remove all 4 wires**.

## Step 5: upload the main code

1. Plug in the USB. Open `bottle_main.ino`, board **ESP32 Dev Module**, then Upload.
   The library it needs, `Arduino_JSON`, is already on this laptop.
   Both sketches compile without warnings with the package **esp32 by Espressif** 3.3.12 and 4.0.0 (Boards Manager shows
   your version). Write down which one you use.
2. Press RST on the camera.
3. Open the Serial Monitor at 115200. It should say `Wi-Fi connected`, then `Server OK`.
4. The red LED on the camera should blink **slowly**. Fast means a camera, Wi-Fi or server problem.

## Step 6: the app

1. Start it with your laptop's address:

       cd frontend
       flutter run --dart-define=API_BASE_URL=http://YOUR_LAPTOP_IP:8000/api/v1

2. Log in as a patient. Open **My Bottle → Pair bottle**, and enter `MC-0001` and the pairing code.
3. Tap **Turn on photo consent**.

## Step 7: Camera test

1. Open **My Bottle → Camera test**.
2. **Hold BOOT for 3 seconds**, until the 4 LEDs turn on together, then let go.
3. The camera flash blinks once = photo sent. The photo appears in the app in a few seconds.

| Square | Meaning |
|---|---|
| Red, blue, orange, purple | Slot 1, 2, 3, 4 |
| Green | A pocket with a pill |
| White | An empty pocket |

Test photos never change your doses.

### Set the slot positions (once)

The printed drawer has no corner markers, so tell the app where the slots are:

1. Line the four slots with matte black card or foam, about 18 to 20 mm high. Do this before the photo.
2. Fix the camera so it can't move. All four slots must be in the photo and sharp. If the sides are cut off, the lens is
   too narrow: use a wide-angle one (about 120 degrees).
3. Take a test photo, then open **Set slot positions** on the Camera test page. Put the lines on the top edge of each slot.
4. Did the camera move? Do it again.

If the page says "The camera found 0 of the 4 corner markers" and has no **Set slot positions** button, the bottle was
added before the printed drawer. Run one of these once, then open the page again:

    # laptop as server
    .venv\Scripts\python -m scripts.seed --devices 0 --printed-drawer MC-0001
    # online server, by somebody with access to our Railway project
    railway ssh --service web -- python -m scripts.seed --devices 0 --printed-drawer MC-0001

## Step 8: a real dose

1. In the app, add a medicine to a slot with a time a few minutes from now.
2. The main ESP32 downloads it within 1 minute. At that time, the slot's LED and the buzzer turn on.
3. Take the pill, then press **CONFIRM** once (a short press on BOOT does the same).
   Not ready yet? Press **SNOOZE** while it beeps: it goes quiet and beeps again after the snooze minutes. Snooze in the app does the same within some seconds.
4. The app shows the dose as taken after about 10-20 seconds. This comes from pressing CONFIRM. The bottle has no sensor on
   the drawer. The camera only watches for now (`CAMERA_MODE=shadow`).

## Test with the online server (15 minutes)

**Nobody has tried this on real boards yet.** Both sketches compile, and the code was compared with the ESP32 library, but
only this test shows if it works. Do it early, and write down what you see.

Before you start: both boards have the new code with `SERVER` = `https://...`. The phone has the normal app, and the bottle
is paired with photo consent on. The USB cable is in the main board and the Serial Monitor is at 115200.

| # | Minutes | Do | You should see |
|---|---|---|---|
| 1 | 2 | Press EN (or RST) on the main board | `MediCue bottle 1.1.0`, `Server: https://... (online, https)`, `Wi-Fi connected`, `The clock is set` with the right time, `Server OK, it answered in ... ms`. **Write the ms down** |
| 2 | 1 | Look at the camera | The red LED blinks slowly |
| 3 | 1 | Open **My Bottle** in the app | **Online** next to the serial number |
| 4 | 2 | Open **Camera test**, hold BOOT until the 4 LEDs turn on | The flash blinks once, and the photo is in the app in less than a minute |
| 5 | 4 | Add a medicine with a time 3 minutes from now, and wait | LED and buzzer start. The beep stays regular: no long tone, no long gap |
| 6 | 1 | Press **SNOOZE** while it beeps | The beep stops at once. `snoozed` can come some seconds later, the board may be talking to the server |
| 7 | 1 | Press **CONFIRM** once, then wait. A second press while it sends is ignored | `CONFIRM pressed`, then `Sent ... events`. In the app the dose is taken after about 10-20 seconds |
| 8 | 2 | Turn the Wi-Fi off, press CONFIRM, wait 20 seconds, turn the Wi-Fi on | `Wi-Fi lost`, then `Wi-Fi connected` and `Sent ... events` by itself. No restart in between |

Later, leave both boards on for an hour. Nothing should restart (`MediCue bottle 1.1.0` must not appear again).

**If it fails:** look for the message in the table [Problems](#problems).

**To see the camera's messages** (nobody has tried this yet): the camera has no cable after step 4.

1. Unplug the USB. Connect the upload wires again, but **without** IO0 → GND. Plug in, open the Serial Monitor, press RST on
   the camera. You should see `MediCue camera`, then `Server OK ... Ready for photos`.
2. The main ESP32 is off now (EN → GND), so holding BOOT does nothing. To take a test photo, pull the camera wire off D13,
   **keep the 1 kΩ resistor in the line**, and touch its free end to **3V3** of the main ESP32 for about 2 seconds (never
   5V). Let go: the photo is taken then.
3. You should see `Test photo taken`, then `Photo sent to the server`, or the reason why not.
4. Unplug the USB, remove the upload wires and put the camera wire back on D13.

More help:

- **Is it the bottle or the server?** Open `https://<address>/health` on a phone in the **same Wi-Fi**. No
  `{"status":"ok"}`: it is the Wi-Fi or the server, not your code.
- **Is it the Wi-Fi?** University Wi-Fi often has a login page, and the boards can't fill that in. Try a phone hotspot
  (2.4 GHz).
- **The board restarts, or `https problem` comes again and again:** copy the last 20 lines of the Serial Monitor and send
  them to the team. Remove the Wi-Fi name and the server address first.
- **No time left:** use the laptop as server (`docs/DEPLOY.md`, section 11). It needs other values in `settings.h` and an
  upload to **both** boards, so try it once before the discussion.

### What changed in the code for `https://`

- The newest ESP32 package (4.0.0) refuses an `https://` address unless the code says how to check the server. The code now
  says: **don't check it**. The data is encrypted, but a person who controls the Wi-Fi could pretend to be our server. That
  is good enough for a demo with invented data, **not for real patients**.
- Why not check? Nobody could try the check on a real board yet, and if it goes wrong the bottle can't connect at all. To
  add it later, **replace** `tls.setInsecure()` with `tls.useBuiltinCACertBundle()` in `prepare()`. If both lines are there,
  package 3.3.12 stays on "don't check" without a message. Don't use a copy of today's certificate: the host changes it about
  every two months.
- Every message makes a new safe connection, so it takes longer than on the laptop. The buttons and the buzzer have their
  own task, so they keep working. The LEDs, a new reminder and the message after a button can come some seconds late,
  and up to about a minute late when the server doesn't answer (worked out from the time limits in the code, not measured).

## No Wi-Fi or no power

- The pill times stay inside the ESP32 (`schedule.json`). Reminders work without Wi-Fi.
- What happened while offline is kept (`events.json`) and sent later.
- After a power cut **without Wi-Fi**, the ESP32 does not know the time, so it can't remind until the Wi-Fi is back.

## Problems

| Serial Monitor says | What to do |
|---|---|
| `No Wi-Fi` | Check the name and password. It must be 2.4 GHz |
| `PROBLEM: SERVER in settings.h ...` | Read the line, it says what is wrong with the address. Change it and upload again |
| `Can't reach the server`, laptop | Is window 1 running? Is the laptop's address right? Allow Python in the Windows firewall |
| `Can't reach the server ... No connection: check the name` | First compare `SERVER` letter by letter with the real address. Is it right? Then the Wi-Fi has no internet, is very slow, or blocks it: try a phone hotspot |
| `https problem ...` | The safe connection failed. Press EN. If it comes again, send the line to the team |
| `The server sent us to another address` | `SERVER` has `http://`. The online server needs `https://` |
| `Nothing at this address (answer 404)` | The name in `SERVER` is wrong, or the server got a new address |
| `The server refused the bottle` | The serial or the secret is wrong in `settings.h`, or it is the secret of the other server |
| `The server is starting or has a problem` | Wait a minute. If it stays, the team must look at the server |
| `the time is not known yet` | No internet time and no answer from the server since power-on. Repair the connection first |
| `The clocks are more than 5 minutes apart` | The laptop's clock is wrong. Turn on automatic time in Windows, then press RST on the camera |
| `button looks pressed all the time` | The wrong two legs are connected. Use two legs in opposite corners |
| `No photo: the camera is off` | Turn on the photo consent and the camera in **My Bottle** |

| App says | What to do |
|---|---|
| Serial number or pairing code is wrong | After 5 wrong tries the old code stops working. The bottle then prints a new one: look for `>>> Pairing code for the app` in the Serial Monitor of the bottle board |
| `The server can't read photos yet` | Do step 1.1 and start the server again |
| The photo is dark | In `bottle_camera/settings.h`, set `USE_LIGHT` to `true` and upload again |
