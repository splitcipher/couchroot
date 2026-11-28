# Adversarial review fixes

Scope: local implementation and tests for the review of `fd8a945..88922ef`.
No device contact, deployment, signing, or hardware qualification is authorized
by this plan. Preserve displayed plans and owner approval before device mutation.

## Implementation sequence

1. SDK safety: bind forward switching to its exact live rollback on-device,
   preserve rehearsal intent across interruption, and wait for service completion.
   Test delayed arming, resumed transitions, running services, and malformed state.
2. Snapshot parsing: populate the Developer Mode host after settings are parsed;
   exercise the real parser and loopback setup gate.
3. Package recovery: require verified signed recovery before managed updates;
   recover apply/readback failures, including attributable partial installations,
   while refusing unrelated drift and uncertain installer replay.
4. Coordinator availability: launch the disabled coordinator after an agent
   update and verify its version and reachable pinned endpoint before completion.
5. Audit: repair all native admission/settlement hooks and allow guarded archive
   retirement at capacity without bypassing genuine integrity failures.
6. Validation: repair the synthetic privacy fixture, run focused regressions and
   authoritative Python/JavaScript/documentation/privacy checks, and review diff.

## Hardware qualification remains separate

- Kill or exhaust worker acquisition while rollback is armed; prove automatic
  restoration and a fresh worker identity without manual rescue.
- Exercise wrong-host refusal without overwriting an unrelated host.
- Repeat rollback rehearsal on QN90A.
- Verify physical Hub launch/navigation, reboot, standby, and power loss.
- Qualify external switching and deliberate rollback with the updated agent.
  Successful loopback handoff and managed coordinator startup on both TVs are
  recorded below; they do not replace those failure-path tests.

Existing S90D timer rehearsal is evidence for the earlier implementation only.
Local tests do not replace any of these observations.

The new paired SDK plan requires an updated agent. External switching refuses
older agents before arming anything. Installing this change on a TV currently
using an older agent on loopback requires separately approved external
maintenance (for example, the owner's physical Developer Mode setting); this
implementation does not fall back to the unsafe unpaired switch protocol.

## Completion record

All nine code findings and the managed coordinator-startup gap are implemented.

| Review item | Implemented behavior | Local evidence |
| --- | --- | --- |
| Expired rollback before forward switch | Digest-bound paired rollback, device deadline/state checks at arm and execution, old-agent refusal before arming | Both generated guards executed under a local shell; delayed-arm regression |
| Incorrect loopback snapshot | Developer host assigned after settings parsing | Real snapshot parser for both models |
| Rehearsal resume | Fallback intent saved with readiness and honored on resume/finalize | Interrupted `ready` rehearsal reaches rollback verification without retirement |
| Running service accepted as complete | Require successful exited oneshot state and zero PID; bounded polling | Running, completed, failed, and timeout cases |
| Hub recovery contract | Signed inverse required during preparation and immediately before update; shared automatic recovery on apply/readback failure | Missing inverse and old prepared-run refusals; shared engine recovery tests |
| Partial installed bytes | Immediate-attempt-only recovery, idle installer, exact package identity/version, unrelated-state checks, and a second readback after signing | Real engine plus signer/installer fixtures; corruption restored; busy installer and later drift refused |
| Native audit hooks | Correct argument positions on all three broken routes | Admission refusal and settlement checked for all ten native task routes |
| Full audit retention | Capacity refusal remains recoverable through guarded retirement; storage/integrity failures remain sticky | Fill, refuse append, retire, append and reload in one process |
| Privacy CI fixture | Reserved synthetic UUID | Tracked privacy check and separate scan of added untracked source files |
| Coordinator availability | Bind old listener PID/start ticks, verify exit or quiescence within transport budgets, launch once, verify pinned disabled endpoint/startup-captured version; resume cannot skip readiness | Shell/process fixtures, lost reply, retained-host reuse, unrelated PID reuse, timeout, policy and CLI-resume tests |

Final local validation:

- Authoritative `.venv/bin/python -m unittest discover -s tests -p '*_test.py'`:
  976 tests total, 711 passed and 265 skipped on this Mac (including deployment-discovered regressions).
- `npm test`: passed.
- Python and service-JavaScript formatting: passed.
- Shipped ES5 syntax, documentation links/index, privacy audit, and diff whitespace:
  passed. No private-artifact findings in added untracked source files.

The initial implementation phase performed no TV contact, deployment, package
signing, or hardware qualification. The owner subsequently authorized deployment
to both TVs; deployment observations are recorded below.
Missing/changed package identity, active installers, subsequent drift, and uncertain
recovery still fail closed for inspection; automatic recovery does not waive those
guards. First installations retain their existing separate acceptance workflow.
Source-revision gate removal and firmware simplification were left unchanged
because the review found no defect in those changes. Existing commit history was
not rewritten; the fixes were subsequently committed separately as recorded below.

## Deployment-discovered corrections

- Coordinator preflight initially exceeded the bounded root transport window
  while scanning every process's descriptors. It now selects service-host
  executables first, then binds their listener descriptors. The revised preflight
  and managed coordinator launch passed on S90D.
- Samsung formats `NextElapseUSecMonotonic` as a duration (for example,
  `3h 44min 17.248642s`). The initial guard expected raw microseconds and refused
  the switch before changing the host. Both generators and the host inspector
  now accept strictly ordered systemd duration units as well as raw microseconds.
  Shell tests exercise both generators with formatted, expired, boundary,
  duplicate-unit, reordered-unit, and malformed values.
- Resume now inspects uncertain arm results before attempting worker acquisition.
  When rollback completed and exact unit inspection proves the switch absent,
  it can close the failed transition without replay. S90D's refused switch was
  reconciled this way after successful rollback, retaining external SDK access.
- A subsequent S90D update demonstrated that Samsung can retain the old
  `wrt-service` host after its listener closes and the service stops. The launch
  barrier now accepts this verified quiescent state as well as process exit. It
  still checks boot/PID/start ticks/executable, refuses a live listener or running
  service, and repeats the check before launch. The restarted service can reuse
  that same host PID; readiness therefore verifies its authenticated version
  captured when the service context starts. It does not kill the host.
- A generated launch-script syntax error was found before the launch command
  executed. Its private result and script proved non-submission; the pending
  intent was explicitly reconciled before resuming. Tests now execute the full
  generated launch shell against stopped/listening process fixtures, in addition
  to testing the individual barrier and lost-reply behavior.
- The first corrected-duration switch still failed: systemd expanded the shell's
  `${...}` parameter expression in `ExecStart` before the delayed shell ran.
  Both generators now escape dollar signs for systemd. Harmless on-device
  predicates reproduced the unescaped failure and verified the escaped form;
  their transient test units were stopped afterward. The host rollback succeeded.
  The failed forward timer was inspected, stopped with exact identity guards, and
  explicitly reconciled before the next update. This was a forward guard failure,
  not evidence of successful worker-loss or wrong-host qualification.

## Authorized deployment result

Both TVs were updated to signed agent **0.7.75**. S90D's final update enrolled
signed 0.7.74 recovery; QN90A enrolled signed 0.7.72 recovery. The updater verified
installed bytes, `app_onboot`/`app_autorestart`, and authenticated coordinator
readiness before completing. Both guarded external-to-loopback transitions then
completed with worker readiness and rollback retirement.

Final checks passed on both devices: version 0.7.75, enabled, connected,
worker ready, live Developer Mode host on loopback, public shell disabled, same
boot as the update, and no pending setup/SDK/native operations. No reboot was
submitted. Signed packages, credentials, raw journals, and operation evidence
remain outside Git. This was the initial deployment, before the follow-up below.

Physical Hub navigation, reboot, standby, power loss, deliberate worker-loss and
wrong-host tests, and QN90A's deliberate rollback rehearsal remain unqualified.

## Authorized follow-up

The owner authorized addressing the remaining items and confirmed both TVs are
available for disruptive checks with physical assistance.

- Failed forward switches now retain their error while completing verified
  rollback reconciliation. Exact paired-unit guards stop only the failed forward
  timer after successful inverse execution and host readback. Queued/running
  services remain pending; lost replies and unloaded timers reconcile without
  replay. A failed forward rehearsal is not reported as a successful rehearsal.
- A dedicated [systemd suite](../../tests/systemd/README.md) executes both complete
  generators inside a disposable, network-isolated container. All four tests
  passed against real systemd; the suite is also configured in CI.
- Local Python validation: 983 total, 714 passed, 269 skipped on macOS. The four
  systemd tests pass separately in their container. JavaScript, formatting, ES5,
  documentation, and privacy checks passed.
- Source changes are separated into commits for SDK safety/reconciliation,
  signed package recovery, coordinator readiness, audit behavior, SDK snapshot
  parsing, and systemd execution tests. No private artifacts are included.

### Follow-up deployment and fault qualification

Both TVs now run signed agent **0.7.76**, with signed 0.7.75 recovery enrolled.
Managed updates verified installed bytes, startup registration, and coordinator
readiness. Guarded external SDK switching and return to loopback completed on
both models without a physical Developer Mode change.

Both models passed the live fault rehearsal: the pinned helper refused a request
whose expected host did not match the actual host, leaving settings unchanged.
After a successful external switch, the exact verified native worker was killed
while rollback remained armed. Worker loss was observed; automatic rollback then
restored loopback and a fresh worker identity without manual rescue. Both agents
were enabled, connected and ready, with public shell disabled and no reboot.

S90D's first attempt encountered a transient SDK connection failure before fault
injection. Its existing rollback was reconciled successfully; that attempt is
not counted as worker-loss evidence. A separate subsequent run performed and
passed the fault test. Private journals retain both attempts.

The owner confirmed Hub launch, directional navigation, app launch/return, and
Samsung Home fallback worked on both models. S90D also returned from standby
with working Hub navigation. Authenticated post-standby checks verified agent
readiness, loopback, disabled public shell, and no pending setup/SDK/native work.
Software readiness alone is not evidence of visible startup or navigation.

An S90D paired network-remote Power hold entered standby without changing the
boot ID. A separate wake command restored the reported on state and ready agent.
This is remote standby/wake evidence, not a cold-restart pass. The deployed agent
has no dedicated keypress, screenshot, or reboot endpoint; general command
operations remain disabled by the public-shell policy.

The owner subsequently reported working automatic Hub launch after a physical
Power hold, but fresh authenticated status still showed the original boot ID.
That observation confirms usable Hub return, not a verified cold restart.

S90D subsequently passed an actual unplug/replug test. The owner observed Hub
launch automatically; authenticated checks verified a new boot, agent 0.7.76,
enabled/connected/root-worker readiness, live SDK loopback, public shell disabled,
and no pending setup/SDK/native work. No manual agent launch or recovery was used.
The endpoint initially refused connections during startup. A first read-only SDK
survey was rejected by the readiness gate; after readiness settled, a fresh
survey completed and all 12 post-power-loss checks passed. Raw attempts remain
private. The owner subsequently confirmed post-power-loss Hub navigation works.

QN90A also passed all 12 authenticated post-power-loss checks, including a new
boot, enabled/connected/root-worker readiness, live SDK loopback, disabled public
shell, and no pending work. The owner observed Live TV at startup; pressing Home
opened Hub and all navigation worked. The owner reports this startup behavior
predates these changes and explicitly deferred its repair. Automatic Hub launch
on QN90A is therefore not a pass and is outside the remaining repair scope.

Both models have now demonstrated agent recovery from actual AC loss. Separate
controlled-restart qualification remains unverified and is not inferred from the
power-loss passes.

QN90A passed all 11 authenticated post-standby checks: the agent and root worker
were ready, SDK host remained on loopback, public shell remained disabled, and
there was no pending setup/SDK/native work. The owner observed a black screen
after wake; Home opened Hub and navigation worked. The owner explicitly deferred
this startup/wake presentation issue too. Automatic visible Hub return is not
counted as a pass.

Final authenticated status checks passed on both TVs: agent 0.7.76, enabled,
connected, worker ready, public shell disabled, native state settled, and no
pending setup or SDK runs. The current qualification work is closed with QN90A
startup/wake presentation deferred and controlled restart separately unverified.
No startup behavior was changed during these physical checks.
