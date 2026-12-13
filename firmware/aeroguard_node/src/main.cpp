/*
 * AeroGuard Sensor Node Firmware (ESP32 + MQ-2 + DHT22 + LED + Buzzer)
 * Build & Flash: VS Code + PlatformIO (see firmware/aeroguard_node/platformio.ini)
 * Requirements: FR-SN-01 to FR-SN-11, FR-LI-01 to FR-LI-03, Section 5.1
 *
 * SAFETY CHECK (FR-SN-01):
 *   MQ-2 AO (5V max) MUST pass through a voltage divider (e.g. 10 kOhm series,
 *   15 kOhm to GND) so ADC input never exceeds 3.3 V. Measure with a multimeter
 *   before connecting GPIO34!
 *
 * Dependencies (auto-installed by PlatformIO from platformio.ini):
 *   - adafruit/DHT sensor library
 *   - adafruit/Adafruit Unified Sensor
 *
 * Serial settings:
 *   - 115200 baud, newline-delimited JSON telemetry at 1 Hz.
 *   - Optional incoming status command from backend/PC:
 *       STATUS:<STATE>:<MUTED>\n
 *     where <STATE> is NORMAL|MONITORING|REVIEW_REQUIRED|ALERT|WARMING_UP|FAULT|UNAVAILABLE
 *     and <MUTED> is 0 or 1.
 */

#include <Arduino.h>
#include <DHT.h>

// ===================== Configuration =====================
static const char* DEVICE_ID  = "esp32-node-01";
static const char* FW_VERSION = "0.1.0";

// Pin mapping (adjust if your wiring differs)
static const int PIN_MQ2_ADC = 34;   // Input-only ADC1 pin (safe with Wi-Fi)
static const int PIN_DHT22   = 4;    // DHT22 DATA pin (with 10 kOhm pull-up if bare sensor)
static const int PIN_LED_G   = 25;   // Green LED (NORMAL)
static const int PIN_LED_Y   = 26;   // Yellow LED (MONITORING / REVIEW_REQUIRED / WARMING_UP)
static const int PIN_LED_R   = 27;   // Red LED (ALERT / FAULT / CONNECTION LOST)
static const int PIN_BUZZER  = 14;   // Active buzzer (sounds ONLY in ALERT when not muted)

static const uint32_t SAMPLE_G_INTERVAL_MS   = 1000;  // 1 Hz (FR-SN-02)
static const uint32_t SAMPLE_DHT_INTERVAL_MS = 2000;  // 0.5 Hz (FR-SN-03)
static const uint32_t WATCHDOG_TIMEOUT_MS    = 10000; // 10 s no-backend watchdog (FR-SN-08)

// ===================== State =====================
DHT dht(PIN_DHT22, DHT22);

uint32_t seq_num = 0;
uint32_t last_g_ms = 0;
uint32_t last_dht_ms = 0;
uint32_t last_status_rx_ms = 0;
bool has_received_status = false;

bool dht_ok = false;
float last_t_c = NAN;
float last_h_rh = NAN;

String current_status = "WARMING_UP";
bool buzzer_muted = false;
String serial_rx_buf = "";

// ===================== Helpers =====================
void readDht22() {
  float h = dht.readHumidity();
  float t = dht.readTemperature();

  if (isnan(h) || isnan(t) || t < -40.0f || t > 80.0f || h < 0.0f || h > 100.0f) {
    // FR-SN-06: never resend stale values when a DHT22 read fails
    dht_ok = false;
    last_t_c = NAN;
    last_h_rh = NAN;
  } else {
    dht_ok = true;
    last_t_c = t;
    last_h_rh = h;
  }
}

void sendTelemetryJson(uint32_t now_ms) {
  int g_raw = analogRead(PIN_MQ2_ADC); // 0..4095 on ESP32 12-bit ADC

  // Build compact JSON line matching Section 5.1 schema
  Serial.print("{\"device_id\":\"");
  Serial.print(DEVICE_ID);
  Serial.print("\",\"fw_version\":\"");
  Serial.print(FW_VERSION);
  Serial.print("\",\"seq\":");
  Serial.print(seq_num);
  Serial.print(",\"uptime_ms\":");
  Serial.print(now_ms);
  Serial.print(",\"g_raw\":");
  Serial.print(g_raw);

  if (dht_ok) {
    Serial.print(",\"t_c\":");
    Serial.print(last_t_c, 2);
    Serial.print(",\"h_rh\":");
    Serial.print(last_h_rh, 2);
    Serial.print(",\"dht_ok\":true}");
  } else {
    Serial.print(",\"t_c\":null,\"h_rh\":null,\"dht_ok\":false}");
  }
  Serial.println();

  seq_num++;
}

void handleSerialInput(uint32_t now_ms) {
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      serial_rx_buf.trim();
      if (serial_rx_buf.startsWith("STATUS:")) {
        // Format: STATUS:<STATE>:<MUTED>
        int first_colon = serial_rx_buf.indexOf(':');
        int second_colon = serial_rx_buf.indexOf(':', first_colon + 1);
        if (second_colon > first_colon) {
          current_status = serial_rx_buf.substring(first_colon + 1, second_colon);
          String muted_str = serial_rx_buf.substring(second_colon + 1);
          buzzer_muted = (muted_str == "1" || muted_str == "true");
          has_received_status = true;
          last_status_rx_ms = now_ms;
        }
      }
      serial_rx_buf = "";
    } else if (serial_rx_buf.length() < 128) {
      serial_rx_buf += c;
    }
  }
}

void updateIndicators(uint32_t now_ms) {
  // FR-SN-08: if backend status has timed out, show connection-lost (never NORMAL)
  String effective_status = current_status;
  if (has_received_status && (now_ms - last_status_rx_ms > WATCHDOG_TIMEOUT_MS)) {
    effective_status = "UNAVAILABLE";
  }

  bool blink_slow = ((now_ms / 500) % 2) == 0;
  bool blink_fast = ((now_ms / 200) % 2) == 0;

  digitalWrite(PIN_LED_G, LOW);
  digitalWrite(PIN_LED_Y, LOW);
  digitalWrite(PIN_LED_R, LOW);

  // FR-LI-02 & FR-LI-03: buzzer sounds ONLY in ALERT when not muted
  bool sound_buzzer = (effective_status == "ALERT" && !buzzer_muted);
  digitalWrite(PIN_BUZZER, sound_buzzer ? HIGH : LOW);

  // FR-LI-01: 5 distinct indicator groups
  if (effective_status == "NORMAL") {
    digitalWrite(PIN_LED_G, HIGH);
  } else if (effective_status == "MONITORING" || effective_status == "REVIEW_REQUIRED") {
    digitalWrite(PIN_LED_Y, HIGH);
  } else if (effective_status == "WARMING_UP") {
    digitalWrite(PIN_LED_Y, blink_slow ? HIGH : LOW);
  } else if (effective_status == "ALERT") {
    digitalWrite(PIN_LED_R, HIGH);
  } else {
    // FAULT or UNAVAILABLE (connection lost)
    digitalWrite(PIN_LED_R, blink_fast ? HIGH : LOW);
  }
}

// ===================== Firmware Entrypoints =====================
void setup() {
  Serial.begin(115200);
  analogReadResolution(12); // 0..4095

  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_Y, OUTPUT);
  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);

  digitalWrite(PIN_LED_G, LOW);
  digitalWrite(PIN_LED_Y, LOW);
  digitalWrite(PIN_LED_R, LOW);
  digitalWrite(PIN_BUZZER, LOW);

  dht.begin();

  // Perform initial DHT read right after startup
  readDht22();
  last_dht_ms = millis();
  last_g_ms = millis();
}

void loop() {
  uint32_t now_ms = millis();

  handleSerialInput(now_ms);
  updateIndicators(now_ms);

  // 0.5 Hz DHT22 read
  if (now_ms - last_dht_ms >= SAMPLE_DHT_INTERVAL_MS) {
    last_dht_ms = now_ms;
    readDht22();
  }

  // 1 Hz MQ-2 read + JSON telemetry emit
  if (now_ms - last_g_ms >= SAMPLE_G_INTERVAL_MS) {
    last_g_ms = now_ms;
    sendTelemetryJson(now_ms);
  }
}
