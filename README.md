# Fedora setup

Accessible, reproducible Fedora GNOME workstation configuration. See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md), [testing](TESTING.md) and [engineering conventions](CONVENTIONS.md).

Local roles only; no Galaxy, external collections or INI files.
Run as the normal logged-in GNOME user, not root.

    sudo dnf install ansible-core
    ansible-playbook -i inventory/hosts.yml site.yml --tags base -K
    ansible-playbook -i inventory/hosts.yml site.yml --tags accessibility

Before security, check `sudo firewall-cmd --get-active-zones` and edit inventory/group_vars/workstation.yml if necessary. Keep an existing SSH session open and test another connection.

    ansible-playbook -i inventory/hosts.yml site.yml --tags security -K

Full run: `ansible-playbook -i inventory/hosts.yml site.yml -K`.

Firewall rules manage only the selected zone's SSH service and trusted rich rule; other ports, policies, zones and existing rich rules are not audited or removed. No firewall reload is needed. Desktop assumes Ptyxis and an active user D-Bus session. The desktop role sets the system monospace font, not an overriding terminal profile font. Piper is deferred. Check mode skips native command writes and does not fully predict their changes; fresh systems may need packages and services installed first. Existing configuration has been exercised on Fedora; see TESTING.md for reported evidence.

## Bootstrap

Use the separate [fedora-bootstrap repository](https://github.com/daves0304/fedora-bootstrap) to prepare prerequisites and clone this repository. Bootstrap does not apply roles or automatically pull updates. Obtain scripts from a trusted source and configure GitHub authentication as needed.

Synchronise an existing clean checkout with `git pull --ff-only`.
