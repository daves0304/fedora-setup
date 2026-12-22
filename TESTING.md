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
