# Architecture

## Purpose and scope

Build a reproducible, accessible Fedora GNOME workstation. Accessibility is a primary requirement, including login, initial configuration, terminal use and everyday operation. The current development platform is a spare laptop; broader hardware support and network provisioning are future objectives.

## Repository boundaries

- fedora-bootstrap prepares prerequisites and clones fedora-setup. It does not apply configuration or automatically update an existing checkout.
- fedora-setup owns workstation configuration and the overall project architecture, roadmap and test evidence.
- GitHub is authoritative. Local checkouts are synchronised explicitly.

## Configuration design

The current site.yml targets the fedora_workstation inventory group using a local connection and gathered facts. Inventory and group variables are YAML. Use local roles and ansible.builtin modules only; no Galaxy, external collections or project INI configuration.

Current roles, in execution order:

- base: operating system prerequisites.
- security: selected firewall zone and trusted SSH access.
- desktop: GNOME desktop configuration.
- power: AC availability and lid policy.
- accessibility: accessibility configuration.

The desktop role also runs under the accessibility tag. Configuration should converge on repeated execution. Privileged system configuration and normal-user GNOME configuration must be distinguished. Native commands require explicit attention to idempotence and check-mode behaviour.

## Inventory architecture

Inventory is a YAML directed acyclic graph, not a single inheritance tree. Purpose and operating system are independent classification dimensions. Linux is the supported scope; other distributions and server groups are introduced when needed. The current localhost belongs to workstation, linux, linux_workstation, fedora and fedora_workstation. The combined Fedora workstation group inherits from linux_workstation and fedora; linux_workstation inherits from workstation and linux. Fedora-specific roles target fedora_workstation rather than every workstation.

Variables have one natural owner at the broadest appropriate group. Avoid duplicate definitions across unrelated groups; deliberate overrides belong in more specific groups and must be documented. Host connection and interpreter settings remain host-specific. Linux owns trusted_subnet; linux_workstation owns systemd lid policy; fedora_workstation owns the Fedora firewall zone and current GNOME-specific settings until a desktop classification is needed. Workstation is reserved for generic workstation policy. Future Fedora target release belongs in group_vars/fedora.yml; this change does not introduce upgrade behaviour.

## Initialisation, maintenance and lifecycle orchestration

Preserve Fedora ISO defaults during initial provisioning. Discover any native staged initial update transaction and complete it using Fedora's supported offline update mechanism before taking ownership of ongoing update policy. Do not cancel a valid initial transaction merely to replace it with another package manager invocation. Initialisation is per-machine, state-driven, idempotent and resumable after interruption or reboot; Ansible run_once is not a machine-lifetime mechanism. Absence of a staged transaction is not a blocker. Record completion only after verification; do not mark a failed or pending transaction complete.

Separate initialisation, desired-state configuration, maintenance and lifecycle orchestration. Routine OS/security and application patches (including applicable Flatpak updates) are authorised by managed policy. Firmware installation remains explicitly authorised. Preserve accessible notifications and failure reporting; avoid competing update mechanisms. Major Fedora release upgrades are authorised for preparation by a Git-controlled fedora_target_release in inventory/group_vars/fedora.yml. Validate supported upgrade paths and prerequisites, never downgrade automatically, and report newer stable releases without changing the target. Check mode must not download, stage, install or reboot.

A common lifecycle role is the proposed owner of reboot orchestration. Roles notify a shared handler (Reboot required) to record requests; the handler itself must not reboot. Consolidate requests at explicit safe checkpoints, and discover outstanding requirements from previous executions independently of transient handler notifications. Preserve sufficient state to resume and verify after reboot. Ordinary and distribution-specific offline reboot preparation are distinct; never assume an ordinary reboot applies an unarmed offline transaction.

Reboot authorisation and execution topology are independent. Proposed global policy automatic_reboot_allowed defaults to false in inventory/group_vars/all.yml. Derive local versus remote execution capability from the effective connection configuration; localhost remains explicitly local. Local execution must never automatically reboot its own controller, even when remote automatic reboot is authorised. Report required manual action and stop at a safe checkpoint when continuation depends on reboot. Remote execution (including future AWX/Tower) may reboot only when authorised and use ansible.builtin.reboot for ordinary reboot/reconnection verification, with appropriate distribution-specific handling for offline transactions. Verify successful transaction completion, release and required services before continuing. Check mode reports intent without disruptive actions. No automatic logout.

The first discovery increment implements the global false reboot policy, a shared in-memory request handler, connection capability reporting and read-only Fedora offline metadata discovery in initialise.yml. It does not execute reboots, persist requests, mark initialisation complete or alter transactions. Remote capability detection is conservative and is not sufficient authorisation to reboot; remote topology must be validated before enabling execution. Remaining lifecycle requirements are not implemented. Exact persistent state representation, offline transaction handling and remote verification details require implementation and testing. Remote orchestration testing is deferred until a suitable separate controller and target exist.

## Python management

Fedora owns system Python and /usr/bin/python3; do not replace its symlink or redirect it through alternatives. Bootstrap installs distribution-managed Ansible prerequisites, not the latest upstream Python. Inventory explicitly selects /usr/bin/python3 for managed-node module execution; the Ansible controller runtime is a separate concern. Future development tooling may retain multiple Python versions using user-scoped pyenv selection and project virtual environments. Development interpreter selection must not alter the system or administrative execution environment.

## Accessibility

The workstation must support effective operation with limited sight. Current inventory includes text scaling and a monospace font preference. A terminal profile may override the system font. Orca laptop keyboard operation, natural Piper speech, speech controls, terminal font, magnification, contrast and accessible login remain development objectives, not completed features.

## Security

SSH is restricted to the configured trusted IPv4 subnet in the selected active firewall zone. Keep an existing SSH session available and verify a second connection when changing firewall policy. Other ports, policies, zones and rich rules are outside the current role's audit scope. Broad existing port ranges require later review. Avoid embedding credentials in repository content.

## Power management

The intended AC policy is continued availability when idle or with the laptop lid closed, including before physical login. Battery operation should retain appropriate suspend behaviour; verify separately.

GNOME user-session settings, GDM greeter settings and systemd-logind lid policy are separate configuration layers. Manual experiments support the AC design (see TESTING.md). A dedicated power role is implemented, awaiting runtime verification. It leaves display blanking, brightness, locking and battery idle settings unchanged. No automatic logind or GDM restart is performed; verify system policy after explicit reboot. Discover session identity and environment dynamically rather than hardcoding greeter UIDs.

## Hardware and provisioning

Gather hardware capabilities before applying hardware-dependent settings. Wake-on-WLAN is an investigation, not an enabled feature. Future network provisioning may use PXE/iPXE and Kickstart, with dedicated infrastructure and network segmentation to be designed later.

## Engineering constraints

Prefer small coherent changes, explicit configuration, reproducibility and accessible operating instructions. Distinguish requirements, decisions, observations and proposals. Formal traceability is deferred until the engineering framework is restructured. See CONVENTIONS.md, ROADMAP.md and TESTING.md.

Package trust ordering: discovery is not authorisation. Require global package and local RPM signature policy, independently approved publisher key contents, installed key validation, repository identity/source/key association and effective signature policy before granting package operation authorisation. Current standalone role validates global repository-package signature policy and installed keys before repository eligibility checks; the operation gate defaults false and cannot yet open. Publisher content validation and local RPM enforcement remain outstanding. Future managed package operations must consume the gate in the same execution; native timers and GNOME Software are not yet controlled by it. Existing enabled repositories are not disabled by this increment.

Package trust refinement (operator decision): repository authorisation is per repository. Unverified publisher fingerprints produce an actionable warning and exclude affected repositories from managed package operations, without blocking independently verified repositories. Global signature policy failure remains fatal. Managed transactions must explicitly restrict all repositories, including dependency resolution, to the authorised set; no fallback to excluded repositories. RPM Fusion nonfree candidate fingerprint 79BDB88F9BBF73910FD4095B6A2AF96194843C65 is corroborated by third-party sources and upstream release specification identifies the 2020 key, but full primary-source fingerprint verification remains outstanding; do not add it to the approved fingerprint list. This is a design decision, not implemented enforcement; current global gate remains closed.

### Opportunistic laptop maintenance

Agreed policy: security RPM maintenance becomes due daily; routine RPM and Flatpak maintenance become due weekly, measured from each job's last successful completion rather than its last trigger. Separate due frequency from execution opportunities and eligibility. The current Fedora workstation inventory defaults to opportunities every 30 minutes, with up to five minutes of randomized delay. Missed calendar opportunities are caught up by systemd; deferred jobs remain due and are retried at subsequent opportunities. Start only when awake and on AC power; never wake, reboot or log out automatically. Future server policies may use different opportunity windows and eligibility. The common lock remains necessary to avoid overlapping jobs.

The disabled infrastructure now expresses the opportunity calendar, persistent catch-up, no wake, and a systemd AC-power start condition. That condition treats unknown AC connectors as satisfying AC; verify actual laptop power discovery and fail-closed eligibility before authorising execution. It does not monitor power throughout a transaction. Success timestamps, due checks, retry handling, actionable notifications and package trust enforcement remain future work. Timers remain disabled and service commands still deliberately fail without performing updates.

### Persistent maintenance due state

Each job has an independent versioned success record under /var/lib/fedora-setup/maintenance/ (root:root, directory mode 0700, records 0600). Use elapsed UTC seconds from the last verified successful completion: daily=86400; weekly=604800. A missing record is immediately due. A successful transaction with no updates counts as successful completion. Failed, deferred or interrupted attempts must never advance the timestamp; read-only inspections do not change it. Reboots do not reset the state. An invalid record, unsafe ownership/mode, symlink or future timestamp is an actionable failure, not a silent reset or permission to execute. A backwards clock requires investigation. Automatic enablement policy is separate from due state.

The maintenance state role reports due state and creates only the root-owned directories, after validating existing state. Check mode can inspect missing state without creating it. The Python helper exposes a read-only command; its isolated success-recording function uses a private temporary file, fsync and atomic replacement, is tested only against temporary directories, and has no installed writer or transaction caller. Future verified-success callers must hold the shared maintenance lock across due check, transaction and record write. The tested failure before atomic replacement preserves the previous record; actual power-loss durability and lock contention remain untested. Service commands and timers remain unchanged and blocked. No live last-success record is created by this increment.

### Non-executing eligibility diagnostic

The diagnostic consumes inventory automatic enablement, independent due state and AC requirement, then requires explicit Linux sysfs Mains/online evidence when AC is required (unknown or malformed data defers). USB-only supplies are not yet qualified; an absence of recognised connectors never authorises execution. It attempts the common nonblocking flock at /run/lock/fedora-setup-maintenance.lock only after the initial policy, due and power checks. The diagnostic repeats due and power checks under the acquired lock to avoid stale initial decisions, then observes the intentionally closed package trust gate. Lock contention defers normally; invalid/inaccessible lock files fail rather than masquerading as contention. The runtime lock may be created with mode 0600; an existing root-owned non-writable-to-others regular file is accepted. Do not unlink it to avoid split locks. The lock is released on return; no transaction runs, no success recorded, and the diagnostic result cannot authorise later execution. Check mode skips the real power/lock probe; read-only due inspection remains available. Future actual execution must validate trust and perform the transaction under that same held lock, not rely on a past diagnostic. AC changes during transactions, USB-C support, real transaction verification and actionable notifications remain outstanding. All timers remain disabled and existing service commands remain blocked.

### RPM maintenance trust integration (informational preflight)

The standalone package-trust.yml role retains signature-policy enforcement, shared effective-config/publisher validation and restricted assume-no transaction previews in their original order. Maintenance reuses the same initialisation and validation tasks through a separate inspection-only entry point. Normal same-release maintenance runs the RPM preflight once when at least one security/routine diagnostic reaches the closed trust boundary. Check mode, release mismatch and deferred jobs do not trigger publisher network reads through this path. Preflight checks effective global/local RPM signature settings, installed key identities, repository identity/signature/source policy, approved publisher key contents, and exact candidate-only DNF repository restriction; it neither changes DNF policy nor invokes transaction previews. Unverified RPM Fusion publishers remain warnings and excluded. Flatpak trust is a separate outstanding requirement.

Preflight completion is informational, not transaction authorisation: it runs after the diagnostic lock has been released and does not establish an in-lock transaction trust decision. It cannot open the gate, persist a trust token, authorise a repository, or record maintenance success. The future transaction worker must repeat applicable trust validation, exact key binding and signature enforcement under its continuously held lock and consume the resulting restricted configuration in that same transaction. Do not reuse preflight evidence as a grant. The current services remain deliberately blocked and timers disabled.

### Root-owned RPM preview worker

maintenance-worker.yml provisions an explicit preview-only runtime at /var/lib/fedora-setup/maintenance-worker/ (root:root 0700, files 0600), separately from maintenance.yml so transient maintenance diagnostic overrides do not persist. It copies the shared state helper and trust-validation tasks plus a resolved same-release inventory policy snapshot through Ansible. The installed Python entry point accepts only security or routine; isolated Python mode and a restricted environment are used for the root-owned local Ansible preview playbook. It refuses unsafe runtime file ownership, modes, links and invalid context. Regenerate the snapshot explicitly after policy or release changes; no automatic Git pull or timer execution. The installed runtime must be treated as trusted administrative code. The standalone package-trust role and installed worker share the exact key binding and assume-no preview command; standalone also retains its absent-package qualification probe.

The worker checks initial policy/due/power and acquires the existing nonblocking shared flock via the state helper. It rechecks due and power, invokes the root-owned local trust playbook under the held lock, validates current same-release identity, verifies installed and publisher keys, restricts repositories, binds the verified snapshots and resolves a DNF upgrade with --assumeno and assumeyes=False (security adds --security). No installation mode exists; both a declined transaction and no updates are informational preview results, never a maintenance success. The callback returns a closed gate even on success. Explicitly invoked only, no systemd service or timer changes. The lock is held for the lifetime of the normal child invocation and released on return or handled error; abrupt termination of the parent while a child survives, concurrent reprovisioning, external/native package managers, machine reboots, real signature enforcement and live transactions remain unqualified. Before authorising installation, design process-lifetime lock ownership and immutable runtime/config handoff across interruption, and repeat signature-rejection testing. Do not treat the root-owned preview runtime as production transaction authorisation.

### Controlled preview interruption

The installed preview worker now supervises the local Ansible process in a new Linux session/process group. SIGINT, SIGTERM and SIGHUP handlers record a stop request instead of raising during the lock scope. The supervisor sends SIGTERM to the group, escalates to SIGKILL after five seconds or a repeated interruption, and waits for the original process group to disappear before allowing the lock context to unwind. Linux child-subreaper support reaps orphaned descendants in that group; surviving group members after an otherwise normal leader exit are treated as a failure and drained. Normal child exit and nonzero status preserve signal handlers and release the lock as before. Interruption is non-success (128+first signal), with no completion recorded. There is intentionally no finite cleanup timeout that would release a lock while known group members remain. The lock file remains on disk; kernel lock ownership, not the file's existence, determines contention.

This is controlled interruption handling, not full containment. SIGKILL of the supervisor itself, process-group/session escape, abrupt OS failure, and concurrent reprovisioning still require explicit engineering and qualification before a real transaction. A future production worker must use a process-lifetime containment boundary suitable for all transaction descendants; no installation mode exists now.

### Single-version worker provisioning

Operator decision (27 December 2026): provision from one consistent Git checkout, including its resolved inventory. Retain one installed worker runtime rather than versioned deployment generations. Normal maintenance-worker.yml assembles the full runtime bundle and applies it in one privileged helper invocation holding the same nonblocking maintenance flock as the worker. A busy lock defers provisioning with an actionable failure; no runtime changes are made. Check mode predicts changes without acquiring the lock or writing runtime files; its results are informational if a concurrent deployment is in progress.

Files are replaced atomically, and a root-owned SHA-256 content manifest is published last after syncing the runtime directory. The worker validates the complete manifest and compares its identity again at the in-lock preview boundary. Missing, mixed or changed runtime content refuses preview; rerun provisioning to repair an interrupted deployment. This is consistency detection, not Git commit attestation, a defence against malicious root, or immutable generation rollback. Use a clean, stable checkout and do not pull or edit it during Ansible execution. The first migration must be performed with the old preview worker idle. The worker initially loads Python code before acquiring the lock; process-lifetime containment and abrupt-death/escaped-descendant qualification remain outstanding. Timers remain disabled and no transaction authorisation is added.

### Linux SELinux baseline

Operator decision (27 December 2026): SELinux enforcing is a requirement for every managed Linux host, not a workstation-specific setting. The shared linux inventory expresses the mandatory mode; Fedora inventory specifies the targeted loaded policy. Other Linux distributions must have a known loaded policy and may declare their own distribution-specific policy name. Hosts without SELinux support are nonconforming, not silently exempted; qualifying additional distributions and their bootstrap prerequisites requires a separate decision.

The read-only linux_selinux role reads sestatus in the C locale in both check and normal mode. It refuses unavailable status, disabled/permissive runtime state, non-enforcing persistent mode, ambiguous/missing required fields and a mismatched distribution policy. The standalone selinux.yml play targets the linux group; site.yml imports the role as an always-tagged pre-task before its Fedora workstation roles. It does not install packages, set enforcement, modify configuration, relabel or reboot. Separate maintenance playbooks are not changed by this increment; production transaction integration remains outstanding. Nonconforming hosts require an agreed remediation plan. Global enforcing status does not establish that every domain is enforcing or the full boot/relabel policy is correct, nor establish CIS/SCAP compliance.
