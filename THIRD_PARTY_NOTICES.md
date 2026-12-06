# Third-party notices

This file records third-party components used by ResilienceLab and the licence
metadata observed for them. ResilienceLab itself is licensed under the Apache
License, Version 2.0 (`LICENSE`, `NOTICE`); this file does not change that.

Versions below are taken from `host/requirements.lock`, `ui/package.json` and
`ui/package-lock.json`. Licence identifiers were read from the installed
package metadata in the project `.venv` (`importlib.metadata`) and from
`ui/node_modules/*/package.json` for top-level npm packages. Where the
metadata does not state an exact variant, that is recorded rather than guessed.

## Vendored C++ header: nlohmann/json

| Component | Version | Licence | Location |
| --- | --- | --- | --- |
| nlohmann/json (single-header) | 3.11.3 | MIT | `target/vendor/nlohmann/json.hpp` |

Copyright (c) 2013-2022 Niels Lohmann.

The full MIT text is shipped with the header at
`target/vendor/nlohmann/LICENSE.MIT` and is incorporated here by reference.
The header is used by the native v1 contract validator and the gateway; it is
not modified.

## Python dependencies

Environment: CPython 3.12 on Windows x86-64. The lock file pins versions and
wheel SHA-256 hashes; install with `--require-hashes --only-binary=:all:`.

| Package | Version | Licence observed |
| --- | --- | --- |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| colorama | 0.4.6 | BSD (UNKNOWN exact variant; classifier says "BSD License") |
| fastapi | 0.165.2 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.21 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-specifications | 2025.9.1 | MIT |
| opentelemetry-api | 1.46.1 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pluggy | 1.7.0 | MIT |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| Pygments | 2.21.0 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| PyYAML | 6.0.4 | MIT |
| referencing | 0.37.0 | MIT |
| rpds-py | 2026.9.1 | MIT |
| setuptools | 84.2.1 | MIT |
| starlette | 1.10.0 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| uvicorn | 0.55.0 | BSD-3-Clause |
| wheel | 0.48.0 | MIT |

The runtime and test extras are declared in `host/pyproject.toml`. The lock
file is the complete transitive set for this environment. `certifi` is
MPL-2.0; `opentelemetry-api` is Apache-2.0 and is pulled in by the installed
FastAPI/Starlette stack, not called directly by this project. No Python
package is vendored into this repository.

## npm dependencies

Top-level packages from `ui/package.json`:

| Package | Version | Licence |
| --- | --- | --- |
| react | 19.3.1 | MIT |
| react-dom | 19.3.1 | MIT |
| yaml | 2.9.1 | ISC |
| @testing-library/jest-dom | 7.0.1 | MIT |
| @testing-library/react | 16.3.3 | MIT |
| @testing-library/user-event | 14.6.14 | MIT |
| @types/react | 19.3.3 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @vitejs/plugin-react | 5.2.0 | MIT |
| jsdom | 27.4.0 | MIT |
| typescript | 5.9.3 | Apache-2.0 |
| vite | 7.3.8 | MIT |
| vitest | 4.1.12 | MIT |

The transitive npm set is recorded in `ui/package-lock.json` (lockfile
version 3) and installed under `ui/node_modules/`. Transitive licences are
**UNKNOWN here** and are not enumerated. A redistribution review must inspect
the lockfile and installed package metadata; at least one transitive package
observed in the current install is BlueOak-1.0.0, so "all npm dependencies are
MIT" would be false.

## QNX SDP, OpenSSL and VMware

- **QNX Software Development Platform 8.0** is not redistributed. It is
  obtained and licensed separately by the user. The cross-compiler, target
  libraries, `mkqnximage`, `tracelogger` and SDK OpenSSL are part of that
  installation. No SDK source, binary or licence file is included here.
- **OpenSSL** is linked from the licensed QNX SDK (`-lcrypto`); this repository
  does not vendor OpenSSL.
- **VMware Workstation** and the QNX guest image are not redistributed. They
  are separate products under their own terms.
- **Node.js, npm and Git** are host tools, not vendored dependencies.

## Project licence state

ResilienceLab is licensed under the **Apache License, Version 2.0**, copyright
2026 Hanpeng Ma (`LICENSE`, `NOTICE`). The licence covers this repository only,
not the third-party components above or the QNX SDP, guest images, VMware or
QEMU.

## Unknowns

- The exact BSD variant for `colorama` is not stated in the installed metadata;
  the classifier says "BSD License".
- Transitive npm licence obligations are not enumerated in this file. They
  must be determined from `ui/package-lock.json` and the installed packages
  before redistributing `ui/node_modules/` (which this repository does not
  recommend; only the source and lockfile are public).
- No separate licence file was found for the vendored nlohmann header beyond
  `LICENSE.MIT`; that file is the notice.
