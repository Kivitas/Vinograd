/*
 * panel_sim.c - bench harness for the physical panel buttons.
 *
 * Reads "<now_us> <bitmask>" lines from stdin and prints one JSON event
 * line per debounced press/release/hold. Bit n corresponds to the action
 * (n+1) in the order ARM, DISARM, ABORT, MODE_NEXT, DEPLOY, SELFTEST.
 *
 * This exercises the real C debounce code (buttons.c) so the CLI panel
 * simulator is not a reimplementation in another language.
 *
 * Usage: panel-sim < script.txt
 */
#include "buttons.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define BUTTON_COUNT 6

int main(int argc, char **argv) {
    uint32_t debounce_us = 30000;
    uint32_t hold_us = 1500000;
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "--debounce-us") == 0) debounce_us = (uint32_t)strtoul(argv[i + 1], NULL, 10);
        if (strcmp(argv[i], "--hold-us") == 0) hold_us = (uint32_t)strtoul(argv[i + 1], NULL, 10);
    }
    static const uint32_t actions[BUTTON_COUNT] = {
        HAL_BTN_ARM, HAL_BTN_DISARM, HAL_BTN_ABORT,
        HAL_BTN_MODE_NEXT, HAL_BTN_DEPLOY, HAL_BTN_SELFTEST};
    hal_button_t buttons[BUTTON_COUNT];
    for (int i = 0; i < BUTTON_COUNT; i++) {
        hal_button_config_t cfg;
        cfg.action = actions[i];
        cfg.pin = 10 + i;
        cfg.debounce_us = debounce_us;
        cfg.hold_us = hold_us;
        hal_button_init(&buttons[i], &cfg);
    }

    unsigned long long now_us = 0;
    unsigned mask = 0;
    while (scanf("%llu %u", &now_us, &mask) == 2) {
        for (int i = 0; i < BUTTON_COUNT; i++) {
            const uint32_t raw = (mask >> i) & 1u;
            const uint32_t event = hal_button_update(&buttons[i], raw, now_us);
            if (event == HAL_BTN_EVENT_PRESS) {
                printf("{\"t_us\":%llu,\"action\":%u,\"event\":\"press\"}\n",
                       now_us, actions[i]);
            } else if (event == HAL_BTN_EVENT_RELEASE) {
                printf("{\"t_us\":%llu,\"action\":%u,\"event\":\"release\"}\n",
                       now_us, actions[i]);
            } else if (event == HAL_BTN_EVENT_HOLD) {
                printf("{\"t_us\":%llu,\"action\":%u,\"event\":\"hold\"}\n",
                       now_us, actions[i]);
            }
        }
    }
    return 0;
}
