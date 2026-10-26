# Contributing to Couchroot

Original contributions are made under the project's [0BSD license](../LICENSE).
Preserve existing third-party notices and document the origin of copied code.

Couchroot is a personal project and outside contributions are welcome. AI coding
assistants are used throughout it; AI-assisted contributions are fine, provided
you understand the change and describe how you tested it.

Use an isolated branch. Keep changes focused, document behavior and add tests for
meaningful failures. Run the offline checks in docs/project/release-readiness.md. Do not
contact or modify someone else's TV or NAS, and do not treat mocked device state
as hardware validation. Live mutations require the device owner's authorization.

CI runs independent Node 24 browser checks and a Python 3.12/3.14 setup matrix on
Linux, with shared static checks and retained managed adapters, native worker,
ARM launcher builds and QN90A saver checks. Splitting the matrices avoids
repeating Chromium and reproducibility work for every Python version.
A focused macOS 14/Python 3.12 job covers setup, installer and UI deployment.
ARM64 parity runs the real native workers and process observer in an
isolated container. Actions and pulled images are pinned. Dependabot proposes weekly Actions,
npm, pip and Dockerfile updates; it does not update the Emscripten container or
.NET SDK `docker run` image embedded in `validate.yml`. Review those manually.
Docker runtime major updates and the test image's Python minor are deliberate.
The collector's Bullseye base is excluded from automatic updates: changing its
version or digest requires a fresh byte-identity review. CI runs on pull requests and `main`; use the manual workflow
trigger for a branch without a PR. See the [remaining opt-in suites](../tests/worker-parity/README.md#ci-coverage)
and [validation details](../docs/project/release-readiness.md#validation-and-reproducibility).

New firmware/model support needs a separate reviewed profile, original resource
hashes, model-specific transport evidence and a documented recovery path. Never
weaken firmware, signature, package protection or cleanup allowlist checks to make
a test pass. Never copy S90D writable-cache assumptions or offsets into QN90A.
NAS changes must preserve all device identities, credentials and history.

Submit only redacted reproduction steps. Fixtures use reserved example addresses
and synthetic identities/tokens. Never commit real journals, signing material,
raw backups, vendor binaries or device/account identifiers. Follow SECURITY.md
for vulnerability reporting. A change description must distinguish local tests,
read-only observations and owner-authorized hardware mutations.

## Formatting

Install the pinned tools with `npm ci` and
`python3 -m pip install --require-hashes -r .github/requirements-format.txt`.
Run `npx prettier --write "agent/service/**/*.js"` and
`ruff format tvsetup scripts`. Check with `npm run format:check` and
`ruff format --check tvsetup scripts`. Vendor JavaScript is excluded; `web/` is
outside this formatting scope. Use `.git-blame-ignore-revs` when reviewing blame.
