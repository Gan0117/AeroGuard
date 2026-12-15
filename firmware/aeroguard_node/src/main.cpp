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
 * Serial settings (USB Serial only):
 *   - 115200 baud, newline-delimited JSON telemetry at 1 Hz.
 *   - Incoming status command from backend/PC via local serial bridge:
 *       STATUS:<STATE>:<MUTED>\n
 *     where <STATE> is NORMAL|MONITORING|REVIEW_REQUIRED|ALERT|WARMING_UP|FAULT|UNAVAILABLE
 *     and <MUTED> is 0 or 1.
 *
 * Indicator hardware (single common-cathode RGB LED + active buzzer):
 *   - GPIO 25: Red anode (via 220 Ohm)
 *   - GPIO 26: Green anode (via 220 Ohm)
 *   - GPIO 27: Blue anode (via 220 Ohm)
 *   - GPIO 14: Active buzzer (pulsing beep ONLY in ALERT when not muted)
 */

#include <Arduino.h>
#include <DHT.h>

// ===================== Configuration =====================
static const char* DEVICE_ID  = "esp32-node-01";
static const char* FW_VERSION = "0.1.0";

// Pin mapping (adjust if your wiring differs)
static const int PIN_MQ2_ADC = 34;   // Input-only ADC1 pin
static const int PIN_DHT22   = 4;    // DHT22 DATA pin (with 10 kOhm pull-up if bare sensor)
static const int PIN_LED_R   = 25;   // Single common-cathode RGB LED — Red (via 220 Ohm)
static const int PIN_LED_G   = 26;   // Single common-cathode RGB LED — Green (via 220 Ohm)
static const int PIN_LED_B   = 27;   // Single common-cathode RGB LED — Blue (via 220 Ohm)
static const int PIN_BUZZER  = 14;   // Active buzzer (pulsing beep ONLY in ALERT when not muted)

static const uint32_t SAMPLE_G_INTERVAL_MS   = 1000;  // 1 Hz (FR-SN-02)
static const uint32_t SAMPLE_DHT_INTERVAL_MS = 2000;  // 0.5 Hz (FR-SN-03)
static const uint32_t WATCHDOG_TIMEOUT_MS    = 10000; // 10 s no-backend watchdog (FR-SN-08)

// ===================== State =====================
DHT dht(PIN_DHT22, DHT22);

uint32_t seq_num = 0;
uint32_t last_g_ms = 0;
uint32_t last_dht_ms = 0;
uint32_t last_status_rx_ms = 0;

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
          last_status_rx_ms = now_ms;
        }
      }
      serial_rx_buf = "";
    } else if (serial_rx_buf.length() < 128) {
      serial_rx_buf += c;
    }
  }
}

void setRgb(bool r, bool g, bool b) {
  digitalWrite(PIN_LED_R, r ? HIGH : LOW);
  digitalWrite(PIN_LED_G, g ? HIGH : LOW);
  digitalWrite(PIN_LED_B, b ? HIGH : LOW);
}

void updateIndicators(uint32_t now_ms) {
  // FR-SN-08: if backend status has timed out (>10 s, including from boot), show connection-lost (never NORMAL)
  String effective_status = current_status;
  if (now_ms - last_status_rx_ms > WATCHDOG_TIMEOUT_MS) {
    effective_status = "UNAVAILABLE";
  }

  bool blink_0_5hz = ((now_ms / 1000) % 2) == 0;
  bool blink_1hz = ((now_ms / 500) % 2) == 0;
  bool blink_4hz = ((now_ms / 125) % 2) == 0;
  uint32_t phase_ms = now_ms % 1000;
  bool double_blink = (phase_ms < 125) || (phase_ms >= 250 && phase_ms < 375);

  // FR-LI-02 & FR-LI-03: pulsing beep ONLY in ALERT when not muted
  bool buzz_on = (effective_status == "ALERT" && !buzzer_muted && ((now_ms / 250) % 2 == 0));
  digitalWrite(PIN_BUZZER, buzz_on ? HIGH : LOW);

  // FR-LI-01 & OI-12: 5 distinct RGB indicator groups (matches docs/system_architecture.md Section 2.5)
  if (effective_status == "NORMAL") {
    setRgb(false, true, false);                     // Solid Green
  } else if (effective_status == "MONITORING") {
    setRgb(true, true, false);                      // Solid Amber (R+G)
  } else if (effective_status == "REVIEW_REQUIRED") {
    setRgb(blink_1hz, blink_1hz, false);            // Slow-blink Amber (1 Hz)
  } else if (effective_status == "ALERT") {
    setRgb(blink_4hz, false, false);                // Fast-blink Red (4 Hz), unchanged when muted
  } else if (effective_status == "WARMING_UP") {
    setRgb(false, false, blink_0_5hz);              // Slow-blink Blue (0.5 Hz)
  } else {
    // FAULT, UNAVAILABLE, or 10 s watchdog timeout
    setRgb(double_blink, false, double_blink);      // Double-blink Magenta (R+B)
  }
}

// ===================== Firmware Entrypoints =====================
void setup() {
  Serial.begin(115200);
  analogReadResolution(12); // 0..4095

  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_B, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);

  setRgb(false, false, false);
  digitalWrite(PIN_BUZZER, LOW);

  dht.begin();

  // Perform initial DHT read right after startup
  readDht22();
  uint32_t boot_ms = millis();
  last_dht_ms = boot_ms;
  last_g_ms = boot_ms;
  last_status_rx_ms = boot_ms;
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
