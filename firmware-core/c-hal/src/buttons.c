/*
 * buttons.c - debounce and press/hold detection for panel buttons.
 *
 * Debounce rule: a raw level must remain stable for debounce_us before it
 * becomes the stable level. This is a classic integrator debounce: cheap,
 * deterministic and easy to test, and it does not depend on wall time --
 * the caller supplies the monotonic timestamp.
 */
#include "buttons.h"

#include <string.h>

void hal_button_init(hal_button_t *btn, const hal_button_config_t *cfg) {
    memset(btn, 0, sizeof(*btn));
    if (cfg) btn->cfg = *cfg;
    if (btn->cfg.debounce_us == 0) btn->cfg.debounce_us = 30000;
    if (btn->cfg.hold_us == 0) btn->cfg.hold_us = 1500000;
}

uint32_t hal_button_update(hal_button_t *btn, uint32_t raw_pressed,
                           uint64_t now_us) {
    if (!btn) return 0;
    const uint32_t raw = raw_pressed ? 1u : 0u;

    if (raw != btn->raw_pressed) {
        btn->raw_pressed = raw;
        btn->raw_changed_us = now_us;
        return 0; /* candidate level, not yet stable */
    }

    /* Stable long enough to be believed. */
    if (raw != btn->stable_pressed &&
        now_us - btn->raw_changed_us >= btn->cfg.debounce_us) {
        btn->stable_pressed = raw;
        if (raw) {
            btn->pressed_at_us = now_us;
            btn->hold_reported = 0;
            btn->events++;
            return HAL_BTN_EVENT_PRESS;
        }
        return HAL_BTN_EVENT_RELEASE;
    }

    /* Long press: reported once per press, after hold_us. */
    if (btn->stable_pressed && !btn->hold_reported &&
        now_us - btn->pressed_at_us >= btn->cfg.hold_us) {
        btn->hold_reported = 1;
        return HAL_BTN_EVENT_HOLD;
    }
    return 0;
}

uint32_t hal_buttons_poll(hal_button_t *btns, uint32_t count,
                          const uint32_t *raw, uint64_t now_us) {
    uint32_t action = HAL_BTN_NONE;
    for (uint32_t i = 0; i < count; i++) {
        const uint32_t event = hal_button_update(&btns[i], raw[i], now_us);
        if (event == HAL_BTN_EVENT_PRESS && action == HAL_BTN_NONE) {
            action = btns[i].cfg.action;
        }
    }
    return action;
}
