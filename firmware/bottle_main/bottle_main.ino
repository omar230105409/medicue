/*
  MediCue bottle - code for the main ESP32
  Board in Arduino IDE : "ESP32 Dev Module"
  Library              : Arduino_JSON (by Arduino)
  First copy settings_example.h to settings.h, then change it (the second tab).

  Wiring: D33, D25, D26, D27 -> LED 1, 2, 3, 4     D23 -> buzzer transistor
          D13 -> 1k -> camera IO13                 no reed switch
          D19 -> CONFIRM button -> GND             D18 -> SNOOZE button -> GND
          (no resistors for the buttons; use two legs in opposite corners)

  CONFIRM button                  : "I took the pill and closed the drawer"
  SNOOZE button, while it beeps   : stop the beep, beep again after the snooze minutes (the LED stays on)
  BOOT button, short press        : the same as CONFIRM
  BOOT button, hold for 3 seconds : take a TEST photo for the app's Camera test page (no dose changes)

  The pill times are saved in schedule.json inside the ESP32, so they stay when the power is off.
  Events that could not be sent are saved in events.json and sent later.
*/

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <Arduino_JSON.h>
#include <vector>
#include <time.h>
#include <sys/time.h>
#include "settings.h"

const int LED_PINS[4] = {33, 25, 26, 27};   // slot 1, 2, 3, 4
#define BUZZER_PIN 23
#define CAMERA_PIN 13
#define BOOT_BUTTON 0
#define CONFIRM_BUTTON 19
#define SNOOZE_BUTTON 18

#define FIRMWARE_VERSION "1.1.0"   // 1.1.0: works with the online server (https)
#define API "/api/v1/device-api"

const int BEEP_SECONDS = 60;         // how long one reminder beeps
const int RINGING_CHECK_MS = 3000;   // while it beeps, ask the server this often: "Taken" in the app stops it
const int DUE_CHECK_MS = 10000;      // while only the LED is on
const int FAILED_CHECK_MS = 20000;   // the last try failed. One try can take up to about 20 seconds (usually much less), and the LEDs wait for it
const int RECHECK_SECONDS = 240;     // after CONFIRM: still not recorded by the server? remind again

struct Dose {
  String id;
  int slot;
  time_t at;             // when to take it
  time_t windowEnd;      // after this it is missed
  int pills;
  time_t answeredAt;     // when CONFIRM was pressed for it, 0 = not yet
  int reminders;         // how many times we beeped
  time_t lastReminder;
  bool ignoredSent;
  bool snoozed;          // SNOOZE was pressed: quiet until the next reminder
  time_t appSnooze;      // snoozed in the app until this time, 0 = not
};

struct Button {
  int pin;
  const char* name;
  uint32_t pressedAt;    // 0 = not pressed
  bool warned;
};

struct Event {
  String type;
  int slot;              // 0 = no slot (the drawer is for all slots)
  time_t at;
};

std::vector<Dose> doses;
std::vector<Event> events;       // not sent yet

bool buzzerOn = true;
int snoozeMinutes = 10;
int maxSnoozes = 3;
int quietStart = -1, quietEnd = -1;    // minutes after midnight, -1 = none
bool cameraActive = false;

String savedSchedule;            // what is in schedule.json now
time_t lastEventSent = 0;        // when the server last got our events
uint32_t fastRefreshUntil = 0;   // ask the server more often for a while after CONFIRM
String pairingCode;

// shared with the button and buzzer task
volatile bool beeping = false;
volatile bool shortPress = false;    // CONFIRM, or a short press on BOOT
volatile bool snoozePress = false;
volatile bool longPress = false;

// ------------------------------------------------------------------ time

bool timeKnown() { return time(nullptr) > 1700000000; }

// "2026-12-16T06:00:00Z" or "2026-12-16T08:00:00.123+02:00" -> seconds since 1970 (UTC). 0 = not a time
time_t parseTime(const char* text) {
  int y, mo, d, h, mi, s;
  if (!text || sscanf(text, "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &mi, &s) != 6) return 0;
  int yy = y - (mo <= 2);                    // days since 1970-01-01
  int era = yy / 400, yoe = yy - era * 400;
  int doy = (153 * (mo + (mo > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  int64_t days = (int64_t)era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468;
  int64_t seconds = days * 86400 + h * 3600 + mi * 60 + s;
  const char* zone = text + 19;
  while (*zone == '.' || (*zone >= '0' && *zone <= '9')) zone++;
  int zh = 0, zm = 0;
  if ((*zone == '+' || *zone == '-') && sscanf(zone + 1, "%d:%d", &zh, &zm) >= 1) {
    int offset = zh * 3600 + zm * 60;
    seconds += (*zone == '+') ? -offset : offset;
  }
  return (time_t)seconds;
}

String formatTime(time_t t) {              // -> "2026-12-16T06:00:00Z"
  struct tm tm;
  gmtime_r(&t, &tm);
  char text[24];
  strftime(text, sizeof(text), "%Y-%m-%dT%H:%M:%SZ", &tm);
  return String(text);
}

String localTime(time_t t) {               // for the Serial Monitor
  struct tm tm;
  localtime_r(&t, &tm);
  char text[24];
  strftime(text, sizeof(text), "%d/%m %H:%M:%S", &tm);
  return String(text);
}

int parseMinutes(const char* text) {       // "22:30:00" -> 1350
  int h, m;
  if (!text || sscanf(text, "%d:%d", &h, &m) != 2) return -1;
  return h * 60 + m;
}

bool quietNow() {
  if (quietStart < 0 || quietEnd < 0 || quietStart == quietEnd) return false;
  time_t now = time(nullptr);
  struct tm tm;
  localtime_r(&now, &tm);
  int m = tm.tm_hour * 60 + tm.tm_min;
  return quietStart < quietEnd ? (m >= quietStart && m < quietEnd) : (m >= quietStart || m < quietEnd);
}

// ------------------------------------------------------------------ files in the ESP32

String readFile(const char* path) {
  if (!LittleFS.exists(path)) return "";
  File f = LittleFS.open(path, "r");
  if (!f) return "";
  String text = f.readString();
  f.close();
  return text;
}

// write a new file, then swap it in: a power cut in the middle keeps the old one
bool writeFile(const char* path, const String& text) {
  File f = LittleFS.open("/new.tmp", "w");
  if (!f) return false;
  bool ok = f.print(text) == text.length();
  f.close();
  ok = ok && LittleFS.rename("/new.tmp", path);
  if (!ok) Serial.printf("PROBLEM: could not save %s\n", path);
  return ok;
}

void saveSchedule() {
  JSONVar root;
  root["buzzer"] = buzzerOn;
  root["snooze_min"] = snoozeMinutes;
  root["max_snoozes"] = maxSnoozes;
  root["quiet_start"] = quietStart;
  root["quiet_end"] = quietEnd;
  root["camera_active"] = cameraActive;
  JSONVar list = JSON.parse("[]");
  for (size_t i = 0; i < doses.size(); i++) {
    JSONVar d;
    d["dose_id"] = doses[i].id;
    d["slot_number"] = doses[i].slot;
    d["scheduled_at"] = formatTime(doses[i].at);
    d["window_end"] = formatTime(doses[i].windowEnd);
    d["pills"] = doses[i].pills;
    d["answered_at"] = doses[i].answeredAt ? formatTime(doses[i].answeredAt) : String("");
    list[(int)i] = d;
  }
  root["doses"] = list;
  String text = JSON.stringify(root);
  if (text == savedSchedule) return;             // no change: do not wear the memory
  if (writeFile("/schedule.json", text)) savedSchedule = text;
}

void loadSchedule() {
  String text = readFile("/schedule.json");
  if (text.length() == 0) return;
  JSONVar root = JSON.parse(text);
  if (JSON.typeof(root) != "object") return;
  buzzerOn = (bool)root["buzzer"];
  snoozeMinutes = (int)root["snooze_min"];
  maxSnoozes = (int)root["max_snoozes"];
  quietStart = (int)root["quiet_start"];
  quietEnd = (int)root["quiet_end"];
  cameraActive = (bool)root["camera_active"];
  JSONVar list = root["doses"];
  for (int i = 0; i < list.length(); i++) {
    Dose d = {};
    d.id = (const char*)list[i]["dose_id"];
    d.slot = (int)list[i]["slot_number"];
    d.at = parseTime((const char*)list[i]["scheduled_at"]);
    d.windowEnd = parseTime((const char*)list[i]["window_end"]);
    d.pills = (int)list[i]["pills"];
    d.answeredAt = parseTime((const char*)list[i]["answered_at"]);
    doses.push_back(d);
  }
  savedSchedule = text;
  Serial.printf("Loaded %d pill times from the ESP32 memory\n", (int)doses.size());
}

void saveEvents() {
  JSONVar list = JSON.parse("[]");
  for (size_t i = 0; i < events.size(); i++) {
    JSONVar e;
    e["type"] = events[i].type;
    e["slot"] = events[i].slot;
    e["at"] = formatTime(events[i].at);
    list[(int)i] = e;
  }
  writeFile("/events.json", JSON.stringify(list));
}

void loadEvents() {
  String text = readFile("/events.json");
  if (text.length() == 0) return;
  JSONVar list = JSON.parse(text);
  if (JSON.typeof(list) != "array") return;
  for (int i = 0; i < list.length(); i++) {
    Event e;
    e.type = (const char*)list[i]["type"];
    e.slot = (int)list[i]["slot"];
    e.at = parseTime((const char*)list[i]["at"]);
    events.push_back(e);
  }
  if (events.size()) Serial.printf("%d events are waiting to be sent\n", (int)events.size());
}

// ------------------------------------------------------------------ server

// SERVER without a "/" at the end: "https://host/" would ask for "//api/..." and the answer is 404
String serverAddress() {
  String address = SERVER;
  while (address.endsWith("/")) address.remove(address.length() - 1);
  return address;
}

bool onlineServer() { return String(SERVER).startsWith("https://"); }

// the usual mistakes in settings.h, shown once at the start
void checkSettings() {
  String address = serverAddress();
  int nameAt = address.indexOf("://") + 3;
  if (address.indexOf("YOUR_") >= 0) {
    Serial.println("PROBLEM: SERVER in settings.h is still the example. Write the real address there");
  } else if (!address.startsWith("https://") && !address.startsWith("http://")) {
    Serial.println("PROBLEM: SERVER in settings.h must start with https:// (online server) or http:// (laptop), in small letters");
  } else if (address.indexOf('/', nameAt) >= 0 || address.indexOf(' ') >= 0) {
    Serial.println("PROBLEM: SERVER in settings.h must end after the name: no /api/v1, no /docs, no spaces");
  } else if (onlineServer() && address.indexOf(':', nameAt) >= 0) {
    Serial.println("PROBLEM: SERVER in settings.h: the online server has no :8000 at the end");
  }
  Serial.printf("Server: %s (%s)\n", address.c_str(), onlineServer() ? "online, https" : "laptop, http");
}

// setInsecure: the data is encrypted, but we don't check WHO the server is. Without this line the newest ESP32 library
// (4.0.0) refuses every https:// address. Good enough for the demo, not for real patients: see START_HERE.md.
void prepare(WiFiClientSecure& tls) {
  tls.setInsecure();
  tls.setHandshakeTimeout(10);             // seconds. Without this it can wait 2 minutes
}

// says in simple words why a request failed. status < 0 = no answer at all
void explainProblem(int status, WiFiClientSecure& tls, uint32_t ms, const String& answer) {
  if (status < 0) {
    Serial.printf("Can't reach the server %s (%s, after %lu ms). ", serverAddress().c_str(),
                  HTTPClient::errorToString(status).c_str(), (unsigned long)ms);
    if (!onlineServer()) {
      Serial.println("Is it running with --host 0.0.0.0? Is the laptop's address right?");
      return;
    }
    char why[100] = "";
    int error = tls.lastError(why, sizeof(why));
    if (status != HTTPC_ERROR_CONNECTION_REFUSED) Serial.println("It connected, but the answer did not come. Trying again");
    // one text for both: with package 3.3.12 a name that does not exist gives -1 too, the same as no internet
    else if (error == 0 || error == -1) Serial.println("No connection: check the name in SERVER for typing mistakes, and that this Wi-Fi has internet");
    else Serial.printf("https problem %d %s, free memory %u\n", error, why, (unsigned)ESP.getFreeHeap());
  } else if (status == 401) {
    Serial.println("The server refused the bottle: check BOTTLE_SERIAL and BOTTLE_SECRET in settings.h. "
                   "The laptop and the online server can have different secrets");
  } else if (status >= 300 && status < 400) {
    Serial.printf("The server sent us to another address (answer %d). The online server needs https://, not http://\n", status);
  } else if (status == 404) {
    Serial.println("Nothing at this address (answer 404). Check the name in SERVER in settings.h");
  } else {
    Serial.printf("Server answer %d: %s\n", status, answer.substring(0, 300).c_str());
    if (status >= 502) Serial.println("The server is starting or has a problem. Trying again");
  }
}

// returns the HTTP status, or a negative number when the server can't be reached
int request(const char* method, const String& path, const String& body, String& answer) {
  if (WiFi.status() != WL_CONNECTED) return -1;
  static bool serverOk = false;
  WiFiClient plain;                        // for http://, the laptop
  WiFiClientSecure tls;                    // for https://, the online server
  prepare(tls);
  HTTPClient http;
  http.setConnectTimeout(4000);
  http.setTimeout(6000);
  http.setReuse(false);                    // the server closes the connection after its answer
  if (!http.begin(onlineServer() ? tls : plain, serverAddress() + API + path)) {
    checkSettings();                       // no http:// or https:// in front
    return -1;
  }
  http.addHeader("X-Device-Serial", BOTTLE_SERIAL);
  http.addHeader("X-Device-Secret", BOTTLE_SECRET);
  if (body.length()) http.addHeader("Content-Type", "application/json");
  uint32_t started = millis();
  int status = http.sendRequest(method, body);
  // 204 = "done, no text". Waiting for the text would hold loop() until the server hangs up (up to a minute)
  answer = status > 0 && status != 204 ? http.getString() : String("");
  uint32_t ms = millis() - started;
  http.end();
  bool ok = status >= 200 && status < 300;
  if (!ok) explainProblem(status, tls, ms, answer);
  else if (!serverOk) Serial.printf("Server OK, it answered in %lu ms\n", (unsigned long)ms);
  serverOk = ok;
  return status;
}

void addEvent(const char* type, int slot, time_t at) {
  if (events.size() >= 200) events.erase(events.begin());   // very long offline: forget the oldest
  events.push_back({String(type), slot, at});
  saveEvents();
}

bool sendEvents() {
  while (!events.empty()) {
    size_t count = events.size() < 100 ? events.size() : 100;   // the server takes 100 at a time
    JSONVar list = JSON.parse("[]");
    for (size_t i = 0; i < count; i++) {
      JSONVar e;
      e["type"] = events[i].type;
      if (events[i].slot > 0) e["slot_number"] = events[i].slot;
      e["occurred_at"] = formatTime(events[i].at);
      list[(int)i] = e;
    }
    JSONVar root;
    root["events"] = list;
    String answer;
    int status = request("POST", "/events", JSON.stringify(root), answer);
    if (status != 200 && status != 422) return false;    // 422 = will never be accepted: drop them
    events.erase(events.begin(), events.begin() + count);
    saveEvents();
    lastEventSent = time(nullptr);
    Serial.printf("Sent %d events to the server\n", (int)count);
    if (answer.indexOf("\"reason\"") >= 0) Serial.printf("NOTE: the server did not take all of them: %s\n", answer.c_str());
  }
  return true;
}

void sendPairingCode() {
  char code[8];
  snprintf(code, sizeof(code), "%06u", (unsigned)(esp_random() % 1000000));
  String answer;
  if (request("POST", "/pairing-code", String("{\"pairing_code\":\"") + code + "\"}", answer) == 204) {
    pairingCode = code;
  }
}

const Dose* findDose(const String& id) {
  for (const auto& d : doses) if (d.id == id) return &d;
  return nullptr;
}

bool downloadSchedule() {
  String answer;
  if (request("GET", "/schedule", "", answer) != 200) return false;
  JSONVar root = JSON.parse(answer);
  if (JSON.typeof(root) != "object" || JSON.typeof(root["doses"]) != "array") {
    Serial.println("PROBLEM: could not understand the server's answer");
    return false;
  }

  if (!timeKnown()) {                               // no internet time: use the server's clock
    time_t t = parseTime((const char*)root["server_time"]);
    if (t) {
      struct timeval tv = {t, 0};
      settimeofday(&tv, nullptr);
    }
  }

  JSONVar s = root["settings"];
  buzzerOn = (bool)s["buzzer"];
  snoozeMinutes = max(1, (int)s["snooze_min"]);
  maxSnoozes = (int)s["max_snoozes"];
  bool quiet = JSON.typeof(s["quiet_hours_start"]) == "string" && JSON.typeof(s["quiet_hours_end"]) == "string";
  quietStart = quiet ? parseMinutes((const char*)s["quiet_hours_start"]) : -1;
  quietEnd = quiet ? parseMinutes((const char*)s["quiet_hours_end"]) : -1;
  cameraActive = (bool)root["camera_active"];

  time_t now = time(nullptr);
  std::vector<Dose> fresh;
  JSONVar list = root["doses"];
  for (int i = 0; i < list.length(); i++) {
    Dose d = {};
    d.id = (const char*)list[i]["dose_id"];
    const Dose* old = findDose(d.id);
    if (old) d = *old;                              // keep what we know about its reminders
    d.slot = (int)list[i]["slot_number"];
    d.at = parseTime((const char*)list[i]["scheduled_at"]);
    d.windowEnd = parseTime((const char*)list[i]["window_end"]);
    d.pills = (int)list[i]["pills"];
    // CONFIRM was pressed, the server knows it, and some minutes later the dose is still not recorded:
    // the camera saw that no pill was taken, so remind again
    time_t known = max(d.answeredAt, lastEventSent);
    if (d.answeredAt && events.empty() && now - known > RECHECK_SECONDS) {
      Serial.printf("Slot %d: the pill is still there. Reminding again\n", d.slot);
      d.answeredAt = 0;
      d.reminders = 0;
      d.lastReminder = 0;
      d.ignoredSent = false;
    }
    // snoozed in the app: stop the beep, and remind again at the time the app says (the LED stays on)
    time_t until = JSON.typeof(list[i]["snoozed_until"]) == "string" ? parseTime((const char*)list[i]["snoozed_until"]) : 0;
    if (until != d.appSnooze) {
      d.appSnooze = until;
      if (until > now) {
        d.snoozed = true;
        d.lastReminder = until - snoozeMinutes * 60;
        Serial.printf("Slot %d: snoozed in the app until %s\n", d.slot, localTime(until).c_str());
      }
    }
    fresh.push_back(d);
  }
  for (const auto& d : doses) {
    bool still = false;
    for (const auto& f : fresh) still = still || f.id == d.id;
    if (!still && d.at <= now) Serial.printf("Slot %d: this dose is closed on the server\n", d.slot);
  }
  if (fresh.size() != doses.size()) {
    Serial.printf("%d pill times in the next 24 hours\n", (int)fresh.size());
    for (const auto& d : fresh) {
      Serial.printf("   slot %d at %s, %d pill(s)\n", d.slot, localTime(d.at).c_str(), d.pills);
    }
  }
  doses = fresh;
  saveSchedule();

  if ((bool)root["pairing_code_needed"]) sendPairingCode();
  if (pairingCode.length()) {
    if (cameraActive || !doses.empty()) pairingCode = "";      // it is paired
    else Serial.printf(">>> Pairing code for the app: %s   (serial %s)\n", pairingCode.c_str(), BOTTLE_SERIAL);
  }
  return true;
}

// ------------------------------------------------------------------ button, buzzer, camera

// true once, when the button is let go. So a button with the wrong legs connected (always "pressed") does nothing
bool released(Button& b, uint32_t now) {
  if (digitalRead(b.pin) == LOW) {
    if (!b.pressedAt) b.pressedAt = now ? now : 1;
    if (!b.warned && now - b.pressedAt >= 10000) {
      b.warned = true;
      Serial.println(String("PROBLEM: the ") + b.name + " button looks pressed all the time. Use two legs in opposite corners");
    }
    return false;
  }
  bool pressed = b.pressedAt && now - b.pressedAt >= 40;   // shorter = the contact bouncing
  b.pressedAt = 0;
  b.warned = false;
  return pressed;
}

// runs beside loop(), so a press is never missed and the beep continues while we talk to the server
void buttonAndBuzzerTask(void*) {
  uint32_t pressedAt = 0;
  bool longDone = false;
  Button confirm = {CONFIRM_BUTTON, "CONFIRM", 0, false};
  Button snooze = {SNOOZE_BUTTON, "SNOOZE", 0, false};
  for (;;) {
    uint32_t now = millis();
    if (digitalRead(BOOT_BUTTON) == LOW) {
      if (!pressedAt) { pressedAt = now ? now : 1; longDone = false; }
      if (!longDone && now - pressedAt >= 3000) { longDone = true; longPress = true; }
    } else {
      if (pressedAt && !longDone && now - pressedAt >= 40) { shortPress = true; beeping = false; }
      pressedAt = 0;
    }
    if (released(confirm, now)) { shortPress = true; beeping = false; }
    if (released(snooze, now) && beeping) { snoozePress = true; beeping = false; }
    uint32_t phase = now % 1000;                   // 2 short beeps every second
    digitalWrite(BUZZER_PIN, beeping && !shortPress && !snoozePress && (phase < 120 || (phase >= 240 && phase < 360)) ? HIGH : LOW);
    delay(10);
  }
}

// short pulse = the drawer closed, long pulse = test photo
void askCamera(bool test) {
  digitalWrite(CAMERA_PIN, HIGH);
  delay(test ? 1000 : 300);
  digitalWrite(CAMERA_PIN, LOW);
}

bool isDue(const Dose& d, time_t now) { return d.at <= now && now < d.windowEnd && d.answeredAt == 0; }

void pillTaken() {
  if (!timeKnown()) {
    Serial.println("CONFIRM pressed, but the time is not known yet (no internet and no server since power-on). Not recorded");
    return;
  }
  time_t now = time(nullptr);
  Serial.printf("CONFIRM pressed at %s: drawer opened and closed\n", localTime(now).c_str());
  addEvent("drawer_opened", 0, now - 5);           // it was opened a moment before CONFIRM was pressed
  addEvent("drawer_closed", 0, now);
  for (auto& d : doses) if (isDue(d, now)) d.answeredAt = now;
  saveSchedule();
  for (int i = 0; i < 4; i++) digitalWrite(LED_PINS[i], LOW);
  sendEvents();
  if (cameraActive) askCamera(false);
  else Serial.println("No photo: the camera is off in the server or in the app");
  fastRefreshUntil = millis() + 180000;
}

void snoozeAlarm() {
  time_t now = time(nullptr);
  for (auto& d : doses) {
    if (!isDue(d, now) || d.reminders == 0 || d.ignoredSent) continue;
    d.snoozed = true;
    d.lastReminder = now;                          // the next reminder is snoozeMinutes from now
    if (d.reminders <= maxSnoozes) Serial.printf("Slot %d: snoozed for %d minutes\n", d.slot, snoozeMinutes);
    else Serial.printf("Slot %d: snoozed. That was the last reminder\n", d.slot);
  }
}

bool anyDue() {
  if (!timeKnown()) return false;
  time_t now = time(nullptr);
  for (const auto& d : doses) if (isDue(d, now)) return true;
  return false;
}

void remind() {
  bool led[4] = {false, false, false, false};
  bool beep = false;
  if (timeKnown()) {
    time_t now = time(nullptr);
    for (auto& d : doses) {
      if (!isDue(d, now)) continue;
      if (d.slot >= 1 && d.slot <= 4) led[d.slot - 1] = true;
      bool next = d.reminders == 0 ? now >= d.appSnooze : now - d.lastReminder >= snoozeMinutes * 60;
      if (next && d.reminders <= maxSnoozes) {          // the first time, then maxSnoozes more
        d.reminders++;
        d.lastReminder = now;
        d.snoozed = false;
        Serial.printf("Slot %d: time to take %d pill(s), reminder %d\n", d.slot, d.pills, d.reminders);
        if (d.reminders == 1) addEvent("reminder_started", d.slot, now);
      } else if (next && !d.ignoredSent) {
        d.ignoredSent = true;
        Serial.printf("Slot %d: nobody answered\n", d.slot);
        addEvent("reminder_ignored", d.slot, now);
      }
      if (!d.ignoredSent && !d.snoozed && now - d.lastReminder < BEEP_SECONDS) beep = true;
    }
  }
  beeping = beep && buzzerOn && !quietNow() && !shortPress && !snoozePress;
  for (int i = 0; i < 4; i++) digitalWrite(LED_PINS[i], led[i] ? HIGH : LOW);
}

// ------------------------------------------------------------------ start and loop

void setup() {
  pinMode(CAMERA_PIN, OUTPUT);  digitalWrite(CAMERA_PIN, LOW);
  pinMode(BUZZER_PIN, OUTPUT);  digitalWrite(BUZZER_PIN, LOW);
  for (int i = 0; i < 4; i++) { pinMode(LED_PINS[i], OUTPUT); digitalWrite(LED_PINS[i], LOW); }
  pinMode(BOOT_BUTTON, INPUT_PULLUP);
  pinMode(CONFIRM_BUTTON, INPUT_PULLUP);
  pinMode(SNOOZE_BUTTON, INPUT_PULLUP);
  Serial.begin(115200);
  delay(500);
  Serial.println("\n\nMediCue bottle " FIRMWARE_VERSION);
  checkSettings();

  if (!LittleFS.begin(true)) Serial.println("PROBLEM: the ESP32 memory for files did not open");
  loadSchedule();
  loadEvents();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  configTzTime(TIME_ZONE, "pool.ntp.org", "time.google.com");
  Serial.printf("Connecting to the Wi-Fi %s ...\n", WIFI_NAME);

  xTaskCreate(buttonAndBuzzerTask, "button", 4096, nullptr, 2, nullptr);
}

void loop() {
  static bool wasOnline = false, clockShown = false, reached = true;
  static uint32_t nextSchedule = 0, lastSchedule = 0, nextHeartbeat = 0, nextEvents = 0, nextWifiNote = 15000;
  uint32_t ms = millis();

  bool online = WiFi.status() == WL_CONNECTED;
  if (online != wasOnline) {
    wasOnline = online;
    if (online) {
      Serial.printf("Wi-Fi connected, my address is %s\n", WiFi.localIP().toString().c_str());
      nextSchedule = nextHeartbeat = nextEvents = ms;
    } else {
      Serial.println("Wi-Fi lost. Reminders continue from the saved pill times");
    }
  }
  if (!online && (int32_t)(ms - nextWifiNote) >= 0) {
    Serial.println("No Wi-Fi. Check the name and password in settings.h (it must be 2.4 GHz)");
    nextWifiNote = ms + 30000;
    WiFi.reconnect();
  }

  if (!clockShown && timeKnown()) {
    clockShown = true;
    Serial.printf("The clock is set: %s\n", localTime(time(nullptr)).c_str());
  }

  if (shortPress) {
    pillTaken();
    shortPress = false;              // only now: a second press while we send is an impatient one, not a new opening
    nextSchedule = millis() + 10000;
  }
  if (snoozePress) {
    snoozeAlarm();
    snoozePress = false;
  }
  if (longPress) {
    longPress = false;
    Serial.println("BOOT held: the camera takes a TEST photo. Open Camera test in the app");
    for (int i = 0; i < 4; i++) digitalWrite(LED_PINS[i], HIGH);
    askCamera(true);
  }
  remind();

  if (online) {
    ms = millis();
    if (!events.empty() && (int32_t)(ms - nextEvents) >= 0) {
      nextEvents = ms + 30000;
      sendEvents();
    }
    // Taken or skipped in the app: the server drops the dose, so the next download stops the alarm
    int wait = !reached ? FAILED_CHECK_MS : beeping ? RINGING_CHECK_MS : DUE_CHECK_MS;
    bool checkAlarm = anyDue() && millis() - lastSchedule >= (uint32_t)wait;
    if (checkAlarm || (int32_t)(ms - nextSchedule) >= 0) {
      reached = downloadSchedule();
      lastSchedule = millis();
      nextSchedule = millis() + ((int32_t)(fastRefreshUntil - millis()) > 0 ? 10000 : 60000);
    }
    if ((int32_t)(ms - nextHeartbeat) >= 0) {
      nextHeartbeat = ms + 300000;
      String answer;
      request("POST", "/heartbeat", "{\"firmware_version\":\"" FIRMWARE_VERSION "\"}", answer);
    }
  }
  delay(20);
}
