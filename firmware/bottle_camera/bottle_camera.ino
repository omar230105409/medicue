/*
  MediCue bottle - code for the ESP32-CAM
  Board in Arduino IDE : "AI Thinker ESP32-CAM"
  First copy settings_example.h to settings.h, then change it (the second tab).

  Waits for a pulse from the main ESP32 (D13 -> 1k -> IO13), takes one photo of all 4 slots and sends it
  to the MediCue server.
    short pulse = the drawer closed: the server counts the pills for the dose
    long pulse  = test photo for the app's Camera test page: no dose changes

  White flash after a photo  :  1 blink = photo sent,  3 blinks = problem (see the Serial Monitor)
  Small red LED on the back  :  slow blink = ready,  fast blink = camera, Wi-Fi or server problem
*/

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <time.h>
#include <sys/time.h>
#include "esp_camera.h"
#include "settings.h"

#define TRIGGER_PIN 13   // <- main ESP32 D13, through the 1k resistor
#define RED_LED 33       // on the back of the board, ON when LOW
#define FLASH_LED 4      // big white LED
#define API "/api/v1/device-api"
#define MAX_PHOTO 250000 // the server refuses bigger photos
#define BOUNDARY "medicuephoto7d91"

bool cameraOk = false;
esp_err_t cameraError = ESP_OK;

// the request that is being sent: the photo with its time and number
uint8_t* body = nullptr;
size_t bodySize = 0;
int triesLeft = 0;
uint32_t nextTry = 0;

volatile int pulse = 0;        // 0 = none, 1 = drawer closed, 2 = test photo

// ------------------------------------------------------------------ time

bool timeKnown() { return time(nullptr) > 1700000000; }

// "2026-12-16T06:00:00Z" or "...+02:00" -> seconds since 1970 (UTC). 0 = not a time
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

// ------------------------------------------------------------------ camera

bool startCamera() {
  camera_config_t c = {};
  // these pins are fixed inside the AI Thinker board
  c.pin_pwdn = 32;  c.pin_reset = -1;  c.pin_xclk = 0;
  c.pin_sccb_sda = 26;  c.pin_sccb_scl = 27;
  c.pin_d0 = 5;   c.pin_d1 = 18;  c.pin_d2 = 19;  c.pin_d3 = 21;
  c.pin_d4 = 36;  c.pin_d5 = 39;  c.pin_d6 = 34;  c.pin_d7 = 35;
  c.pin_vsync = 25;  c.pin_href = 23;  c.pin_pclk = 22;
  c.ledc_channel = LEDC_CHANNEL_0;
  c.ledc_timer = LEDC_TIMER_0;
  c.xclk_freq_hz = 20000000;
  c.pixel_format = PIXFORMAT_JPEG;
  c.jpeg_quality = 12;                     // smaller number = better photo
  c.fb_count = 1;
  c.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  if (psramFound()) {
    c.frame_size = FRAMESIZE_XGA;          // 1024 x 768
    c.fb_location = CAMERA_FB_IN_PSRAM;
  } else {
    c.frame_size = FRAMESIZE_VGA;          // 640 x 480, for boards without extra memory
    c.fb_location = CAMERA_FB_IN_DRAM;
  }
  cameraError = esp_camera_init(&c);
  if (cameraError != ESP_OK) {
    Serial.printf("CAMERA FAILED (error 0x%x). Unplug the USB, push the camera ribbon cable in and close its latch\n",
                  (unsigned)cameraError);
  }
  return cameraError == ESP_OK;
}

camera_fb_t* freshPhoto() {
  for (int i = 0; i < 2; i++) {            // the first picture can be old: throw it away
    camera_fb_t* old = esp_camera_fb_get();
    if (old) esp_camera_fb_return(old);
  }
  return esp_camera_fb_get();
}

void addField(String& text, const char* name, const String& value) {
  text += String("--" BOUNDARY "\r\nContent-Disposition: form-data; name=\"") + name + "\"\r\n\r\n" + value + "\r\n";
}

// puts the photo and its details in `body`, ready to send
bool takePhoto(bool test) {
  if (!cameraOk) cameraOk = startCamera();         // try again, the cable may be fixed now
  if (!cameraOk) return false;
  if (!timeKnown()) {
    Serial.println("The time is not known yet. Check the Wi-Fi and the server, then try again");
    return false;
  }
  if (USE_LIGHT) { digitalWrite(FLASH_LED, HIGH); delay(400); }
  camera_fb_t* fb = freshPhoto();
  if (fb && fb->len > MAX_PHOTO) {                 // too big for the server: use a lower quality
    esp_camera_fb_return(fb);
    sensor_t* sensor = esp_camera_sensor_get();
    sensor->set_quality(sensor, 25);
    fb = freshPhoto();
    sensor->set_quality(sensor, 12);
  }
  time_t takenAt = time(nullptr);
  digitalWrite(FLASH_LED, LOW);
  if (!fb) {
    Serial.println("The camera gave no picture. Press RST on the camera and try again");
    return false;
  }

  char number[40];
  snprintf(number, sizeof(number), "cam-%lu-%08x", (unsigned long)takenAt, (unsigned)esp_random());
  String head;
  addField(head, "capture_id", number);
  addField(head, "captured_at", formatTime(takenAt));
  addField(head, "trigger", test ? "data_collection" : "drawer_closed");
  head += "--" BOUNDARY "\r\nContent-Disposition: form-data; name=\"image\"; filename=\"photo.jpg\"\r\n"
          "Content-Type: image/jpeg\r\n\r\n";
  String tail = "\r\n--" BOUNDARY "--\r\n";

  free(body);
  bodySize = head.length() + fb->len + tail.length();
  body = (uint8_t*)(psramFound() ? ps_malloc(bodySize) : malloc(bodySize));
  if (body) {
    memcpy(body, head.c_str(), head.length());
    memcpy(body + head.length(), fb->buf, fb->len);
    memcpy(body + head.length() + fb->len, tail.c_str(), tail.length());
    Serial.printf("%s photo taken, %u bytes\n", test ? "Test" : "Drawer", (unsigned)fb->len);
  } else {
    Serial.println("Not enough memory for the photo");
  }
  esp_camera_fb_return(fb);
  return body != nullptr;
}

void flash(int times) {
  for (int i = 0; i < times; i++) {
    digitalWrite(FLASH_LED, HIGH);  delay(60);
    digitalWrite(FLASH_LED, LOW);   delay(200);
  }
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

void addBottle(HTTPClient& http) {
  http.setConnectTimeout(4000);
  http.setTimeout(10000);
  http.setReuse(false);                    // the server closes the connection after its answer
  http.addHeader("X-Device-Serial", BOTTLE_SERIAL);
  http.addHeader("X-Device-Secret", BOTTLE_SECRET);
}

// checks the settings, and takes the time from the server when there is no internet
bool checkServer() {
  WiFiClient plain;                        // for http://, the laptop
  WiFiClientSecure tls;                    // for https://, the online server
  prepare(tls);
  HTTPClient http;
  if (!http.begin(onlineServer() ? tls : plain, serverAddress() + API + "/schedule")) {
    checkSettings();                       // no http:// or https:// in front
    return false;
  }
  addBottle(http);
  uint32_t started = millis();
  int status = http.GET();
  String answer = status > 0 ? http.getString() : String("");
  uint32_t ms = millis() - started;
  http.end();
  if (status != 200) {
    explainProblem(status, tls, ms, answer);
    return false;
  }
  int at = answer.indexOf("\"server_time\":\"");
  if (!timeKnown() && at >= 0) {
    time_t t = parseTime(answer.c_str() + at + 15);
    if (t) {
      struct timeval tv = {t, 0};
      settimeofday(&tv, nullptr);
    }
  }
  Serial.printf("Server OK, it answered in %lu ms. Ready for photos\n", (unsigned long)ms);
  if (answer.indexOf("\"camera_active\":true") < 0) {
    Serial.println("NOTE: photos are off. Pair the bottle and allow photos in the app. On the server, CAMERA_MODE must be shadow, not off");
  }
  return true;
}

void sendPhoto() {
  triesLeft--;
  int status = -1;
  String answer;
  if (WiFi.status() == WL_CONNECTED) {
    WiFiClient plain;
    WiFiClientSecure tls;
    prepare(tls);
    HTTPClient http;
    if (http.begin(onlineServer() ? tls : plain, serverAddress() + API + "/snapshots")) {
      addBottle(http);
      http.addHeader("Content-Type", "multipart/form-data; boundary=" BOUNDARY);
      uint32_t started = millis();
      status = http.POST(body, bodySize);
      if (status > 0) answer = http.getString();
      uint32_t ms = millis() - started;
      http.end();
      if (status == 202) Serial.printf("The photo took %lu ms to send\n", (unsigned long)ms);
      else if (status != 409) explainProblem(status, tls, ms, answer);
    }
  }
  bool sent = status == 202 || (status == 409 && answer.indexOf("DUPLICATE_SNAPSHOT") >= 0);
  bool tryAgain = status < 0 || status == 429 || status >= 500;
  if (sent) {
    Serial.println("Photo sent to the server");
  } else {
    Serial.printf("Photo not sent (answer %d) %s\n", status, status == 409 ? answer.c_str() : "");
    if (answer.indexOf("CAPTURED_AT_IN_FUTURE") >= 0) {
      Serial.println("The clocks are more than 5 minutes apart. Set the laptop's clock right, then press RST on the camera");
    }
    if (tryAgain && triesLeft > 0) {
      nextTry = millis() + 5000;             // same photo, same number: the server never stores it twice
      return;
    }
  }
  triesLeft = 0;
  free(body);
  body = nullptr;
  flash(sent ? 1 : 3);
}

// ------------------------------------------------------------------ start and loop

// runs beside loop(), so a pulse is never missed while a photo is being sent
void watchTrigger(void*) {
  int high = 0;                              // how long the pin is HIGH, in steps of 10 ms
  for (;;) {
    if (digitalRead(TRIGGER_PIN) == HIGH) {
      if (high < 1000) high++;
    } else {
      if (high >= 65) pulse = 2;             // about 1 second: test photo
      else if (high >= 10) pulse = 1;        // about 0.3 seconds: the drawer closed
      high = 0;
    }
    delay(10);
  }
}

void setup() {
  pinMode(FLASH_LED, OUTPUT);  digitalWrite(FLASH_LED, LOW);
  pinMode(RED_LED, OUTPUT);    digitalWrite(RED_LED, HIGH);
  pinMode(TRIGGER_PIN, INPUT_PULLDOWN);
  Serial.begin(115200);
  Serial.println("\n\nMediCue camera");
  checkSettings();

  cameraOk = startCamera();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
  WiFi.setTxPower(WIFI_POWER_11dBm);         // less power: easier on a laptop USB port
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  Serial.printf("Connecting to the Wi-Fi %s ...\n", WIFI_NAME);
  xTaskCreate(watchTrigger, "trigger", 2048, nullptr, 2, nullptr);
}

void loop() {
  static bool serverOk = false;
  static uint32_t nextCheck = 0, nextWifiNote = 15000, lastBlink = 0;
  uint32_t ms = millis();
  bool online = WiFi.status() == WL_CONNECTED;

  if (online && !serverOk && (int32_t)(ms - nextCheck) >= 0) {
    serverOk = checkServer();
    nextCheck = millis() + 10000;
  }
  if (!online && (int32_t)(ms - nextWifiNote) >= 0) {
    Serial.println("No Wi-Fi. Check the name and password in settings.h (it must be 2.4 GHz)");
    nextWifiNote = ms + 30000;
    WiFi.reconnect();
  }

  if (pulse) {
    bool test = pulse == 2;
    pulse = 0;
    if (takePhoto(test)) {
      triesLeft = 10;
      nextTry = millis();
    } else {
      triesLeft = 0;
      flash(3);
    }
  }
  if (triesLeft > 0 && (int32_t)(millis() - nextTry) >= 0) sendPhoto();

  if (millis() - lastBlink > (cameraOk && serverOk && online ? 1000 : 200)) {
    lastBlink = millis();
    digitalWrite(RED_LED, !digitalRead(RED_LED));
  }
  delay(5);
}
