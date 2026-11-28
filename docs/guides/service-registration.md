# Administration service registration evidence

Setup snapshots include `agent_registration` schema 1 for the exact
`MiniRoot01.Service` / `MiniRoot01` registration. The generic `apps` inventory
remains two columns. This record is freshly observed during the snapshot; a saved
journal is historical evidence, not current state.

`expected` means the service component is `svcapp`, package and app are explicitly
not disabled, and the text startup flags are both `true`, matching the signed
agent manifest. `disabled` distinguishes disabled registration from reset startup
flags. NULL, unfamiliar types/values, missing/duplicate rows, wrong components,
unreadable databases and unsupported schemas remain `unknown`. SQLite values are
typed; unfamiliar flag strings are redacted. No SQL writes or acquisition changes
are part of observation. Worker readiness and new-boot readiness are explicitly
`not_observed`; registration alone cannot establish either.

The existing telemetry inspector provides similar operational fields, but cached
telemetry is not a substitute for fresh setup verification. Exact firmware schema
and flag representation still require separately authorized readback on QN90A and
S90D. Unexpected representations require review, not permissive coercion.

Hardware acceptance must bind exact firmware, enrolled trust and signed package;
compare fresh registration with the manifest and inspector, then separately check
an authenticated worker, executable hash, selected runtime, pending maintenance,
retained jobs and SDK rescue. Confirm a new boot ID without manually opening the
agent. Physical Home, standby, app return and playback are separate observations.
Power-loss/interrupted-update acceptance is also separate.

Removing this observation field needs no TV rollback. Preserve private snapshots
outside Git. Automatic finalization is authorized only for the known installer
reset: an enabled, uniquely identified service with familiar text `true`/`false`
flags. An `unknown` result or an intentionally disabled app/package is never
repaired.

## Verification and recovery

Agent package installation/update and signed forward recovery require schema-1
`expected` registration evidence in addition to existing file, identity, protection
and preservation checks. Shared signature verification also requires the exact
single service manifest with both startup flags true. A changed manifest policy
requires review; it cannot silently redefine a repair target.

After each agent install, including forward recovery, a transactional finalize step
sets only `app_onboot` and `app_autorestart` on the exact owned row. A guard requires
the enabled package/app identity and known flag representation, and a fresh capture
must then be `expected`. Installed package bytes are independently read back by the
Engine. Failure leaves the run pending or triggers the agent update's enrolled
package recovery; it never restores a whole package database or replays an
uncertain install merely to fix registration.

Keep the prior signed recovery package and journal. The recorded source revision is
provenance; resume and rollback instead rely on the journal's frozen actions,
artifact digests, target binding and current-state checks. Missing registration
evidence remains unknown, never grandfathered as successful. A no-op return to an
already-original package is not a new installation or a boot-readiness claim.
