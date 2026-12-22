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

## v0.5 — accessibility

Orca laptop keyboard layout, natural Piper speech, speech rate and volume, Ptyxis profile font, magnification, contrast and accessible login.

## v0.6 — hardware discovery

Discover capabilities, select laptop-specific configuration and investigate Wake-on-WLAN without enabling it by default.

## v0.7 — workstation environment

Applications, Git identity, shell environment and backup arrangements.

## v1.0 — reproducible accessible workstation

Demonstrate a fresh installation through to an accepted accessible workstation, with repeatable configuration and supporting test evidence.

## v2.0 — network provisioning

Explore PXE/iPXE, Kickstart and dedicated home infrastructure, including switch/VLAN design. Detailed architecture and any repository restructuring remain future decisions.

## Cross-cutting work

Capture requirements, design rationale, observations and tests now. Introduce more formal traceability when the wider engineering framework is ready. Revisit priorities with Dave before materially changing scope.
