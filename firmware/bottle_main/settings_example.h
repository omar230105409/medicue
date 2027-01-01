// COPY THIS FILE to settings.h in the same folder, then change the 5 lines there.
// settings.h is ignored by git, so your Wi-Fi password and bottle secret stay on your PC.
// Do not type real values into this file: it is in the repository and everyone would see them.

// Use the SAME values in both bottle_main/settings.h and bottle_camera/settings.h
#define WIFI_NAME      "YOUR_WIFI_NAME"            // 2.4 GHz Wi-Fi
#define WIFI_PASSWORD  "YOUR_WIFI_PASSWORD"
// The online server. https://, then only the name: no :8000, no / at the end. The team has the address
#define SERVER         "https://YOUR_ONLINE_ADDRESS"
// The laptop as server: http:// (no s), its IP address and :8000. Put // in front of the line above, remove it here
// #define SERVER      "http://YOUR_LAPTOP_IP:8000"
#define BOTTLE_SERIAL  "MC-0001"
#define BOTTLE_SECRET  "YOUR_BOTTLE_SECRET"        // START_HERE.md says how to get it

// Egypt time (with summer time). Only used for the quiet hours; the pill times come from the server.
#define TIME_ZONE      "EET-2EEST,M4.5.5/0,M10.5.4/24"
