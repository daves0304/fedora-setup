# Engineering conventions

## Working together

- Use consistent, unambiguous terminology. Avoid term overloading; clarify ambiguous terms before proceeding.
- Dave determines requirements, priorities and acceptance criteria.
- ChatGPT implements agreed code and documentation changes and performs commits.
- Discuss objectives, scope and acceptance criteria before implementation. Ask about material decisions rather than assume approval.
- Discuss proposed deviations and unrelated improvements before implementing them. Stop at the agreed scope boundary.
- Do not introduce autonomous or scheduled work without explicit agreement.

## Delegation and knowledge capture

- ChatGPT may organise technical information, maintain documentation and make minor implementation and editorial decisions within agreed scope.
- Dave retains project direction, material design decisions and acceptance.
- Capture requirements, rationale, observations and evidence now; formal traceability and restructuring are deferred.

## Repository and testing

- GitHub is the authoritative repository. Establish the current commit baseline before making changes.
- Work directly in `main` for now. Revisit branching if the development model changes.
- Make small, coherent commits with meaningful messages.
- Dave performs physical acceptance testing on Fedora and determines acceptance.
- Tags identify accepted releases.

## Terminology

- **Committed:** changes recorded in Git.
- **Tested:** changes have supporting test evidence.
- **Accepted:** Dave has agreed that changes satisfy the requirements.

A commit does not imply testing or acceptance.

## Stateless session recovery

The project shall not depend on the conversational memory of any AI assistant. Maintain sufficient engineering knowledge and project state in the authoritative repository to enable a new engineering session to resume without previous conversations. AGENTS.md provides the entry point; STATUS.md records meaningful engineering checkpoints. Initial recovery is read-only until a shared understanding is established.

## Inventory conventions

Use independent purpose and operating-system classifications with combined groups where needed. Assign each variable a natural owner; avoid conflicting peer-group definitions and document intentional more-specific overrides. Introduce groups as needed, not every hypothetical combination. Privileged command blocks supplied for interactive testing start with sudo -v when authentication is required; omit sudo -v and Ansible -K on Dave's current passwordless-sudo development laptop as requested. Retain normal-user execution for user settings.

## Ansible-first implementation

Use Ansible for managed state changes. Manual commands are for discovery, diagnostics and independent verification; necessary operator interventions require explicit agreement and documentation. Test the actual implementation rather than manually preparing the desired state. Local controller reboot is an explicit operator checkpoint.

### Collection readiness

Design new roles and shared utilities for later extraction into Ansible collections; do not restructure or publish a collection until its namespace, distribution and dependency policy are agreed.

- Keep inventory, environment-specific policy, orchestration/playbooks and physical acceptance evidence in the deployment repository; reusable roles, plugins, argument specifications, modules/module utilities and portable tests should have explicit boundaries.
- Use fully qualified names for built-in/external modules; declare, qualify and pin external collection dependencies. Keep current local-role names until a migration is agreed; do not invent a permanent collection namespace.
- Define role interfaces with descriptive role-prefixed input/output names, documented types/defaults, validation (role argument specifications where practical), ownership, privilege/check-mode contract and explicit failure behavior. Do not depend on accidental variable leakage, task order outside the documented interface or a previously set global authorization fact. Security-sensitive authorizations cannot cross an invocation.
- Use role-local templates/files and internal relative task includes; do not add hard-coded repository-root locations, sibling role filesystem walks, cross-role `role_path` assumptions or controller-side imports relying on checkout layout. Share functionality through explicit documented role/module interfaces; shared helpers should be relocatable and separately testable. Keep local vs remote execution and target-user identity explicit.
- Treat existing cross-role source assembly and direct package operations as migration debt to address when touching the relevant interface, not a reason for a disruptive blanket rewrite. Preserve current working playbook/tag entry points with compatibility shims if needed during a future collection migration.
- Keep focused portable regression tests with reusable code and independent deployment integration/physical acceptance tests. No publishing, naming or collection split is implied by this guideline.

### Accessible reporting

Use quiet successful assertions, compact loop items and concise summaries. Report actionable failures and warnings. Gate safe diagnostic detail behind increased verbosity; protect raw configuration and credentials with no_log, including on failure. Never dump secrets even at increased verbosity.

Reporting terminology: describe suppression of potentially sensitive configuration or log fields as redaction, not censorship. Ansible's built-in `censored due to no_log` message is upstream wording; retain no_log protection and use redaction in project documentation and authored reports.

For accessible systemctl diagnostics, use --no-pager and --full to avoid interactive pagers and truncated lines. Prefer explicitly selected properties and concise readback.

### Build policy gate

Run `python3 -B scripts/test_build.py` from the checkout before deployment/acceptance; the static policy gate runs before automated tests and stops the build on any violation. Run `python3 -B scripts/check_build_policy.py` for policy-only feedback (no sudo). Keep policy rules version-controlled, with stable IDs, explicit approval boundaries and positive/negative tests. No blanket grandfathering of existing violations.

PKG-001 confines explicit RPM package-management module calls and literal native package-management command invocations in YAML to the approved package-trust role. Package-consuming roles declare intent and use the reviewed trust-controlled interface instead. The path for any future installation role or collection move must be explicitly reviewed and updated in policy; do not enlarge the boundary simply to make tests pass.

This is a static engineering guard, not a runtime security boundary. Dynamic Jinja-generated commands, arbitrary Python/scripts, executable templates, runtime plugins and code outside the scanned YAML require independent review and transaction enforcement. The gate scans tracked and nonignored untracked YAML in the working tree, including embedded YAML; it does not inspect ignored content or prove signer validity. Do not run package-changing site/base playbooks until the legacy direct call is migrated.

### Platform prerequisite discipline

Every new reusable role must document its controller and target capabilities, mandatory versus optional dependencies, supported OS/application versions, discovery and failure semantics. Discover before use; do not assume the current workstation's software is part of a minimal host. Do not install missing trust-provider prerequisites through an unqualified path or pull desktop packages into shared/server roles. Only the independently qualified bootstrap boundary can remediate missing trust infrastructure; other package requirements use the trusted installer once available. Include absent/unsupported dependency fixtures and minimal-host acceptance tests. Separate capability presence from actual qualification; no automatic fallback to an unsupported implementation.

For interactive diagnostics scope locale overrides to the individual command (e.g. LC_ALL=C command), not the entire login shell. Ansible requires UTF-8; preserve the operator's UTF-8 environment. Provide concise copyable command blocks without shell prompts or output; prefer short single-line commands for operator testing when practical. Do not accept command-not-found package installation prompts as part of tests.

### Remote versus local accessibility testing

Dave normally conducts engineering and silent qualification through SSH to the Fedora laptop. Clearly label tests requiring physical listening, screen-reader interaction or other laptop-local observation; do not conflate an SSH protocol result with physical accessibility acceptance. For local-only commands Dave normally saves SSH Bash history with `history -a` and recalls the command on the laptop. Provide complete copyable commands and, when helpful, suggest staging a local-only command with `history -s` followed by `history -a` in the SSH shell without executing it there. Do not require visual navigation or assume the SSH session represents the physical desktop interaction.

### Automated test reporting

Default build reporting omits individual passing test names; retain the policy result, total tests, elapsed time, skipped count, failure/error names, diagnostic tracebacks and nonzero exit status. Use verbose per-test output only for explicit investigation. This reduces screen-reader effort and unnecessary transcript/token consumption without reducing test coverage.
