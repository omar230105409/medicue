// COPY THIS FILE to settings.h in the same folder, then change the 5 lines there.
// settings.h is ignored by git, so your Wi-Fi password and bottle secret stay on your PC.
// Do not type real values into this file: it is in the repository and everyone would see them.

// Use the SAME values in both bottle_main/settings.h and bottle_camera/settings.h
#define WIFI_NAME      "YOUR_WIFI_NAME"            // 2.4 GHz Wi-Fi
#define WIFI_PASSWORD  "YOUR_WIFI_PASSWORD"
#define SERVER         "http://YOUR_LAPTOP_IP:8000"   // your laptop's IP address, then :8000
#define BOTTLE_SERIAL  "MC-0001"
#define BOTTLE_SECRET  "YOUR_BOTTLE_SECRET"        // START_HERE.md says how to get it

// Egypt time (with summer time). Only used for the quiet hours; the pill times come from the server.
#define TIME_ZONE      "EET-2EEST,M4.5.5/0,M10.5.4/24"
