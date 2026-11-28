# QN90A signed Hub startup handoff

## Current state

On the owner's QN90A (firmware `T-NKM2AKUC-2310.0`), automatic startup and wake
combine a pre-systemd entry, a source-role Hub package, the AT-HUB dispatcher
and signed boot relay, and Samsung's "Autorun Last App" setting.

- **Full boot (quiet boot):** The pre-systemd AWK entry at
  `/opt/usr/apps/libave/libavePreload` runs the preserved vendor binary and the
  hash-checked `source.sh` worker before the boot manager selects its mode
  (conservative default, `launch.sh` retired). When Hub owns the ISP slot and
  `db/boot/last_service` is `vc-service` or `tv-service`, the worker restores
  `isp-service` so the firmware starts Live TV hidden (`init_mode_background`).
  Hub `0.5.6` (reconciled console-tiles UI with 5-second input polling disabled
  on unsupported TVs) is registered as a source app (`D2TV=ISPBound`,
  `is_ispbound=1`, preserved profile-driven via `tvsetup/profiles/qn90a.json`).
  The `/opt/etc/parseinfo.sh` hook then runs the AT-HUB dispatcher, which
  submits the signed relay once (`MiniHubBoot` `0.2.10`); the relay checks
  identity, foreground and power, launches Hub once with
  `__NO_LOADING_LAUNCH=enable` if needed, confirms stable Hub foreground, and
  re-arms `isp-service` on terminal outcomes.
- **Early launch worker (opt-in; retired on TV):** `native/qn90a-early/launch.sh.in`
  is behind an explicit opt-in (`python -m tvsetup.qn90a_early install --early-launch`;
  default `install` omits and removes it). In 5+6 software-reboot comparisons on
  2026-11-28, routing the early worker through `MiniHubBoot.Start` eliminated
  the duplicate launch (`attempts=1/1` on 5/5 boots), but the `4.3 s` trigger
  exited `status=255` on 5/5 boots (too early for the `.NET` relay), left
  `couchroot-early-hub-launch.service` failed, and slowed `hub-first` (median
  `26.57 s` vs `23.02 s` in conservative mode). The TV therefore runs in
  conservative mode (`launch.sh` absent).
- **Reviewed ad/ACR startup exclusions:** Vendor `ConditionPathExists` markers
  at `/opt/usr/share/systemd/system/pisa-service` (`adagent-service`,
  `pisa-service`) and `/opt/usr/share/systemd/system/canalysis-daemon`
  (`canalysis-service`) are active and managed through the opt-in QN90A-only
  `bin/tv-setup` component `--components ad-markers` (off by default, refused
  for S90D, using the shared journal, transport binding, and rollback; qualified
  across 3+3+3 trial software reboots plus `tv-setup` adoption, rollback,
  re-apply, and 2 confirming software reboots on 2026-11-28; read-only
  inspection also remains available via `python -m tvsetup.qn90a_markers
  plan|status`; see
  [ad and tracker cleanup](../lab/devices/qn90a/ad-tracker-cleanup-20261128.md)).
- **Same-boot sleep/wake:** Samsung's "Autorun Last App" setting
  (`db/menu/app_booting=1`) keeps the context manager from activating Live TV on
  a quick wake, returning directly to the last app (Hub when Hub was in front).
  The `context:standby` `disable` routing rule (`tvsetup.planner.WAKE_RULE`) and
  the relay's post-120-second wake watch stay installed as a safety net: the
  relay watches up to 20 seconds, launches Hub once if Live TV, Samsung Home or
  an empty foreground is shown with the display on, leaves a retained Hub or
  another app alone, and restores `isp-service`.
- **Control plane:** These components are managed over the QN90A root SSH
  control plane (set `TV_SETUP_SSH_STATE` for `bin/tv-setup`, `bin/deploy-ui`,
  and `python -m tvsetup.qn90a_early`; unset falls back to SDB). Scoped reboot
  verification (`bin/tv-setup verify --device qn90a --reboot --components
  startup --wait-seconds 180`) verifies only selected components without hanging
  on unselected telemetry. See the
  [SSH control plane guide](ssh-control-plane.md).

| Component on TV | Managed by |
| --- | --- |
| Pre-systemd saved-source entry (`/opt/usr/apps/libave/libavePreload`, conservative mode) | `.venv/bin/python -m tvsetup.qn90a_early` |
| Reviewed ad/ACR vendor condition markers (`/opt/usr/share/systemd/system/{pisa-service,canalysis-daemon}`) | `bin/tv-setup plan\|status\|apply\|verify --device qn90a --components ad-markers` and `bin/tv-setup rollback --device qn90a --run RUN_ID --yes` (read-only `tvsetup.qn90a_markers plan\|status`) |
| Dispatcher hook, welcome + standby routing rules, signed relay `0.2.10` | `bin/tv-setup --components startup` |
| Hub `0.5.6` with profile-driven `D2TV=ISPBound` (`tvsetup/profiles/qn90a.json`) | `bin/deploy-ui`, `bin/tv-setup` (S90D omits `D2TV=ISPBound`) |
| "Autorun Last App" (`db/menu/app_booting=1`) | Samsung menu (Settings → General → Smart Features → Autorun Last App) or guarded daemon write; outside the setup journal |

**Not yet established:** AC mains power-cycle (unplug/replug) behavior and
same-boot soft-power-off/on behavior under the current conservative Hub `0.5.6`
+ `ad-markers` configuration (the 2026-11-28 trials were **23 software reboots**
via DeviceD—5 early-launch, 6 conservative Hub `0.5.3`, 1 post-deploy Hub
`0.5.6`, 9 `ad-markers` arm trials, and 2 tie-off verifications—not AC cold
starts or sleep/wake; earlier 2026-11-28 owner-watched AC and sleep/wake checks
predated Hub `0.5.6` and `ad-markers`); whether the ~15-second visual dimming
previously reported by the owner still occurs; same-boot wake from another app's
foreground, wakes inside the first 120 seconds of a boot, and
Ambient/Voice/TV Plus/SmartThings physical user interactions; and first-paint or
physical remote-input latency (relay records measure framework foreground only).

**Recovery order:** (1) press Home to open Hub now; (2) remove the ad/ACR
markers with `bin/tv-setup rollback --device qn90a --run RUN_ID --yes` (or
remove the exact hash-checked files under `/opt/usr/share/systemd/system/` and
reboot); (3) restore the vendor pre-systemd program with
`.venv/bin/python -m tvsetup.qn90a_early restore`; (4) set `db/menu/app_booting`
back to `0` to restore prior wake behavior; (5) roll Hub back with
`bin/deploy-ui rollback --device qn90a --run RUN_ID --yes` using an enrolled
signed inverse (do not uninstall Hub); (6) roll back the `startup` component
through `bin/tv-setup rollback`.

## History and evidence

The sections below are dated records in the order the work happened; earlier
sections describe states that later changes superseded.

### Initial qualification summary — 2026-10-26

_Superseded: see Current state._

This is a locally tested candidate for T-NKM2AKUC-2310.0, installed on the owner's
QN90A for supervised qualification on 2026-10-26. The first 0.2.5 cold-start test
failed: the owner saw a black screen until pressing Home, which opened a working
Hub. Subsequent dispatcher-assisted unplug/replug and soft-power-off/on tests both succeeded and produced new boot IDs. Broader repeatability and same-boot standby remain unqualified. Initial Live TV picture/audio is allowed: this change asks
Samsung to launch the signed Hub without suppressing Viewer or fastvideo.

The welcome-process route still requests `MiniHubBoot.Start`, but two supervised
boots left no fresh relay record. A separately reviewed AT-HUB dispatcher now
provides an independent entry to the same signed relay. Its early-boot behavior
still requires qualification; this does not change standby routing or establish
that Samsung emits the welcome event on every restart.

### Handoff behavior

_Superseded in part: boot-path rules remain in force; relay 0.2.8–0.2.9 later added saved-source re-arm and post-120-second wake watch, and the pre-systemd entry now also attempts an earlier launch. See Current state._

The no-window relay checks the exact firmware family/version, ARM32, boot ID and
boot uptime, then exclusively creates its once-per-boot claim in
`/tmp/minimal-hub-boot`. An existing claim, symlink or nonempty pre-existing state
directory is refused without clearing another launcher's state. The runtime
family check complements the setup engine's exact model and physical identity
checks; it does not broaden supported devices.

One background worker reads foreground/display state and performs app-control
operations. The observer timer contains no native platform calls. It enforces
the remaining portion of the 120-second boot window using a monotonic clock and
exits the process when the deadline expires, including when a platform call hangs.
The former unconditional `boot_done` gate and five-second settle delay are gone.
Unknown foreground or power never authorizes a launch. A known unrelated app or
display-off state ends the attempt. Hub already in front needs no new request.

Before sending, the worker checks foreground/power again. Definite preparation
failures have at most three attempts. Once the native send may have started,
negative replies, exceptions and timeouts are uncertain delivery: the relay
does not send again. Process exit cannot revoke a request already accepted by
Samsung, and a small race remains between the last observation and dispatch.
TV Viewer foreground cannot distinguish passive boot television from deliberate
channel viewing; this candidate does not claim to observe every user interaction.

Two consecutive readable Hub-foreground observations produce
`framework-foreground-stable-physical-unknown`. Status records preserve bounded
attempt history and always distinguish framework foreground from rendered cards,
focus, working remote input and TV audio. An intervening unreadable observation
breaks the confirmation sequence. Diagnostics are atomic files on tmpfs, not Git.

This is one bounded attempt, not a persistent retry daemon. Terminal failures
retain the claim to prevent a later event from blindly replaying an uncertain or
cancelled handoff. Timer/entry failure can therefore prevent another automatic
attempt in that boot. Existing Home navigation remains the manual recovery path;
there is no automatic native-to-web fallback or guaranteed same-boot recovery.

### Existing native experiments and deployment

_Superseded in part: the installed relay is now 0.2.9 and quiet-boot and wake handling were added later. See Current state._

Planning the QN90A `startup` component requires the reviewed vendor hook or the
generated signed-relay hook with both exact dependency hashes, and an absent
`couchroot-native-hub-boot.service`. The vendor hash identifies the reviewed
2301 script; it is not an assertion that all 2310 installations use those bytes.
Unknown/custom hooks, unavailable probes, altered dependencies or a present
native unit refuse startup. Exact systemd properties are required;
a nonzero exit with complete absent-unit properties remains interpretable.

The engine repeats this check before startup changes, including after backup.
This detects the captured private native experiment; it does not enumerate every
possible unnamed startup owner or make inspection atomic with external changes.
Hub-only updates and S90D retain their existing scope.

Do not restore a guessed vendor hook, delete claim files, or stack this relay on
the existing WebView trial. First inspect the current hook, dependencies, native
unit and private installation/recovery journal. Prepare an exact, reversible
migration that preserves autonomous root recovery and retires the competing owner.
That device-specific migration is not implemented by this candidate.

The supervised installation found that the previous hook referenced missing
private dependencies and its named native service was absent. Both completion
services already reported failure. A private, reviewed setup-engine transaction
backed up the exact hook and metadata, atomically restored the reviewed minimal
script, and installed signed relay 0.2.5 with matching, signature-verified 0.2.4
recovery enrolled. Installed bytes, version, unchanged welcome registration and
root-agent startup flags were checked. The source settings and completion
services were not changed. Loopback and authenticated root-agent readiness were
restored with no pending runs and the public shell disabled. This is installation
evidence, not evidence of unattended startup; exact-byte rollback to the old
orphaned hook is not a guarantee of a working automatic Hub fallback.

After migration has been separately reviewed, the existing
[setup workflow](tv-setup.md) can plan the `startup` component. Package operations
still require a displayed plan, owner authorization, a verified signed previous
package enrolled for recovery, installed-byte readback and registration checks.
The current package version is 0.2.7; setup advances it above the installed version when
necessary. Source changes do not authorize deployment.

Fresh inspection confirmed a new boot, successful execution of the minimal
parseinfo script, a running welcome-mode process, and no relay claim or status
directory. The root coordinator started around 102 seconds and its native worker
recovered; an earlier connection refusal was observed around 57 seconds. The
completion services still failed, while their target units were active. These
facts do not establish whether the relay's event was missed, its launch was
blocked, or it refused before creating its claim. The available Samsung log
buffers were empty. Home recovery does not qualify the automatic path.

Version 0.2.6 adds a bounded, best-effort `entry.json` in the existing app data
directory. It records main entry, the create callback, explicit refusal reasons
and terminal outcome, with independently read boot ID and uptime. Atomic
replacement avoids partial records; the latest invocation wins. Diagnostic
failures do not change launch decisions or clear claims. A missing record remains
ambiguous if the directory is unavailable or unwritable. A late manual invocation
can test that write path and the uptime refusal, but cannot prove boot invocation
or authorize another launch attempt in the same boot.

The 0.2.6 update was installed with signed 0.2.5 recovery and verified bytes,
version and registration. A late manual invocation wrote a current-boot
`refused`/`uptime` record from the app domain and left the foreground unchanged.
Loopback and root-worker readiness were restored before the repeat cold test.

The repeat power-reset test reached Live TV at about ten seconds and stayed
there through the owner's wait. The entry record still belonged to the prior
manual test, with no new relay claim/status. Readback confirmed normal boot mode
and the active `vc-service` source, so the dormant ISP app ID was not changed as
an explanation for this failure. The root agent recovered independently.

### Independent boot entry candidate

The generated AWK hook invokes the exact retained vendor script first and
propagates its failure. After success it submits a transient systemd unit using
`--no-block`. The submission itself uses systemd's D-Bus behavior, without an
additional shell timeout. The unit checks the dispatcher hash and runs it as UID 5001 with
the User label and owner-session bus. A late on-TV test of that context reached
the signed relay, which refused on uptime without changing the foreground.

The dispatcher creates its own private tmpfs log directory, validates identity,
waits for the owner session and an exact application-query response, and submits
the signed relay at most once before its 110-second pre-submit cutoff. A query
response is not a guarantee that launch will succeed. The unit limits execution
to 115 seconds with a one-second stop grace and control-group cleanup. A hung
query consumes that budget and fails closed rather than authorizing a launch.
The cutoff is checked again after every returned query. A timeout or lost reply
after submission is uncertain and never retried. Its own log directory and
retained unit prevent a repeated attempt in that boot; it never creates or
clears the relay's claim. The relay retains its separate 120-second gate and all
foreground and single-send rules. Welcome and dispatcher requests can converge
on the same relay; the relay claim arbitrates Hub launch.

This device-specific installation uses the shared engine to back up the hook and
install the dependencies before replacing it, with exact inverses. The existing
Samsung hook/directory permissions and labels are preserved; hash checks are not
isolation from another actor able to rewrite those paths. A failed installation
restores the hook before removing newly installed dependencies. An empty owned
dependency directory can remain after rollback.

The first late dispatcher test exposed an unavailable `timeout` utility on the
TV before a new cold test was attempted. The candidate removes that dependency
and uses systemd for the execution bound; host utilities are not evidence of TV
utility availability. The next late test showed that the unit started, but Samsung UEP refused an
unsigned shell script opened by filename under UID 5001. The hook now verifies
the same dispatcher bytes and feeds them to the shell through standard input;
it does not change UEP or other policy. A late on-TV test of that exact unit
command recorded entry and deadline refusal, with unchanged relay entry and
foreground. The corrected hook was then installed through a new shared-engine
transaction, with backup and verified readback. The first supervised unplug/replug with this corrected dispatcher succeeded
(the owner clarified the power cycle after the initial report).
The dispatcher entered at 12.31 seconds of boot uptime and submitted once at
13.37 seconds. Relay entry was at 14.86 seconds; one send returned zero, and
Hub foreground was confirmed stable by 24.94 seconds. The owner observed
Live TV followed automatically by Hub, estimated about ten seconds for the
transition, and answered yes to the audio-stop, arrows/OK and Settings 0.5.1
checks. A later authenticated readback confirmed Hub foreground, loopback and
a ready root worker with public shell disabled. The owner subsequently reported the same successful automatic handoff after
soft power-off/on. Readback confirmed a different boot ID, one dispatcher
submission and one relay send. The relay entered at 15.57 seconds and confirmed
stable Hub foreground about 8.45 seconds later. Loopback, Hub foreground and
the authenticated root worker were healthy with public shell disabled. Thus
these are two successful new-boot recoveries, including mains restoration; the
soft-power test does not establish behavior on a genuine same-boot standby
resume. Broader repeatability remains unqualified.

### Evidence and validation

_Superseded in part: same-boot wake handling was added later. See Current state._

The local 2310 corpus independently showed the installed relay's stale 2301 guard
and the native hook's claim-before-launch sequence. AMD's request gate accepts
state 4 as well as ACTIVE state 8; it does not prove successful early WRT launch.
These findings justify testing a simpler handoff, not assuming old workarounds
are valid. See the historical [direct-boot investigation](../lab/devices/qn90a/direct-boot.md).

Run the actual-production managed harness explicitly, outside Python-only CI:

```sh
.venv/bin/python tests/qn90a_boot_relay_test.py
.venv/bin/python -m unittest discover -s tests -p '*_test.py'
```

The harness compiles the production relay, uses real temporary claim files and
controlled native ABI stubs, and runs a real-clock child process blocked inside
native send until the production process-exit deadline. It covers concurrent
claimants, identity refusal, unknown state, foreground interruption, preparation
failures, uncertain results, late completion, and stable foreground confirmation.
These tests cannot establish Tizen background-thread API compatibility, timer
scheduling, device labels, visible Hub content or physical input behavior.

Hardware acceptance must separately verify: actual welcome-event invocation;
cold restart and mains restoration; first saved-card frame and remote response;
Viewer picture/audio yielding; foreign app/input preservation; Home recovery;
and no second request after uncertain delivery. Genuine same-boot standby wake
remains a separate unimplemented lifecycle, not a passed test of this relay.


### Latency and loading-overlay investigation — 2026-10-26

_Superseded in part: Hub is now 0.5.3 and the relay is now 0.2.9 with the loading hint enabled. See Current state._

Three Terra analysis scopes reviewed relay scheduling, web initialization and the
captured 2310 launch/splash code after the two successful boots. No TV change was
performed for this investigation.

The recorded 10.071 and 8.447 seconds cover relay claim acquisition through the
second stable foreground observation. They are not measurements of the native
send call or first rendered frame. With immediate workers and an immediately
available Hub, the current 250 ms timer has a nominal earliest five-tick path of
about 1.25 seconds through initial observation, launch and two Hub observations.
This is a scheduling model, not a measured overhead or upper bound. Native state
reads, thread scheduling, app-control preparation/send and actual WRT startup
are not separately timed in the retained successful records.

There is no fixed eight-second relay wait. The web app's eight-second discovery
timer is an error timeout; saved cards and handlers initialize before discovery.
The QN90A idle adapter does immediately call model identification from the final
deferred script. That optional Tizen API initialization could delay first paint,
as could discovery scheduled at zero delay after focus, but neither is established
as the cause of the framework-foreground interval. Deferring optional work until
after initial frames is a measurement candidate, not a promised speedup.

The owner describes the spinner as an overlay. Its exact native window has not
been captured on these two boots. The current relay sends the default operation
without extra data. The historical QN90A boot launcher supplied
`__NO_LOADING_LAUNCH=enable` and had an owner-observed spinner-free transition;
that historical experiment did not establish a speed improvement. The web bridge
still supplies the hint for launches from inside Hub, which does not affect the
separate boot relay launching Hub itself.

The captured 2310 app-control implementation accepts extra-data keys except two
reserved prefixes (`__AUL_` and `__APP_SVC_`), so the hint is not excluded by that
check. The launch path passes its bundle onward to AUL. A matching vendor consumer
of this particular hint was not identified in the searched exports. The captured
AMD splash, Crosswalk splash and compositor launch-screen components are distinct;
manifest splash options and global indicator configuration are not established
substitutes for the per-launch hint. A scoped hint trial should preserve the
original single send, safety checks and deadline, and separately observe whether
suppression exposes Live TV or a black interval while WRT initializes.

The next diagnostic build should record bounded, monotonic milestones for native
observation begin/end, app-control preparation, send begin/return, and first and
second Hub observations. Correlate those with diagnostic page entry, Tizen API
call-return/callback, initial DOM, frames and actual input response without
subtracting unrelated clocks. Diagnostics must not wait for a hung worker or
change launch decisions. Obtain this baseline before changing scheduling; then
test the optional loading hint and any measured web deferral independently.


#### Timing and optional quiet-launch relay 0.2.7

Relay 0.2.7 adds bounded monotonic timing records without changing scheduling or
launch eligibility. Preparation, optional hint and app-control destruction are
recorded per attempt. Send begin/return are recorded once, and first/second Hub
observations are observer-processing timestamps, including polling and scheduling
latency. Native observation samples are bounded; they do not constitute a
continuous foreground trace. Compare intervals on the same monotonic clock;
`bootUptime` is sampled separately and is not an exact clock calibration.

The relay adds `__NO_LOADING_LAUNCH=enable` to the existing app-control object
before the final safety read and send barrier. A returned error or unavailable
hint API falls through to the same launch; it never causes a second request.
`hintResult=0` establishes API acceptance only, not visible suppression.
The sentinel -2147483648 means no hint return was recorded, and -2147483647 means
the hint call threw. Interpret intermediate records with the matching hint-end
timestamp. The original claim, deadline, foreground/power checks and one-send
rules remain in force. A blocked native call remains subject to the observer's
existing process deadline; timing snapshots do not wait for that worker.

The target build and focused relay harness passed, including hint acceptance,
rejection and missing-API cases, bounded diagnostic state, and the existing
real-process hung-send deadline scenario. The full Python suite ran 1,008 tests
with 269 skips. These are local checks; the overlay and timing require a fresh
on-TV boot observation. Hub remains 0.5.1 and no web tracing is deployed in this
trial. The current managed UI deployment does not support the separate optional
web-trace asset or a consistent live browser-storage export, so those changes
were kept out of this narrow relay update.


The 0.2.7 package was installed through the shared engine with matching,
signature-verified 0.2.6 recovery enrolled. Installed bytes/version, relay and
agent startup registration, dispatcher hashes and persistent settings passed
readback. This does not yet qualify the loading hint's visual result or establish
a speed improvement.


### Quiet boot: Hub as the saved source — 2026-11-28

_Superseded in part: pre-systemd source restore and same-boot wake handling were added afterward. See Current state._

This trial removes initial Live TV rather than allowing it. On 2310.0 the boot
manager still selects the viewer's hidden background initialization only when
`db/boot/last_service` is `isp-service`. Its bytes differ from 2301.1 only in
prelink data, and `fb_common.sh` and `tv-viewer.sh` are unchanged. The earlier
[2301.1 evidence](../lab/devices/qn90a/direct-boot.md) is comparison material,
not a 2310.0 result.

Installed state, through the shared engine and private journal:

- Hub 0.5.3 is the installed 0.5.2 payload with one added manifest entry,
  `http://samsung.com/tv/metadata/D2TV` = `ISPBound`. Every other member is
  byte-identical. A signed 0.5.4 inverse without the entry is prepared.
  `scripts/prepare_qn90a_d2tv_trial.py --base-version` and
  `tvsetup.qn90a_source_trial` now derive versions from the installed baseline.
- WAS readback shows `is_ispbound=1`. `db/was/isp_app_id` already named Hub.
- `db/boot/last_service` was changed from `vc-service` to `isp-service` by a
  guarded daemon write with readback. Its write privilege was unchanged.

The dispatcher, hook and relay 0.2.7 were not changed for the first boot test.
Background mode with the current dispatcher is unqualified until an owner-watched
power cycle is recorded here; both target-completion services still fail on
this firmware, which on 2301.1 coincided with a long blank wait.

Recovery, in order: press Home for Hub now; set the saved source back to
`vc-service` to restore normal-mode boots; then roll the source trial back to
install the 0.5.4 inverse. Do not uninstall Hub.

#### Owner-watched mains boots — 2026-11-28

Relay 0.2.8 was installed through the shared engine with signed 0.2.7 recovery
before these boots. A late start on the TV restored a deliberately unset saved
source and recorded `rearmed`, with the foreground unchanged.

| Boot | Foreground at power cut | Mode marker | Owner observation | Relay entry / Hub foreground |
| --- | --- | --- | --- | --- |
| First unplug/replug | Live TV | `init_mode_normal` | Live TV, then Hub after a few seconds | 15.78 s / 27.22 s, `rearm=rearmed` |
| Second unplug/replug | Hub | `init_mode_background` | Hub directly, no Live TV | 12.72 s / 19.43 s, `rearm=already` |

The first boot's saved source was no longer `isp-service` by relay entry; Live
TV had been in front when power was removed. The second boot kept the value and
showed no viewer ready/show-done markers. Both completion services failed on
both boots, so that failure did not delay the dispatcher here. These are two
boots: repeatability, soft power-off and TV Plus audio are not separately
qualified, and foreground times are framework observations, not first paint.

A same-boot sleep/resume between the two tests woke to Live TV with no Hub
launch; Home opened Hub. That viewer had started in normal mode. Resume remains
unhandled: the dispatcher and relay run only on a new boot.

#### Saved-source re-arm in relay 0.2.8

Opening Live TV or TV Plus rewrites the saved source, and the following boot
shows Live TV again. The relay now restores `isp-service` on every terminal
outcome, and when started after the boot window, where it still never claims or
launches. It writes only when Hub owns the ISP slot and the saved value is
`vc-service` or `tv-service`. The call runs off the timer thread with a
three-second bound and never affects launch, claim or deadline decisions; the
result is recorded as `rearm` in the status and entry records. A boot after
Live TV use is therefore still a normal-mode boot once, then quiet again.
Nothing yet triggers the late start when Hub returns to the foreground.


### Pre-systemd saved-source entry — 2026-11-28

Boot-time re-arm in the relay cannot help the boot it runs in: the boot manager
has already chosen its mode. Samsung's `fb.sh` starts
`/opt/usr/apps/libave/libavePreload` as root from `init.wrapper`, before the
settings daemon, TV viewer and boot manager, and the file is on writable `/opt`.
The kernel refused an unsigned native replacement there (`Operation not
permitted`), consistent with earlier native-execution findings. An AWK program
run through the read-only interpreter is accepted, as with the existing
`/opt/etc/parseinfo.sh` and HitComp hooks.

`tvsetup.qn90a_early` installs an AWK entry in that path. It starts the
preserved vendor program from `/opt/couchroot-early/libavePreload.vendor`, then
a hash-checked worker fed to the shell on standard input. The worker waits for
the settings daemon and restores `isp-service` only when Hub owns the ISP slot
and the saved value is `vc-service` or `tv-service`. It records each step with
boot uptime and the mode markers in `/tmp/couchroot-early/log`, once per boot.

```sh
.venv/bin/python -m tvsetup.qn90a_early plan      # offline: hashes and entry text
.venv/bin/python -m tvsetup.qn90a_early install
.venv/bin/python -m tvsetup.qn90a_early status    # hashes, boot record, no-write probe
.venv/bin/python -m tvsetup.qn90a_early restore   # vendor program back in place
```

Install replaces only the pinned vendor bytes or an entry recorded in its
private ledger, keeps the first verified vendor copy, and publishes by rename.
Restore leaves that copy in place. The entry is exact-firmware integration: a
firmware or picture-data update may replace the file, and the 2310.0
`init.wrapper` ordering is inferred from 2301.1 plus the unchanged fastboot
script.

All three owned AWK hooks now render through `tvsetup/early_hook.py`: this
entry, the Hub dispatcher hook and the SSH service's HitComp wrapper. Quoting,
the verified standard-input worker and guarded publication are written once.
The rendered dispatcher hook and SSH wrappers are byte-identical to before, so
neither installed hook changed. The SSH service still starts from its own
HitComp hook; moving it onto this entry would need its ledger and launch guards
migrated and is not done.

On the running TV the installed entry, started by hand with the saved source
unset, restored and read back `isp-service` in about 30 ms. 
An owner-watched unplug/replug then started with the saved source deliberately
left at `vc-service`, the state that showed Live TV earlier the same day. The
owner saw Hub directly with no Live TV.

| Boot uptime | Entry record |
| ---: | --- |
| 0.81 s | Worker entered as root; settings daemon not yet ready |
| 0.88 s | Settings daemon ready |
| 1.06 s | Read `vc-service`, Hub owns the slot |
| 1.13–1.20 s | Write returned 0; readback `isp-service` |
| 2.09 s | Firmware created `init_mode_background` |

The write led the mode decision by about 0.9 s on this boot. The dispatcher
then entered at 11.49 s and the relay recorded Hub foreground at 23.8 s with
`rearm=already`. This is one boot; the margin is not a guaranteed bound, and
foreground is a framework observation rather than first paint.


### Same-boot wake return — 2026-11-28

A power press can either power the TV off, so the next press is a new boot
handled above, or leave the system running with the panel off. An owner test
with about 15 seconds off produced a new boot; presses 2–3 seconds apart stayed
in the same boot. Which one occurs is the firmware's choice.

A read-only recorder showed the same-boot case before any wake handling:
`memory/pm/state` went 1 → 4 → 1, the firmware activated `org.tizen.tv-viewer`
about a second after the panel returned, and the viewer rewrote the saved
source. Hub's process survived. Nothing owned by this project ran, because the
dispatcher and welcome rule exist only on a new boot.

Two changes handle it:

- **Routing rule.** `tvsetup.planner.WAKE_RULE` adds one `task_filter` row:
  `context:standby`, event `disable`, launching `MiniHubBoot.Start`. The vendor
  configuration uses the matching `enable` event. An installation with only the
  welcome rule is planned as a route update.
- **Relay 0.2.9 wake watch.** A start after the 120-second boot window no longer
  just restores the source. It watches for at most 20 seconds without touching
  the boot claim. Live TV, Samsung Home or an empty foreground with the display
  on gets one Hub launch, with the same final safety read and single-send rule
  as boot. A retained Hub, another app, a dark panel or unknown power gets none.
  The saved source is restored at the end. The record is `wake.json` beside
  `entry.json`.

Owner-watched result with both installed, same boot ID before and after:

| Boot uptime | Event |
| ---: | --- |
| 754.25 s | Panel off, Hub still foreground |
| 758.58 s | Panel on |
| 761.28 s | Relay started by the routing rule |
| 761.41 s | Firmware puts Live TV in front |
| 762.41 s | One Hub launch sent, accepted |
| 763.59 s | Hub foreground again; source restored at 764.26 s |

The owner saw Live TV briefly, then Hub. Live TV was in front for about 2.2
seconds and Hub returned about 5 seconds after the panel came on. This is one
wake. A wake inside the first 120 seconds of a boot is still refused by the boot
claim, a wake from another app's foreground was not exercised on the TV, and
the brief Live TV picture is not removed: the relay starts only after the
firmware delivers the event.

The first route installation rolled back because `tvsetup/native/Control.cs`
still required firmware 2301.1 for its reload notification. Its QN90A pin now
matches the certified 2310.0 profile.

#### Why Live TV appears on wake, and the firmware's own alternative

Static analysis of the exact context manager (`tvctx-manager`) identifies the
source of the brief Live TV picture. `app-boot-manager` does not run on a
same-boot wake. The context manager's `power_state_changed` handler checks its
`autorun_last_app` property, backed by `db/menu/app_booting` (Samsung's
"Autorun Last App" menu setting). When it is off, the handler logs "autorun
last app is off, activate livetv" and launches `org.tizen.tv-viewer` with
`activate`. When it is on, that activation is skipped and the vendor
`power.app` rule runs the last app instead.

The same handler keeps the `standby` context set for 3000 ms after power
returns, which is why the wake rule starts the relay about 2.7 seconds after
the panel comes on.

Live readback shows `db/menu/app_booting=0`, while
`memory/volt/last_service_app_booting` already names `MiniHub001.Hub`: the
firmware tracks Hub as the last app and only the switch is off. Enabling the
setting is therefore the candidate for a wake with no Live TV picture. It is
untested on this TV. It also changes what wake returns to: the last app, which
may be a streaming app rather than Hub, and the code applies wake-reason and
Ambient checks that were not traced in full. The relay's wake watch leaves a
retained Hub or another app alone, so the two do not conflict.

With the owner's approval `db/menu/app_booting` was then set from 0 to 1 by a
guarded daemon write with readback. On the next owner-watched quick wake, same
boot ID, the panel went off at 1130.35 s and returned at 1133.97 s with Hub in
the foreground throughout. The viewer was never activated and the saved source
stayed `isp-service`. The owner saw no Live TV. The routing rule still started
the relay at 1136.59 s; it recorded `wake-no-takeover` with no launch. This is
one wake from Hub. Waking from another app, other wake reasons and the effect
on a full boot are not yet observed. The setting is Samsung's own (Settings →
General → Smart Features → Autorun Last App) and is outside the setup engine's
journal; writing 0 restores the earlier behavior.

A later owner power cycle with `db/menu/app_booting=1` was a new boot: the
early entry found the source already correct, the firmware chose background
mode, and the relay recorded Hub foreground at 20.71 s. The owner saw Hub with
no Live TV. The setting did not change full-boot behavior on this boot.


### Early Hub launch from the pre-systemd entry — 2026-11-28

_Superseded: early launch is now behind `--early-launch` opt-in and retired on the TV after the 5+6 software-reboot comparison. See Current state._

One measured boot put the launch request at 15.8 s although the window manager
was ready at about 2.2 s and the app-launch daemon at about 5.2 s: the vendor
hook does not run the dispatcher until about 8.5 s, and the dispatcher and
relay add several seconds more. The pre-systemd entry now also starts
`native/qn90a-early/launch.sh.in`, hash-checked like the source worker.

It makes at most one launch request per boot and records each step in
`/tmp/couchroot-early-launch/log`:

- It waits for the firmware's mode marker, `amd_ready`, the window-manager
  marker and the owner session directory, and stops at 40 s of boot uptime.
- It proceeds only in background mode, when Hub owns the ISP slot, the
  foreground reads as empty and the display state reads as on. An unreadable or
  unexpected value means no launch.
- The request is `app_launcher -s MiniHub001.Hub __NO_LOADING_LAUNCH enable`
  as the owner, submitted through a transient unit with the dispatcher's
  context. It is never retried. Foreground is then observed for 15 s.

The dispatcher and relay are unchanged and still run. They are the fallback
when this worker declines, and otherwise find Hub in front and send nothing; if
Hub is still starting when the relay looks, the relay may send its own single
request.

Installed over SSH with `tvsetup.qn90a_early install`. On the running TV the
probe evaluated every gate and declined because an app was in front, and the
exact owner-context command, run once by hand, exited 0 and brought Hub to the
foreground. Whether the framework accepts the request this early in a boot, and
whether Hub arrives sooner, is **not yet observed**.

#### First observed boot — 2026-11-28

On the one observed boot with the early launch worker installed, the records
show:

| Boot uptime | Event |
| ---: | --- |
| 0.87 s | Launch worker entered |
| 4.20 s | All readiness markers present, background mode |
| 4.39 s | Gates passed (Hub owns the slot, empty foreground, display on); request submitted, accepted at 4.55 s |
| 6.49 s | Hub process started (15.79 s on the earlier measured boot) |
| 13.76 s | Relay, still seeing an empty foreground, sent its own single request |
| 15.80 s | Hub foreground (20.71–23.51 s on the three boots before) |

Hub reached the framework foreground about five to eight seconds earlier. The
owner, however, reported Hub appearing dimmed about 20 seconds after pressing
power and becoming bright roughly 15 seconds later, so usable startup was later
than before. The cause is not identified. Candidates, none confirmed: the
installed Hub marks saved shortcuts unavailable when the TV's app list returns
without them, which an early, incomplete list could trigger; the panel itself
still ramping; or the relay's second request arriving while Hub was starting.
The owner has not yet said whether the whole picture or only the tiles were
dim. A usable speedup from early launch is therefore not established, and the
worker remains installed pending that answer.
