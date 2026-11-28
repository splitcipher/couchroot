# SSH control plane

The SSH control plane drives QN90A inspection and changes over a
host-key-pinned root SSH connection (`tvsetup/ssh_transport.py`) to the TV's
managed SSH service on port 22. It is the primary way to inspect and change the
QN90A, while SDB remains the installation and recovery fallback. It replaces an
SDB session and resident root worker, and does not depend on Developer Mode,
the SDK host setting, or Developer Mode loopback. Turn it on by setting
`TV_SETUP_SSH_STATE=/path/to/PRIVATE_SSH_STATE` in your shell, and unset the
variable to return to SDB.

## At a glance

| Operation | Control plane | Status |
| --- | --- | --- |
| Status and plan (`tv-setup`) | SSH | Qualified on QN90A (`status` ~2 s vs 1+ min on SDB) |
| UI deployment (`bin/deploy-ui`) | SSH | Qualified on QN90A (2026-11-28: Hub `0.5.3` → `0.5.4`, signed forward rollback to `0.5.5`, then forward deploy to `0.5.6` with `--launch`) |
| Component setup (`bin/tv-setup`) | SSH | Qualified on QN90A: `startup` (relay install, routing rules, guarded writes), opt-in `ad-markers` (adopt/apply/verify/rollback), and scoped `verify --reboot --components` |
| Startup entry (`qn90a_early`) | SSH | Qualified on QN90A (conservative default; `--early-launch` opt-in retired on TV) |
| Reviewed app cleanup | SDB | Refused over SSH; needs the managed SDB transport |
| Service upgrade / rollback | SDB | `supervisor.py` switches the service over SDB |
| First-time service install | SDB | Research code only; not a product workflow |
| S90D operations | SDB | Offline preparation only; remote SSH refused |

## Quick start

Point `TV_SETUP_SSH_STATE` at your private QN90A SSH state directory, then run
ordinary commands:

```sh
export TV_SETUP_SSH_STATE=/path/to/PRIVATE_SSH_STATE
bin/tv-setup status --device qn90a
bin/tv-setup plan --device qn90a
bin/deploy-ui plan --device qn90a
python -m tvsetup.qn90a_early status
```

With SSH active, full setup does not require Developer Mode loopback (that rule
exists only so an SDB-acquired root worker can return). See the
[setup guide](tv-setup.md) and [UI deployment guide](ui-deployment.md) for
normal command workflows. Unset the variable to return to SDB:

```sh
unset TV_SETUP_SSH_STATE
```

## What the state directory holds

Keep `PRIVATE_SSH_STATE` private and outside Git. It holds two files:

- `client_rsa` — the private RSA identity matching the single public key
  authorized for `root` on the TV.
- `known_hosts` — the pinned host key for the TV's configured address
  (`TV_ADDRESS`).

Before opening any connection, `SshTransport` (`tvsetup/ssh_transport.py`)
checks both paths and refuses the run if:

- either file is missing, is not a regular file, or is a symlink;
- `client_rsa` has any group or other permission bits set (mode bits `0o077`
  must be zero, such as `0600`);
- `known_hosts` does not contain exactly one non-empty entry with at least
  three fields, or its host field does not match `host` for the selected device
  in private `site.json`.

OpenSSH runs with `-F /dev/null`, `IdentitiesOnly=yes`, `BatchMode=yes`,
`PasswordAuthentication=no`, `StrictHostKeyChecking=yes`,
`UserKnownHostsFile` pointing at the state directory's `known_hosts`, and
`GlobalKnownHostsFile=/dev/null`. On startup, `SshTransport` runs the read-only
identity probe, runs the managed guard, and verifies UID `0`.

## How operations behave

- **Bounded single invocations**: each operation runs one bounded `ssh` call
  (`-T`, port 22, 10 s connect timeout, 5 s keepalive with 3 probes,
  per-operation timeout) with the script sent on standard input. Forwarding,
  PTYs, and subsystems (such as sftp/scp) are disabled.
- **Journalling and unknown outcomes**: every submission is written atomically
  to the run's private evidence before `ssh` starts (`submitted`) and again on
  completion (`completed`) or timeout (`timed-out`). Nothing is retried. A
  timeout or OpenSSH exit code 255 (connection, authentication, or host-key
  failure) fails as an unknown outcome; inspect the recorded evidence file and
  read live state back instead of blindly repeating the command.
- **File publication**: uploads write exact bytes to a unique sibling temporary
  file (`umask 077`), refuse an existing target or symlink, verify the SHA-256
  digest on the TV, apply permissions and optional Smack label, recheck target
  absence, and rename into place without overwriting.
- **Package installation**: `.wgt` and `.tpk` packages stage root-only under
  `/opt/usr/home/owner/share/tmp/sdk_tools`, register a cleanup trap, confirm
  no other installer is running, verify non-symlink parents, `0:0` ownership,
  and SHA-256, apply `0444` and Smack label `User`, re-verify SHA-256, and run
  `/usr/bin/pkgcmd`.
- **Hub activation (`--launch` / `--activate`)**: submits one transient
  `systemd-run` oneshot unit as UID `5001`, GID `100`, Smack label `User` with
  the owner session D-Bus and `XDG_RUNTIME_DIR` environment so `app_launcher`
  runs in the owner session. For UI deployments (`bin/deploy-ui --launch`), it
  then polls `memory/appfw/current_fullscreen_appid` for up to 15 seconds until
  Minimal Hub settles in the foreground.
- **Credential redaction**: privileged reads omit raw stdout from per-command
  journal records and use the same pairing-credential redaction as the SDB
  worker.
- **Transport binding**: each setup journal records its transport (`ssh`,
  `sdb`, or `agent`). Resume and rollback refuse to switch channels during
  recovery.

## Service lifecycle

The managed QN90A SSH service lives in research code
([QN90A SSH service README](../../research/qn90a-ssh-service/README.md)): a
`netcoreapp3.1` C# server and Python tooling, not part of the installable
`tvsetup` product package. It listens on port 22 on `TV_ADDRESS`, accepts one
authorized RSA public key for `root`, and disables passwords, forwarding,
subsystems, and PTYs.

The TV's HitComp boot hook (an AWK entry rendered through
`tvsetup/early_hook.py`) starts the restart supervisor (`supervise.sh.in`) by
verifying its SHA-256 and feeding it on standard input:

- **Singleton and hash checks**: `flock` on `supervisor.lock` keeps one
  supervisor per boot (the service does not inherit the lock). Before every
  start it verifies the runtime host and `SshService.dll` hashes and exits on
  changed bytes.
- **Restart policy and back-off**: exit `0` (orderly `TERM`) and exit `64`
  (configuration error or duplicate instance) end supervision. Other exits
  (including `70` for post-startup listener failure) restart with 2, 5, 15, and
  60 s back-off while runs last under 60 s.
- **Stop flag**: creating a `stop` file in the runtime directory ends
  supervision so a deliberate stop is never restarted.

Use `research/qn90a-ssh-service/supervisor.py` to manage the QN90A supervisor
(the older `persistence.py` carries pre-supervisor pins and refuses the current
installation):

- `plan` — renders the supervisor script and HitComp hook offline with digests.
- `upgrade --state PRIVATE_SSH_STATE` — stages `SshService.dll` over SSH, keeps
  `*.pre-supervisor` backups, and switches the service over SDB.
- `verify --state PRIVATE_SSH_STATE [--crash-test]` — checks root SSH readiness
  and recent `service.log` lines; `--crash-test` sends `SIGKILL` to verify
  automatic restart.
- `rollback --state PRIVATE_SSH_STATE` — sets `stop`, restores the
  `*.pre-supervisor` hook and service over SDB, starts the prior build, and
  verifies hashes over SSH.

## When to use SDB instead

- **Reviewed app cleanup**: `SshTransport` refuses cleanup operations; unset
  `TV_SETUP_SSH_STATE` to use the managed SDB transport.
- **SSH service upgrade or rollback**: `supervisor.py` switches the service
  over SDB so a bad build is never repaired through itself.
- **Recovery when SSH does not answer**: keep SDB available as the fallback
  (boot-hook startup has repeated across 24 software reboots, but AC mains
  power cycles and sleep/wake under the final configuration still need owner
  confirmation).
- **Anything on the S90D**: SSH on the S90D is offline preparation only; every
  remote entry point refuses that profile.
- **First-time service installation**: the service is research-directory code
  and not a documented product installation workflow.

## Qualification status

All on-TV observations below are from **2026-11-28** on one QN90A TV
(`QN85QN90AAFXZA`, firmware `T-NKM2AKUC-2310.0`):

| Area | Status (2026-11-28) |
| --- | --- |
| Read paths (`status`, `plan`, snapshot) | Observed: snapshot ~1.2 s, `status` ~2 s (1+ min on SDB) |
| Setup mutations over SSH only | Observed: signed relay install (`MiniHubBoot` `0.2.10`) with recovery enrolled, routing-rule removal/restore, guarded file publication, and opt-in `ad-markers` adopt/apply/rollback/re-apply/verify |
| UI deployment (`bin/deploy-ui`) over SSH | Observed: Hub `0.5.3` → `0.5.4`, signed forward rollback to `0.5.5`, then forward deploy to `0.5.6` with `--launch` owner-session activation, foreground settle wait, and `D2TV=ISPBound` preserved (`is_ispbound=1`) |
| Package rollback over SSH | Observed once: `bin/deploy-ui rollback` forward-version signed recovery (`0.5.4` → `0.5.5`) with exact installed-byte readback |
| Scoped reboot verification (`verify --reboot --components`) | Observed once: `bin/tv-setup verify --device qn90a --reboot --components startup --wait-seconds 180` exited `0` (~49 s) without hanging on unselected telemetry |
| Listener hardening | Observed: accept-error resilience, TCP keepalive slot release, bounded 5 s output drain, 16 sessions / 32 channels default |
| Crash restart supervision | Observed twice: `SIGKILL` restarted the service ~2 s later |
| Boot-hook startup | Observed across **24 software reboots** (1 initial qualification boot + 21 Phase 3/4 trial reboots + 2 tie-off reboots on 2026-11-28; new boot ID each time, no SDB or manual start). **Limits:** software reboots via DeviceD only; AC mains unplug/replug and same-boot sleep/wake under the current Hub `0.5.6` + `ad-markers` state remain to be confirmed at the TV |
| `supervisor.py rollback` | Observed once against a boot-started supervisor, then re-applied |
| Reviewed app cleanup over SSH | **Not supported** (refused; requires managed SDB) |
| First-time service installation | **Not a product workflow** (research code only) |
| S90D remote SSH | **Not supported** (offline preparation only; refused) |

## Troubleshooting

- **Connection refused or timed out**: check that the TV is powered on and on
  the LAN, then run `supervisor.py verify --state PRIVATE_SSH_STATE`. If SSH
  still does not answer, unset `TV_SETUP_SSH_STATE` and inspect or recover over
  SDB (run `supervisor.py rollback` if an upgrade broke startup).
- **Host key mismatch**: OpenSSH exits 255 under `StrictHostKeyChecking=yes`.
  Never bypass the check or replace `known_hosts` blindly; the pin is
  deliberate. Confirm `site.json` addresses the right TV and inspect the TV
  over SDB.
- **"Outcome unknown" after timeout or lost connection**: open the private JSON
  evidence record cited in the error and read live state back with
  `bin/tv-setup status --device qn90a`. Do not blindly repeat mutations;
  reconcile with `--resume` or `rollback` once state is confirmed.
- **Refused identity or pin file**: ensure `client_rsa` and `known_hosts` under
  `PRIVATE_SSH_STATE` are regular non-symlink files, `client_rsa` is owner-only
  (such as `chmod 600`), and `known_hosts` has one entry matching the device's
  `host` in `site.json`.
- **Run refuses to resume over a different transport**: the journal records
  `ssh`, `sdb`, or `agent` and blocks channel switches during recovery. Match
  the recorded transport: set `TV_SETUP_SSH_STATE` for `ssh`, unset it for
  `sdb`, or pass `--agent` for `agent`.
