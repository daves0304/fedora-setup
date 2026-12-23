# Engineering status

## Checkpoint — 23 December 2026

- Repository: daves0304/fedora-setup, main.
- Last accepted software release: v0.3.1.
- Current development objective: v0.4 stability, power management and engineering workflow.
- Documentation baseline 0de47ed was synchronised successfully on the Fedora laptop. Subsequent recovery documentation commits extend that baseline; retrieve current HEAD from Git rather than treating this record as a live commit pointer.
- GitHub collaboration and fast-forward synchronisation have been demonstrated. Both project repositories have selected-repository connector authorisation; write access has been demonstrated on fedora-setup only.

## Accepted engineering capability

Stateless session recovery was tested in a fresh ChatGPT conversation at setup baseline 51dcf1c and explicitly accepted by Dave on 22 December 2026. See TESTING.md. The accepted software release remains v0.3.1.

## Next action

Inventory graph restructuring committed and local membership, effective-variable and full regression tests passed at 0e9a3e5; see TESTING.md. Existing values preserved; site.yml targets fedora_workstation. Check-mode improvements tested (see TESTING.md). Next: update policy design and implementation. Agreed automatic OS and application patching, no automatic reboot/logout or firmware installation; major Fedora upgrade authorised by Git-controlled target release, staged separately with explicit reboot approval. Report newer stable releases without changing target. Existing GNOME Software automatic downloads/install setting and staged same-release Fedora 45 transaction discovered; no changes or cancellation performed. Agreed to preserve Fedora ISO defaults and complete the existing valid initial staged transaction through the native offline mechanism, with explicit manual reboot approval on localhost. Initialisation is per-machine and resumable; shared lifecycle handler records reboot requests, with policy-controlled orchestration at safe checkpoints. Local execution never automatically reboots; remote authorised orchestration is future test scope. First Ansible-first discovery increment committed: initialise.yml, lifecycle role, shared request handler and global automatic_reboot_allowed=false, Fedora initialisation read-only metadata and boot marker discovery. Discovery syntax, check and normal tests passed at e4ff763; see TESTING.md. Second increment 76f96f3 validates same-release native staged transaction, persists root-owned pending checkpoint with boot ID and metadata, notifies shared handler and recovers same-boot requests. Check mode predicts checkpoint without writing. After boot change collects offline log; completion certification and clearing checkpoint are deliberately not implemented pending actual log evidence. No reboot execution or transaction mutation implemented. Checkpoint check/apply/retry and pre-update site regression passed. Explicitly authorised offline update succeeded; see TESTING.md. Completion verification and shared post-task reporting committed, awaiting check/apply/retry and post-update site regression. OpenPGP warning requires investigation before scheduled patching. No automatic reboot execution.


Power role runtime and AC behaviour validated; see TESTING.md. Further suspend investigation on the legacy ASUS laptop is deferred by Dave until replacement hardware is available. Continue remaining v0.4 work; no permanent sleep-mode override requested.

## Outstanding work

- Power role convergence, drift repair, reboot and GDM/GNOME AC idle/lid tests passed. Battery lid suspend initiated correctly; deep resume failed, temporary s2idle resumed once. Retest on replacement laptop.
- Battery idle, explicit suspend/shutdown and clean-install verification remain outstanding. v0.4 is not yet accepted.
- Remaining firewall exposure and bootstrap inconsistencies; deferred check-mode coverage in TESTING.md.
- Accessibility and hardware objectives remain in ROADMAP.md.
- Formal traceability and wider restructuring are deferred.

## Recovery and acceptance

No known blocker to continuing lifecycle design; offline update execution requires explicit reboot approval. Confirm current source and repository access in each new session. Dave determines acceptance. Historical observations are not formal qualification evidence. Update this record at meaningful engineering checkpoints, not every commit.


23 December checkpoint: initialisation completion and post-update site regression passed at f3506ed. Positive path complete on development laptop; fresh install and negative paths outstanding. Reporting corrections pending retest. Investigate OpenPGP warning before enabling scheduled updates. No release acceptance or tag yet.

Package trust discovery: standalone package-trust.yml targets fedora; read-only effective DNF settings and RPM key identities, signature configuration assertions. Committed, pending laptop tests. Fedora 45 installed key matches packaged key locally; independent fingerprint approval and offline signature warning investigation outstanding. Third-party repositories intentionally selected at installation; approval policy pending. Fresh credentials for clean installs; persistent encrypted identity storage deferred to network provisioning.

Publisher trust investigation: Fedora 45 fingerprint confirmed at https://fedoraproject.org/security/; Google active primary fingerprint published at https://www.google.com/linuxrepositories/ (obsolete key excluded). RPM Fusion official keys page denied automated access; fingerprint approval remains pending. Upstream https://github.com/rpm-software-management/dnf5/issues/2206 explains signature checks during offline transaction preparation and skipped repeat checks during execution. Historical laptop preparation not independently verified; retain warning evidence. No automatic key import or patching authorised by this increment.

Package trust ordering: discovery is not authorisation. Require global package and local RPM signature policy, independently approved publisher key contents, installed key validation, repository identity/source/key association and effective signature policy before granting package operation authorisation. Current standalone role validates global repository-package signature policy and installed keys before repository eligibility checks; the operation gate defaults false and cannot yet open. Publisher content validation and local RPM enforcement remain outstanding. Future managed package operations must consume the gate in the same execution; native timers and GNOME Software are not yet controlled by it. Existing enabled repositories are not disabled by this increment.

Package trust refinement (operator decision): repository authorisation is per repository. Unverified publisher fingerprints produce an actionable warning and exclude affected repositories from managed package operations, without blocking independently verified repositories. Global signature policy failure remains fatal. Managed transactions must explicitly restrict all repositories, including dependency resolution, to the authorised set; no fallback to excluded repositories. RPM Fusion nonfree candidate fingerprint 79BDB88F9BBF73910FD4095B6A2AF96194843C65 is corroborated by third-party sources and upstream release specification identifies the 2020 key, but full primary-source fingerprint verification remains outstanding; do not add it to the approved fingerprint list. This is a design decision, not implemented enforcement; current global gate remains closed.

Package trust checkpoint: tests 1–12 passed after documented corrections; four publisher candidates verified, RPM Fusion excluded. Test 13 blocked by RPM 6.1.0 isolated database initialisation EACCES; operator agreed to defer investigation to clean-install testing. Experimental tasks retained in roles/fedora_package_trust/tasks/isolated_rpm_probe.yml, not included by default. Default role restored to test 12 task sequence; regression pending. Existing dependency previews remain in the role pending transaction integration/refactoring. No package-operation authorisation, no automatic patching, no release acceptance. Next: regression, then continue update management design and implementation without claiming signature enforcement qualification.

Maintenance policy increment: post-probe regression passed at 54fcc86 (TESTING.md). Desired automatic security RPM daily and routine RPM weekly policy in linux.yml; Fedora target release 45 in fedora.yml; desired weekly automatic Flatpak policy in fedora_workstation.yml. maintenance.yml validates types/frequencies, refuses downgrade targets and reports installed versus target and desired policy. No execution, timer changes, GNOME Software changes, release discovery or reboot implementation. Existing native mechanisms unchanged. Test pending; next increment discover and manage competing update owners before enabling scheduled execution.

Maintenance checkpoint: tests 1–3 passed. Inventory policy and native update discovery implemented; GNOME Software preferences converged with automatic downloads disabled, manual updates and notification preferences retained. Managed scheduled updates remain blocked; temporary automatic maintenance gap accepted. Actual notification delivery, user-level timer discovery, transaction enforcement and scheduling remain outstanding.

Maintenance scheduling checkpoint: tests 4 and 5a–c passed for disabled unit installation, idempotence, independent calendar/state/command verification and deliberate execution refusal. Timers remain disabled. Laptop maintenance windows require agreement before activation; transaction trust integration, lock contention and timer drift prediction remain outstanding. Intentional failed service states from test 5c require cleanup.

Test 5d PASS: intentional maintenance service failures cleared; zero failed system units reported. Disabled scheduling infrastructure test sequence complete. No activation authorised.

Opportunistic maintenance increment: agreed laptop policy separates daily/weekly due frequency from recurring opportunities. Workstation defaults every 30 minutes, up to five minutes random delay, persistent catch-up, AC start condition and no automatic wake. Discovery includes all managed units; check mode predicts installed timer state drift. Timers remain disabled, commands remain blocked. Success-based due tracking, retry semantics, AC hardware verification and package trust integration remain outstanding. Physical tests pending.

Opportunistic maintenance checkpoint: tests 6a–c passed at 8f3113a (TESTING.md). Unit changes converged; all six units discovered; independent calendar, no wake, persistent catch-up, delay, AC condition and blocked command configuration verified; enable-only timer drift predicted and repaired without activation. All timers disabled/inactive. Next: runtime AC/battery eligibility verification, then success-based due-state design. No package execution authorised and no release acceptance.

Maintenance test 6d passed: live AC condition evaluation returned rc0 on AC and rc1 on battery (TESTING.md). Next: agree and implement persistent success-based due-state tracking and retry semantics, independently of package execution, which remains blocked. Timers remain disabled.

Persistent maintenance state increment: independent elapsed UTC daily/weekly due state, root-owned directories and read-only inspection via maintenance.yml; missing record immediately due, invalid/unsafe/future records fail closed. Atomic success recording function exercised only by isolated tests; not connected to real transactions. No real records written, timers disabled and package operations blocked. Twelve isolated Python tests and YAML parsing passed in development environment; Fedora test 7 pending. Remaining: trust integration, verified-success caller under common lock, runtime eligibility/retry/notification policy and real transaction verification.

Persistent maintenance state checkpoint: tests 7a–b passed at 9e588d6; Python unit tests passed on Fedora, Ansible check/apply/convergence and independent root-owned empty state directory verified. All three jobs due, no false success. Next proposed: exercise execution eligibility, lock contention and defer/refuse logic without package transactions, before integrating actual package trust. No timer activation or package execution authorised.
