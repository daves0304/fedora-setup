# Testing and evidence

This is an initial knowledge-capture record, not a formal qualification report. Historical observations below are reconstructed from reported interactive testing; original full logs are not archived here. A commit is not proof of testing or acceptance.

## Existing workstation baseline

Reported repeated full Ansible runs on the development laptop: ok=20, changed=0, failed=0, skipped=6. SSH reconnection succeeded after restricting access to the trusted subnet. Existing firewall port ranges remain outside that verification.

## Manual power-management experiments — December 2026

Configuration investigated:

- GNOME power setting sleep-inactive-ac-type set to 'nothing' for the normal user.
- systemd-logind drop-in: HandleLidSwitch=suspend, HandleLidSwitchExternalPower=ignore, HandleLidSwitchDocked=ignore.
- GDM system dconf database: org/gnome/settings-daemon/plugins/power sleep-inactive-ac-type='nothing', followed by dconf update.
- Effective greeter setting verified as 'nothing'. The greeter session has its own identity, D-Bus environment and dconf profile; discover these rather than hardcoding them.

Reported observations after reboot on 21 December, without physical login:

| Experiment | Observed result |
| --- | --- |
| Immediate lid closure on AC | Passed |
| Approximately one hour open and unattended | Passed |
| Approximately two hours closed and unattended without SSH | Passed |
| Overnight closed on AC with SSH connected | Passed |

On 22 December at approximately 09:07, reported uptime was 18 hours 6 minutes, lid closed approximately 16 hours 47 minutes, AC connected and no suspend or hibernate journal entries found.

These observations support the manual AC configuration only. They do not establish that an Ansible power role exists or works.

Outstanding: logged-in GNOME AC idle and lid tests, battery tests, automated application of the settings, repeated-run convergence and fresh-install verification.

## Hardware investigation

Wake-on-WLAN capabilities including magic packet support were reported; Wake-on-WLAN was disabled. Deep sleep support was reported. No Wake-on-WLAN configuration change or wake test is claimed.

## Repository collaboration — 22 December 2026

Commit d92c9d5 introduced CONVENTIONS.md on main. GitHub read-back matched the intended content. The local Fedora checkout fast-forwarded from 665f07e to d92c9d5, with local HEAD and origin/main aligned. A subsequent pull reported already up to date. No executable changes were involved.

## Future evidence

Record the baseline, configuration, test conditions, procedure, expected result, observed result and outstanding limitations. Dave determines acceptance. Preserve evidence before introducing formal traceability.

## Stateless session recovery — 22 December 2026

Baseline: fedora-setup 51dcf1c; fedora-bootstrap cd9ee05. Dave opened a fresh ChatGPT session using the README recovery prompt and supplied its recovery report for review. The report correctly identified both repository baselines, engineering responsibilities, architecture, accepted v0.3.1 release, v0.4 objective, historical manual AC evidence, outstanding tests and the next power-role task. It reported no changes or tests during recovery. A subsequent Fedora git pull --ff-only reported already up to date, and the setup HEAD was independently checked before recording this result. The bootstrap repository's unchanged state was reported by the fresh session, not independently rechecked during this assessment. Full recovery transcript is not archived in this repository.

Result: passed. Dave explicitly accepted the stateless recovery capability on 22 December 2026. This acceptance concerns the engineering workflow, not a new software release.

## v0.4 power role — 22–23 December 2026

Implementation baseline c351646 (power role enabled at 1986794). Reported interactive tests:

- Syntax, check mode and repeated application passed. Steady state power-only recap: ok=9 changed=0 failed=0 skipped=3.
- Logind file drift, GDM file drift, GNOME setting drift and missing managed files: check mode predicted changes, application repaired drift and subsequent runs converged. GDM database compilation observed. Missing directories and clean installation not tested.
- Two full playbook runs: ok=28 changed=0 failed=0 skipped=9. Existing accessibility and firewall checks passed.
- 8a: reboot and SSH recovery passed.
- 8b–8e: AC unattended without SSH, GDM lid open (1h55), GDM lid closed (1h08), GNOME lid open (1h02), GNOME lid closed (2h22): passed; no suspend/hibernate journal entries.
- 8f: battery lid suspend initiation passed; journal at 09:48:07 on 23 December recorded systemd suspend and kernel PM: suspend entry (deep).
- 8g: resume failed; no recorded suspend exit, no SSH or local response after lid opening, Shift, brief power button press or AC reconnection. Forced power cycle restored operation at 10:04:53. Earlier ACPI unexpected lid state firmware warning observed; root cause unconfirmed.
- 8h: temporary runtime selection of s2idle; suspend entry 10:14:28, exit 10:16:25, user slice thawed, SSH recovered without reboot. Passed once.

### Deferred hardware limitation

Development laptop ASUS X411UA, BIOS X411UA.300 dated 08/04/2017, kernel 7.2.11-300.fc45.x86_64. Advertises s2idle and deep, default deep. Battery reported 83.2% design capacity and 98% charge. fwupd offered Secure Boot database updates but no system firmware update through configured sources. No firmware installed.

Dave directed on 23 December that further suspend investigation on this nine-year-old laptop be deferred until a replacement laptop is available. Record deep resume as failed, not waived as a pass; s2idle is a demonstrated temporary alternative, not a permanent configuration or proven reliable workaround. No additional power-role changes requested. Revalidate suspend/resume on replacement hardware. Battery idle behaviour, explicit suspend/shutdown and clean-install verification remain outstanding. Software release acceptance remains a separate decision.

## v0.4 — interpreter and role cleanup regression (23 December 2026)

- Fedora 45, Python 3.15.0, ansible-core 2.22.1. Explicit /usr/bin/python3 inventory selection (f50fc11); Python policy documented in f3bb182 and b3264eb. Syntax check passed. Initial check run stopped at sudo authentication because -K was omitted; rerun with -K passed (ok=28 changed=0 failed=0 skipped=9), with no interpreter discovery warning.
- Desktop and accessibility fact references and loop labels updated in 0c916cc and f6a84a2. Local checkout f6a84a2: syntax check, full check/diff and normal execution passed. Both runs: ok=28 changed=0 unreachable=0 failed=0 skipped=9 rescued=0 ignored=0. No interpreter discovery or fact-injection warnings; concise schema/key labels observed for both roles. Existing configuration converged; drift correction and broader check-mode semantics were not exercised by this regression.
- Tested, not release acceptance. Wider check-mode review remains outstanding.

### Check-mode improvements — 23 December 2026

Implementation baseline: `d107fcebf0ea24e6787e7db47e6b9b4d8198d9d4`.

- Baseline regression: syntax check passed; full check mode ok=32 changed=0 skipped=17; normal mode ok=30 changed=0 skipped=19.
- Temporary extra variables (terminal_font Monospace 26, trusted_subnet 192.0.2.0/24, power_ac_idle_action suspend): check mode ok=37 changed=6 skipped=12, predicting two SSH rule additions, font, user AC idle, GDM policy and compilation. Mutation tasks skipped. Initial baseline confirmation failed at sudo authentication; retry passed ok=32 changed=0 skipped=17.
- Desktop lifecycle: temporary font applied, checked, restored from inventory and checked; change counts 1/0/1/0, ok counts 5/4/5/4. No sudo required.
- GDM interrupted-run simulation: touch managed source file without changing contents; check/apply/check yielded ok=12/12/11, changed=1/1/0, skipped=4/4/5. Timestamp-based compilation recovery passed; arbitrary corruption not tested.
- Successful runs had zero failures, unreachable, rescued or ignored tasks and no reported warnings.
- Deferred to disposable VM or fresh installation: accessibility drift, broad SSH removal prediction, absent policy directories, unavailable/stopped firewalld prerequisites. Do not disrupt working accessibility or SSH solely for testing. Fresh installation remains untested.

Check-mode improvements tested within this coverage; v0.4 not yet accepted or tagged.

### Inventory graph regression — 23 December 2026

Baseline 0e9a3e59004c85fccb3911413a4ad7f0c0635b99. Fast-forward from d107fce succeeded. Inventory graph confirmed localhost membership of workstation, linux, linux_workstation, fedora and fedora_workstation, including multiple inheritance paths. Effective host variables matched all ten previous values. Syntax check passed. Full check mode: ok=32 changed=0 skipped=17. Normal execution: ok=30 changed=0 skipped=19. Both had zero failed, unreachable, rescued or ignored tasks; no warnings reported. No workstation configuration changes reported. Regression passed; acceptance remains with Dave.

### Lifecycle discovery regression — 23 December 2026

Baseline e4ff763. Fast-forward and syntax check passed. Check and normal initialise.yml each ok=9 changed=0 unreachable=0 failed=0 skipped=0 rescued=0 ignored=0. Both reported remote capability false, automatic reboot authorised false, Fedora 45, download-complete transaction from dnf5daemon-server with source and target 45, no boot markers. No transaction mutation. Handler execution and site regression not exercised by this test.

### Initialisation checkpoint regression — 23 December 2026

Baseline da5948b. Fast-forward and syntax check passed. Check mode ok=17 changed=2 skipped=7, predicting state directory and checkpoint creation. First normal run ok=18 changed=2 skipped=7, creating both and executing shared Reboot required handler. Repeat normal run ok=17 changed=0 skipped=7, reading persistent checkpoint, validating unchanged same-boot metadata and recovering reboot request. All runs zero failed, unreachable, rescued and ignored; no warnings reported. Fedora 45 same-release download-complete transaction from dnf5daemon-server remained present and unarmed. No reboot or patch installation. Post-reboot verification, completion certification, remote orchestration and site regression remain outstanding.

### Pre-update and offline reboot evidence — 23 December 2026

Baseline 1abb388: site syntax passed, check ok=32 changed=0 skipped=17, normal ok=30 changed=0 skipped=19, no failures or warnings. Dave explicitly authorised local offline reboot; dnf offline reboot confirmed at 13:34:16. SSH recovered; Dave installed an SSH public key independently. Running kernel changed from 7.2.11 to 7.3.10-300.fc45; release remained 45. Initialisation check ok=15 changed=0 skipped=9 recovered pending checkpoint, changed boot identity, no offline state or markers. Offline boot 0011edccf73f42ac80fa4610c742e011 journal reported Transaction complete! Cleaning up and rebooting... and successful service deactivation; 1513 operations, 8min12s elapsed. needs-restarting JSON reboot_required false; zero failed systemd units. Warning: skipped OpenPGP checks for 760 packages from fedora-cisco-openh264 and updates; original download verification not established. Investigate before scheduled patching. Completion implementation and post-update site regression not yet tested.

### Initialisation completion and post-update regression — 23 December 2026

At f3506ed, syntax passed; initialisation check and first normal run each ok=21 changed=2 skipped=11, repeat ok=16 changed=0 skipped=16. All failed=0, unreachable=0. Journal verification identified the expected offline boot and signature warning. Completion persisted before pending removal; repeat recognised completion. Shared summary appeared before recap. Post-update site check ok=32 changed=0 skipped=17 and normal ok=30 changed=0 skipped=19, no failures or warnings. Positive path passed on development laptop; fresh installation and negative paths remain untested. Reporting follow-up retains the saved signature warning on repeats and removes stale discovery wording; retest pending.

Reporting retest at 3807510: check and normal each ok=17 changed=0 skipped=16 failed=0 unreachable=0. Persistent signature warning true, initialisation complete, no reboot requested, corrected safeguard wording. PASS.

Package trust discovery test at 908abe3: syntax PASS; check and normal each ok=8 changed=0 failed=0 skipped=0 unreachable=0. Six enabled repositories, one installed Fedora key, effective RPM signature assertions passed. No Ansible warnings. Discovery only; independent key approval and historical offline verification remain outstanding.

Package trust test 2 at e297bdf: check mode ok=13 changed=0 failed=0; repository and installed key assertions passed; excessive raw configuration output identified. Test 3 at 9dd6d96: syntax PASS, check and normal each ok=13 changed=0 failed=0 skipped=1 unreachable=0. Six approved enabled repositories and one approved installed key identity reported; raw configuration censored. Verbose and negative paths not yet tested. Independent publisher fingerprint verification and offline warning investigation remain outstanding.

Package trust test 4 at df0048a: syntax PASS; check and normal each ok=15 changed=0 failed=0 skipped=1 unreachable=0. All six enabled repository key-source assertions passed; one installed key approved. Actual source key contents and negative paths remain untested.

Package trust test 5: initial implementation at 08baba8 failed YAML syntax validation before execution due to malformed string replacement. Corrected at d04be52 using intact task blocks from tested baseline. Retry syntax PASS; check and normal each ok=16 changed=0 failed=0 skipped=1 unreachable=0. Global signature policy and installed key validation precede candidate repository eligibility; six candidates match; authorisation remains blocked. Publisher content validation and system-wide enforcement remain untested/unimplemented.

Package trust test 6 at 0106fdeb: syntax PASS; check and first application each ok=19 changed=1 failed=0 skipped=1; repeat ok=19 changed=0 failed=0 skipped=1. Three DNF settings predicted/applied and converged; effective localpkg_gpgcheck confirmed enabled after application. Six candidate repositories and one installed key passed; operation gate remains closed. Actual rejection of unsigned RPMs, drift recovery and publisher key contents not yet tested.

Package trust test 7 at c43827a: syntax PASS; check and normal each ok=22 changed=0 failed=0 skipped=1 unreachable=0. Fedora, updates, fedora-cisco-openh264 and google-chrome publisher key contents matched their configured fingerprint sets. Both RPM Fusion repositories excluded with warnings, no play failure. Transaction gate remains closed. Negative key-content tests and transaction enforcement outstanding.

Package trust test 8: initial 36c079a failed closed (ok=25 changed=0 failed=1) because the restricted repository parser was over-escaped. Corrected at 57e110b by reusing the tested parser. Retry syntax PASS; check and normal each ok=28 changed=0 failed=0 skipped=1 unreachable=0. DNF effective restricted repository list exactly matched fedora, fedora-cisco-openh264, google-chrome, updates. Both RPM Fusion repositories excluded from this invocation. No persistent repository changes or transactions. Dependency resolution, key import restrictions and transaction integration remain untested; gate closed.

Package trust test 9 at b3b64de: syntax PASS; check and normal each ok=31 changed=0 failed=0 skipped=1. Four validated key snapshots reported matching digests across runs; three Fedora repositories shared the same digest. RPM Fusion excluded; transaction gate closed. Operator explicitly requested manual account-specific passwordless sudo for workstation administrator; command supplied, execution not yet confirmed. Manage this policy in v0.4.1.

Package trust test 10 at b82ab65: syntax PASS; check and normal each ok=34 changed=0 failed=0 skipped=1. Effective DNF key source overrides and snapshot digest validation passed for all four eligible repositories; temporary directory cleanup reported. Transaction gate remains closed; actual dependency resolution and package signature enforcement not yet tested. Manual sudo exception confirmed: visudo parsed both files successfully and sudo -k followed by sudo -n whoami returned root. Operator requested omission of sudo -v and -K on this host; retain password-first convention on password-requiring hosts.

Package trust test 11 at b60763e: syntax PASS; check and normal each ok=36 changed=0 failed=0 skipped=1. Restricted DNF assume-no upgrade preview reported No updates available in both runs. Four repository restrictions and key bindings passed; RPM Fusion excluded; gate closed. Non-empty transaction resolution/decline, package signature rejection and actual transaction enforcement remain untested. Metadata cache activity is possible during preview.

Package trust test 12 at 029f077: syntax PASS; check and normal each ok=38 changed=0 failed=0 skipped=1. Non-empty restricted install preview selected hello; both runs reported declined=True, absent=True, DNF exit=1. Upgrade preview reported no updates. RPM Fusion excluded; gate closed. Actual package signature rejection and installation enforcement remain untested.

Package trust test 13 (656eebb, diagnostic retry fa341e3): BLOCKED. Initial check failed; retry syntax passed, check ok=39 changed=0 failed=1 at temporary RPM database initialisation, after successful download and before key import. Normal run not reached. Independent RPM 6.1.0 diagnostics reproduced EACCES with --dbpath under /tmp and /var/tmp and --root under /var/tmp. Root could create an ordinary lock file; no recent AVC matches. Operator authorised manual installation of strace 7.3-1.fc45 from restricted Fedora repositories; weak dependency yama-ptrace-enable also installed. DNF transaction completed with package verification stage. Trace showed EACCES on directory stat and lock open; observed UID/GID remained zero. Cause unconfirmed. Operator agreed to defer to clean-install testing; review ptrace policy if retaining this installation. Experimental tasks preserved separately at 2c5ac4d and removed from default execution at b7c0e5e. Verify database and keyring isolation before running them again. No signature rejection result established. Default role regression pending; operation gate remains closed.

Post-separation regression at 54fcc86: fast-forward and syntax PASS; check and normal each ok=38 changed=0 unreachable=0 failed=0 skipped=1. Four verified publisher candidates, two RPM Fusion exclusions, exact key binding and repository restriction passed; no updates available; hello preview declined and package absent. Gate remains closed. Default execution no longer runs isolated RPM probe. PASS; test 13 remains deferred.

Maintenance test 1 at 94186fb: fast-forward and syntax PASS; check and normal each ok=4 changed=0 unreachable=0 failed=0 skipped=0. Installed and target Fedora 45; desired automatic security daily, routine RPM weekly, Flatpak weekly; automatic reboot false; managed execution blocked. Existing native mechanisms unchanged. Positive policy validation PASS; invalid types, downgrade rejection and upgrade-target paths not yet tested.

Maintenance test 2: initial 334d09f syntax passed but check failed at systemctl list-unit-files (ok=5 changed=0 failed=1) because YAML flow sequence split unquoted --type=service,timer. Normal not reached. Corrected at b7a9c9e; retry syntax PASS, check and normal each ok=12 changed=0 unreachable=0 failed=0 skipped=1. DNF makecache timer enabled and scheduled; no DNF automatic patch timer found; fwupd refresh disabled; PackageKit and Flatpak helper definitions present. GNOME allow-updates, download-updates and download-updates-notify true, show-upgrade-prerelease false. No state changes. PASS; user-level timers and competing-owner enforcement not yet covered.

Maintenance test 3 at f8d26a5: syntax PASS; check ok17 changed1 skipped4, first application ok19 changed1 skipped2, repeat ok18 changed0 skipped3; all failed/unreachable zero. Only download-updates changed true to false. First normal discovery still true confirms check did not write; repeat discovery false and all four effective preference assertions passed. Independent standalone gsettings command not supplied. Notification delivery and actual automatic-update suppression behavior not yet verified. PASS for preference convergence.

Maintenance test 4 at 1977b61: syntax PASS; check ok21 changed2 skipped7, first normal ok25 changed2 skipped3, repeat ok24 changed0 skipped4; all failed/unreachable zero. Six unit files converged, daemon reload succeeded, all three timers stopped/disabled by module. Independent unit validation and execution guard test pending. Discovery filter omits managed security/routine units; add fedora-setup prefix. PASS for installation and idempotence.

Maintenance tests 5a/5b: systemd-analyze verify succeeded; all three timers inactive and disabled. Effective calendars daily midnight (security), Monday midnight (routine and Flatpak), next_elapse null. Initial ExecStart output truncated; full readback confirmed all three use /usr/bin/flock --nonblock /run/lock/fedora-setup-maintenance.lock /usr/bin/false, ignore_errors=no, no execution timestamps. PASS for independent unit verification; actual execution guard test pending.

Maintenance test 5c: manually started each blocked security, routine and Flatpak service. All returned start rc1, Result=exit-code, ExecMainStatus=1 as expected. PASS for deliberate execution refusal. Lock contention and real transaction enforcement not tested. Intentional failed unit states require cleanup.

Maintenance test 5d: reset-failed for the three intentionally failed maintenance services succeeded; systemctl --failed reported 0 loaded units listed. PASS; diagnostic cleanup complete.

Maintenance test 6 (planned): syntax, check, apply, repeat check; verify all six managed unit names in discovery, all three timers disabled/inactive, opportunity calendar every half-hour, persistent=true, WakeSystem=false, randomized delay 300s, AC condition and unchanged blocked ExecStart. Check mode must not mutate state. Independently test timer state drift using enable-only (no start) and confirm check predicts disabling, normal repairs and repeat converges. Do not start timers; perform enable-only drift testing separately with no reboot before repair, and only after operator agreement. Due tracking, actual AC/battery behavior and transaction enforcement are not covered by this test.

Maintenance test 6a at 8f3113a: fast-forward and syntax PASS; initial check ok23 changed2 skipped6, apply ok26 changed2 skipped3, final check ok23 changed0 skipped6; all failed/unreachable zero. All six managed unit names discovered. Both definition tasks predicted and applied changes for all three jobs; daemon reload succeeded; timers remained stopped/disabled. PASS for convergence.

Maintenance test 6b: systemd-analyze verify passed; all three timers independently confirmed inactive/disabled, calendar *-*-* *:00,30:00, random delay 5min, Persistent=yes, WakeSystem=no, unchanged blocked flock/false commands. Conditions property unprintable; systemctl cat confirmed ConditionACPower=true for all three services; output partly truncated by pager. PASS for configuration (not runtime power behavior).

Maintenance test 6c: operator authorised enable-only security timer drift with no start or reboot. Initial state enabled/inactive; check ok23 changed1 skipped6 predicted security timer correction and independently remained enabled/inactive. Apply ok25 changed1 skipped4 restored disabled/inactive. Final check ok23 changed0 skipped6. All failed/unreachable zero. PASS for enablement drift prediction and repair. Active-state drift, lock contention, actual power eligibility, due tracking and real update execution not tested.

Maintenance test 6d: independent systemd-analyze condition 'ConditionACPower=true' returned success and rc0 on AC and failed condition with rc1 on battery, as reported by operator. PASS for power-condition evaluation on development laptop. No services started or updates installed. Unknown AC connector handling, behavior during transactions and replacement hardware remain untested.

Maintenance test 7 (planned): run `python3 -B tests/test_maintenance_state.py` (isolated temporary directories), then maintenance.yml syntax, check, apply, repeat check. First check predicts creation of missing state directory only; apply creates it root:root mode 0700; three never-completed jobs report due=true and null success/next-due values; repeat check changed=0. Independently inspect directory ownership and absence of JSON records; all timers remain disabled/inactive. Local development tests: 12 Python tests PASS (missing records, exact daily/weekly boundaries, independence/persistence, read-only retries, interval reset, idempotence, simulated interrupted replace, malformed records, clock rollback/future timestamps, permissions/symlink, invalid job/frequency); changed YAML files parse successfully. No real update, actual power loss, cross-boot persistence or runtime lock contention tested.

Maintenance test 7a at 9e588d6: all 12 isolated Python tests passed on Fedora; syntax PASS; check ok28 changed1 skipped6, apply ok30 changed1 skipped4, final check ok28 changed0 skipped6; all failed/unreachable zero. Only missing maintenance directory predicted/created. All three jobs reported due=true, respective daily/weekly frequency, null last_success_utc and next_due_utc in each run. PASS for integration and convergence; no real success recorded.

Maintenance test 7b: independent sudo stat confirmed /var/lib/fedora-setup and /var/lib/fedora-setup/maintenance both root:root mode 0700. sudo ls -la showed empty maintenance directory (only . and ..). PASS. No live state manufactured to simulate a successful transaction. Actual verified-success caller, reboot persistence, lock contention and transactions remain untested.

Maintenance test 8 (planned): run `python3 -B tests/test_maintenance_state.py`, maintenance.yml syntax, check, apply, repeat check. On powered laptop with no held lock, all three due jobs should report outcome blocked, reason package_trust_incomplete, power mains_online, lock acquired (released before report), trust_gate closed; check mode skips real eligibility. Battery or unknown power must defer; lock contention with AC connected must defer without trust evaluation. Perform live lock contention separately with a temporary holder, never start a timer or service. Development environment: 26 isolated tests including real flock contention/release, util-linux interoperability, exceptions, invalid lock, synthetic Mains state, policy/due/power/lock/trust order and under-lock due/power rechecks; all passed. No package transaction or live success record written.

Maintenance test 8a (27 December 2026) at 38367f3: 26 automated tests passed on Fedora; syntax PASS; initial check ok29 changed0 skipped8, normal ok32 changed0 skipped5, final check ok29 changed0 skipped8; all failed/unreachable zero. All three due jobs reported mains_online, lock acquired, trust gate closed and outcome blocked/package_trust_incomplete. Check mode skipped power/lock probing. PASS.

Maintenance test 8b: live util-linux flock holder and independent security diagnostic on AC reported deferred/lock_busy, due=true, mains_online, lock busy, trust_gate not_checked. A later standalone diagnostic acquired the lock and again reported package_trust_incomplete. PASS for live contention and release.

Maintenance test 8c: NOT COMPLETED. Operator reported the old development laptop entered sleep immediately when mains was disconnected; subsequent diagnostic reported mains_online rather than battery operation. Battery deferral therefore remains unverified on hardware, although isolated synthetic tests passed and systemd AC condition evaluation passed test 6d earlier. No power-policy change requested or performed. Recommend repeat on replacement hardware or a suitable disposable test platform.

Maintenance test 9 (planned): syntax check both maintenance.yml and package-trust.yml; run maintenance check/apply/repeat check on AC. Check mode skips RPM preflight and package execution; normal same-release eligible due RPM maintenance invokes shared validation once; four verified candidates expected on existing Fedora laptop, RPM Fusion warnings/exclusion maintained. Preflight must not enforce DNF settings, invoke transaction previews or authorise repositories; report independent blocked RPM and Flatpak gates. Standalone package-trust.yml regression must retain original task sequence including declined previews. Test an automatic RPM policy-disabled path separately (no eligible RPM preflight) without changing persistent inventory. Preflight is not evidence of package transaction security under lock.

Maintenance test 9a (27 December 2026) at f9b349b: fast-forward and both syntax checks PASS; maintenance check ok33 changed0 skipped10, normal ok69 changed0 skipped5, final check ok33 changed0 skipped10; all failed/unreachable zero. Check modes skipped preflight; normal invoked shared preflight once. Four verified candidates (fedora, fedora-cisco-openh264, google-chrome, updates); RPM Fusion NVIDIA and Steam exclusions warned. No transaction previews in maintenance path; independent RPM/Flatpak gates blocked. PASS.

Maintenance test 9b: standalone package-trust.yml check and normal each ok38 changed0 skipped1 failed0 unreachable0. Restricted upgrade preview resolved and declined (updates available); hello install preview declined=True, absent=True, exit=1. Four verified candidates and two RPM Fusion exclusions unchanged, gate closed. PASS for standalone regression.

Maintenance test 9c: one invocation with JSON extra vars security_updates_automatic=false and routine_updates_automatic=false: ok37 changed0 skipped6 failed0 unreachable0. Both RPM diagnostics deferred/automatic_policy_disabled, power/lock/trust not checked; Flatpak reached closed independent execution boundary. RPM preflight skipped; both gates blocked. PASS; persistent inventory not changed.

Maintenance test 10 (planned): run existing 26 state tests and seven new preview worker tests (PyYAML used to extract shared task command; DNF/RPM calls mocked). Syntax check maintenance-worker.yml and package-trust.yml. Check/apply/repeat check dedicated worker provisioning; first check on missing runtime predicts directory creation and reports dependent files deferred, normal provisions root:root directory 0700 and files 0600, final check changed=0. Then as an explicit operator diagnostic invoke installed worker through /usr/bin/python3 -I with security and routine on AC: each should validate trust and exact binding under held lock, decline any transaction or report no updates, preview_completed=true, outcome blocked, trust_gate closed. Verify lock contention defers without running the child, no success records exist and timers remain disabled. Standalone package-trust.yml regression required because preview command shared. Local seven new tests PASS: real lock held during callback, busy/disabled deferral, exception release, security/routine arguments and refusal, qualification absent-package probe, invalid digest/source/mode rejection; YAML parse PASS. No actual RPM signature rejection, subprocess abrupt-death containment or package installation tested.

Maintenance test 10a (27 December 2026) at 0ac0c0e: fast-forward, 26 state and seven worker tests PASS (33 total), both syntax checks PASS. Provision check ok10 changed1 skipped2, apply ok11 changed3 skipped1, final check ok11 changed0 skipped1; all failed/unreachable zero. PASS for provisioning and convergence. Independent ownership and explicit live worker preview not yet tested.

Controlled interruption increment (test 10b planned): 13 preview worker tests PASS locally, including actual throwaway child process tests for normal exit/handler restoration, nonzero exit propagation, SIGINT graceful stop with lock still busy until child exits, SIGTERM escalation against ignoring group descendants, SIGHUP plus repeated interruption, orphaned group cleanup when leader exits. Independent flock checks confirm release after group disappearance. Re-run all 39 tests on Fedora, reprovision updated worker with check/apply/check; no actual package operation. Scope excludes SIGKILL of supervisor, escaped descendants, actual Ansible/DNF interruption and real transactions; must not claim production containment.

Automated suite entry point: `python3 -B -m unittest discover -s tests -v` from repository root; see tests/README.md for assertion-group coverage and relationship to manual acceptance evidence. Standard unittest discovery is the current runner; no new pytest dependency. Formal requirement-level traceability and CI/machine-readable test reports remain deferred.

Maintenance test 10b at a25f7e7: all 39 tests passed on Fedora (26 state, 13 worker); provisioning check/apply/check each ok11, changed1/1/0, skipped1, no failures/unreachable. PASS for supervisor fixtures and redeployment. Live Ansible interruption and supervisor SIGKILL/escaped processes remain unqualified.

Maintenance tests 10c/10d: explicitly invoked installed security and routine worker on AC; each nested play ok37 changed0 failed0 skipped0, four verified candidates, both RPM Fusion exclusions, exact key binding and non-empty transaction resolved and declined. Each reported due=true, mains_online, lock acquired, preview_completed=true, outcome blocked, trust_gate closed. Routine acquisition confirms release following security. PASS for live preview execution.

Maintenance test 10e: independently held common flock and invoked installed security worker; due=true, mains_online, lock busy, deferred/lock_busy, trust_gate not_checked, preview_completed=false. No Ansible play launched. PASS.

Maintenance test 10f: first stat wildcard expanded before sudo and failed because normal user cannot traverse root-only directory; corrected privileged expansion showed runtime directory root:root 0700 and seven required files root:root 0600. Additional Python __pycache__ directory root:root 0755 was protected by parent; generated unmanaged cache to remove. Maintenance state empty, lock independently available, all three timers disabled/inactive. PASS with cache observation; no success records. Standalone shared preview regression still pending.

Worker cache correction planned verification: full unittest discovery (40 tests after addition of cache fixture), worker check/apply/repeat check, independent absence of runtime __pycache__ after running preview, and standalone package-trust.yml regression. No activation or package installation.

Maintenance test 10g (27 December 2026) at 7574630: unified unittest discovery 40 PASS on Fedora; syntax PASS; worker provision check/apply/repeat each ok12 skipped1, changed2/2/0, zero failures/unreachable. Worker source update and cache removal predicted/applied. PASS.

Maintenance test 10h: explicit installed security preview after cache repair, ok37 changed0 failed0 skipped0; exact snapshot binding, transaction resolved and declined, outcome blocked, trust_gate closed, preview_completed=true. Independent sudo ls showed seven root-owned 0600 files in 0700 runtime directory, no __pycache__. PASS.

Maintenance test 10i: standalone package-trust.yml syntax PASS, check and normal both ok38 changed0 failed0 skipped1 unreachable0; four verified candidates, RPM Fusion warnings/exclusions, upgrade preview resolved/declined and hello absent preview declined=True, absent=True, exit=1, package gate closed. PASS for shared preview regression. Tests 10a–i complete within preview scope. Live actual signature-rejection, supervisor SIGKILL/session escape, real transaction, concurrency during reprovisioning, Flatpak trust and replacement hardware tests remain outstanding.

Maintenance test 11a planned (single-version provisioning): all 48 local unittest fixtures PASS, including eight new provisioning fixtures covering no-write check, convergence, real flock contention, write ordering/lock ownership, partial failure and repair, content tampering, cache cleanup and refusal on runtime change. On Fedora run full unittest discovery without sudo, maintenance-worker.yml syntax check, check/apply/check while the previous worker is idle. Expect the first check and apply to predict/perform runtime changes, including runtime-manifest.json, then final check changed=0. Next verify actual busy-lock provisioning refuses without changes; explicitly invoke installed preview and confirm closed gate, no recorded success, and disabled timers. Check mode is a prediction, not transactional evidence. No release acceptance, real RPM signature rejection, installation, or abrupt process-death qualification is implied.

Maintenance test 11a (27 December 2026) at e0ea043: Fedora operator output shows 48 unittest fixtures PASS (3.823 seconds), syntax check completed, worker check/apply/recheck each ok14, changed1/1/0, zero failures/unreachable/skips. The manifest was included in predicted/applied changes and final check reported no drift. PASS for this provisioning and convergence run only; live busy-lock provisioning and post-deployment worker preview remain pending.

SELinux baseline discovery (27 December 2026): getenforce=Enforcing; sestatus enabled, targeted policy, current mode enforcing, config-file mode enforcing, MLS enabled, deny_unknown allowed, memory protection actual (secure), maximum kernel policy version 35. openscap-scanner and scap-security-guide not installed. PASS for observed current and persistent enforcing mode and targeted policy only; no managed-state assertion, reboot or SCAP assessment tested.

Maintenance test 11b (27 December 2026) at 4cd2c79: operator held the shared maintenance flock externally (flock --nonblock --close, Ansible executed as Dave). Provisioning reported outcome deferred, reason shared maintenance lock busy; provisioning deferred, changed=false. Final assertion deliberately failed; recap ok12 changed0 failed1 unreachable0. PASS for real busy-lock refusal and no reported changes. Independent post-contention convergence, lock availability and live worker preview to be verified in 11c.

Maintenance test 11c (27 December 2026) at 780f51e: shared lock independently available; worker provision check ok14 changed0 failed0, files_changed empty. Installed security worker ran successfully through manifest validation and in-lock restricted trust preview; nested play ok37 changed0 failed0, four verified candidates, both RPM Fusion exclusions, exact snapshot binding, transaction resolved and declined. Final worker outcome blocked/package_trust_incomplete, due=true, mains_online, lock acquired, trust_gate closed, preview_completed=true. PASS for post-contention recovery and live preview. No actual transaction, success recording or production signature qualification demonstrated.

SELinux baseline test 12 (planned): 48 existing tests pass locally; 11 new actual-Ansible assertion fixtures skipped locally because ansible-playbook is unavailable. YAML parsing and positive regex smoke check PASS. On Fedora run python3 -B -m unittest discover -s tests -v (59 tests, no skips expected), selinux.yml and site.yml syntax checks, and selinux.yml check/normal. Expect baseline summary enabled; current and configured mode enforcing; loaded policy targeted; no changes. Then run site.yml --tags security --check to verify the always-tagged baseline before existing firewall/SSH tasks (read-only check). Mocked negative tests use synthetic sestatus results and actual validation tasks, without modifying live SELinux. Test unavailable, disabled, runtime/persistent permissive, wrong/missing policy, duplicate status field, non-enforcing inventory, positive Fedora/generic policy and Ansible check mode. Do not disable SELinux or reboot for these fixtures. No claim of full policy hardening, actual recovery, other Linux support or SCAP compliance.

SELinux baseline test 12 (27 December 2026) at d98425a: Fedora unittest discovery ran all 59 tests in 12.005 seconds, OK without skips. selinux.yml and site.yml syntax checks completed. Standalone check and normal each ok8 changed0 failed0 skipped0; enabled, current/configured enforcing, targeted reported. site.yml --tags security --check ran the baseline before firewall/SSH; recap ok23 changed0 failed0 skipped8 (expected non-applicable change tasks). PASS for observed and asserted Fedora baseline and simulated negative assertions. Other Linux distributions, reboot/remediation, SCAP and production maintenance guard integration remain unqualified.

Controller backup test B1 (planned): local unified suite ran 70 tests, 58 passed (48 previous + 10 backup), 12 skipped due to absent Ansible (11 SELinux + one actual Vault crypto fixture). Backup fixtures select only named key pairs, refuse duplicate/traversal/missing public/unsafe permissions/symlink, confirm matching passphrase with retry, validate in-memory tar and path refusal, publish owner-only without overwrite, format Mac copy command without shell injection. Fedora run should pass all 70, including real Vault encryption/decryption, wrong password and altered ciphertext refusal. Then manually create a real backup from the operator's explicitly selected personal and management key pairs, without revealing any key contents or Vault passphrase. Copy using printed Mac SCP line and compare encrypted SHA256; verify using script on an authorised controller or copied-back ciphertext. Full restore/authentication before wipe remains pending. No private key transfer to target or Git; advisory monitoring is separate future Ansible post-task.

Controller backup test B1 automated portion (27 December 2026) at 993ae6f: Fedora operator unittest discovery ran all 70 tests in 12.662 seconds, OK without skips, including actual Ansible Vault crypto round-trip/wrong-password/tampering refusal. Existing personal public-key filename identified as id_ed25519.pub; management key not yet present in the reported public-key listing. PASS automated only; actual key generation, backup, Mac transfer and recovery not yet performed.

Cryptographic agility discovery (27 December 2026): operator ssh-keygen confirmed Ed25519 personal public key and successful SSH authentication to GitHub. Observed negotiated key exchange mlkem768x25519-sha256 (hybrid ML-KEM-768/X25519), host key ssh-ed25519, aes256-gcm@openssh.com in both directions with implicit MAC and no compression. Evidence is one observed outbound connection, not an enforced policy or full post-quantum authentication guarantee; retain classical user/host signing limitation and future protocol-specific inventory work. No key fingerprint, IP or private material retained in project documentation.

Controller backup test B1 live backup and export (27 December 2026) at 9425b77: operator generated separate Ed25519 management key; backup script selected the Dave and management private/public pairs only, requested passphrase and confirmation, successfully performed encrypted round-trip verification, published mode 0600 archive, and printed Mac SCP command. Operator copied the encrypted archive to Mac, set mode 0600, and reported identical SHA256 on Fedora and Mac. PASS for creation, integrity verification and independent off-device ciphertext copy. Passphrase contents, fingerprints, archive path and digest are not retained in repository documentation. Independent decrypt/verify and full recovery authentication remain to be tested before destructive install.

Controller backup B1 independent verification (27 December 2026) at d37d74c: operator separately invoked backup_ssh_keys.py verify, entered hidden Vault passphrase, and received PASS for complete personal and controller management key pairs with no extraction. Encrypted SHA256 matched prior creation/Mac transfer. PASS for independent decrypt and no-extraction verification. Full restore/authentication checkpoint before wipe remains outstanding.

Management identity test M1 (planned): preflight reports management account absent, required packages installed, sudoers parsed, sshd syntax and full-context effective query rc0, global password/GSSAPI allowed and public key enabled. Local changed YAML parsed; unified unittest discovery 75 total, 58 PASS, 17 skipped because Ansible unavailable (five new actual-Ansible SSH assertion fixtures; positive case insensitive, password allowed, alternate key source, changed operator, missing context). Fedora: all 75 tests expected pass; management-ssh.yml syntax and check (predict marked block only), keep current SSH session open; apply and repeat check separately after review. Before reload compare complete operator policy and verify management publickey-only including authorized key path and no command/CA alternatives in inspected contexts; independently verify new Dave SSH login after apply. No target account or sudo grant should exist. No actual production account access or interruption rollback qualification yet.

Management identity test M1 check portion (27 December 2026) at 37f485d: Fedora full unittest discovery 75 PASS in 15.870 seconds without skips; management-ssh.yml syntax check completed, SELinux baseline passed, two operator SSH contexts inspected, check predicts one marked-block change, effective candidate readback/reload skipped as intended; recap ok18 changed1 failed0 skipped2 unreachable0. PASS for fixtures, syntax and read-only prediction. Normal apply, unchanged-operator verification, repeat check and independent new SSH connection pending. No account or sudo grant created.

Management identity test M1 apply/convergence (27 December 2026) at 4c5472c: operator normal run ok25 changed2 failed0 skipped0 (marked Match block and sshd reload), complete existing and candidate config valid; public-key-only effective management policy and unchanged Dave effective policy in loopback/current-session contexts reported PASS before reload. Repeat check ok24 changed0 failed0 skipped1 (reload skipped), same effective assertions PASS. PASS for normal apply and convergence; existing session survived. Independent new Dave SSH login and post-account-creation policy revalidation remain pending, not assumed from surviving session. No management account or sudo grant created.
