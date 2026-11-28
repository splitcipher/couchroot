# Couchroot project guidance

Use the current repository checkout. Keep UI development, UI deployment, and full
device setup distinct; the user's requested scope determines which workflow runs.

| Task | Entry point |
| --- | --- |
| Design or change the UI | [UI skill](.agents/skills/samsung-tv-ui/SKILL.md) |
| Deploy, inspect, or recover a TV | [Operations skill](.agents/skills/samsung-tv-ops/SKILL.md) |
| Local preview and browser checks | [UI development](docs/guides/ui-development.md) |
| Update just the Hub package | [UI deployment](docs/guides/ui-deployment.md), `bin/deploy-ui` |
| Full device setup/recovery | [Setup guide](docs/guides/tv-setup.md), `bin/tv-setup` |
| QN90A root SSH control plane | [SSH control plane](docs/guides/ssh-control-plane.md), `TV_SETUP_SSH_STATE` |

On the QN90A, prefer the root SSH transport (`TV_SETUP_SSH_STATE`) when its
private state directory is configured; it does not need SDB or Developer Mode
loopback. Use SDB for the S90D (SSH is offline preparation only), first-time
setup, reviewed app cleanup, SSH service upgrade/rollback, and recovery.

`web/` is the shipped interface; `preview/` serves that same source with simulated
APIs. Keep browser tooling out of signed packages. Preserve remote navigation,
saved preference keys, the Samsung Home fallback, and QN90A's older browser support.

Use the shared setup engine for signing, identity checks, backups and journals.
Device targets and signing trust live in private site configuration. Keep signed
packages, credentials, raw logs and device identities outside Git. Source changes
alone do not authorize device deployment.

Validate changes at the affected boundary: `npm test` for UI/preview,
`python3 -m unittest discover -s tests -p '*_test.py'` for setup/deployment,
and skill validation when editing skills. Report local tests separately from
actual device verification. See [CONTRIBUTING.md](.github/CONTRIBUTING.md) for release work.

For fast local iteration, the same Python tests also run under pytest in parallel
(`pytest -n auto` is ~7s on the current development machine; install the dev extras:
`pip install -e '.[dev]'`; worksteal distribution is preconfigured). Inner loop while
editing a module: `pytest tests/<name>_test.py` (sub-second). Broad check skipping
the one slow suite is no longer necessary. These are convenience runners only — the
`unittest` command above remains the authoritative gate, and device/sandbox
validation should use the Python tests, not `npm test` (its UI suite launches a
browser).

`tests/s90d_recovery_test.py` still runs the real generated recovery shell against
a temp filesystem. Its shared compiled utility fixture avoids starting a Python
interpreter for every simulated device utility, preserving the recovery-safety
coverage without making it a slow outlier. Keep it in normal local and CI runs.
