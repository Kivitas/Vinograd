/*
 * test_backend.c - actuator backend frame/mapping checks (no hardware).
 *
 * Verifies the VG1 frame format and CRC that ESP32/Arduino nodes parse,
 * the standard 1000..2000 us PWM mapping, and that the NULL backend is a
 * safe no-op. Serial/Linux opens are exercised only when a device/config
 * is supplied via argv by a human on a bench.
 */
#define _XOPEN_SOURCE 600

#include "actuator_backend.h"
#include "hal.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int failures = 0;

static void check(int cond, const char *what) {
    if (!cond) {
        fprintf(stderr, "BACKEND FAIL: %s\n", what);
        failures++;
    }
}

int main(void) {
    /* PWM mapping. */
    check(hal_backend_throttle_us(0.0) == 1000, "throttle_zero_us");
    check(hal_backend_throttle_us(100.0) == 2000, "throttle_full_us");
    check(hal_backend_throttle_us(50.0) == 1500, "throttle_half_us");
    check(hal_backend_servo_us(0.0, 15.0) == 1500, "servo_centre_us");
    check(hal_backend_servo_us(15.0, 15.0) == 2000, "servo_max_us");
    check(hal_backend_servo_us(-45.0, 45.0) == 1000, "servo_min_us");
    check(hal_backend_servo_us(999.0, 15.0) == 2000, "servo_clamps");

    /* Frame encoding + CRC round-trip. */
    hal_actuator_cmd_t c;
    memset(&c, 0, sizeof(c));
    c.armed = 1;
    c.throttle_pct = 55.5;
    c.tvc_pitch_deg = -3.25;
    c.tvc_yaw_deg = 1.5;
    c.fin_roll_deg = 12.0;
    c.parachute_pct = 0.0;
    char line[128];
    const int n = hal_backend_encode_frame(42, &c, line, sizeof(line));
    check(n > 0, "frame_encodes");
    check(strncmp(line, "VG1,42,1,0,555,-325,150,1200,0,", 31) == 0, "frame_fields");
    {
        /* Recompute CRC over the text before the final comma. */
        char *last = strrchr(line, ',');
        check(last != NULL, "frame_has_crc");
        if (last) {
            const uint32_t got = hal_crc32(line, (size_t)(last - line));
            unsigned want = 0;
            sscanf(last + 1, "%x", &want);
            check(got == want, "frame_crc_matches");
        }
    }

    /* NULL backend: open/write/safe/close must be inert. */
    hal_backend_config_t cfg;
    hal_backend_config_defaults(&cfg);
    char err[256];
    hal_backend_t *b = hal_backend_open(&cfg, err, sizeof(err));
    check(b != NULL, "null_backend_opens");
    if (b) {
        hal_backend_write(b, 0, &c);
        hal_backend_safe(b);
        check(hal_backend_frames(b) >= 1, "null_backend_counts_frames");
        check(strcmp(hal_backend_name(b), "null") == 0, "null_backend_name");
        hal_backend_close(b);
    }
    hal_backend_close(NULL);
    hal_backend_write(NULL, 0, &c); /* must not crash */
    hal_backend_safe(NULL);

    /* Bad serial baud is rejected loudly, never silently defaulted. */
    cfg.kind = HAL_BACKEND_SERIAL;
    cfg.baud = 12345;
    snprintf(cfg.serial_device, sizeof(cfg.serial_device), "/dev/null");
    b = hal_backend_open(&cfg, err, sizeof(err));
    check(b == NULL && err[0] != '\0', "serial_bad_baud_rejected");

    /* Poll on NULL / non-serial backend returns 0 and zeroes output. */
    hal_node_reading_t nr;
    memset(&nr, 0x5a, sizeof(nr));
    check(hal_backend_poll_node(NULL, &nr) == 0, "poll_null_returns_0");
    check(nr.valid == 0 && nr.rx_frames == 0, "poll_null_zeroes_out");

    /* PTY bidirectional serial test + ESP32 JSON RX parsing. */
    int master = posix_openpt(O_RDWR | O_NOCTTY);
    check(master >= 0, "pty_master_open");
    if (master >= 0) {
        check(grantpt(master) == 0, "pty_grantpt");
        check(unlockpt(master) == 0, "pty_unlockpt");
        const char *slave = ptsname(master);
        check(slave != NULL, "pty_ptsname");
        if (slave) {
            int mflags = fcntl(master, F_GETFL, 0);
            if (mflags >= 0) fcntl(master, F_SETFL, mflags | O_NONBLOCK);

            hal_backend_config_defaults(&cfg);
            cfg.kind = HAL_BACKEND_SERIAL;
            cfg.baud = 115200;
            snprintf(cfg.serial_device, sizeof(cfg.serial_device), "%s", slave);
            b = hal_backend_open(&cfg, err, sizeof(err));
            check(b != NULL, "pty_serial_backend_opens");
            if (b) {
                struct timespec ts = {0, 5000000L}; /* 5 ms for pty ldisc flush */

                /* Bidirectional TX: host -> ESP32 PTY master */
                hal_backend_write(b, 7, &c);
                nanosleep(&ts, NULL);
                char tx_rx[128];
                ssize_t got = read(master, tx_rx, sizeof(tx_rx) - 1);
                check(got > 0, "pty_tx_received_on_master");
                if (got > 0) {
                    tx_rx[got] = '\0';
                    check(strncmp(tx_rx, "VG1,7,1,0,", 10) == 0, "pty_tx_vg1_frame");
                }

                /* Empty poll returns 0. */
                check(hal_backend_poll_node(b, &nr) == 0, "pty_empty_poll_0");
                check(nr.valid == 0 && nr.rx_frames == 0, "pty_empty_poll_invalid");

                /* Complete ESP32 JSON frame. */
                const char *frame1 =
                    "{\"node\":\"vinograd-esp32\",\"sonar_m\":1.25,\"lidar_m\":42.5,"
                    "\"radar_m\":120.4,\"radar_vel\":-3.5,\"temp_c\":21.4,"
                    "\"pressure_hpa\":1012.3,\"imu_g\":1.01,\"btn_arm\":1,"
                    "\"btn_abort\":0,\"crc_errors\":2}\n";
                ssize_t w1 = write(master, frame1, strlen(frame1));
                check(w1 == (ssize_t)strlen(frame1), "pty_write_frame1");
                nanosleep(&ts, NULL);
                int n1 = hal_backend_poll_node(b, &nr);
                check(n1 == 1, "pty_poll_frame1_count");
                check(nr.valid == 1, "pty_frame1_valid");
                check(nr.rx_frames == 1, "pty_frame1_rx_frames");
                check(fabs(nr.sonar_m - 1.25) < 1e-6, "pty_frame1_sonar");
                check(fabs(nr.lidar_m - 42.5) < 1e-6, "pty_frame1_lidar");
                check(fabs(nr.radar_m - 120.4) < 1e-6, "pty_frame1_radar");
                check(fabs(nr.radar_vel_mps - (-3.5)) < 1e-6, "pty_frame1_radar_vel");
                check(fabs(nr.temp_c - 21.4) < 1e-6, "pty_frame1_temp");
                check(fabs(nr.pressure_hpa - 1012.3) < 1e-6, "pty_frame1_pressure");
                check(fabs(nr.imu_g - 1.01) < 1e-6, "pty_frame1_imu_g");
                check(nr.btn_arm == 1, "pty_frame1_btn_arm");
                check(nr.btn_abort == 0, "pty_frame1_btn_abort");
                check(nr.crc_errors == 2, "pty_frame1_crc_errors");

                /* Partial/split write across two poll calls + btn_abort:1. */
                const char *part1 =
                    "{\"node\":\"vinograd-esp32\",\"sonar_m\":3.75,\"lidar_m\":18.25,\"radar_m\":88.0,";
                const char *part2 =
                    "\"radar_vel\":4.25,\"temp_c\":23.5,\"pressure_hpa\":1009.8,"
                    "\"imu_g\":1.15,\"btn_arm\":0,\"btn_abort\":1,\"crc_errors\":5}\n";
                check(write(master, part1, strlen(part1)) == (ssize_t)strlen(part1), "pty_write_part1");
                nanosleep(&ts, NULL);
                check(hal_backend_poll_node(b, &nr) == 0, "pty_poll_partial_returns_0");
                check(nr.rx_frames == 1 && fabs(nr.sonar_m - 1.25) < 1e-6, "pty_poll_partial_preserves_prev");

                check(write(master, part2, strlen(part2)) == (ssize_t)strlen(part2), "pty_write_part2");
                nanosleep(&ts, NULL);
                check(hal_backend_poll_node(b, &nr) == 1, "pty_poll_split_completes");
                check(nr.rx_frames == 2, "pty_split_rx_frames");
                check(fabs(nr.sonar_m - 3.75) < 1e-6, "pty_split_sonar");
                check(fabs(nr.lidar_m - 18.25) < 1e-6, "pty_split_lidar");
                check(fabs(nr.radar_m - 88.0) < 1e-6, "pty_split_radar");
                check(fabs(nr.radar_vel_mps - 4.25) < 1e-6, "pty_split_radar_vel");
                check(fabs(nr.temp_c - 23.5) < 1e-6, "pty_split_temp");
                check(fabs(nr.pressure_hpa - 1009.8) < 1e-6, "pty_split_pressure");
                check(fabs(nr.imu_g - 1.15) < 1e-6, "pty_split_imu_g");
                check(nr.btn_arm == 0, "pty_split_btn_arm");
                check(nr.btn_abort == 1, "pty_split_btn_abort");
                check(nr.crc_errors == 5, "pty_split_crc_errors");

                /* Overflow line resync check. */
                char junk[602];
                memset(junk, 'x', 600);
                junk[600] = '\n';
                junk[601] = '\0';
                const char *after_junk = "{\"sonar_m\":9.5,\"btn_abort\":0}\n";
                check(write(master, junk, 601) == 601, "pty_write_overflow");
                check(write(master, after_junk, strlen(after_junk)) == (ssize_t)strlen(after_junk),
                      "pty_write_after_overflow");
                nanosleep(&ts, NULL);
                check(hal_backend_poll_node(b, &nr) == 1, "pty_poll_after_overflow");
                check(nr.rx_frames == 3 && fabs(nr.sonar_m - 9.5) < 1e-6 && nr.btn_abort == 0,
                      "pty_overflow_resync_values");

                hal_backend_close(b);
            }
        }
        close(master);
    }

    if (failures == 0) {
        printf("{\"backend_test\":\"passed\"}\n");
        return 0;
    }
    fprintf(stderr, "{\"backend_test\":\"failed\",\"failures\":%d}\n", failures);
    return 1;
}
