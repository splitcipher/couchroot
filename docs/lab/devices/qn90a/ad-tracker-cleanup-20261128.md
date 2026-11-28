# QN90A advertising and tracker cleanup — 2026-11-28

Controlled evaluation and deployment of vendor `ConditionPathExists` exclusions on
the owner's QN90A (`QN85QN90AAFXZA`, firmware `T-NKM2AKUC-2310.0`, ARM32) over
the pinned root SSH control plane. All timings below are **software reboots**
submitted through `tvsetup.reboot.reboot_command` (not AC mains power cycles and
not sleep/wake). Framework foreground confirmation (`MiniHub001.Hub`) does not
establish painted pixels or physical remote input.

## Scope and boundaries

- Only components classified with recorded evidence as **advertising**,
  **analytics/telemetry**, **promotion**, or **content recognition (ACR)** were
  considered for change.
- Voice assistants, Ambient mode, Samsung TV Plus (`slive-provider-daemon`), and
  SmartThings were treated as in use and left completely untouched.
- No systemd units were masked, no firmware files were edited, no packages were
  uninstalled, and no guards were weakened.
- Each trialed family uses Samsung's existing negative `ConditionPathExists`
  guard under `/opt/usr/share/systemd/system/`, managed through the opt-in
  QN90A-only `bin/tv-setup --components ad-markers` component (sharing
  definitions and read-only inspection with `tvsetup.qn90a_markers`), with
  firmware pinning, ancestor non-symlink directory checks, exact unit-file
  SHA-256 verification, atomic `link`/`ln -T` creation, and journalled
  exact-hash rollback.

## Inventory and classification (firmware 2310.0)

Baseline costs were captured on a single baseline boot (`boot_id` redacted as
`00000000-0000-4000-8000-000000000100`; full unredacted boot IDs stay in private
run records) at uptime `1894.9 s`, `1852 MiB` RAM, `838 MiB` available, `zram0`
`698 MiB` original / `229 MiB` compressed, `372` processes, `810` systemd units.

| Component / Unit | Classification | Baseline Cost (RSS / Swap / CPU / Net) | Least-Invasive Control | Feature Lost | Disposition |
| --- | --- | --- | --- | --- | --- |
| `adagent-service.service` + `pisa-service.service` (`com.samsung.tv.pisa-service` `31.12.1521`) | Advertising | `adagent`: `17.5 MiB` RSS, `4.0 MiB` swap, `3.36 s` CPU, starts `1.69 s` (`basic.target`), `127.0.0.1:19201` (connected to `csfs.dll`); `pisa`: `9.9 MiB` RSS, `1.9 MiB` swap, `0.57 s` CPU, `127.0.0.1:19152,19154` | Vendor marker `/opt/usr/share/systemd/system/pisa-service` | Stock Smart Hub ad delivery (unused by Minimal Hub) | **Trialed & kept** (`--family advertising`) |
| `canalysis-service.service` (`com.samsung.tv.canalysis-service` `21.1.56`) | Content recognition (ACR) | `4.7 MiB` RSS, `1.3 MiB` swap, `0.07 s` idle CPU, starts `19.74 s` | Vendor marker `/opt/usr/share/systemd/system/canalysis-daemon` | Samsung ACR content analysis / recommendations | **Trialed & kept** (`--family canalysis`) |
| `com.samsung.tv.targeted-ad-service` (`0.0.31`) | Advertising | `10.8 MiB` RSS, `2.6 MiB` swap when spawned on demand (`onboot=false`, `autorestart=false`) | Already disabled at boot; not spawned in combined trial | Targeted ad fetch | **Left alone** (observed absent in combined arm) |
| `contents-recognition-service.service`, `contents-ui-detector-service.service` | Content recognition (ACR) | `12.4 + 7.1 MiB` RSS, `2.6 + 2.5 MiB` swap | No vendor `ConditionPathExists` marker; unit masking disallowed | ACR / UI detection | **Left alone on TV**; block ACR domains at router/LAN DNS |
| `kpi-logging.service`, `org.tizen.tv.sp-kpi.service`, `devicetracker.service`, `abnormal_user_behavior.service`, `issue_report_agent.service` | Analytics / telemetry | Combined ~`55 MiB` RSS, ~`12 s` CPU (`issue_report_agent` is `RequiredBy` `devicetracker` and `abnormal_user_behavior`) | No vendor `ConditionPathExists` marker; unit masking disallowed | Diagnostics / telemetry upload | **Left alone on TV**; block telemetry domains at router/LAN DNS |
| `com.samsung.tv.context-aware-agent`, `com.samsung.tv.context-aware-service` | Mixed (context engine) | `5.7 + 13.1 MiB` RSS, `7.77 s` CPU (`org.tizen.tv.contextaware2`) | Vendor markers exist, but may serve SmartThings / Ambient / Voice | Potential loss of SmartThings / Ambient / Voice context | **Left alone** (conservative feature boundary) |
| `vision-data-recognition-service.service` | Mixed (vision analysis) | `inactive/dead` (`pid=0`, `0` RAM/CPU at idle) | Vendor marker exists, but already inactive and may serve Ambient | Potential vision/Ambient feature | **Left alone** |
| `slive-provider-daemon.service` | Samsung TV Plus | `13.7 MiB` RSS, `56.7 MiB` swap, `18.78 s` CPU | Treated as in use | Samsung TV Plus | **Left alone** |
| `org.tizen.voice-app`, `com.samsung.tv.farfieldvoice`, `com.samsung.tv.ondevice-voice` | Voice assistant | Active voice stack | Treated as in use | Voice assistant | **Left alone** |
| `samsunghealth-service-tv.service` | Health app (non-ad) | Crash-looping (`RestartSec=1800`) | Outside ad/analytics/promotion/ACR scope | Samsung Health | **Left alone** (reported for owner awareness) |
| `GHI3a0zMSx` (Xbox `4.55.962`), `LImG0QPABV` (QVC+ and HSN+ `2.2.18`) | Promotion / optional apps (reinstalled by Samsung) | `0` running processes at idle (`onboot=false`) | Reviewed SDB cleanup allowlist (pins updated from `4.55.698` / `2.2.17` to `4.55.962` / `2.2.18` in `tvsetup/profiles/qn90a.json` and `native/qn90a-app-cleanup/Program.cs`; SDB setup requires loopback SDK host) | Preinstalled Xbox / QVC+ tiles | **Left alone** (cleanup not run; no Developer Mode/SDK host changes; zero idle cost) |

## TV vs. router/LAN DNS blocking split

A bounded 15-second DNS sample on `wlan0` confirmed that the owner's LAN DNS
resolver already sinkholes Samsung telemetry domains (for example,
`lcprd1.samsungcloudsolution.net` resolves to `0.0.0.0` / `::`).

- **On the TV (`bin/tv-setup --components ad-markers`):** Stop `adagent-service`,
  `pisa-service`, and `canalysis-service` before launch using Samsung's vendor
  condition markers. This reclaims ~`32 MiB` RSS + ~`7 MiB` swap, removes
  `adagent-service` from `basic.target` early boot (`1.69 s`), and eliminates
  loopback ad listeners (`127.0.0.1:19201`, `:19152`, `:19154`).
- **At the router / LAN DNS:** Keep sinkholing Samsung ad/ACR/telemetry
  domains (`*.samsungcloudsolution.net`, `*.samsungacr.com`,
  `*.samsungadhub.com`, `*.samsungqbe.com`, `config.samsungads.com`) to cover
  analytics daemons that have no vendor condition guard without risking unit
  masking or firmware changes on the TV.

## Controlled software-reboot trials (2026-11-28)

All arms ran on conservative startup mode (`libavePreload` `6270c573…`,
`source.sh` only, `launch.sh` absent) with `MiniHubBoot` `0.2.10` (`attempts=1/1`
on every boot) and `init_mode_background` on every boot. Each boot produced a
distinct kernel `boot_id` (redacted below as synthetic `00000000-…` IDs; raw
UUIDs remain in private logs). Every individual sample is reported below:

| Arm | Sample | Redacted Boot ID | Foreground | `claim` (s) | `send` (s) | `hub-first` (s) | `terminal` (s) | SSH wall (s) | MemAvail (MiB) | Failed units (66 s) |
| --- | --- | --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| **Control (Arm B, no markers, Hub 0.5.3)** | `boot1` | `00000000-0000-4000-8000-000000000101` | `MiniHub001.Hub` | `14.260` | `14.953->17.295` | `22.207` | `22.461` | `34.86` | `793.8` | `8` |
| Control (Arm B) | `boot2` | `00000000-0000-4000-8000-000000000102` | `MiniHub001.Hub` | `13.900` | `14.552->18.332` | `35.876` | `36.129` | `30.96` | `802.6` | `13` |
| Control (Arm B) | `boot3` | `00000000-0000-4000-8000-000000000103` | `MiniHub001.Hub` | `14.646` | `15.405->17.861` | `22.884` | `23.149` | `30.83` | `781.7` | `8` |
| Control (Arm B) | `boot4` | `00000000-0000-4000-8000-000000000104` | `MiniHub001.Hub` | `15.153` | `15.770->17.877` | `23.532` | `23.783` | `34.25` | `751.7` | `8` |
| Control (Arm B) | `boot5` | `00000000-0000-4000-8000-000000000105` | `MiniHub001.Hub` | `12.315` | `12.934->17.936` | `23.153` | `23.656` | `30.51` | `785.0` | `12` |
| Control (Arm B) | `boot6` | `00000000-0000-4000-8000-000000000106` | `MiniHub001.Hub` | `12.956` | `13.577->15.458` | `21.321` | `21.574` | `31.98` | `775.7` | `15` |
| Control (post-deploy Hub 0.5.6) | `boot1` | `00000000-0000-4000-8000-000000000107` | `MiniHub001.Hub` | `14.985` | `15.605->17.783` | `38.162` | `38.413` | `33.84` | `763.0` | `13` |
| **Trial 1 (`advertising` only)** | `boot1` | `00000000-0000-4000-8000-000000000108` | `MiniHub001.Hub` | `15.012` | `15.581->17.809` | `23.584` | `23.836` | `32.93` | `768.7` | `10` |
| Trial 1 (`advertising` only) | `boot2` | `00000000-0000-4000-8000-000000000109` | `MiniHub001.Hub` | `14.541` | `15.142->17.646` | `22.391` | `22.643` | `31.56` | `759.0` | `11` |
| Trial 1 (`advertising` only) | `boot3` | `00000000-0000-4000-8000-000000000110` | `MiniHub001.Hub` | `14.068` | `14.699->16.867` | `23.201` | `23.703` | `30.08` | `753.5` | `9` |
| **Trial 2 (`canalysis` only)** | `boot1` | `00000000-0000-4000-8000-000000000111` | `MiniHub001.Hub` | `12.463` | `13.112->15.601` | `20.852` | `21.103` | `37.01` | `750.8` | `8` |
| Trial 2 (`canalysis` only) | `boot2` | `00000000-0000-4000-8000-000000000112` | `MiniHub001.Hub` | `13.976` | `14.640->16.521` | `22.133` | `22.385` | `33.90` | `740.9` | `11` |
| Trial 2 (`canalysis` only) | `boot3` | `00000000-0000-4000-8000-000000000113` | `MiniHub001.Hub` | `14.247` | `14.866->17.041` | `23.105` | `23.357` | `30.98` | `759.0` | `8` |
| **Combined (`advertising` + `canalysis`)** | `boot1` | `00000000-0000-4000-8000-000000000114` | `MiniHub001.Hub` | `14.436` | `15.055->17.212` | `22.028` | `22.290` | `33.07` | `775.5` | `11` |
| Combined (`advertising` + `canalysis`) | `boot2` | `00000000-0000-4000-8000-000000000115` | `MiniHub001.Hub` | `14.119` | `14.688->17.274` | `22.950` | `23.201` | `30.02` | `775.1` | `11` |
| Combined (`advertising` + `canalysis`) | `boot3` | `00000000-0000-4000-8000-000000000116` | `MiniHub001.Hub` | `14.137` | `14.740->16.628` | `21.496` | `21.747` | `33.22` | `754.1` | `9` |

### Acceptance checks and observations

- **Service exclusion proven:** In every trial arm, all targeted services
  reported `ActiveState=inactive`, `SubState=dead`, `ConditionResult=no`,
  `MainPID=0`, and zero running processes. In the combined arm, loopback ad
  listeners (`127.0.0.1:19201`, `:19152`, `:19154`) and `targeted-ad-service` /
  `ACRService` processes were absent.
- **Failed units:** Control boots on `2310.0` showed `8–15` failed units at
  `uptime ~66 s` (including transient Samsung voice/ICS/provider failures on
  back-to-back reboots). Trial 1 (`9–11`), Trial 2 (`8–11`), and Combined
  (`9–11`) were no worse than same-day controls.
- **Timing effect:** Control `hub-first` spanned `21.32–38.16 s` (median
  `23.15 s` across all 7 control boots); Combined spanned `21.50–22.95 s`
  (median `22.03 s`), with zero `35+ s` outliers and `attempts=1/1` on every
  boot. Small sequential samples do not prove a permanent wall-clock speedup;
  the primary confirmed gain is eliminating ad/ACR background daemons cleanly
  without destabilizing boot.
- **App launch & Home return:** After each arm (Trial 1, Trial 2, Combined),
  launching `kIciSQlYEM.plex` in owner session context reached foreground, and
  native `input_keyevent XF86Home` returned foreground to `MiniHub001.Hub`.
  `app-context-manager.service`, `com.samsung.tv.airplay-service.service`,
  `connman.service`, and root SSH remained active.
- **Live inverses and `tv-setup` integration verified:** Between trial arms,
  both families were removed and restored cleanly (`pisa-service` restarted
  immediately via `pisa-service.path` upon marker removal). After integrating
  `ad-markers` into `bin/tv-setup` on 2026-11-28, live QN90A checks verified
  non-mutating adoption of the already-installed markers, journalled `apply` →
  `bin/tv-setup rollback` (exact-hash removal) → fresh `apply` (exact-hash
  restoration), and two subsequent software reboots (redacted IDs
  `00000000-0000-4000-8000-000000000117`, `hub-first=23.800 s`, and
  `00000000-0000-4000-8000-000000000118`, `hub-first=19.947 s`) with
  `MiniHub001.Hub` foreground, root SSH active, and
  `bin/tv-setup verify --device qn90a --components ad-markers` exiting `0`.

## Applying, inspecting, and rolling back

```sh
# Inspect markers, unit hashes, and systemd exclusion status (read-only)
TV_SETUP_SSH_STATE=... bin/tv-setup status --device qn90a --components ad-markers
TV_SETUP_SSH_STATE=... bin/tv-setup verify --device qn90a --components ad-markers
TV_SETUP_SSH_STATE=... .venv/bin/python -m tvsetup.qn90a_markers status

# Plan and apply both reviewed families through the shared setup journal
TV_SETUP_SSH_STATE=... bin/tv-setup plan --device qn90a --components ad-markers
TV_SETUP_SSH_STATE=... bin/tv-setup apply --device qn90a --components ad-markers --yes

# Journalled exact-hash rollback (removes only Couchroot-owned marker files)
TV_SETUP_SSH_STATE=... bin/tv-setup rollback --device qn90a --run RUN_ID --yes
```

To undo by hand over root SSH (after checking the exact file hashes
`19185890c54c5bf1831a4d7e097586ea5bb31d0d8e6b0e6944c75d01b0d9d3e6` for
`pisa-service` and
`f156a60fc268bb934c3d8a09d6123cdc348cdcb2abc20d5d43c259fb0d1f866b` for
`canalysis-daemon`): remove `/opt/usr/share/systemd/system/pisa-service` and
`/opt/usr/share/systemd/system/canalysis-daemon` and reboot.
