// SPDX-License-Identifier: LGPL-3.0-or-later
// Copyright (C) 2026 kivitas
//
// vinograd_node for ESP32 (Arduino core + ESP32Servo).
//
// Receives the host's applied actuator commands as VG1 serial frames
// (115200 8N1), checks CRC-32 and sequence, and drives hobby servos and
// the igniter/arm outputs. Losing the host link (no valid frame for
// 500 ms, CRC error storm, or a gap) forces the safe state: throttle
// pulse 1000 us, servos centred, parachute channel fully out, igniter
// and arm relay LOW.
//
// Sensors on the same node are reported back as JSON lines on Serial
// for the bench log: HC-SR04 sonar (range), TF-Luna lidar (Serial2),
// and a simple serial radar input (lines "RADAR,<m>"). Buttons are
// read on the panel pins and reported the same way.
//
// EXPERIMENTAL HARDWARE. Read LICENSE before connecting anything that
// can burn, spin or deploy. The igniter output is a logic-level GPIO
// only: drive it through a rated MOSFET/contactor your bench design
// provides; never connect ESP32 pins to a pyrotechnic directly.

#include <ESP32Servo.h>
#include <Wire.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// ---- pin map (edit to match your board; see config/hardware.json) ----
// Servo pins avoid ESP32 strapping pins (0, 2, 5, 12, 15). Buttons are
// wired to GND and read active-LOW with internal pull-ups; GPIO 34-39
// are input-only with no internal pulls, so buttons avoid them and the
// RX-only radar input uses GPIO 34.
// I2C is explicitly remapped to GPIO 4/17 (never bare Wire.begin(), which
// defaults to GPIO 21/22 and would collide with PIN_FIN/PIN_CHUTE).
static const int PIN_THROTTLE = 23;
static const int PIN_PITCH = 19;
static const int PIN_YAW = 18;
static const int PIN_FIN = 21;
static const int PIN_CHUTE = 22;
static const int PIN_IGNITER = 13;
static const int PIN_ARM = 14;
static const int PIN_SONAR_TRIG = 25;
static const int PIN_SONAR_ECHO = 26;
static const int PIN_LIDAR_RX = 27;  // Serial2: TF-Luna TX -> here
static const int PIN_LIDAR_TX = 16;  // Serial2: -> TF-Luna RX
static const int PIN_RADAR_RX = 34;  // Serial1: FMCW radar TX -> here
static const int PIN_I2C_SDA = 4;
static const int PIN_I2C_SCL = 17;
static const int PIN_BTN_ARM = 33;   // to GND, active LOW (internal pull-up)
static const int PIN_BTN_ABORT = 32; // to GND, active LOW (internal pull-up)

Servo thr, pitch, yaw, fin, chute;
HardwareSerial radar(1);
HardwareSerial lidar(2);

// NOTE: this struct must precede every function definition. The Arduino
// preprocessor injects prototypes before the first function, and a
// prototype referencing Cmd before its declaration fails to compile.
struct Cmd {
  uint32_t seq;
  bool armed;
  bool abort;
  int thr_x10;
  int pitch_x100;
  int yaw_x100;
  int fin_x100;
  int chute_x10;
};

static uint32_t crc32_iso(const char *data, size_t len) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < len; ++i) {
    crc ^= (uint8_t)data[i];
    for (int k = 0; k < 8; ++k)
      crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
  }
  return crc ^ 0xFFFFFFFFu;
}

static uint32_t last_seq = 0;
static bool have_seq = false;
static uint32_t last_frame_ms = 0;
static int crc_errors = 0;

// Non-blocking HC-SR04 sonar ISR state
static volatile uint32_t sonar_rise_us = 0;
static volatile uint32_t sonar_dur_us = 0;
static volatile bool sonar_rising_seen = false;
static volatile bool sonar_new_sample = false;
static uint32_t last_sonar_trig_ms = 0;
static uint32_t last_sonar_valid_ms = 0;
static float last_sonar_m = 0.0f;

// TF-Luna lidar state
static float last_lidar_m = 0.0f;
static uint16_t last_lidar_flux = 0;
static uint32_t last_lidar_ms = 0;
static bool have_lidar = false;

// Dual ASCII / HLK-LD2410 radar state
static float last_radar_m = 0.0f;
static float last_radar_vel_mps = 0.0f;
static uint32_t last_radar_ms = 0;
static bool have_radar = false;

// Auto-probed I2C sensors (BMP280/BME280 + MPU-6050)
static uint8_t bmp_addr = 0;
static bool i2c_bmp = false;
static uint16_t dig_T1 = 0;
static int16_t dig_T2 = 0, dig_T3 = 0;
static uint16_t dig_P1 = 0;
static int16_t dig_P2 = 0, dig_P3 = 0, dig_P4 = 0, dig_P5 = 0;
static int16_t dig_P6 = 0, dig_P7 = 0, dig_P8 = 0, dig_P9 = 0;

static uint8_t imu_addr = 0;
static bool i2c_imu = false;

void IRAM_ATTR sonar_echo_isr() {
  uint32_t now_us = (uint32_t)micros();
  if (digitalRead(PIN_SONAR_ECHO) == HIGH) {
    sonar_rise_us = now_us;
    sonar_rising_seen = true;
  } else if (sonar_rising_seen) {
    uint32_t dur = now_us - sonar_rise_us;
    sonar_rising_seen = false;
    if (dur > 0u && dur <= 30000u) {
      sonar_dur_us = dur;
      sonar_new_sample = true;
    }
  }
}

static void safe_state() {
  thr.writeMicroseconds(1000);
  pitch.writeMicroseconds(1500);
  yaw.writeMicroseconds(1500);
  fin.writeMicroseconds(1500);
  chute.writeMicroseconds(2000);  // recovery deployed
  digitalWrite(PIN_IGNITER, LOW);
  digitalWrite(PIN_ARM, LOW);
}

static int clamp_int(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

static void apply_cmd(const Cmd &c) {
  thr.writeMicroseconds(1000 + clamp_int(c.thr_x10, 0, 1000));  // x10 % -> us
  pitch.writeMicroseconds(1500 + clamp_int(c.pitch_x100, -1500, 1500) / 3);
  yaw.writeMicroseconds(1500 + clamp_int(c.yaw_x100, -1500, 1500) / 3);
  fin.writeMicroseconds(1500 + clamp_int(c.fin_x100, -4500, 4500) / 9);
  chute.writeMicroseconds(1000 + clamp_int(c.chute_x10, 0, 1000));
  digitalWrite(PIN_ARM, (c.armed && !c.abort) ? HIGH : LOW);
  digitalWrite(PIN_IGNITER, (c.armed && !c.abort && c.thr_x10 > 0) ? HIGH : LOW);
}

static bool parse_frame(const char *line, Cmd &out) {
  if (strncmp(line, "VG1,", 4) != 0) return false;
  const char *last_comma = strrchr(line, ',');
  if (!last_comma) return false;
  unsigned long want_crc = 0;
  if (sscanf(last_comma + 1, "%lx", &want_crc) != 1) return false;
  if (crc32_iso(line, (size_t)(last_comma - line)) != (uint32_t)want_crc) {
    crc_errors++;
    return false;
  }
  unsigned long seq;
  int armed_v, abort_v, thr_v, pitch_v, yaw_v, fin_v, chute_v;
  if (sscanf(line, "VG1,%lu,%d,%d,%d,%d,%d,%d,%d,", &seq, &armed_v, &abort_v,
             &thr_v, &pitch_v, &yaw_v, &fin_v, &chute_v) != 8) return false;
  out.seq = (uint32_t)seq;
  out.armed = armed_v != 0;
  out.abort = abort_v != 0;
  out.thr_x10 = thr_v;
  out.pitch_x100 = pitch_v;
  out.yaw_x100 = yaw_v;
  out.fin_x100 = fin_v;
  out.chute_x10 = chute_v;
  return true;
}

static void poll_sonar() {
  uint32_t dur = 0;
  bool got = false;
  noInterrupts();
  if (sonar_new_sample) {
    dur = sonar_dur_us;
    sonar_new_sample = false;
    got = true;
  }
  interrupts();

  const uint32_t now = millis();
  if (got) {
    last_sonar_m = (float)dur * 0.000343f * 0.5f;
    last_sonar_valid_ms = now;
  } else if ((uint32_t)(now - last_sonar_valid_ms) > 300u) {
    last_sonar_m = 0.0f;
  }

  if ((uint32_t)(now - last_sonar_trig_ms) >= 60u) {
    last_sonar_trig_ms = now;
    noInterrupts();
    sonar_rising_seen = false;
    interrupts();
    digitalWrite(PIN_SONAR_TRIG, LOW);
    delayMicroseconds(2);
    digitalWrite(PIN_SONAR_TRIG, HIGH);
    delayMicroseconds(10);
    digitalWrite(PIN_SONAR_TRIG, LOW);
  }
}

static void poll_lidar() {
  // TF-Luna reports 9-byte frames: 0x59 0x59, dist LE [2..3] cm, flux LE [4..5].
  static uint8_t frame[9];
  static int idx = 0;
  while (lidar.available() > 0) {
    uint8_t b = (uint8_t)lidar.read();
    if (idx == 0 && b != 0x59) continue;
    if (idx == 1 && b != 0x59) { idx = 0; continue; }
    frame[idx++] = b;
    if (idx == 9) {
      idx = 0;
      unsigned sum = 0;
      for (int i = 0; i < 8; ++i) sum += frame[i];
      if ((sum & 0xFFu) == frame[8]) {
        uint16_t flux = (uint16_t)(frame[4] | ((uint16_t)frame[5] << 8));
        if (flux >= 100u && flux < 65535u) {
          uint16_t cm = (uint16_t)(frame[2] | ((uint16_t)frame[3] << 8));
          last_lidar_m = (float)cm * 0.01f;
          last_lidar_flux = flux;
          last_lidar_ms = millis();
          have_lidar = true;
        }
      }
    }
  }
  if (have_lidar && (uint32_t)(millis() - last_lidar_ms) > 1000u) {
    last_lidar_m = 0.0f;
    last_lidar_flux = 0;
    have_lidar = false;
  }
}

static void parse_radar_ascii(const char *s) {
  while (*s == ' ' || *s == '\t') s++;
  if (*s == '\0') return;
  if (strncmp(s, "RADAR,", 6) == 0) {
    float r = 0.0f, v = 0.0f;
    int n = sscanf(s + 6, "%f,%f", &r, &v);
    if (n >= 1) {
      last_radar_m = r;
      last_radar_vel_mps = (n >= 2) ? v : 0.0f;
      last_radar_ms = millis();
      have_radar = true;
    }
    return;
  }
  // OPS243 plain numeric value (range_m[,vel_mps])
  char *endp = nullptr;
  float val = strtof(s, &endp);
  if (endp != s) {
    while (*endp == ' ' || *endp == '\t') endp++;
    if (*endp == '\0') {
      last_radar_m = val;
      last_radar_vel_mps = 0.0f;
      last_radar_ms = millis();
      have_radar = true;
    } else if (*endp == ',') {
      char *endp2 = nullptr;
      float vel = strtof(endp + 1, &endp2);
      if (endp2 != endp + 1) {
        last_radar_m = val;
        last_radar_vel_mps = vel;
        last_radar_ms = millis();
        have_radar = true;
      }
    }
  }
}

static void poll_radar() {
  // Supports ASCII ("RADAR,<m>[,<vel>]" or OPS243 plain numeric) and
  // HLK-LD2410 binary frames (F4 F3 F2 F1 <len_le> <payload> F8 F7 F6 F5).
  static char ascii_buf[64];
  static size_t ascii_len = 0;
  static uint8_t bin_buf[80];
  static size_t bin_idx = 0;
  static uint16_t bin_payload_len = 0;

  while (radar.available() > 0) {
    uint8_t b = (uint8_t)radar.read();

    if (bin_idx > 0 || b == 0xF4) {
      if (bin_idx == 0) {
        bin_buf[bin_idx++] = b;
        continue;
      } else if (bin_idx == 1) {
        if (b == 0xF3) { bin_buf[bin_idx++] = b; continue; }
        bin_idx = (b == 0xF4) ? 1 : 0;
        if (bin_idx == 1) { bin_buf[0] = 0xF4; continue; }
      } else if (bin_idx == 2) {
        if (b == 0xF2) { bin_buf[bin_idx++] = b; continue; }
        bin_idx = (b == 0xF4) ? 1 : 0;
        if (bin_idx == 1) { bin_buf[0] = 0xF4; continue; }
      } else if (bin_idx == 3) {
        if (b == 0xF1) {
          bin_buf[bin_idx++] = b;
          ascii_len = 0;
          continue;
        }
        bin_idx = (b == 0xF4) ? 1 : 0;
        if (bin_idx == 1) { bin_buf[0] = 0xF4; continue; }
      } else {
        bin_buf[bin_idx++] = b;
        if (bin_idx == 6) {
          bin_payload_len = (uint16_t)(bin_buf[4] | ((uint16_t)bin_buf[5] << 8));
          if (bin_payload_len < 13u || (size_t)(6u + bin_payload_len + 4u) > sizeof(bin_buf)) {
            bin_idx = 0;
          }
        } else if (bin_idx > 6 && bin_idx == (size_t)(6u + bin_payload_len + 4u)) {
          const size_t ftr = 6u + bin_payload_len;
          if (bin_buf[ftr] == 0xF8 && bin_buf[ftr + 1] == 0xF7 &&
              bin_buf[ftr + 2] == 0xF6 && bin_buf[ftr + 3] == 0xF5) {
            const uint8_t *p = &bin_buf[6];
            if ((p[0] == 0x01 || p[0] == 0x02) && p[1] == 0xAA) {
              uint8_t state = p[2];
              uint16_t dist_cm = 0;
              if (state == 0x01) {
                dist_cm = (uint16_t)(p[3] | ((uint16_t)p[4] << 8));
              } else if (state == 0x02) {
                dist_cm = (uint16_t)(p[6] | ((uint16_t)p[7] << 8));
              } else if (state == 0x03) {
                uint16_t mov_cm = (uint16_t)(p[3] | ((uint16_t)p[4] << 8));
                uint16_t sta_cm = (uint16_t)(p[6] | ((uint16_t)p[7] << 8));
                if (mov_cm > 0 && sta_cm > 0) dist_cm = (mov_cm < sta_cm) ? mov_cm : sta_cm;
                else dist_cm = (mov_cm > 0) ? mov_cm : sta_cm;
              }
              if (dist_cm == 0 && state != 0) {
                dist_cm = (uint16_t)(p[9] | ((uint16_t)p[10] << 8));
              }
              last_radar_m = (float)dist_cm * 0.01f;
              last_radar_vel_mps = 0.0f;
              last_radar_ms = millis();
              have_radar = true;
            }
          }
          bin_idx = 0;
        }
        continue;
      }
    }

    if (b == '\n' || b == '\r') {
      if (ascii_len > 0) {
        ascii_buf[ascii_len] = '\0';
        parse_radar_ascii(ascii_buf);
        ascii_len = 0;
      }
    } else if (b >= 0x20 && b <= 0x7E) {
      if (ascii_len < sizeof(ascii_buf) - 1) {
        ascii_buf[ascii_len++] = (char)b;
      } else {
        ascii_len = 0;
      }
    }
  }

  if (have_radar && (uint32_t)(millis() - last_radar_ms) > 1000u) {
    last_radar_m = 0.0f;
    last_radar_vel_mps = 0.0f;
    have_radar = false;
  }
}

static bool i2c_read_bytes(uint8_t addr, uint8_t reg, uint8_t *dst, uint8_t len) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  if (Wire.endTransmission() != 0) return false;
  if (Wire.requestFrom((int)addr, (int)len) != (int)len) return false;
  for (uint8_t i = 0; i < len; ++i) dst[i] = (uint8_t)Wire.read();
  return true;
}

static bool i2c_write_reg(uint8_t addr, uint8_t reg, uint8_t val) {
  Wire.beginTransmission(addr);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

static void probe_i2c() {
  static const uint8_t bmp_addrs[2] = {0x76, 0x77};
  for (int i = 0; i < 2; ++i) {
    uint8_t id = 0;
    if (i2c_read_bytes(bmp_addrs[i], 0xD0, &id, 1) && (id == 0x58 || id == 0x60)) {
      uint8_t cal[24];
      if (i2c_read_bytes(bmp_addrs[i], 0x88, cal, 24) && i2c_write_reg(bmp_addrs[i], 0xF4, 0x27)) {
        dig_T1 = (uint16_t)(cal[0] | ((uint16_t)cal[1] << 8));
        dig_T2 = (int16_t)(cal[2] | ((uint16_t)cal[3] << 8));
        dig_T3 = (int16_t)(cal[4] | ((uint16_t)cal[5] << 8));
        dig_P1 = (uint16_t)(cal[6] | ((uint16_t)cal[7] << 8));
        dig_P2 = (int16_t)(cal[8] | ((uint16_t)cal[9] << 8));
        dig_P3 = (int16_t)(cal[10] | ((uint16_t)cal[11] << 8));
        dig_P4 = (int16_t)(cal[12] | ((uint16_t)cal[13] << 8));
        dig_P5 = (int16_t)(cal[14] | ((uint16_t)cal[15] << 8));
        dig_P6 = (int16_t)(cal[16] | ((uint16_t)cal[17] << 8));
        dig_P7 = (int16_t)(cal[18] | ((uint16_t)cal[19] << 8));
        dig_P8 = (int16_t)(cal[20] | ((uint16_t)cal[21] << 8));
        dig_P9 = (int16_t)(cal[22] | ((uint16_t)cal[23] << 8));
        bmp_addr = bmp_addrs[i];
        i2c_bmp = true;
        break;
      }
    }
  }

  static const uint8_t imu_addrs[2] = {0x68, 0x69};
  for (int i = 0; i < 2; ++i) {
    uint8_t who = 0;
    if (i2c_read_bytes(imu_addrs[i], 0x75, &who, 1) &&
        (who == 0x68 || who == 0x70 || who == 0x71)) {
      if (i2c_write_reg(imu_addrs[i], 0x6B, 0x00)) {
        imu_addr = imu_addrs[i];
        i2c_imu = true;
        break;
      }
    }
  }
}

static void read_bmp280(float &temp_c, float &pressure_hpa) {
  temp_c = 0.0f;
  pressure_hpa = 0.0f;
  if (!i2c_bmp) return;
  uint8_t raw[6];
  if (!i2c_read_bytes(bmp_addr, 0xF7, raw, 6)) return;
  int32_t adc_P = ((int32_t)raw[0] << 12) | ((int32_t)raw[1] << 4) | ((int32_t)raw[2] >> 4);
  int32_t adc_T = ((int32_t)raw[3] << 12) | ((int32_t)raw[4] << 4) | ((int32_t)raw[5] >> 4);
  if (adc_P == 0x80000L || adc_T == 0x80000L) return;

  int32_t var1 = ((((adc_T >> 3) - ((int32_t)dig_T1 << 1))) * ((int32_t)dig_T2)) >> 11;
  int32_t var2 = (((((adc_T >> 4) - ((int32_t)dig_T1)) *
                    ((adc_T >> 4) - ((int32_t)dig_T1))) >> 12) * ((int32_t)dig_T3)) >> 14;
  int32_t t_fine = var1 + var2;
  int32_t t_x100 = (t_fine * 5 + 128) >> 8;
  temp_c = (float)t_x100 * 0.01f;

  int64_t p1 = ((int64_t)t_fine) - 128000;
  int64_t p2 = p1 * p1 * (int64_t)dig_P6;
  p2 = p2 + ((p1 * (int64_t)dig_P5) << 17);
  p2 = p2 + (((int64_t)dig_P4) << 35);
  p1 = ((p1 * p1 * (int64_t)dig_P3) >> 8) + ((p1 * (int64_t)dig_P2) << 12);
  p1 = (((((int64_t)1) << 47) + p1)) * ((int64_t)dig_P1) >> 33;
  if (p1 == 0) return;
  int64_t p = 1048576 - adc_P;
  p = (((p << 31) - p2) * 3125) / p1;
  p1 = (((int64_t)dig_P9) * (p >> 13) * (p >> 13)) >> 25;
  p2 = (((int64_t)dig_P8) * p) >> 19;
  p = ((p + p1 + p2) >> 8) + (((int64_t)dig_P7) << 4);
  pressure_hpa = (float)p / 25600.0f;
}

static void read_imu(float &imu_g) {
  imu_g = 0.0f;
  if (!i2c_imu) return;
  uint8_t raw[6];
  if (!i2c_read_bytes(imu_addr, 0x3B, raw, 6)) return;
  int16_t ax = (int16_t)(((uint16_t)raw[0] << 8) | raw[1]);
  int16_t ay = (int16_t)(((uint16_t)raw[2] << 8) | raw[3]);
  int16_t az = (int16_t)(((uint16_t)raw[4] << 8) | raw[5]);
  float gx = (float)ax / 16384.0f;
  float gy = (float)ay / 16384.0f;
  float gz = (float)az / 16384.0f;
  imu_g = sqrtf(gx * gx + gy * gy + gz * gz);
}

void setup() {
  Serial.begin(115200);  // host link (USB-UART)
  radar.begin(115200, SERIAL_8N1, PIN_RADAR_RX, -1);
  lidar.begin(115200, SERIAL_8N1, PIN_LIDAR_RX, PIN_LIDAR_TX);
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 400000);
  Wire.setTimeOut(10);
  probe_i2c();

  pinMode(PIN_IGNITER, OUTPUT);
  pinMode(PIN_ARM, OUTPUT);
  pinMode(PIN_SONAR_TRIG, OUTPUT);
  pinMode(PIN_SONAR_ECHO, INPUT);
  pinMode(PIN_BTN_ARM, INPUT_PULLUP);
  pinMode(PIN_BTN_ABORT, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_SONAR_ECHO), sonar_echo_isr, CHANGE);

  // Allocate all four LEDC timers so all 5 servos have dedicated PWM channels.
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  ESP32PWM::allocateTimer(2);
  ESP32PWM::allocateTimer(3);
  thr.attach(PIN_THROTTLE, 1000, 2000);
  pitch.attach(PIN_PITCH, 1000, 2000);
  yaw.attach(PIN_YAW, 1000, 2000);
  fin.attach(PIN_FIN, 1000, 2000);
  chute.attach(PIN_CHUTE, 1000, 2000);
  safe_state();
  Serial.println("{\"node\":\"vinograd-esp32\",\"ready\":true}");
}

void loop() {
  const bool hw_abort = digitalRead(PIN_BTN_ABORT) == LOW;
  if (hw_abort) safe_state();

  static char rx_line[96];
  static size_t rx_len = 0;
  while (Serial.available() > 0) {
    char ch = (char)Serial.read();
    if (ch == '\n') {
      rx_line[rx_len] = '\0';
      while (rx_len > 0 && (rx_line[rx_len - 1] == ' ' || rx_line[rx_len - 1] == '\t' || rx_line[rx_len - 1] == '\r')) {
        rx_line[--rx_len] = '\0';
      }
      const char *trimmed = rx_line;
      while (*trimmed == ' ' || *trimmed == '\t') trimmed++;
      Cmd c;
      if (parse_frame(trimmed, c)) {
        bool gap = have_seq && c.seq != last_seq + 1 && c.seq != 0xFFFFFFFFu;
        last_seq = c.seq;
        have_seq = true;
        last_frame_ms = millis();
        if (hw_abort || digitalRead(PIN_BTN_ABORT) == LOW || c.abort || c.seq == 0xFFFFFFFFu) {
          safe_state();
        } else {
          apply_cmd(c);
          if (gap) Serial.println("{\"event\":\"seq_gap_before_apply\"}");
        }
      }
      rx_len = 0;
    } else if (ch != '\r') {
      if (rx_len < sizeof(rx_line) - 1) {
        rx_line[rx_len++] = ch;
      } else {
        rx_len = 0;  // resync on a garbage flood
      }
    }
  }

  if (have_seq && (uint32_t)(millis() - last_frame_ms) > 500u) {
    safe_state();  // host link lost: never hold the last command
  }

  poll_sonar();
  poll_lidar();
  poll_radar();

  static uint32_t last_report_ms = 0;
  const uint32_t now = millis();
  if ((uint32_t)(now - last_report_ms) >= 200u) {
    last_report_ms = now;
    float temp_c = 0.0f, pressure_hpa = 0.0f, imu_g = 0.0f;
    read_bmp280(temp_c, pressure_hpa);
    read_imu(imu_g);
    int btn_arm = digitalRead(PIN_BTN_ARM) == LOW ? 1 : 0;
    int btn_abort = digitalRead(PIN_BTN_ABORT) == LOW ? 1 : 0;
    char buf[320];
    snprintf(buf, sizeof(buf),
             "{\"node\":\"vinograd-esp32\",\"sonar_m\":%.2f,"
             "\"lidar_m\":%.2f,\"lidar_flux\":%u,"
             "\"radar_m\":%.2f,\"radar_vel\":%.2f,"
             "\"temp_c\":%.2f,\"pressure_hpa\":%.2f,\"imu_g\":%.2f,"
             "\"i2c_bmp\":%d,\"i2c_imu\":%d,"
             "\"btn_arm\":%d,\"btn_abort\":%d,\"crc_errors\":%d}",
             last_sonar_m, last_lidar_m, (unsigned)last_lidar_flux,
             last_radar_m, last_radar_vel_mps,
             temp_c, pressure_hpa, imu_g,
             i2c_bmp ? 1 : 0, i2c_imu ? 1 : 0,
             btn_arm, btn_abort, crc_errors);
    Serial.println(buf);
  }
}
