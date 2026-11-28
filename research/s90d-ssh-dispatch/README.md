# S90D runtime dispatcher trial

This is an **offline preparation tool**, separate from the working QN90A and
S90D HitComp research manager. It has no transport, deployment, hook activation,
cache editing, agent maintenance, or reboot command. The existing S90D remote
gate remains disabled.

The output uses a fresh `/run/couchroot-s90d-trial-<generation>` tree, a disposable
parent unit, and a separate transient SSH unit. It is disabled when prepared.
The parent runs a harmless `sleep`; it never starts a second `Boot.dll`.
An eight-minute runtime rollback timer and shell-only recovery service are also
included. Enable verifies their exact bytes, ownership, loaded paths, absence of
drop-ins and active/waiting state; the timer must have been armed within the last
minute. Submission and worker admission recheck the timer. This fallback retires
only this SSH trial; SDK maintenance still requires the existing agent-restoration
fallback to be armed separately.

## Boundaries

`Dispatcher.dll submit` supervises the complete submission shell in its own
session/process group. It allows 1.8 seconds, kills the group on timeout, waits
at most another 200 ms, and returns 124 for an uncertain timed-out submission.
The parent unit's `TimeoutStartSec=2500ms` additionally covers CLR initialization;
its SIGKILL stop policy and 200 ms stop budget bound control-group cleanup.
Submission is refused outside this exact parent cgroup. Post failure is deliberately
not ignored: even SIGKILL of the CLR fails the disposable parent and kills its
remaining children. This is **not** a proven
failure-isolated AT-HUB boot hook, and no cache candidate is emitted.

`--no-block` only submits a systemd job. It is not readiness and is not itself a
deadline. The long-lived SSH process executes in its own unit/cgroup, with
`Restart=no`, `KillMode=control-group`, and `TimeoutStopSec=15s`. Its
`Type=notify` and five-second startup deadline bound worker admission independently
of the parent. The firmware-pinned `systemd-notify` completes admission immediately
before the SSH exec; this notification does not claim listener readiness. Readiness is
checked separately using the generation, unit MainPID, process start stamp,
executable hash, command line and listener marker. An authenticated SSH probe
is still necessary. Bind retry remains 120 seconds inside the SSH service.

The root-owned manifest pins the S90D profile, address, explicit trial port,
all DLLs/runtime configuration and both key files. Runtime checks reject wrong
firmware/architecture/runtime/host, symlinks, hard-linked payloads, wrong modes,
owners, SMACK labels, unknown units and conflicting listeners. The preparation
ledger additionally hashes every generated script and unit: a future staging
workflow must verify **all** destination bytes and metadata before enabling.

Admission and rollback cleanup share a precreated kernel `flock` inode. Submission uses
a nonblocking lock; the worker repeats admission under the lock after PID 1
starts it. It verifies that it is the owned unit's MainPID, records its exec-stable
PID/start stamp, opens the log once, then separately closes the lock descriptor
before `exec`. No log is opened before admission or reopened after unlocking.

Rollback atomically creates a terminal `retired` directory before removing the
enabled marker. This remains disabled even if rollback is killed immediately
after the directory creation. Retirement and stopping the verified owned unit
never wait for the admission lock. After verifying termination, rollback acquires
the lock for cleanup, removes a concurrently published enabled marker and only
the four known process/log files. Enable also rechecks retirement after publishing. It never kills an unverified PID or stops a unit with a different
description/transient identity. Corrupt payload hashes do not prevent retirement.
`Dispatcher.dll rollback` has a 20-second command budget; timeout/failure is not a
successful restoration and must be investigated/retried. The independent recovery
service retries failures after one second, limited to three starts in 120 seconds;
each attempt has a 25-second start and three-second stop budget. Cleanup failure
cannot undo terminal retirement.

The disabled control tree, original lock inode and payload are intentionally
retained. A submitted D-Bus request can arrive after its client has exited; its
worker must still find the retired guard. No re-enable of a retired generation
is supported. Use a new generation for another trial. Do not delete the old tree
while queued submissions or callers may remain. Unrelated files are not removed.

## Offline preparation

Use already cached NuGet packages. `NuGet.Config` has no package feeds; a missing
dependency fails locally. Build restores use `--locked-mode` with auditing off.
Use the project's editable Python environment and a fresh private output path
outside this repository. Supply an RSA client public key and an unencrypted RSA
host private key from that trial's private state; never borrow deployment keys.

```sh
.venv/bin/python research/s90d-ssh-dispatch/prepare.py --device s90d \
  --output /absolute/private/fresh-candidate \
  --authorized-key /absolute/private/trial-client.pub \
  --host-key /absolute/private/trial-host --port 22222
```

The bind address comes from the locally enrolled S90D profile. The CLI accepts no
QN90A profile or bind override. Candidate runtime configs select S90D's .NET 6.0.9;
the existing SSH service source, DLL and deployment configuration are unchanged.

## Future runtime validation, not executed by preparation

1. Journal fresh S90D identity and an absence check for every generated path/unit.
   Snapshot cache/table/helper, HitComp hook and agent state. Arm and rehearse
   independent rollback before any separately authorized SDK maintenance.
2. Stage the complete disabled tree with directory mode 700, file mode 600,
   root ownership and SMACK `_`. Verify every `plan.json` destination hash.
   Place only the three generated trial unit files in `/run/systemd/system`;
   arm the rollback timer and verify it before enabling. Do not install
   or edit AT-HUB, HitComp, boot cache, existing units or QN90A paths.
3. Validate a harmless post-start marker first. Then explicitly run `enable.sh`
   through the authorized root workflow and start the disposable parent. Observe
   actual post timing, unit identity/cgroup, readiness and authenticated protocol
   behavior. A successful parent start is only submission evidence, not SSH
   readiness. A failed parent means stop and inspect the submission/rollback state.
4. Exercise duplicate submission, listener failure, delayed bind, callback-FD
   closure, crash, descendant cleanup, and rollback during delayed submission
   and pre-exec admission. Invoke the reviewed rollback from an independent
   recovery context. It stops the SSH unit; stop and remove the benign parent
   separately after verifying its exact generated identity and file hash. Do not
   disarm the rollback timer until retirement and preserved-state checks pass.
5. Verify retirement, no listener/process/readiness/log recreation, no pending
   owned jobs, and preserved lock inode. Restore SDK loopback and the original
   S90D agent through the existing recovery workflow if maintenance was used.
   Recompute its restoration checks and preserved-state hashes before retiring
   the independent recovery mechanism.

No reboot is needed for this runtime trial. Actual cached boot activation needs
a separately reviewed bounded boot dispatcher and boot-persistent recovery;
ordinary daemon-reload does not refresh PID 1's retained oneservice cache inode.

## Regression tests

`python3 -m unittest discover -s tests -p s90d_dispatch_test.py` executes the
generated shell against temporary files and real kernel flock. Firmware,
metadata and systemd edges use explicit local fixtures.

`s90d_dispatch_systemd_test.py` additionally exercises real systemd, CLR,
process groups and the generated worker, including a TERM-ignoring admitted
lock holder, timer cancellation, the independent admission deadline, and recovery
retry after lock contention. It requires an explicitly
disposable network-disabled systemd container, `S90D_DISPATCH_MANAGED_TESTS=1`,
a prebuilt dispatcher and a local runtime at `/dotnet`. The minimal test image
uses invariant globalization and an executable temporary fixture directory
(`TMPDIR=/var/tmp`). Firmware identity and the SSH executable are substituted;
this is not S90D runtime or protocol acceptance. Existing SSH protocol and
lifecycle tests cover the unchanged service independently.
