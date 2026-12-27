#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <unistd.h>

#include "sim_engine.hpp"

extern "C" int LLVMFuzzerTestOneInput(const uint8_t *data, size_t size) {
    char path[] = "/tmp/vinograd-tsr1-XXXXXX";
    int fd = mkstemp(path);
    if (fd < 0) return 0;
    size_t written = 0;
    while (written < size) {
        ssize_t n = write(fd, data + written, size - written);
        if (n <= 0) break;
        written += (size_t)n;
    }
    close(fd);

    Recorder rec;
    std::string header;
    if (rec.open_read(path, header)) {
        uint64_t seq = 0;
        hal_reading_t r{};
        while (rec.read(seq, r)) {
        }
    }
    rec.close();
    unlink(path);
    return 0;
}
