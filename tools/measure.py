#!/usr/bin/env python3
"""Run a command and report wall time + peak child RSS as JSON.

Used by the acceptance suite because /usr/bin/time is not guaranteed to
exist on minimal hosts. RSS is the kernel-reported peak of the child
process (resource.RUSAGE_CHILDREN), not an estimate.
"""

from __future__ import annotations

import json
import resource
import subprocess
import sys
import time


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"error": "usage: measure.py <command> [args...]"}), file=sys.stderr)
        return 2
    started = time.perf_counter()
    # Child output goes to stderr so stdout stays one parseable JSON object.
    proc = subprocess.run(sys.argv[1:], stdout=sys.stderr)  # noqa: S603 (argv list, no shell)
    elapsed = time.perf_counter() - started
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    print(
        json.dumps(
            {
                "seconds": round(elapsed, 4),
                "max_rss_kb": usage.ru_maxrss,
                "exit_code": proc.returncode,
            }
        )
    )
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
