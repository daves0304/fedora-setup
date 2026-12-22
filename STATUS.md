# Engineering status

## Checkpoint — 22 December 2026

- Repository: daves0304/fedora-setup, main.
- Last accepted software release: v0.3.1.
- Current development objective: v0.4 stability, power management and engineering workflow.
- Documentation baseline 0de47ed was synchronised successfully on the Fedora laptop. Subsequent recovery documentation commits extend that baseline; retrieve current HEAD from Git rather than treating this record as a live commit pointer.
- GitHub collaboration and fast-forward synchronisation have been demonstrated. Both project repositories have selected-repository connector authorisation; write access has been demonstrated on fedora-setup only.

## Accepted engineering capability

Stateless session recovery was tested in a fresh ChatGPT conversation at setup baseline 51dcf1c and explicitly accepted by Dave on 22 December 2026. See TESTING.md. The accepted software release remains v0.3.1.

## Next action

Design and implement the power role, reproducing the manually investigated systemd-logind, GDM and GNOME user-session AC policy. Inspect existing role patterns and configuration before implementation. Avoid hardcoded session identities. Preserve appropriate battery suspend behaviour and verify it separately.

## Outstanding work

- Power role not yet implemented; manual AC observations are recorded in TESTING.md.
- Logged-in GNOME AC idle/lid tests and battery tests remain outstanding.
- Review deprecated fact injection, interpreter selection, check mode, loop readability, remaining firewall exposure and bootstrap inconsistencies.
- Accessibility and hardware objectives remain in ROADMAP.md.
- Formal traceability and wider restructuring are deferred.

## Recovery and acceptance

No known blocker to discussing or implementing the power role. Confirm current source and repository access in each new session. Dave determines acceptance. Historical observations are not formal qualification evidence. Update this record at meaningful engineering checkpoints, not every commit.
