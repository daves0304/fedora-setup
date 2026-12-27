# Roadmap

This is a working development plan, not a schedule or release commitment. Dave determines acceptance. Tags identify accepted releases.

## v0.3.1 — accepted baseline

Local Ansible roles for base, security, desktop and accessibility. Existing SSH access and repeated-run convergence have been exercised on the development laptop.

## v0.4 — stability and engineering workflow

- Establish direct GitHub collaboration and documentation.
- Implement the power role using the manual AC experiments.
- Verify logged-in and greeter power behaviour, including battery operation.
- Address deprecated fact injection, explicit interpreter selection, check-mode behaviour and loop readability.
- Review remaining firewall exposure and bootstrap documentation inconsistencies.
- Implement state-driven initial update completion preserving Fedora ISO defaults; shared lifecycle reboot requests, safe checkpoints and local/remote orchestration policy (see ARCHITECTURE.md).
- Investigate skipped OpenPGP checks reported by native offline patching before enabling scheduled updates.
- Define and implement an update management policy: Fedora packages and security updates, installation cadence, reboot control, failure reporting, GNOME Software notifications and applicable Flatpak updates. Agree policy before implementation; preserve accessible notification of actionable failures.

## v0.4.1 — configuration management identity

- Bootstrap establishes a minimal local-only ansible-local account, with no SSH access; separate future privilege escalation policy and remote LDAP ansible service account; playbooks own ongoing configuration.
- Configure sudo privileges per account; passwordless access explicitly selectable for individual administrators, ordinary users unprivileged by default.
- Separate the bootstrap operator, Ansible execution identity and workstation user.
- Adapt existing roles to resolve the target user's identity and session independently of the executing account. Investigate configuration before graphical login.
- Preserve administrative access during account management and verify bootstrap, passwordless execution and full regression before acceptance.
- Allow for future centralised identity (potentially LDAP). Avoid fixed UIDs, GIDs and home paths; resolve identities through operating-system name services. Keep the local administrative account independent of network identity availability.
- LDAP implementation and selection of identity infrastructure are deferred.

Sequencing decision (27 December 2026): implement and validate the dedicated ansible identity before the next fresh Fedora installation. Continue non-destructive maintenance containment and trust work on the existing development laptop. Fresh-install qualification, including the deferred isolated RPM signature-rejection investigation, remains outstanding and is not waived by this ordering.

## v0.5 — accessibility

Orca laptop keyboard layout, natural Piper speech, speech rate and volume, Ptyxis profile font, magnification, contrast and accessible login.

## v0.6 — hardware discovery

Discover capabilities, select laptop-specific configuration and investigate Wake-on-WLAN without enabling it by default.

## v0.7 — workstation environment

Applications, Git identity, shell environment and backup arrangements. Multiple development Python versions using pyenv and project virtual environments; preserve Fedora system Python and separate Ansible execution. See ARCHITECTURE.md.

## v1.0 — reproducible accessible workstation

Demonstrate a fresh installation through to an accepted accessible workstation, with repeatable configuration and supporting test evidence.

## v2.0 — network provisioning

Explore PXE/iPXE, Kickstart and dedicated home infrastructure, including switch/VLAN design. Detailed architecture and any repository restructuring remain future decisions.

## Cross-cutting work

Capture requirements, design rationale, observations and tests now. Introduce more formal traceability when the wider engineering framework is ready. Revisit priorities with Dave before materially changing scope.

Engineering backlog: introduce pre-commit YAML parsing and Ansible syntax validation, with repeatable repository-side checks, before implementation reaches the workstation. Motivated by package trust test 5 syntax regression. No new tooling selected yet.

Maintenance scheduling design follow-up: laptop opportunities agreed (see ARCHITECTURE.md); implement success-based due tracking, retries, AC eligibility verification, overlap handling and accessible notifications before activation. Server-specific policies remain future work. Timers remain disabled.

Security hardening backlog (27 December 2026): make SELinux enforcing an explicit Fedora baseline (measure effective and persistent policy; investigate drift rather than disabling enforcement to work around failures). Discover Fedora-specific OpenSCAP/ComplianceAsCode profiles and versions; evaluate Standard, CUSP and draft CIS Workstation Levels 1 and 2 in report-only mode. Proposed starting point is Level 1-oriented hardening with individually assessed Level 2 controls and documented exceptions; profile selection and enforcement require operator agreement. Consider NIST CSF 2.0 or NIS2 mappings separately as governance/requirements frameworks, not installable hardening profiles. Preserve accessibility, SSH/bootstrap, package trust and laptop functionality. No bulk remediation, package installation, timer activation or new release commitment is authorised by this backlog.

Identity architecture direction (27 December 2026): Dave wants the personal workstation identity (dave) and eventual routine automation service identity (ansible) directory-backed (LDAP), with future PXE/Kickstart bootstrap. Avoid hard-coded numeric IDs, paths and local-account assumptions in roles; plan local-to-directory migration and avoid overlapping identity names at cutover. Preserve an independent local recovery/bootstrap access path when directory/network is unavailable. Proposed naming (not yet agreed): bootstrap as a process, with a distinctly named local automation fallback rather than a permanent kickstart user. Account names, directory technology/enrolment, credential flows, UID migration and fallback access policy remain design decisions; no LDAP or Kickstart implementation yet.

Identity naming decision (27 December 2026): agreed ansible-local as the initial local management identity, reserving ansible for the future LDAP service account. dave is the future directory-backed personal identity. Bootstrap is a process, not a persistent kickstart login. Preserve local recovery access during any future migration; account creation, key distribution and access policy are still to be implemented and tested.

Future cryptographic agility and post-quantum readiness (operator request, 27 December 2026; deferred research, not current implementation): aim to inventory and make encryption policy configurable for every inbound and outbound workstation network connection, including management SSH, HTTPS/TLS, directory authentication, VPN, update repositories and other application protocols. Investigate post-quantum and hybrid algorithm support for both key establishment and authentication/signatures; establish protocol- and endpoint-specific capabilities, an inventory-driven policy, negotiation/downgrade observability, interoperability testing, and explicit documented exceptions for unsupported or unencrypted protocols. Do not claim universal post-quantum protection simply from one system crypto-policy setting. Consider peer support, transition/fallback policy, software updates and accessibility; distinguish transport protection from package signing, data-at-rest and application-level encryption. No protocol changes, package installs, vendor commitments, dates or weakening of current security are authorised by this backlog. Revisit with Dave when relevant standards, Fedora and peer implementations can be assessed.

Controller credential backup (operator direction 27 December 2026): temporary Ansible Vault for selected Dave and controller management SSH key pairs, with confirmed interactive Vault passphrase, encrypted backup stored outside the repository and copied independently to Dave's Mac. Verify backup and restore before destructive testing. Keep private key/passphrase out of inventory, target account and Git; only the management public key is bootstrap input.

Ansible-run security advisory follow-up (operator clarification 27 December 2026): implement advisory awareness in the Ansible engineering workflow itself, not AI monitoring or scheduled external automation. At run time evaluate trusted upstream Ansible/ansible-core security notices and relevant Fedora security advisories for deployed version/dependencies, especially Vault and secret-handling exposure. Report actionable WARN in a post-task/summary for applicable vulnerabilities and explicitly report unavailable or stale data rather than silently pass. Distinguish vulnerability applicability, suspected exposure, and confirmed compromise; propose revoke/rotate affected keys and re-encrypt backups after fixes if warranted, with operator approval. Decide trusted feed, signature/transport/source verification, freshness, version matching and check-mode/network behavior before implementation. No new timer, automated patching, key rotation or remote monitoring is enabled by this backlog.

OpenSSH server configuration lifecycle (operator request, 27 December 2026; future work): manage SSH policy declaratively in Ansible, considering version-aware templates for owned configuration or managed drop-ins rather than static replacement of vendor defaults. Discover packaged version and effective sshd configuration, record approved version/policy baseline, detect version transitions, vendor config/default changes, RPM configuration migration artifacts (e.g. .rpmnew/.rpmsave), deprecated/removed options and algorithm changes. Report non-fatal, actionable WARN in Ansible post-task summary when upgrade/configuration drift requires review; distinguish intended managed changes from unexpected changes and unavailable baseline/evidence. Before applying an updated template, validate full candidate syntax and compare effective policy across relevant identities/addresses, preserve existing access, retain rollback and independently verify connectivity. Do not blindly overwrite upstream security improvements or accept new defaults without review; preserve Fedora cryptographic policy integration and future post-quantum agility. No template conversion, package upgrade, global SSH policy change or monitoring schedule is authorised by this backlog.

Network exposure ownership (operator direction, 27 December 2026; deferred): take declarative ownership of all managed network listener configuration and the full firewalld policy, including TLS-enabled listeners. Define an inventory-driven service/port/protocol/address/interface/zone/source allowlist for IPv4 and IPv6, distinguish intended local-only versus remote access, discover actual sockets (including socket-activated services) and map them to owning processes/units/configuration. Audit effective runtime/permanent firewall zones, services, ports, rich rules, policies, forwarding and default behavior; detect unmanaged exposure/configuration artifacts and report actionable drift rather than silently tolerate or erase it. Develop safe staged transitions and explicit exceptions for necessary platform/vendor services, user workloads and management access. Include certificate identity, trust anchors, key ownership, renewal/expiry, TLS versions/ciphers/key exchange/authentication, crypto-policy integration and future post-quantum agility per endpoint. Audit listening sockets and firewall policy independently after changes; retain rollback and out-of-band access, validate accessibility and expected connections, and warn in Ansible post-task summary on unexpected listeners, policy drift, or vendor/version changes. No blanket firewall reset, listener shutdown, TLS rewrite, certificate/key distribution or activation is authorised by this roadmap item; choose scope and qualifications before implementation.

Bootstrap trust boundary clarification (27 December 2026): qualify initial enrollment on existing Fedora using Dave as temporary local bootstrap operator first, then integrate the same management identity configuration into bootstrap. Future installer/Kickstart bootstrap may execute locally with installation privileges before LDAP is available; no persistent kickstart account required. Accept a trusted controller-supplied public management key as input (verify provisioning source/fingerprint), not a controller private key or GitHub credential. Separate repository acquisition/trust from target SSH enrollment; remote target need not clone private Git repository with personal keys. The controller retains private keys and can be restored independently from encrypted backup before first use. Design exact authenticated installer input/bootstrap packaging and directory join at later milestones; no change to current bootstrap yet.

Identity correction (27 December 2026; agreed by Dave): ansible-local is local execution only (sudo user transition from existing operator), with locked password and SSH explicitly denied. Remote SSH automation belongs to future LDAP ansible, not ansible-local. Remove only the exact previously enrolled authorized key after SSH policy verification; retain controller key backup for future remote enrollment. Supersedes earlier local SSH key enrollment direction. Keep recovery access, no privilege grant until local transition and denial checks pass. No LDAP or PXE implementation yet.

Directory service as code (operator decision, 27 December 2026; future LDAP milestone): own LDAP configuration and directory lifecycle using Ansible, with declarative definitions in Git, reviewed diffs, reproducible deployment, no routine GUI administration. Manage directory schema, structure, users, groups, role/membership assignments, service identities, access controls, TLS, backup/restore and operational configuration; decide provider and schema before implementation. Git is desired-state authority for managed objects, not a repository for plaintext secrets, private keys, password hashes or uncontrolled personal information. Separate secret handling, approval of destructive changes and independent recovery. Identify existing reviewed modules/collections first (candidate community.general.ldap_entry, ldap_attrs and ldap_search; https://docs.ansible.com/projects/ansible/latest/collections/community/general/ldap_entry_module.html); qualify and pin compatible versions, dependencies, trust and check-mode semantics; implement custom modules only to fill verified gaps, with tests and review. Require read-only discovery, drift reports, idempotency, postcondition assertions, access/denial regression, and controlled execution against one reviewed commit; no unreviewed LDAP edits, no blanket deletion of unknown entries. Maintain explicit separately tested emergency access and auditable reconciliation. Future directory administrator roles must be separate from ordinary workstation users; use inventory-controlled authorization for local execution identity transition and later directory-backed groups, remembering unrestricted root administrators can assume local identities. This is roadmap scope only, no LDAP package, deployment, provider, GUI or module implementation authorised now.
