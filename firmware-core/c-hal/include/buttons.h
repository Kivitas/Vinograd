/*
 * buttons.h - physical panel buttons (arm, abort, mode, deploy).
 *
 * The board wires GPIO to these pins; this layer debounces raw reads
 * into stable events. It never performs an action itself: it reports an
 * event, and the flight computer decides (with its own interlocks) what
 * that means. That separation is why a stuck button cannot directly
 * command an actuator.
 *
 * A BSP supplies `raw_pressed` from its GPIO driver. The CLI panel
 * simulator (tools/panel_sim.py) drives the same state machine for
 * bench testing without hardware.
 */
#ifndef HAL_BUTTONS_H
#define HAL_BUTTONS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Panel actions. Values are stable: they appear in config/audit files. */
#define HAL_BTN_NONE        0u
#define HAL_BTN_ARM         1u
#define HAL_BTN_DISARM      2u
#define HAL_BTN_ABORT       3u
#define HAL_BTN_MODE_NEXT   4u
#define HAL_BTN_DEPLOY      5u
#define HAL_BTN_SELFTEST    6u

#define HAL_BTN_EVENT_PRESS   1
#define HAL_BTN_EVENT_RELEASE 2
#define HAL_BTN_EVENT_HOLD    3  /* held beyond hold_us */

typedef struct {
    uint32_t action;
    int pin;
    uint32_t debounce_us;  /* e.g. 30000 = 30 ms */
    uint32_t hold_us;      /* e.g. 1500000 = 1.5 s long press */
} hal_button_config_t;

typedef struct {
    hal_button_config_t cfg;
    uint32_t raw_pressed;
    uint32_t stable_pressed;
    uint64_t raw_changed_us;
    uint64_t pressed_at_us;
    uint32_t hold_reported;
    uint32_t events;
} hal_button_t;

void hal_button_init(hal_button_t *btn, const hal_button_config_t *cfg);

/* Feed a raw sample (from GPIO or the panel simulator). Returns one of
 * HAL_BTN_EVENT_* when a debounced transition or hold occurs, else 0. */
uint32_t hal_button_update(hal_button_t *btn, uint32_t raw_pressed, uint64_t now_us);

/* Applies a debounce rule to a list of buttons; returns the action of the
 * first button that emitted a PRESS event this sample (or HAL_BTN_NONE). */
uint32_t hal_buttons_poll(hal_button_t *btns, uint32_t count,
                          const uint32_t *raw, uint64_t now_us);

#ifdef __cplusplus
}
#endif
#endif /* HAL_BUTTONS_H */
