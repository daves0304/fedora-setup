# Architecture

## Purpose and scope

Build a reproducible, accessible Fedora GNOME workstation. Accessibility is a primary requirement, including login, initial configuration, terminal use and everyday operation. The current development platform is a spare laptop; broader hardware support and network provisioning are future objectives.

## Repository boundaries

- fedora-bootstrap prepares prerequisites and clones fedora-setup. It does not apply configuration or automatically update an existing checkout.
- fedora-setup owns workstation configuration and the overall project architecture, roadmap and test evidence.
- GitHub is authoritative. Local checkouts are synchronised explicitly.

## Configuration design

The current site.yml targets the workstation inventory group using a local connection and gathered facts. Inventory and group variables are YAML. Use local roles and ansible.builtin modules only; no Galaxy, external collections or project INI configuration.

Current roles, in execution order:

- base: operating system prerequisites.
- security: selected firewall zone and trusted SSH access.
- desktop: GNOME desktop configuration.
- accessibility: accessibility configuration.

The desktop role also runs under the accessibility tag. Configuration should converge on repeated execution. Privileged system configuration and normal-user GNOME configuration must be distinguished. Native commands require explicit attention to idempotence and check-mode behaviour.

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
