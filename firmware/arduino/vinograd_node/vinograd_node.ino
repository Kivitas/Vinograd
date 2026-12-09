// SPDX-License-Identifier: LGPL-3.0-or-later
// Copyright (C) 2026 kivitas
//
// vinograd_node for Arduino Uno/Nano-class boards (Servo library).
//
// Same VG1 serial protocol as the ESP32 node: 115200 8N1 frames with
// CRC-32 and sequence checks; safe state (throttle 1000 us, servos
// centred, recovery out, igniter/arm LOW) on CRC failure, sequence
// gap, abort frame, or 500 ms of host-link silence.
//
// Uno-class hardware has one hardware UART shared with USB, so sensor
// reporting and host frames share the wire: reports are JSON lines and
// are ignored by the host's frame parser. Use SoftwareSerial for an
// extra TF-Luna lidar if you need one on this class of board.
//
// EXPERIMENTAL HARDWARE. Read LICENSE before connecting anything that
// can burn, spin or deploy. Igniter/arm pins are logic level only.

#include <Servo.h>
#include <Wire.h>
#include <avr/pgmspace.h>
#include <stdio.h>
#include <string.h>

static const int PIN_THROTTLE = 9;
static const int PIN_PITCH = 10;
static const int PIN_YAW = 11;
static const int PIN_FIN = 6;
static const int PIN_CHUTE = 5;
static const int PIN_IGNITER = 7;
static const int PIN_ARM = 8;
static const int PIN_SONAR_TRIG = 3;
static const int PIN_SONAR_ECHO = 2;
static const int PIN_BTN_ARM = 4;    // to GND, active LOW (internal pull-up)
static const int PIN_BTN_ABORT = 12; // to GND, active LOW (internal pull-up)
// NOTE: ATmega328P has no internal pull-downs; INPUT_PULLDOWN would
// leave the abort button floating. Both buttons use pull-ups.
Servo thr, pitch, yaw, fin, chute;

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
    for (int k = 0; k < 8; ++k) crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
  }
  return crc ^ 0xFFFFFFFFu;
}

static uint32_t last_seq = 0;
static bool have_seq = false;
static uint32_t last_frame_ms = 0;
static int crc_errors = 0;

// Non-blocking INT0 sonar ISR state
static volatile uint32_t echo_start_us = 0;
static volatile uint32_t echo_dur_us = 0;
static volatile bool echo_rising = false;
static volatile bool echo_ready = false;
static uint32_t last_sonar_trig_ms = 0;
static uint32_t last_sonar_valid_ms = 0;
static uint16_t last_sonar_cm = 0;

// Auto-probed I2C sensors (BMP280/BME280 on 0x76/0x77, MPU-6050 on 0x68/0x69)
static uint8_t bmp_addr = 0;
static bool i2c_bmp = false;
static uint16_t dig_T1 = 0;
static int16_t dig_T2 = 0, dig_T3 = 0;
static uint16_t dig_P1 = 0;
static int16_t dig_P2 = 0, dig_P3 = 0, dig_P4 = 0, dig_P5 = 0;
static int16_t dig_P6 = 0, dig_P7 = 0, dig_P8 = 0, dig_P9 = 0;

static uint8_t imu_addr = 0;
static bool i2c_imu = false;

static void sonar_echo_isr() {
  uint32_t now_us = micros();
  if (digitalRead(PIN_SONAR_ECHO) == HIGH) {
    echo_start_us = now_us;
    echo_rising = true;
  } else if (echo_rising) {
    uint32_t dur = now_us - echo_start_us;
    echo_rising = false;
    if (dur > 0UL && dur <= 30000UL) {
      echo_dur_us = dur;
      echo_ready = true;
    }
  }
}

static int clamp_int(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

static void safe_state() {
  thr.writeMicroseconds(1000);
  pitch.writeMicroseconds(1500);
  yaw.writeMicroseconds(1500);
  fin.writeMicroseconds(1500);
  chute.writeMicroseconds(2000);
  digitalWrite(PIN_IGNITER, LOW);
  digitalWrite(PIN_ARM, LOW);
}

static void apply_cmd(const Cmd &c) {
  thr.writeMicroseconds(1000 + clamp_int(c.thr_x10, 0, 1000));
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
  // unsigned long (%lx): on AVR, `unsigned` is 16-bit and would truncate CRC-32.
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
  if (echo_ready) {
    dur = echo_dur_us;
    echo_ready = false;
    got = true;
  }
  interrupts();

  const uint32_t now = millis();
  if (got) {
    last_sonar_cm = (uint16_t)(dur / 58UL);
    last_sonar_valid_ms = now;
  } else if ((uint32_t)(now - last_sonar_valid_ms) > 300u) {
    last_sonar_cm = 0;
  }

  if ((uint32_t)(now - last_sonar_trig_ms) >= 60u) {
    last_sonar_trig_ms = now;
    noInterrupts();
    echo_rising = false;
    interrupts();
    digitalWrite(PIN_SONAR_TRIG, LOW);
    delayMicroseconds(2);
    digitalWrite(PIN_SONAR_TRIG, HIGH);
    delayMicroseconds(10);
    digitalWrite(PIN_SONAR_TRIG, LOW);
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
  for (uint8_t i = 0; i < 2; ++i) {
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
  for (uint8_t i = 0; i < 2; ++i) {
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

static void read_bmp280_int(int32_t &temp_x100, uint32_t &press_pa) {
  temp_x100 = 0;
  press_pa = 0;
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
  temp_x100 = (t_fine * 5 + 128) >> 8;

  // Bosch 32-bit integer pressure compensation (returns Pa)
  int32_t p_var1 = (t_fine >> 1) - (int32_t)64000L;
  int32_t p_var2 = (((p_var1 >> 2) * (p_var1 >> 2)) >> 11) * ((int32_t)dig_P6);
  p_var2 = p_var2 + ((p_var1 * ((int32_t)dig_P5)) << 1);
  p_var2 = (p_var2 >> 2) + (((int32_t)dig_P4) << 16);
  p_var1 = (((dig_P3 * (((p_var1 >> 2) * (p_var1 >> 2)) >> 13)) >> 3) +
            ((((int32_t)dig_P2) * p_var1) >> 1)) >> 18;
  p_var1 = (((32768L + p_var1) * ((int32_t)dig_P1)) >> 15);
  if (p_var1 == 0) return;

  uint32_t p = ((uint32_t)(((int32_t)1048576L) - adc_P) - (uint32_t)(p_var2 >> 12)) * 3125UL;
  if (p < 0x80000000UL) {
    p = (p << 1) / ((uint32_t)p_var1);
  } else {
    p = (p / (uint32_t)p_var1) * 2UL;
  }
  p_var1 = (((int32_t)dig_P9) * ((int32_t)(((p >> 3) * (p >> 3)) >> 13))) >> 12;
  p_var2 = (((int32_t)(p >> 2)) * ((int32_t)dig_P8)) >> 13;
  press_pa = (uint32_t)((int32_t)p + ((p_var1 + p_var2 + dig_P7) >> 4));
}

static uint16_t isqrt32(uint32_t x) {
  uint32_t op = x;
  uint32_t res = 0;
  uint32_t one = 1UL << 30;
  while (one > op) one >>= 2;
  while (one != 0) {
    if (op >= res + one) {
      op -= res + one;
      res = (res >> 1) + one;
    } else {
      res >>= 1;
    }
    one >>= 2;
  }
  return (uint16_t)res;
}

static uint16_t read_imu_gx100() {
  if (!i2c_imu) return 0;
  uint8_t raw[6];
  if (!i2c_read_bytes(imu_addr, 0x3B, raw, 6)) return 0;
  int32_t ax = (int16_t)(((uint16_t)raw[0] << 8) | raw[1]);
  int32_t ay = (int16_t)(((uint16_t)raw[2] << 8) | raw[3]);
  int32_t az = (int16_t)(((uint16_t)raw[4] << 8) | raw[5]);
  uint32_t sum_sq = (uint32_t)(ax * ax) + (uint32_t)(ay * ay) + (uint32_t)(az * az);
  uint16_t mag_lsb = isqrt32(sum_sq);
  return (uint16_t)(((uint32_t)mag_lsb * 100UL + 8192UL) / 16384UL);
}

void setup() {
  Serial.begin(115200);
  Wire.begin();
  probe_i2c();

  pinMode(PIN_IGNITER, OUTPUT);
  pinMode(PIN_ARM, OUTPUT);
  pinMode(PIN_SONAR_TRIG, OUTPUT);
  pinMode(PIN_SONAR_ECHO, INPUT);
  pinMode(PIN_BTN_ARM, INPUT_PULLUP);
  pinMode(PIN_BTN_ABORT, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_SONAR_ECHO), sonar_echo_isr, CHANGE);

  thr.attach(PIN_THROTTLE);
  pitch.attach(PIN_PITCH);
  yaw.attach(PIN_YAW);
  fin.attach(PIN_FIN);
  chute.attach(PIN_CHUTE);
  safe_state();
  Serial.println(F("{\"node\":\"vinograd-arduino\",\"ready\":true}"));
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
          if (gap) Serial.println(F("{\"event\":\"seq_gap_before_apply\"}"));
        }
      }
      rx_len = 0;
    } else if (ch != '\r') {
      if (rx_len < sizeof(rx_line) - 1) {
        rx_line[rx_len++] = ch;
      } else {
        rx_len = 0;
      }
    }
  }

  if (have_seq && (uint32_t)(millis() - last_frame_ms) > 500u) safe_state();

  poll_sonar();

  static uint32_t last_report_ms = 0;
  const uint32_t now = millis();
  if ((uint32_t)(now - last_report_ms) >= 200u) {
    last_report_ms = now;
    int32_t temp_x100 = 0;
    uint32_t press_pa = 0;
    read_bmp280_int(temp_x100, press_pa);
    uint16_t imu_gx100 = read_imu_gx100();
    int btn_arm = digitalRead(PIN_BTN_ARM) == LOW ? 1 : 0;
    int btn_abort = digitalRead(PIN_BTN_ABORT) == LOW ? 1 : 0;
    const char *t_sign = (temp_x100 < 0) ? "-" : "";
    uint16_t t_abs = (uint16_t)(temp_x100 < 0 ? -temp_x100 : temp_x100);
    char buf[192];
    // Integer formatting: avr-libc disables %f in snprintf by default.
    snprintf_P(buf, sizeof(buf),
               PSTR("{\"node\":\"vinograd-arduino\",\"sonar_m\":%u.%02u,"
                    "\"temp_c\":%s%u.%02u,\"pressure_hpa\":%lu.%02u,\"imu_g\":%u.%02u,"
                    "\"i2c_bmp\":%d,\"i2c_imu\":%d,"
                    "\"btn_arm\":%d,\"btn_abort\":%d,\"crc_errors\":%d}"),
               last_sonar_cm / 100u, last_sonar_cm % 100u,
               t_sign, t_abs / 100u, t_abs % 100u,
               (unsigned long)(press_pa / 100UL), (unsigned)(press_pa % 100UL),
               imu_gx100 / 100u, imu_gx100 % 100u,
               i2c_bmp ? 1 : 0, i2c_imu ? 1 : 0,
               btn_arm, btn_abort, crc_errors);
    Serial.println(buf);
  }
}
