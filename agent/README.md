# Couchroot administration agent

## Support

The agent provides enrolled, authenticated administration for the pinned QN90A
and S90D firmware profiles. It reacquires a temporary namespace root context;
it does not patch firmware or bypass SMACK. Native is the only packaged worker and
acquisition path. The small `agent/native-acquisition/ServiceEntry.cs` .NET bridge still invokes the
native acquisition library; it contains no worker, EXEC or file-transfer engine.
The signed web Hub, native worker and telemetry settings adapter are unchanged.
S90D agent 0.7.54 passed native handoff and unattended reboot acceptance on
2026-10-21. The latest QN90A upgrade remains pending; see the
[current acceptance record](../docs/project/release-readiness.md).

The package deliberately requires an existing, settled native selection and its
committed activation/state records. It refuses managed selections, missing
selection and unfinished legacy migrations. Keep the previous signed package,
immutable journals and matching disabled enrollment to finish those recoveries
before upgrading.
It does not invent a new selection or migrate retained jobs during installation.

Native startup retains its fenced launch, job recovery and readiness checks.
An interrupted bootstrap is sealed and cleaned by a fresh bounded native
acquisition operation; only its exact success and unchanged durable receipt clear
the pending marker. A lost reply leaves the marker for convergent cleanup. Public
requests stay closed until the selected native worker is independently ready and
the bootstrap has retired. No managed fallback is attempted.

The old managed worker and archive-root assemblies, embedded launcher wrapper,
C# protocol/file/EXEC/job/helper implementations and their managed harness are
removed. Historical migration/rollback validators remain in source for recovery tests but
are excluded from new packages; records remain readable;
the running agent no longer exposes managed migration/return methods. Existing
legacy API routes reject unavailable operations. See [release gates](../docs/project/release-readiness.md).

## MQTT integration

The outbound [Home Assistant bridge](../docs/guides/mqtt.md) is implemented through
the existing native worker and coordinator readiness lease. It requires a private
root-owned configuration; without one it remains dormant. Feature 1 provides
discovery and strict command refusal, with hardware controls/state adapters still
unavailable. It has not been deployed or hardware-qualified.

## Enrolment

Use `python3 -m tvsetup.autonomous_root --help` and the shared setup engine to
prepare per-device artifacts with the private site configuration and enrolled
signing trust. Preparation is local; it does not install or change SDK admission.
Keep the generated keys, pinned certificates and client configuration private.
Install disabled only during an owner-approved, journaled acceptance session.
Verify mutual TLS, rejection of foreign certificates and independent SDK recovery
before enabling loopback acquisition. Certificates expire; renew through explicit
enrolment, never by disabling verification.

After device acceptance, query the enrolled agent with:

```sh
python3 agent/client.py --config PRIVATE_RUN/client.json status
```

## Audit trail

The service appends secret-free administrative events to `data/audit.log` and
rotates immutable, digest-named segments into `data/audit.log.archives/`. Each
event carries a monotonic sequence number and a SHA-256 link to the preceding
record. The live file retains at most 1,000 events and at most 32 archived
segments are admitted; reaching that limit refuses new audited actions until
verified segments are explicitly retired.

Events record the enrolled caller's certificate digest, request ID, operation,
argument digest, outcome, completion certainty and duration. Raw command text,
file contents and certificate material are never written. `/v1/status` reports
the audit sequence, head digest, retained counts and health. A failed intent
append prevents dispatch. Once a worker outcome is confirmed, a terminal audit
failure marks the trail unhealthy and blocks later audited requests without
changing the confirmed result already returned to the caller. Responses emitted
while terminal audit persistence is unavailable carry `X-Audit-Degraded: true`.

The authenticated client can page through retained evidence:

```sh
python3 agent/client.py --config PRIVATE_RUN/client.json audit --after 0 --limit 100
python3 agent/client.py --config PRIVATE_RUN/client.json request-status \
  --request-id REQUEST_ID
```

`GET /v1/audit?after=SEQUENCE&limit=COUNT` reads archived and live events in
sequence order. `GET /v1/requests/REQUEST_ID` returns the journal row, whether it
is archived, and all still-retained audit events for that request. Audit-only
actions such as retirement return a `null` journal row with their retained audit
events, which makes a lost retirement reply diagnosable without retrying it.

Retirement is a separate, explicit operation. Export and retain the complete
segments off-device first, then use the current `sequence`, `head_sha256` and
`retirable_through_sequence` from the `audit` object in `/v1/status`:

```sh
python3 agent/client.py --config PRIVATE_RUN/client.json audit-retire \
  --expected-head AUDIT_HEAD --expected-sequence SEQUENCE \
  --through-sequence RETIRABLE_SEQUENCE --request-id NEW_REQUEST_ID
```

The agent durably checkpoints the retired boundary, caller fingerprint and
request ID before deleting its archive segments. A stale head or a boundary
inside a segment is refused. Retired events remain available only in the
operator's exported evidence; later request reconciliation reports the retained
audit range through its status.

## Recovery

Keep the immutable journal, audit log segments, signed recovery
packages and exact former Developer Mode Host PC IP available. Use the shared
engine's pending-run checks and device lock; restore the journal's captured state
rather than starting another update over an unfinished run. The source revision is
retained as provenance but does not have to match the current checkout. See
[setup recovery](../docs/guides/tv-setup.md).

If the authenticated endpoint works, `client.py --config PRIVATE_RUN/client.json
disable` stops reacquisition. It does not restore SDK admission or undo previous
administrative commands. If loopback admission prevents computer access and the
agent cannot acquire root, use Samsung Apps → Developer Mode to restore the
computer's former Host PC IP and restart. Verify ordinary SDK access before
canceling a timed rescue. Do not assume a disabled or restarted service has restored
settings. The [maintenance procedure](../docs/lab/autonomous-root/README.md#service-restart-during-maintenance)
and the full [required device acceptance, in order](../docs/lab/autonomous-root/README.md#required-device-acceptance-in-order)
require an independent rescue and, on S90D, confirmation that the original host
has exited before relaunching.

`bin/tv-setup external-sdk-host` and `bin/tv-setup repair-sdk-host` provide
owner-approved transitions between loopback and this computer for SDB
maintenance. Their `/v1/native/sdk-host` operation accepts only closed survey,
arming, inspection and retirement requests. Transition plans are digest-bound,
permit exactly one loopback direction, and name the exact enrolled recovery
helper. The agent generates privileged commands internally, verifies worker,
boot, firmware and current-host identity, and never accepts request-supplied
shell. External maintenance arms loopback rollback before switching and leaves
the original worker connected until external SDB and rollback retirement are
verified, then disables the agent. Loopback repair restores external access on
failure and re-enables the agent only after verified acquisition. This works with
`allow_public_shell:false`; it is not a generic command endpoint. The workflows
completed both directions on S90D and QN90A on 2026-10-26. Reboot, standby,
power loss and other firmware versions remain outside that targeted acceptance.

## Loopback Hub updates

`bin/deploy-ui --agent PRIVATE_RUN/client.json` uses `/v1/native/hub` for UI-only
MiniHub001 updates while Developer Mode remains on `127.0.0.1`. This is a closed
companion to the shared setup engine, not a generic replacement for SDB or the
public execution API. It remains available with `allow_public_shell:false`.

The coordinator generates every worker command internally. The route supports
only Hub snapshots, package backups, retained-backup verification, installation
of a digest-matched WGT staged as
`/opt/usr/home/owner/share/tmp/sdk_tools/hub-REQUEST_ID.wgt`, and Hub launch.
This canonical backing path avoids the `/home` symlink on QN90A; the native
worker never follows symlink components. Device,
firmware, architecture and boot guards precede execution. Install additionally
requires an idle Samsung installer, the expected managed registration and exact
current file hashes. Before invoking Samsung's SDK-compatible `pkgcmd -q -G`
installation, it makes the root-owned staged package read-only and assigns the
ordinary `User` SMACK label, then verifies its digest again. It reads back the
target version, registration and content afterward. Staged files remain available
for diagnosis after an uncertain result.

The host retains signing verification, owner approval, setup locks/journals and
forward-versioned signed recovery. Request IDs are submitted once. A lost reply
is reconciled only through `/v1/native/status` and `/v1/requests/REQUEST_ID`; the
client never blindly repeats the mutation. A run cannot switch between SDB and
agent transport during resume or rollback. Direct on-TV package installation is
readback-verified on both owned TVs on 2026-10-26; physical launch and remote
navigation were not part of that check.

## Trust boundary

The HTTPS API requires a pinned client certificate; the client verifies and pins
the server. The loopback worker uses authenticated frames and bounded requests.
An enrolled administrator can execute privileged commands, so possession of the
private credentials is administrative access. Request IDs and durable intent
journals prevent automatic replay; a lost reply remains uncertain until reconciled.
Namespace root is still subject to firmware and SMACK policy. Never expose the
endpoint as an unauthenticated LAN service or treat successful signing as proof of
boot entitlement, recovery or hardware acceptance.

See the [protocol](PROTOCOL.md), [source provenance](UPSTREAM.json), and
[historical capabilities](../docs/lab/autonomous-root/CAPABILITIES.md).
Vendor MIT and payload licenses remain beside their sources.

Native worker changes use the explicit [upgrade and recovery workflow](../docs/guides/native-worker-upgrades.md). Package installation alone preserves the committed worker.
