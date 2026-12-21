# Fedora setup v0.3

Local roles only; no Galaxy, external collections or INI files.
Run as the normal logged-in GNOME user, not root.

    sudo dnf install ansible-core
    ansible-playbook -i inventory/hosts.yml site.yml --tags base -K
    ansible-playbook -i inventory/hosts.yml site.yml --tags accessibility

Before security, check `sudo firewall-cmd --get-active-zones` and edit inventory/group_vars/workstation.yml if necessary. Keep an existing SSH session open and test another connection.

    ansible-playbook -i inventory/hosts.yml site.yml --tags security -K

Full run: `ansible-playbook -i inventory/hosts.yml site.yml -K`.

Firewall rules manage only the selected zone's SSH service and trusted rich rule; other ports, policies, zones and existing rich rules are not audited or removed. No firewall reload is needed. Desktop assumes Ptyxis and an active user D-Bus session. The desktop role sets the system monospace font, not an overriding terminal profile font. Piper is deferred. Check mode skips native command writes and does not fully predict their changes; fresh systems may need packages and services installed first. YAML parsed locally; not executed or Ansible syntax-checked on Fedora.

## Bootstrap from GitLab

Edit the URL placeholder in `install.sh`, or supply it at execution time:

    FEDORA_SETUP_REPO_URL='git@gitlab.example.com:group/fedora-setup.git' ./install.sh

Run the script as an executable, not by sourcing it. It installs Git and ansible-core using DNF, clones into `$HOME/fedora-setup` (override with `FEDORA_SETUP_DIR`), and prints the playbook command. It does not apply roles or automatically pull updates. Existing checkouts must have the expected origin and a clean working tree. Private repositories require GitLab authentication already configured. Obtain the bootstrap script from a trusted source before running it. No Galaxy dependencies are introduced.
