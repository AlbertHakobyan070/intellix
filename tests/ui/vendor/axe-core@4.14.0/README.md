# axe-core 4.14.0 (vendored for the console's browser tests only)

Deque's accessibility engine, used by `tests/ui` to run axe's rules in Playwright: `tests/ui/conftest.py`'s `load_axe`
answers a same-origin test URL with this file through `page.route` and loads it as a `<script src>`, so the console's
CSP (`script-src 'self'`) stays as served; `add_script_tag(path=...)` would inline it, which that CSP refuses.
It is never served by the console and never imported by `src/`. Added on the owner's go of 2026-11-19 ("yes, vendor
axe-core under tests/ui/vendor").

- Source: the npm registry, `https://registry.npmjs.org/axe-core/-/axe-core-4.14.0.tgz` (published 2026-10-05).
- Tarball integrity (npm `dist.integrity`, checked on download): `sha512-9WTZxEjsZ7b13TH8JPmbV2z8CHbl80/2hm3XPEG4JgNdQLK81IBRXmSxHfMAOkSqQeRxT/0dwNDz2GOm3zzpcQ==`.
- Licence: MPL-2.0 (`LICENSE`); third-party notices in `LICENSE-3RD-PARTY.txt`. The files are unmodified.

| File | Bytes | sha256 |
|---|---:|---|
| `axe.min.js` | 652140 | `20c09fe157a8a34a30e241aaa1fcdade657734f08ab379ecfbeb7d45cc46e878` |
| `LICENSE` | 15921 | `af175b9d96ee93c21a036152e1b905b0b95304d4ae8c2c921c7609100ba8df7e` |
| `LICENSE-3RD-PARTY.txt` | 3766 | `4f8563870d0fca38bbc3e00b6f670cb7fa9f380ba9f26a7f7d1184a6b18b1653` |
