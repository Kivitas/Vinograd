# Vendored test dependency: axe-core

Used only by `tests/test_offline_accessibility.py`. It is never embedded in a generated review page.

| | |
|---|---|
| Package | [`axe-core`](https://www.npmjs.com/package/axe-core) |
| Version | 4.14.1 |
| Licence | MPL-2.0 (`LICENSE`; third-party notices in `LICENSE-3RD-PARTY.txt`) |
| Source | `npm pack axe-core@4.14.1` from the npm registry, files copied unmodified |
| Tarball integrity | `sha512-FHfa+lmNjQZfJz1q8wKqIDwC6DExcHt/pkjNQb09a3NPjCKg2rhu5qb2S4r76ASyFNNtuFooJpZe37OgudVGtQ==` |
| `axe.min.js` SHA-256 | `29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c` |

To update, pack the new version, check it against `npm view axe-core@<version> dist.integrity`, copy the three
files and change this table. The test fails if `axe.min.js` does not match the SHA-256 above.
