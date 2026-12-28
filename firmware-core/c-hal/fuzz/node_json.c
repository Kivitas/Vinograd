#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include "actuator_backend.h"

int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    char *buf = malloc(size + 1);
    if (!buf) return 0;
    memcpy(buf, data, size);
    buf[size] = '\0';
    (void)hal_backend_fuzz_node_json(buf);
    free(buf);
    return 0;
}
