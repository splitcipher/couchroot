# Deploy the Hub UI

Use `bin/deploy-ui` to update **only Minimal Hub** on an already configured S90D or
QN90A. It reuses the setup engine's model/identity checks, signing trust, forward
package version, backup, content readback and recovery journal. Use
[`tv-setup`](tv-setup.md) for first-time setup and other device components.

On the QN90A, `bin/deploy-ui` uses the host-key-pinned root
[SSH control plane](ssh-control-plane.md) when `TV_SETUP_SSH_STATE` is set, with
SDB and `--agent` as fallbacks; on the S90D, use SDB or `--agent` (SSH is
offline preparation only). On 2026-11-28, QN90A SSH UI deployment (`--launch`
owner-session activation and foreground settle wait), signed forward-version
package rollback (`bin/deploy-ui rollback`), and `D2TV=ISPBound` source
registration preservation were all exercised live on the owner's QN90A. Visual
presentation, remote navigation, and playback still require owner confirmation
at the TV.

## Normal update

```sh
bin/deploy-ui plan --device qn90a
bin/deploy-ui apply --device qn90a --launch --yes
bin/deploy-ui verify --device qn90a
```

Substitute `s90d` for the other model. Select one TV at a time. `plan` and `verify`
inspect the TV; they are not offline commands. `apply` runs `npm test`, prepares
and signs from current source, prints one summary, then updates in place. Omit
`--yes` for an interactive confirmation. Without an interactive terminal,
explicit `--yes` is required.

Before an update, set `TV_SETUP_RECOVERY_DIR` to a private directory containing
the matching prior signed Hub package. Preparation refuses an update without
that verified inverse; a file archive alone is insufficient. Apply/readback
failure automatically attempts signed recovery after installer reconciliation.
An uncertain recovery remains pending and must be inspected without replaying
installation. These requirements apply to SSH, SDB and loopback agent updates.

Both selections build the same unified Hub runtime assets, while model-specific
manifest metadata comes from the device profile (`tvsetup/profiles/qn90a.json`
adds `D2TV=ISPBound` so QN90A UI updates preserve quiet-boot source registration;
S90D omits it). Runtime model detection
selects model-specific behavior; each TV still uses its own signing profile,
identity checks, backup and recovery journal.

### Update over root SSH (QN90A)

On a QN90A with the managed SSH service installed, set `TV_SETUP_SSH_STATE` to
the private state directory (`client_rsa` and single-entry `known_hosts`) before
running `bin/deploy-ui`:

```sh
export TV_SETUP_SSH_STATE=PRIVATE_SSH_STATE
bin/deploy-ui plan --device qn90a
bin/deploy-ui apply --device qn90a --launch --yes
bin/deploy-ui verify --device qn90a
```

No SDB session, Developer Mode host setting or root agent enrollment is needed.
The host still runs UI tests, signs the WGT and checks device identity, then
stages the signed package root-only, verifies its digest, makes it readable and
installs it with the TV's own `pkgcmd`. With `--launch`, SSH runs `app_launcher`
in the owner session (`User=5001`, owner kdbus/runtime env) and polls
`memory/appfw/current_fullscreen_appid` for up to 15 s until Hub settles in the
foreground before recording activation complete. Each SSH operation is one bounded
invocation journalled before and after in private evidence and is never retried;
a timeout or lost connection is an unknown outcome to inspect. The run journal
records transport `ssh`, and `resume` or `rollback` refuses to continue over a
different transport. See [how operations behave](ssh-control-plane.md#how-operations-behave).

Qualification status (2026-11-28): on the owner's QN90A, `bin/deploy-ui apply`
(Hub `0.5.3` → `0.5.4`), `bin/deploy-ui rollback` (signed forward recovery
`0.5.4` → `0.5.5`), `bin/deploy-ui apply --device qn90a --launch --yes` (Hub
`0.5.5` → `0.5.6`), and `bin/deploy-ui verify` all completed over SSH with exact
installed-byte readback, owner-session Hub activation, and `D2TV=ISPBound`
preserved. Installed readback and framework foreground do not establish painted
pixels, remote input, or playback; see
[qualification status](ssh-control-plane.md#qualification-status).

Unset `TV_SETUP_SSH_STATE` to use SDB (required on the S90D, where SSH is
offline preparation only, and available as the fallback on the QN90A). Use
`--agent` below when updating through an enrolled loopback root agent instead.

### Update while Developer Mode uses loopback

An enrolled agent with native Hub-deployment support can carry the same UI-only
workflow without changing Samsung's Host PC IP away from `127.0.0.1`:

```sh
bin/deploy-ui plan --device qn90a --agent PRIVATE_RUN/client.json
bin/deploy-ui apply --device qn90a --agent PRIVATE_RUN/client.json --launch --yes
bin/deploy-ui verify --device qn90a --agent PRIVATE_RUN/client.json
```

Use the client enrollment for the selected TV, not the other TV's credentials.
The agent must report a ready native worker and `hub_deployment` schema 1. An
older agent must be updated and verified through the normal agent-deployment
workflow first; `deploy-ui` does not fall back to SDB or enable public shell
execution.

The host still runs UI tests, builds and verifies the signed WGT, prints the plan,
and requires approval. The agent exposes only fixed MiniHub001 snapshot, backup,
backup-verification, staged-install and launch operations. Requests contain no
shell or arbitrary paths. Each install is bound to the selected device, firmware,
architecture, boot, current package version and exact before/after content hashes.
The staged upload digest, managed registration and installed bytes are checked.

Resume and rollback must use the same transport recorded in the journal:

```sh
bin/deploy-ui resume --device qn90a --agent PRIVATE_RUN/client.json --run RUN_ID --yes
bin/deploy-ui rollback --device qn90a --agent PRIVATE_RUN/client.json --run RUN_ID --yes
```

`--agent` is intentionally rejected by full `tv-setup` and launcher scopes. Direct
on-TV `pkgcmd` installation and installed-byte readback completed on both owned
TVs on 2026-10-26. Physical launch and remote-navigation behavior still require
separate hardware acceptance.

`--launch` closes/reopens Hub after the update and checks its foreground app ID.
It interrupts the current screen. Omit it to let the UI load at its next normal
start. No reboot, Home routing, native helper restart, app cleanup, or NAS changes
are requested by this workflow.

Saved favorites and app settings remain in the installed app's data directory;
there is no uninstall. Full-setup choices remain unchanged, including when none
were saved before. The shared ownership ledger records the new package hashes.
Saved component selections, exclusions and old artifact overrides are ignored:
UI deployment always builds the current Hub source for the selected model.

## Prerequisites

- Install JavaScript/browser dependencies with `npm ci` and
  `npx playwright install chromium`.
- Use Python 3.12+ and the host dependencies from the [setup guide](tv-setup.md).
- Configure private `site.json` and enrolled signing trust as described there.
  Use `--site /path/to/site.json`, `TV_SETUP_SITE`, or the standard
  `~/.config/samsung-tv-hub/site.json` location.
- Use the existing toolkit and Tizen signer (`TIZEN` can select its executable).
  No credentials or target addresses belong in the repository.

To inspect command selection without tests, signing or device contact:

```sh
bin/deploy-ui apply --device qn90a --launch --dry-run
```

`--dry-run` prints the intended workflow; it does not validate prerequisites or
prove that a deployment would succeed. `--json` supports machine-readable setup
summaries; test output goes to stderr. Mutating JSON calls require `--yes`.

During a separately authorized temporary SDK-host maintenance window, Samsung's
HTTP `developerIP` field can still report the prior address. Set
`TV_SETUP_LIVE_SDK_HOST=1` for the deployment commands to require exact live
`vconftool` readback through a connected SDK session instead. This does not change
the setting, enable Developer Mode or relax model, physical identity, firmware,
hash or signing checks. Missing, mismatched, failed or incomplete SDK readback
stops the operation. Arrange and journal the host transition and restoration
separately; restore the original value on completion or abort. Omit the variable
outside that window. The default HTTP admission check remains unchanged.

## Recovery

The summary gives a run ID. Logs and signed packages stay under
`TV_SETUP_STATE` (default: the toolkit's `setup/` directory). UI and full setup
share locks, pending-run checks and the ownership ledger.

```sh
bin/deploy-ui resume --device qn90a --run RUN_ID --yes
bin/deploy-ui rollback --device qn90a --run RUN_ID --yes
```

These commands accept only UI deployment journals. Use `tv-setup` for a full-setup
run. Recovery must also use the same transport recorded in the journal (`ssh`,
`sdb` or `agent`): keep `TV_SETUP_SSH_STATE` set (or unset) to match the
original run. Keep the site/trust configuration and retained packages for recovery;
destination or trust drift blocks it. Source revisions are provenance and do not
require the original checkout. Recovery does not rerun browser tests.

An uncertain installation is not retried automatically. Inspect its private log
and confirm the installer is idle before explicitly using
`resume --retry-unchanged`. An uncertain foreground launch also requires inspection;
the command does not repeat the launch or reboot the TV. In that case the command
returns an error, while the verified installation remains complete in its journal
with an uncertain activation note. Use `verify` and inspect the TV before asking
for another launch; there is no incomplete package installation to resume.

For an automatic package rollback, set `TV_SETUP_RECOVERY_DIR` to a private
directory containing the matching, previously signed WGT before applying. The
engine checks it against the installed content and enrolled signing identity.
An installed-file backup alone is **not** an installable rollback package. If a
matching WGT is absent, the summary reports that limitation; rollback can require
manual package recovery and returns exit code 3.

## Verification limits

Automated checks validate the selected model and installed package content.
On the TV, confirm the new screen, arrows/OK/Back, saved favorites, an app launch,
and the Samsung Home fallback. Browser fixtures and installer completion do not
establish visual, playback, Home-key or reboot behavior.

Direct use of `scripts/sign.py` has the same site/trust requirement: `--site` is
optional only because `TV_SETUP_SITE` or the standard site.json location can
supply it. A named SDK signing profile alone is insufficient.
