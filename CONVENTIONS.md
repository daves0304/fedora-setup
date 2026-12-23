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

### Accessible reporting

Use quiet successful assertions, compact loop items and concise summaries. Report actionable failures and warnings. Gate safe diagnostic detail behind increased verbosity; protect raw configuration and credentials with no_log, including on failure. Never dump secrets even at increased verbosity.

Reporting terminology: describe suppression of potentially sensitive configuration or log fields as redaction, not censorship. Ansible's built-in `censored due to no_log` message is upstream wording; retain no_log protection and use redaction in project documentation and authored reports.

For accessible systemctl diagnostics, use --no-pager and --full to avoid interactive pagers and truncated lines. Prefer explicitly selected properties and concise readback.
