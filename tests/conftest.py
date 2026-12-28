"""Shared Hypothesis settings and strategies.

Guarded so that pytest still collects the other tests where Hypothesis is not installed.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

try:
    from hypothesis import settings, strategies as st
except ImportError:
    st = None

if st is not None:
    settings.register_profile("vinograd", deadline=None)
    settings.load_profile("vinograd")

    UINT64_MAX = 2**64 - 1
    uint64s = st.integers(0, UINT64_MAX)
    finite_floats = st.floats(allow_nan=False, allow_infinity=False)
    nonfinite_text = st.sampled_from(["nan", "NaN", "-nan", "inf", "-inf", "Infinity", "-Infinity", "1e309", "-1e309"])
    malformed_text = st.sampled_from(["1.#INF", "1,5", "1.2.3", "0x10", "--1", "1e", "abc", " ", "."])
    # Not a timestamp or sequence number: signs, padding, fractions, exponents, overflow.
    bad_uint_text = st.one_of(
        st.sampled_from(["+1", "-1", " 1", "1 ", "1.0", "1e6", "1_000", "\u00b2", "\uff11", "1\x00"]),
        st.integers(min_value=2**64).map(str),
        nonfinite_text,
        malformed_text,
    )
    increasing_timestamps = st.lists(uint64s, min_size=1, max_size=8, unique=True).map(sorted)

    # Pieces of hostile artifact paths. "out_dir", "out_file" and "inside" are links made by the test.
    path_parts = st.one_of(
        st.sampled_from(
            [
                "..",
                ".",
                "",
                "sub",
                "data.csv",
                "out_dir",
                "out_file",
                "inside",
                "secret.csv",
                "bundle-evil",
                "..\\",
                "..\\..\\secret.csv",
                "\\\\server\\share",
                "\\\\?\\C:",
                "//server/share",
                "C:",
                "~",
                "\x00",
            ]
        ),
        st.text(max_size=8),
    )
    artifact_paths = st.builds(
        lambda prefix, parts, separator: prefix + separator.join(parts),
        st.sampled_from(["", "", "", "/", "//", "\\", "\\\\", "\\\\?\\"]),
        st.lists(path_parts, min_size=1, max_size=6),
        st.sampled_from(["/", "/", "\\"]),
    )
