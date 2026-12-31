# Connect the bottle to the app

Same wiring as now: LEDs D33, D25, D26, D27 (slots 1-4), buzzer D23, camera D13 → 1 kΩ → IO13.
Two new buttons, no resistors: **CONFIRM** D19 → button → GND, **SNOOZE** D18 → button → GND. Use two legs in opposite
corners of each button.

The laptop, the phone and both boards must use the **same 2.4 GHz Wi-Fi**.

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

Each folder has a `settings_example.h`. Copy it to `settings.h` **in the same folder** and change your copy:

    copy firmware\bottle_main\settings_example.h firmware\bottle_main\settings.h
    copy firmware\bottle_camera\settings_example.h firmware\bottle_camera\settings.h

`settings.h` is ignored by git, so your Wi-Fi password and the bottle secret stay on your PC and are never
pushed. Never type real values into `settings_example.h`: that one is in the repository.

1. Find the laptop's address: run `ipconfig` and look for **IPv4 Address** under **Wireless LAN adapter Wi-Fi**.
2. Open `bottle_main.ino`, click the `settings.h` tab, and fill in the Wi-Fi name, Wi-Fi password, server address and
   bottle secret.
3. Do the same in `bottle_camera.ino`, with the **same values**.

If the laptop's address changes later, change it here and upload both codes again.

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
2. Press RST on the camera.
3. Open the Serial Monitor at 115200. It should say `Wi-Fi connected`.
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
added before the printed drawer. Run this once on the laptop, then open the page again:

    .venv\Scripts\python -m scripts.seed --devices 0 --printed-drawer MC-0001

## Step 8: a real dose

1. In the app, add a medicine to a slot with a time a few minutes from now.
2. The main ESP32 downloads it within 1 minute. At that time, the slot's LED and the buzzer turn on.
3. Take the pill, then press **CONFIRM** once (a short press on BOOT does the same).
   Not ready yet? Press **SNOOZE** while it beeps: it goes quiet and beeps again after the snooze minutes.
4. The app shows the dose as taken after about 10-20 seconds. This comes from pressing CONFIRM. The bottle has no sensor on
   the drawer. The camera only watches for now (`CAMERA_MODE=shadow`).

## No Wi-Fi or no power

- The pill times stay inside the ESP32 (`schedule.json`). Reminders work without Wi-Fi.
- What happened while offline is kept (`events.json`) and sent later.
- After a power cut **without Wi-Fi**, the ESP32 does not know the time, so it can't remind until the Wi-Fi is back.

## Problems

| Serial Monitor says | What to do |
|---|---|
| `No Wi-Fi` | Check the name and password. It must be 2.4 GHz |
| `Can't reach the server` | Is window 1 running? Is the laptop's address right? Allow Python in the Windows firewall |
| `The server refused the bottle` | The serial or the secret is wrong in `settings.h` |
| `button looks pressed all the time` | The wrong two legs are connected. Use two legs in opposite corners |
| `No photo: the camera is off` | Turn on the photo consent and the camera in **My Bottle** |

| App says | What to do |
|---|---|
| Serial number or pairing code is wrong | After 5 wrong tries the old code stops working. The bottle then prints a new one: look for `>>> Pairing code for the app` in the Serial Monitor of the bottle board |
| `The server can't read photos yet` | Do step 1.1 and start the server again |
| The photo is dark | In `bottle_camera/settings.h`, set `USE_LIGHT` to `true` and upload again |
