# Managed root SSH service

## Status

This directory holds research-directory code for the managed root SSH service
(C# server and Python tooling). It is not part of the installable `tvsetup`
product package, and first-time installation of the service on a TV is not a
documented product workflow.

- **QN90A (`QN85QN90AAFXZA`, `T-NKM2AKUC-2310.0`):** Installed, hardened, and
  running under a restart supervisor as the primary control plane for setup; see
  the [SSH control plane guide](../../docs/guides/ssh-control-plane.md). Boot
  start of the supervised service has been observed on one boot only, and SDB
  remains the recovery path: keep Developer Mode pointed at the management
  computer until SSH boot start has repeated across several boots.
- **S90D:** **Offline preparation only.** Every remote entry point refuses that
  profile before opening a transport, making an SSH connection, or generating
  credentials. There is no CLI override for this gate.

| Device | Status | How it is started | Tool to manage it |
| --- | --- | --- | --- |
| QN90A | Installed, supervised, hardened; primary setup control plane | HitComp boot hook (`tvsetup/early_hook.py`) starting `supervise.sh.in`; independent of Developer Mode, SDK host setting, SDB and root agent | `supervisor.py` (`plan`, `upgrade`, `verify`, `rollback`); setup selects SSH via `TV_SETUP_SSH_STATE` |
| S90D | Offline preparation only; all remote entry points refused | Not installed (candidate prepares a HitComp AWK wrapper for offline review) | `manage.py prepare --device s90d` |

## Use as the setup transport

`tvsetup/ssh_transport.py` (`SshTransport`) drives setup through this service;
see the [SSH control plane guide](../../docs/guides/ssh-control-plane.md) and
[setup guide](../../docs/guides/tv-setup.md). Setting `TV_SETUP_SSH_STATE` to a
private state directory containing an owner-only `client_rsa` and a
`known_hosts` file with one host key for the configured TV address switches
`bin/tv-setup`, `bin/deploy-ui` and `python -m tvsetup.qn90a_early` to SSH;
leaving it unset uses SDB as before.

Each operation runs as a single bounded `ssh` invocation with the script on
standard input, is journalled before submission and after completion, and is
never retried on timeout or lost connection. The service listens on port 22 on
the TV's LAN address, accepts one authorized RSA public key for `root`, and
disables password auth, forwarding, subsystems (no `sftp`/`scp`) and PTYs.

## Restart supervision

`supervise.sh.in` restarts the service after a fault. The HitComp entry starts
it as a hash-checked script on standard input, between the existing agent and
the original script chain; both render through `tvsetup/early_hook.py`.

- One supervisor per boot, held by `flock` on `supervisor.lock` in the runtime
  directory. The service does not inherit the lock.
- Exit 0 (orderly `TERM`) and 64 (configuration error or another instance) end
  supervision. Anything else restarts, including 70, which the service now
  returns when its listener fails after valid startup, for example when the
  address never became available.
- Restarts back off 2, 5, 15 then 60 seconds while runs last under a minute.
- Before every start it rechecks the runtime host and service payload hashes
  and refuses changed bytes.
- A `stop` file in the runtime directory ends supervision. Rollback writes it
  before stopping the service, so a deliberate stop is never restarted.

## QN90A upgrade, verification and rollback

```sh
.venv/bin/python research/qn90a-ssh-service/supervisor.py plan
.venv/bin/python research/qn90a-ssh-service/supervisor.py upgrade  --state PRIVATE_SSH_STATE
.venv/bin/python research/qn90a-ssh-service/supervisor.py verify   --state PRIVATE_SSH_STATE --crash-test
.venv/bin/python research/qn90a-ssh-service/supervisor.py rollback --state PRIVATE_SSH_STATE
```

`upgrade` and `rollback` switch the service over SDB, so a build that fails to
start is never repaired through itself. The new build is staged over SSH and
trusted only by hash. The previous hook and service are kept beside the payload
as `*.pre-supervisor`.

The older `research/qn90a-ssh-service/persistence.py` still carries the
pre-supervisor QN90A pins and would refuse the current installation; use
`supervisor.py`.

### QN90A qualification record — 2026-11-28

On 2026-11-28, on one QN90A, the service was upgraded through `supervisor.py`:

- Live hook, service, agent, original script and Dlog hashes matched their
  recorded pins beforehand.
- Root SSH answered from the supervised service. Killing the service with
  `KILL` over SSH was followed by an automatic restart about two seconds later
  (done twice). A twelve-connection burst and a command that left a background
  process both returned correctly.
- After one owner power cycle the same day, on a new boot ID, root SSH answered
  with no SDB and no manual start: the service was running as a child of the
  hook-started supervisor with early process IDs. Boot start has been observed
  on this one boot only.
- `supervisor.py rollback` was exercised once on the TV against a boot-started
  supervisor, restoring the previous build; the upgrade was then re-applied.

## Hardening summary

For setup-transport use, the service tolerates failures that previously ended it
or locked it out until reboot:

- An error accepting or setting up one connection is logged and the listener
  continues. Fifty consecutive failures still end the process.
- Accepted sockets use TCP keepalive (30 s idle, 10 s interval, 3 probes), so a
  client that vanishes releases its session slot.
- After a command exits, output is drained for at most five seconds. A
  descendant still holding the pipes no longer withholds the exit status.
- Defaults are 16 sessions and 32 channels instead of 4 and 8, and the thread
  pool starts with 32 threads.
- The pre-authentication timer can no longer throw on its timer thread.

## S90D offline preparation

The QN90A deployment predates the explicit device/state binding below. Building
or preparing this source does not update that deployment. S90D is **offline
preparation only**: every remote entry point refuses that profile before opening
a transport, making an SSH connection, or generating credentials. There is no
CLI override for this gate.

### Device and state boundaries

Both tools require `--device qn90a|s90d` and `--state`. Device identity, destination,
firmware and trust come from the existing private `tvsetup` site configuration.
`target.json` binds a fresh private state directory to the complete configured
profile and SSH-specific pins; the ledger carries the same binding. A changed
address, identity, profile, or conflicting ledger is refused before remote I/O.
Keys are created only for an explicitly enabled remote install.

| Profile | Payload | Runtime | Unit | Original HitComp behavior |
| --- | --- | --- | --- | --- |
| QN90A | `/opt/couchroot-ssh` | `/run/couchroot-ssh` | `couchroot-ssh-manual` | Existing AWK agent and original script chain retained |
| S90D | `/opt/couchroot-ssh-s90d` | `/run/couchroot-ssh-s90d` | `couchroot-ssh-s90d` | Exact captured script backed up and invoked; no QN90A agent assumptions |

The S90D baseline hash is a captured firmware input, not proof of the live hook's
contents. Unknown live drift must be inspected before any future install.
QN90A's agent and Dlog hashes remain QN90A-only guards.

Nonempty legacy state without a target binding is deliberately refused and left
untouched. The old implicit-QN90A `prototype` and `cleanup` commands are retired;
they must not be used to adopt, replace or remove an existing deployment. A future
QN90A upgrade needs a separately reviewed migration of its verified ledger,
credentials, current hook and old directory lock. This change performs no migration.

### Prepare an offline S90D candidate

Run from the repository with its Python environment and .NET SDK available:

```sh
.venv/bin/python research/qn90a-ssh-service/manage.py prepare \
  --device s90d \
  --state /absolute/private/path/to/new-s90d-state \
  --baseline /absolute/path/to/s90d-capture/rootfs/opt/usr/share/HitComp/Hitcomp_buffer.sh
```

The baseline must match the S90D pin before any build. Preparation uses locked
NuGet restore, builds the managed payload, and writes `candidate/` with the six
runtime artifacts, the unchanged baseline, proposed AWK wrapper, launch preview,
and a hash manifest/qualification plan. It creates no SSH keys and contacts no TV.
An existing candidate is never overwritten; choose a fresh state for a new build.
Preparation requires state containing only its verified `target.json`; any ledger,
credentials, prior candidate or other state is refused before building or writing.
In particular, preparation cannot replace an installed deployment's recovery hashes.
The launch preview is an artifact for review, not an instruction to execute it.

The payload remains `netcoreapp3.1`. S90D's captured custom host loads CoreCLR
6.0.9; local build/host tests cannot establish compatibility with that host,
security labels, or firmware. Future authorized qualification must establish
manual isolated startup, authenticated protocol behavior, process context,
unsigned-AWK behavior, original-script behavior, and stop/rollback before enabling
remote operations or activating the hook. Boot and standby acceptance are separate
gates and are not covered by this preparation.

### Launch, readiness and recovery

These low-level launch, locking, signal, readiness and systemd submission
mechanics apply to the `manage.py` / S90D candidate launcher and the managed
listener itself; the live QN90A installation runs under the `supervise.sh.in`
restart supervisor described above.

Launch and rollback take the same kernel `flock` through descriptor 9, with a
10-second acquisition deadline. The root-owned runtime directory is mode 700;
the retained `launch.flock` is mode 600. A legacy `launch.lock` directory or a
symlink is refused, not removed. Detached submissions close the inherited lock
descriptor, then the child acquires its own lock and revalidates the captured hook
hash. While holding it, the child records its exec-stable PID and Linux process
start time in `launch.pid`. It closes the descriptor in a separate `exec` statement
before executing the managed host, avoiding an inherited shell backup descriptor.
Rollback can identify and stop this pending child before `service.pid` exists;
the start-time check prevents stale PID reuse from identifying another process.
Rollback restores the verified original hook while holding the lock, disabling
waiting children before stopping pending and managed processes. A delayed direct
or systemd submission must still acquire that lock and reject the restored hook,
even after launcher SIGKILL. Duplicate launchers retain the first pending owner.
Rollback retains the lock inode and runtime directory to keep all
waiters on the same lock; reinstall/migration must account for this retained state.

S90D wrappers invoke a separate, hash-named original script beside the payload
directory (`<payload>.hitcomp-original-<baseline SHA-256>`). Installation publishes
verified complete bytes before hook activation and refuses an existing symlink,
content drift, or unexpected ownership, permissions, or Smack label. Rollback
removes the SSH payload and credentials but deliberately retains this original.
An already parsed AWK wrapper can be paused before any registration or lock, so
neither a PID scan nor a bounded drain can prove that deleting its target is safe.
Do not garbage-collect that file while such invocations could still resume.
QN90A continues to use its existing preserved original-script chain. This is a
new S90D candidate layout, not an automatic migration of an older activation.

S90D opens `service.log` only while holding the launch lock after validating the
active hook. The outer AWK worker discards pre-guard output; detached children
inherit already-open output descriptors and open their own log under the same
guard before releasing the lock. No payload pathname is reopened at managed
exec. A delayed invocation therefore cannot recreate the log between rollback's
unlink and `rmdir`; output through an existing descriptor cannot recreate a name.
Post-guard startup/readiness errors still reach the log. QN90A's generated launch
and wrapper remain unchanged.

The systemd launch path doubles shell dollar signs before submitting its child
program: systemd's ExecStart environment expansion must preserve `${...}` and `$$`
for the shell to evaluate. Shell quoting alone does not protect that boundary.

Orderly TERM handling uses the runtime-dispatched POSIX signal API on .NET 6 and
newer. The API is resolved at runtime so the same `netcoreapp3.1` payload retains
QN90A's ProcessExit/CancelKeyPress path. Missing newer-runtime signal support fails
startup; it does not silently fall back to a handler that misses TERM. No managed
delegate runs in a native signal handler. Shutdown disposes channels and their
process groups before removing readiness and releasing the singleton.

The managed listener retries transient address-unavailable, address-in-use and
network-down failures for 120 seconds, checking cancellation every 250 ms. It
always binds the configured address. Exhaustion produces a failed startup; there
is no wildcard fallback or indefinite supervisor. A later hook/manual invocation
can retry a failed startup.

The managed singleton clears stale readiness only after acquiring the PID lock.
It atomically publishes `PID TOKEN` after the listener starts, and removes its
own marker on orderly exit. Duplicate processes cannot clear the owner's marker.
Shell readiness checks validate the signed executable hash, exact DLL argument,
startup token and marker against `/proc`; a PID file alone is insufficient.
Workers release the launch lock before polling readiness for 130 seconds, allowing
rollback to cancel a pending bind. Manager start additionally requires a pinned,
authenticated root SSH response within 135 seconds.

The manager submits the systemd unit synchronously without a remote readiness
waiter, then polls from the host. This lets the SDK callback close as soon as the
guarded submission finishes: redirecting a background shell's standard streams
does not close its other inherited callback descriptors. Submission-only mode is
restricted to systemd, which starts the service independently of those descriptors.
Submission success alone never advances the ledger to running; the authenticated
PID/token/readiness check must pass first.

The AWK wrapper starts its worker asynchronously so delayed networking does not
block the original HitComp script. Failures go to the root-only service log. This
does not provide an independent crash supervisor, PTY, or new cleanup guarantees
for descendants that deliberately escape their process group.

## Local regression checks

```sh
.venv/bin/python -m unittest discover -s tests -p 'qn90a_ssh_*test.py' -v
.venv/bin/python -m unittest discover -s tests -p '*_test.py'
ruff check research/qn90a-ssh-service tests/qn90a_ssh_*test.py
```

Coverage includes cross-device/profile/ledger refusal, legacy-state preservation,
all S90D remote gates, offline artifact preservation, actual AWK exit propagation,
kernel lock contention and SIGKILL recovery with a surviving detached child,
rollback/drift fixtures, delayed bind recovery, readiness timeout/cancellation,
duplicate/start-after-crash behavior and the existing local SSH protocol suite.
Additional regressions preserve deployment ledgers byte-for-byte, pause startup
before managed PID publication, check pending-owner deduplication and descriptor
closure, and release delayed submissions after rollback and launcher SIGKILL.
The launch tests execute real generated shell/flock against a local child with
host-adapted proc metadata and simulated systemd dollar expansion. CI also runs
`qn90a_ssh_systemd_test.py` in the explicit disposable systemd container, checking
both profiles against real ExecStart parsing and `/proc` PID/start-time identity.
It also calls the actual manager startup method with an inherited callback pipe
and delayed readiness, requiring callback EOF before the delay completes. Manager
tests cover submission refusal, incorrect readiness markers and timeout without
advancing the ledger.
The protocol test requires a managed-shutdown record and readiness removal after
TERM with an active process; Linux additionally checks a TERM-ignoring descendant.
These tests do not contact a TV or execute captured firmware.
