# Automated tests and engineering evidence

The build entry point is:

    python3 -B scripts/test_build.py

It runs the repository policy gate (PKG-001) before the unit suite and returns nonzero immediately on violations. Use `python3 -B scripts/check_build_policy.py` for policy alone. The direct unittest command below is for isolated development/regression diagnostics; it is not a passing build if the policy gate is red.

Run all discoverable automated Python tests from the repository root:

    python3 -B -m unittest discover -s tests -v

This uses Python's standard unittest runner (including discovery, named assertions, failure tracebacks and nonzero exit status). No pytest installation is required. PyYAML is used by the preview-command fixture and is already an Ansible prerequisite on the managed development platform. All fixtures use temporary files/processes or mocked package commands; do not run this suite with sudo.

## Coverage map

| Test module / class | Assertions covered | Workstation evidence relationship |
| --- | --- | --- |
| test_maintenance_state / MaintenanceStateTests | Immediate due state, daily/weekly exact boundaries, independent success history, read-only retries, atomic replacement, corruption, ownership/mode, clock validation | Maintenance tests 7a–b |
| test_maintenance_state / EligibilityTests | Policy/due/power ordering, unknown power deferral, real flock contention and release, util-linux interoperability, under-lock rechecks | Maintenance tests 8a–c |
| test_rpm_preview_worker / WorkerTests | Lock retained during preview, busy/disabled deferral, error releases lock, closed gate | Maintenance tests 10c–e |
| test_rpm_preview_worker / SharedPreviewTests | Security/routine DNF command selection, assume-no, restricted repositories, qualification probe, invalid digest/source/mode refusal (mocked commands) | Maintenance tests 9b, 10c–d and standalone qualification regression |
| test_rpm_preview_worker / InterruptionTests | Actual temporary child processes, SIGINT/SIGTERM/SIGHUP, escalation, orphan cleanup, lock held through group exit, normal/failure return and handler restoration | Maintenance test 10b |
| test_rpm_preview_worker / RuntimeCacheTests | Helper import without unmanaged Python bytecode | Maintenance worker cache regression |
| test_worker_provisioning | Read-only check, convergence, real flock contention and write ordering, partial deployment detection/repair, content tamper refusal, cache cleanup, changed runtime refusal | Maintenance test 11a and subsequent live contention/preview integration |

| test_selinux_baseline / SELinuxBaselineTests | Actual Ansible validation tasks with synthetic status; positive enforcing and distribution policy, check mode, disabled/permissive, missing/incorrect/duplicate fields, unavailable status, unsafe inventory refusal | SELinux baseline test 12 |

The SELinux fixtures require ansible-playbook on PATH and run only assertion tasks on localhost without sudo or live policy changes. They are skipped if Ansible is unavailable; skipped fixtures are not passes.

| test_backup_ssh_keys / BackupTests | Synthetic key selection, unsafe path/permissions refusal, passphrase confirmation and retry, archive validation, private atomic publication/no overwrite, copy command, real Vault round-trip/wrong-password/tampering refusal | Controller backup test B1 |

The Vault crypto fixture requires the system Ansible Python package; no actual user keys or secrets are used in the suite. A skipped fixture is not a pass.

| test_management_ssh_policy / ManagementSSHTests | Actual Ansible assertions: local-only effective denial, case-sensitive account name, password/alternate key-source refusal, operator policy unchanged, missing context refusal | Management identity test M1 |

| test_management_account / ManagementAccountTests | Actual Ansible synthetic input and NSS assertions; absence/local identity, provider collision/mismatch, UID zero refusal, plain key vs private or multiple keys, exact former key match before removal, exact sudo denial with rc0/1 and refusal for unexpected listing/exit/identity | Management account M2 |

`TESTING.md` records dated integration and physical test evidence, baseline commits and outstanding limitations. Automated assertion names are the reproducible implementation evidence; successful fixtures do not establish actual Fedora package signature enforcement, physical power behaviour, daemon containment, fresh-install correctness or release acceptance. Run relevant playbook syntax and check/apply/repeat tests separately. Dave determines acceptance.

| test_isolated_rpm_probe / Checks | Strict RPM package-level verdict parsing (including partial/ambiguous output refusal), fingerprint listing, root refusal, explicit isolated backend and strict verification flags, primary vs subkey fingerprint, isolated native signing arguments, simulated unsigned/unapproved controls and temporary agent cleanup | Package trust tests 13d–h; live signature testing remains separate |\n\n| test_positive_transaction_probe / TransactionTests | Fixture validation, strict test-only native arguments, empty repo and vendor policy refusal, root requirement, lock fd inheritance, key list parsing, simulated complete positive sequence and repo-drift refusal, nine negative native controls, unexpected acceptance stops, cryptographic vs generic failure classification | Package trust tests 14b–c; live native transaction tests separate |\n\nThis is an initial coverage map, not a formal requirement-to-test traceability matrix. Future qualification should allocate stable requirement/assertion IDs, map each to automated and manual verification, and retain machine-readable results (e.g. JUnit XML when a runner/reporting format is agreed). Do not count a skipped test as a pass.

| Test module / class | Assertions covered | Evidence |
| --- | --- | --- |
| test_build_policy / PackagePolicyTests | PKG-001: short and FQCN module forms, action/local_action, native command/argv and separate args, nested/alias tasks, exact approved role boundary, non-action message/read-only package facts, invalid YAML and recursive alias refusal | Build policy P1 |

P1 is a static YAML-policy check; it does not prove arbitrary executable code is safe. No GitHub Actions or branch-protection enforcement is configured by this increment.

| Test module / class | Assertions covered | Evidence |
| --- | --- | --- |
| test_provider_capabilities / CapabilityTests | Runtime tolerates missing optional qualification tools; qualification requires yum/native signing; missing native tools/bindings and incompatible callable surface; version/alias/platform/interpreter refusal; release key and installed key policy; empty key query stops before rpmkeys; strict version/fingerprint parsing, no remote release key inspection | Capability test C1; live runtime/qualification and minimal-host tests separate |


| Test module / class | Assertions covered | Evidence |
| --- | --- | --- |
| test_dependency_plan / PlanTests | Exact key snapshots, reject invalid publisher/source, dependency identities and checksum, install-only actions, reject excluded repo/signature disabled, count/group/problem/duplicate/empty plans, effective repo binding, cache-only/no transaction calls, root and real temporary flock contention/release, state drift | Package dependency plan P2; actual target solver/API behavior separate |

| test_module_witness_fixture / ModuleWitnessFixtureTests | Generated local metadata checksum/size and zero-RPM fixture, strict native bool and zero RPM/group/environment/problem checks | P2 module witness experiment; native behavior not covered by mocks |

Explicit native experiment (not auto-run by unittest discovery): `/usr/bin/python3 -I -B tests/probe_module_witness.py` as a non-root user on Fedora. Synthetic local metadata only, no actual RPMs, host repos, transaction execution or authorization. Native result must be separately recorded in TESTING.md.

P2 same-Base witness coverage (test_dependency_plan / PlanTests): reviewed exact installed provider build and rejection of drift/missing/other platform, strict native no-action predicate, unsupported opaque/nonempty cases, unknown count retained, same Base identity and lock ordering. Runtime module-witness experiment remains separate from mocked tests.

P3 exact artifact coverage extends test_dependency_plan / PlanTests with repository-specific isolated keyring destination and digest binding, strict download targets/path limits, staged file size/hash/symlink refusal, publisher and negative empty-keyring verification plus signed header comparison, native downloader destination/object and cache-mode constraints. Native Fedora results remain separately recorded in TESTING.md.

P4 local native test coverage extends test_dependency_plan / PlanTests with exact local install set/path/NEVRA/reason/action/sha256 and no key sources, live RPM strict policy and pre-existing signature acceptance, mocked local-only native write lock, explicit test flag, native test result rejection and no run/download. Native live execution acceptance is recorded separately.

P5 adds coverage in test_dependency_plan / PlanTests for the exact negative specimen bundle and unapproved signer, one-bit tamper, digest/distinctness refusal, strict RPM signature-class controls, exact native ERROR_GPG_CHECK diagnostic path, unexpected success and generic/unrelated rejection refusal. Native test-only, no run or download and lock cleanup continue to be asserted. Physical P5 acceptance separate; mocks do not establish actual native rejection behavior.

P6 extends test_dependency_plan / PlanTests with explicit pinned absent specimen plan/refusal, same native object and held write lock handoff after positive test only, no actual run on negative or unsuccessful test, live state/options/plan revalidation, one run with no bypass flags, exact post-install package multiset and key identity comparisons, refusal of native failure/extra package/key change and restoration of test flag. Native actual apply remains a separately accepted physical test, not auto-run by unittest discovery.

P7 adds test_dependency_plan / PlanTests coverage for versioned literal request schema, duplicate/unsupported name and operation refusal, root architecture/exact-name coverage, installed vs missing classification, no-op under lock without metadata/solver/test, multi-root native solve, mixed request routing to test-only mode, explicit exclusion of generic apply and negative modes. Physical request preview acceptance remains separate; mocks are not provenance validation.

P8 extends test_dependency_plan / PlanTests with canonical approval binding to exact intent, artifact bytes/metadata/reasons and complete pre-state digest, explicit mismatch/missing approval refusal, no apply through preview mode, shared tested native run post-state validation and unchanged already-present apply no-op. Native physical acceptance and durable provenance/interactive authorization remain separate.

P9 extends test_dependency_plan / PlanTests with root-private receipt traversal and file invariants, real temporary file publish/fsync and no-overwrite, linked start/finish verification, corrupt link and symlink/mode rejection, incomplete/failed evidence blocking changing request, no run on receipt-start failure and no-op state evidence. Physical receipt-bearing apply/SELinux/recovery remain separate. No adoption of old installed packages inferred from receipts.

P10 receipt comparison tests in `test_dependency_plan.py` cover exact state matching, extra and missing identities, no receipts, disconnected history and recorded pre/post state digest extraction. Physical check/normal reconciliation is in TESTING.md.

P11 tests in `test_workstation_package_profile.py` verify unchanged profile intent, shared explicit entrypoint routing, and site base ordering. Policy tests allow only exact reviewed DNF version-list data, while rejecting module invocations. The physical full suite and provider preview/apply are required separately.

P12 `test_accessibility_speech_profile.py` asserts the experimental runtime remains outside normal site and package lists and that preview/apply route through the explicit trusted provider entrypoints. Physical runtime and model tests remain separate.

P13 `test_piper_voice_candidate.py` tests the exact manifest shape, known blob digest calculation, size/hash mismatch and HTTPS URL validation offline. Staging on Fedora separately exercises public artifact downloads; no inference or live settings.

P13 `test_piper_inference.py` verifies SHA256-protected private file copies, tamper/symlink denial, WAV format/non-silence and pinned qualification policy without invoking Piper. Live timing and auditory acceptance still require workstation testing.

P15 `test_speech_dispatcher_qualification.py` checks bounded SSIP list parsing, exact dummy alias, refusal of extra/absent modules, malformed and unsuccessful responses. Native daemon startup and cleanup qualification remain separate on Fedora; no speech is requested.

P16 `test_piper_engine.py` verifies pure fake-voice streaming, cancellation and reuse, cancellation during generation drops the resulting chunk, unexpected PCM refusal, consumer exception cleanup, reentry refusal and input bounds. Native fixed-text streaming qualification separately uses real Piper and retained voice candidate, no playback or protocol activation.

P17 `test_piper_dispatcher_handshake.py` tests the qualification-only module protocol fixture (INIT/load once, AUDIO server-only, LOGLEVEL, voice listing/filter, QUIT, refusal of speech, malformed input and unexpected sample rate). Physical script separately verifies exact model snapshots and starts private dispatcher; no live configuration or speech.

P18 extends `test_piper_dispatcher_handshake.py` with server audio framing/escaping, fixed-text-only PCM mode, SSIP notification framing and exact emitted/received byte evidence with negative controls. Native daemon null-output synthesis remains a separate explicit test; no hardware playback or cancellation claims.

P18 envelope correction extends `test_piper_dispatcher_handshake.py` with the physically observed exact bare `<speak>Cori qualification</speak>` wrapper and whitespace variants inside it. Negative cases reject altered text, attributes, nested/extra/malformed tags, entities and extra content. Mocked SPEAK calls confirm only the constant phrase reaches synthesis and refusals emit no PCM or BEGIN. Native daemon qualification remains separate.

P19 `test_piper_dispatcher_interruption.py` covers the controlled first-frame STOP gate via a real pipe, fake voice with real persistent engine and one model load, partial cancellation/recovery, STOP absence and extra speech refusal, exact fixed-text enforcement, SSIP MESSAGE-priority client orchestration and cancellation ACK/event order, message/client identity and stale notification rejection, per-request counts/first-frame gate/extra request refusal, bounded logs and reviewed daemon version. An additional actual local Unix socket fake-daemon fixture exercises buffering, queue/cancel orchestration and quiet recovery; skipped only if socket creation is not permitted by the controller (skip is not a pass). Native daemon P19, actual audible latency and native inference preemption remain separate.

P20 `test_piper_dispatcher_async.py` adds eight tests: exact bounded longer text and reviewed internal marks, independent STOP reading over a real pipe during blocked fake native generation and blocked fake PCM emission, no artificial worker gate, fatal worker error without false terminal event, five correlated client lifecycles with two CANCEL SELF requests and final quiet, independent cancellation-stage observation and strict per-request emitted/decoded/discarded PCM evidence including refusal of missed windows, post-STOP frame claims and stale/mismatched activity. Native P20 qualification is explicit; the unit-test fake pauses are not enabled in the real module. No hardware audio or preemptive inference evidence is implied.

P21 adds `test_piper_audio_route.py` and `test_piper_dispatcher_audible.py`: eight route tests and five protocol/evidence tests, including owned local runtime/socket, active already-running audio service check, sanitized client config, read-only pactl allowlist, exact PipeWire ALSA sink/volume checks, own stream PID/name/sink/format/mute and cleanup, three correlated messages, client-only listening intervals, same-stream revalidation, cancellation of either active synthesis or queued playback, and refusal of incomplete/failed evidence. All offline, no live audio connection, no service or volume changes. The native discovery command is silent; audible mode needs an explicitly reviewed sink and separate operator listening/Orca continuity evidence.

P22 `test_piper_dispatcher_reliability.py` adds 14 tests for safe identity-matched stream snapshots (precise invalid/wrong sink and invalid/true mute outcomes, bounded ambiguous/absent/pending reads, no unrelated raw data), bounded/deduplicated trace and before-refusal observation, cleanup/readback independence and preservation of original failure, exact pre-launch route continuity, three fresh qualification calls and stop-on-first-failure/abort/incomplete-result controls. Existing audible mock confirms observer-aware stream check. No real playback or changes to audio settings; native three-run audible qualification and subjective evidence are explicit separately.

P22 initial pending-linkage correction adds ten tests in `test_piper_dispatcher_reliability.py`: exact observed invalid-sink/zero-volume signature and strict opt-in, invalid index exclusion, read-only subprocess timeout propagation, deterministic pending-to-valid (immediate on positive evidence), already-valid immediate observation, nonrenewable deadline/overall-deadline clipping, slow or timed-out query refusal, unsafe/changed/disappearing/ambiguous stream refusal and strict later requests. Updated audible-client mock verifies no pending opt-in at pre-cancel check. The half-second budget is an explicit qualification bound, not a measured PipeWire requirement or fixed sleep; native transition and audible repeatability require separate local tests.

Build entry point `python3 -B scripts/test_build.py` runs the mandatory policy gate before quiet unittest discovery. Successful test names are omitted; total, elapsed time, skipped count and failure/error diagnostics remain visible. `test_build_runner.py` exercises the actual entry point in isolated synthetic checkouts to verify concise summaries, full failure/error reporting and policy-first fail-closed exit status (3 tests). For a deliberately verbose diagnostic listing, use `python3 -B -m unittest discover -s tests -v` after the policy gate.

P22 broadened initial pending-linkage classification to valid integer mono stream volume 0..65536, while retaining all other checks. Three additional tests exercise positive pending to verified, zero-to-positive pending before true linkage, and changing volume without extending the original deadline; existing negative/strict cases now also cover nonzero pending and malformed/unsafe volume boundaries. The dispatcher deadlines and normal linked-volume requirements are unchanged.

P23 `test_piper_dispatcher_rate.py` adds 16 offline tests for bounded transport-independent length scale and unchanged model defaults, cancellation/reuse, qualification-only fixed rate sequence with actual frame accounting, strict SET parsing and fresh per-request state, private null audio mode and exclusivity, SSIP rate readback and invalid endpoints, correlated lifecycle, scale/PCM duration order and reset plus negative evidence cases. Deterministic fake voice durations are only offline mechanism evidence; actual native Piper rate behavior is verified separately via `--rate-test`. No audible playback or production change.

P24 `test_piper_dispatcher_rate_interruption.py` adds 13 offline tests for per-request validated rate carried into the asynchronous worker, real pipe STOP during fake slow-rate blocked PCM, nondefault recovery/default reset, strict fresh SET/mode, per-rate scale/frame/decoded/discard/queue/terminal and duration evidence, daemon-side queued-audio cancellation, SSIP rate/lifecycle/route checks, private silent versus explicitly selected audible config and cleanup, and exclusivity. Actual native silent cancellation and laptop-local rate/interruption audition are separate acceptance evidence.

P25 `test_piper_dispatcher_volume.py` adds 18 offline tests for bounded native gain/default restoration, independent rate/gain, engine cancellation/reuse, strict fixed SSIP/module volume settings with default rate, actual fake int16 frame peak/RMS/energy and mute, strict evidence refusal and byte/frame coverage, exact client SET/GET/invalid replies, route verification for all five local messages and private null/explicit audible staging/cleanup/exclusivity. Fake normalization is mechanism evidence only; real native amplitude and laptop audition require separate physical qualification.

P26 `test_piper_dispatcher_combined.py` adds 18 offline tests for immutable combined rate/gain, real command-pipe STOP during fake blocked PCM, frame-claim/actual sample evidence, fresh settings/mode, restoration and mute, strict partial/full amplitude and rate/PCM/discard/queue evidence, explicit daemon-side cancellation, paired SSIP setting readbacks/invalid refusal/correlated lifecycle, local route and strict pre-CANCEL checks, private modes/failure cleanup/exclusivity. Actual native combined rate/volume cancellation and local audition are separate physical evidence.

P27 `test_piper_dispatcher_echo.py` adds 17 offline tests for exact fresh settings, fixed English character/key-to-text mapping, UTF-8, space and dot protocol boundaries, native fake PCM/first-chunk/elapsed metrics, independent mixed command and frame evidence, refusal cases, direct SSIP command/lifecycle/early notifications, local route observation for mixed events and private mode/cleanup/exclusivity. Native pronunciation, audible responsiveness and actual Orca keyboard interaction are separate; future reusable physical laptop test framework is recorded in ROADMAP.md.

P27 `test_piper_dispatcher_shift_comparison.py` adds 12 offline tests for a distinct fixed comparison mode (five three-request groups and recovery), unchanged original mapping, one fake model/exact mapped inputs and PCM coverage, strict fresh settings/order/mode refusal, independent daemon command/frame evidence, repeated direct SSIP lifecycle and recovery, per-request route observations and grouped listening gaps, abort without retry, private config/cleanup and no inferred acceptance. Native pronunciation comparison and laptop-local operator choice are separate evidence; ordinary P27 remains unaccepted until corrected and requalified.

P27 `test_piper_dispatcher_letter_comparison.py` adds 13 offline tests for separate standalone A candidates on the same fixed CHAR event, preserved ordinary P27 and Shift A sequences, one model and independent PCM evidence, refused text/command/settings/order/mode/evidence mismatches, identity and grouped local-route listening observations, abort without retry, private staging/cleanup and no inferred acceptance. Native and physical listening remain separate; this fixture is not a general model/user pronunciation profile mechanism.

P27 Cori mapping correction updates the existing 42 echo/comparison tests (no new test count): the ordinary exact eleven-event test expects `A` and `shift A`, rejects stale `ay`/`shift ay` mapping evidence, verifies other commands/text unchanged, and both fixed comparisons independently retain their original candidate sequences. The renamed `comparison_changes_mapping` flag describes a comparison's lack of mapping side effects. Audition remains independently required.

P28 `test_piper_dispatcher_echo_interruption.py` adds 19 offline tests covering fixed corrected mixed events, real command pipe STOP after actual fake PCM gate for both active CHAR and KEY, one model and exact recovery, refused missing settings/identity/modes, failure without STOP/with insufficient withheld PCM, strict independent module/daemon frame and queue-clear evidence, no stale events/frames and no queued synthesis, gate observation refusal, SSIP active/queued correlation, private route checks and immediate pre-CANCEL stream identity (no timed success trigger), mode exclusivity and cleanup. Native silent and laptop-local physical tests remain separate; controlled gate is not ungated echo or actual Orca keyboard interaction.

- `test_piper_dispatcher_plain_text.py`: P29 separate bounded text adapter candidate; strict 0.12.1 envelope/escapes and generated marks, UTF-8 multiline/dot-stuffing, malformed/oversize/settings refusal, diagnostic privacy, variable text warm worker, cancellation during a blocked PCM writer, recovery and binary wire consistency, SSIP and independent synthetic evidence incl cancellation/queue/route/cleanup. Run with the standard build; real Piper/0.12.1 silent then explicit laptop-local audible modes are separate physical gates. Punctuation-level control, general SSML and actual Orca are not qualified.

- P29 audible END correction: three offline tests exercise the observed >5-second/223232-byte passage against the engine-derived playback budget, failure on expiry/wrong message ID, restoration of the ordinary short control timeout and unchanged cancellation/quiet timing. Physical retest remains required.

- P29 manual follow-up cases test exact three-item pronunciation/recovery scenario evidence, Enter before every submitted sample, no automated inter-item delay, terminal-only/SSH refusal, route change before speech, EOF/abort cleanup, and truthful scoped qualification flags. Real laptop listening and ordinary Orca continuity separately required; not the full future manual framework.

- `test_piper_manual_prompts.py` and expanded P29 manual query tests: read-only exact RPM prerequisites, private WAV format/duration, explicit paplay sink/client identity without gain change, independent route and drain/stream cleanup, timeout/abort, instruction completion before Enter and candidate request, result announcement after safe cleanup, no start on failed prompt. Requires laptop observation for perceived instruction audibility and Orca recovery; no live configuration changes.

- `test_piper_dispatcher_punctuation.py`: P30 exact RPM ownership/dictionary integrity and locale override refusal, source-derived all four English levels plus explicit CHAR dot/NONE reset, native log transformation sequence vs exact unchanged P29 adapter digest and PCM, wrong settings/message identity/extra audio refusal and private mode/cleanup. Offline tests model the reviewed protocol; native dictionary and Cori execution require Fedora `--punctuation-test`, physical listening separate.

- P30 loader diagnostic regression: separate locale-specific and nonlocalized native lookup attempts, fail on unknown successful selection or missing terminal, preserve bounded early loader/transform diagnostics on private failure and check cleanup. No simulated PASS substitutes for the Fedora dictionary load observation.

- P30 implicit base dictionary regression: match actual native en_GB/English/base lookup sequence, require exactly English then base successful, disallow missing, reversed, duplicate, substituted or extra success; verify base RPM ownership, pinned bytes and non-symlink file before/after. No semantic fixture or engine changes; native execution separately required.

- P30 manual subsets: eight focused regressions cover selected text/CHAR evidence and explicit Pulse, prompt drain/blank Enter and route before every sample, no timed gap, per-request playback END and final NONE reset, prompt failure/nonblank/EOF, route/identity refusal, local-only/SSH and mode exclusivity, scoped result flags and cleanup/result announcement. Actual laptop route, hearing and ordinary Orca continuity still require operator evidence.
