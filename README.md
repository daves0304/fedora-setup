# Fedora setup

Accessible, reproducible Fedora GNOME workstation configuration. See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md), [testing](TESTING.md) and [engineering conventions](CONVENTIONS.md).

Local roles only; no Galaxy, external collections or INI files.
Run as the normal logged-in GNOME user, not root.

**Development gate:** before applying configuration, run `python3 -B scripts/test_build.py`. The new package policy intentionally reports the existing base role's direct DNF call as a build failure until it is migrated. Do not use the package-changing base or full site commands below until the trusted installation path is qualified and this gate passes. The older bootstrap commands remain historical workflow guidance; bootstrap prerequisite trust is a separate boundary.

    sudo dnf install ansible-core
    ansible-playbook -i inventory/hosts.yml site.yml --tags base -K
    ansible-playbook -i inventory/hosts.yml site.yml --tags accessibility

Before security, check `sudo firewall-cmd --get-active-zones` and edit inventory/group_vars/workstation.yml if necessary. Keep an existing SSH session open and test another connection.

    ansible-playbook -i inventory/hosts.yml site.yml --tags security -K

Full run: `ansible-playbook -i inventory/hosts.yml site.yml -K`.

Firewall rules manage only the selected zone's SSH service and trusted rich rule; other ports, policies, zones and existing rich rules are not audited or removed. No firewall reload is needed. Desktop assumes Ptyxis and an active user D-Bus session. The desktop role sets the system monospace font, not an overriding terminal profile font. Piper is deferred. Check mode skips native command writes and does not fully predict their changes; fresh systems may need packages and services installed first. Existing configuration has been exercised on Fedora; see TESTING.md for reported evidence.

## Power management

Run as the logged-in GNOME user:

    ansible-playbook -i inventory/hosts.yml site.yml --tags power -K

The role manages AC idle suspend and lid policy. Display settings and battery idle settings are unchanged. Reboot explicitly when ready to verify system policy. Check mode predicts user setting drift and file changes, except dependent files in missing policy directories. No services are restarted automatically.

## Bootstrap

Use the separate [fedora-bootstrap repository](https://github.com/daves0304/fedora-bootstrap) to prepare prerequisites and clone this repository. Bootstrap does not apply roles or automatically pull updates. Obtain scripts from a trusted source and configure GitHub authentication as needed.

Synchronise an existing clean checkout with `git pull --ff-only`.


## Controller SSH key backup (development)

Run `scripts/backup_ssh_keys.py` as the controller operator, never with sudo. Create a separate controller management key if not already present (e.g. `ssh-keygen -t ed25519 -f ~/.ssh/ansible-management-ed25519 -C dave-ansible-management`). Identify Dave's actual existing key basename(s) using only filenames (`ls -1 ~/.ssh/*.pub`). Example with Dave's key named `id_ed25519` and a Mac-reachable Fedora address (substitute actual values):

    /usr/bin/python3 -I -B scripts/backup_ssh_keys.py backup --dave-key id_ed25519 --host fedora.local

Repeat `--dave-key` for additional personal key pairs; `--management-key` selects a different management key basename if needed. Both the private and matching-named `.pub` file must exist. The script prompts for a new Vault passphrase and repeats until confirmed without echo. It selects only explicitly named keys; reads them under the operator's `.ssh`, validates file ownership/modes, creates a tar archive in memory and calls the system ansible-core Vault library (internal API, covered by a round-trip fixture). It verifies decryption byte-for-byte before publishing a new owner-only encrypted archive under `~/.ssh/fedora-setup-backups/`, outside Git. It prints a Mac-side SCP one-liner and SHA-256 for comparison; it does not initiate a transfer. Verify the Fedora SSH host identity independently. Keep the Vault passphrase separately from the backup and never paste it or private-key contents into chat or Git. No plaintext archive or password file is created; process memory/swap and a compromised controller remain outside this guarantee.

To verify a copied-back vault without extracting any keys, run `/usr/bin/python3 -I -B scripts/backup_ssh_keys.py verify /path/to/ssh-keys-....tar.vault` (the copy must be owned by you, mode 0600). Confirm the same encrypted SHA-256 after transfer and exercise recovery before wiping the workstation. Full key restoration and authentication testing remain separate qualification steps; this is not an unattended restore mechanism. The management private key is never sent to a managed `ansible-local` account; only its public key is provisioned there. No secrets or vault artifacts are committed to either repository.

## Starting or recovering an AI engineering session

Copy the following block into a new AI conversation with GitHub access. See [AI entry point](AGENTS.md) and [current engineering status](STATUS.md).

```text
You are joining an existing engineering project. Treat this as a stateless session with no reliable knowledge of previous conversations.

The authoritative GitHub repositories are:
- https://github.com/daves0304/fedora-setup
- https://github.com/daves0304/fedora-bootstrap

Use the GitHub connection to establish the current repository state. Read AGENTS.md, CONVENTIONS.md, README.md, ARCHITECTURE.md, ROADMAP.md, TESTING.md and STATUS.md from the main branch of fedora-setup. Establish the current commit baseline and inspect relevant source before proposing implementation changes.

Treat repository documentation as the authoritative project context. Do not assume previous conversations are available or planned work has been implemented.

Dave determines project direction and acceptance. You are the engineering collaborator responsible for agreed implementation, documentation and commits.

Accessibility is fundamental, including the engineering workflow. Provide concise, accessible instructions and complete copyable command blocks. Avoid relying on visual navigation.

Distinguish committed, tested and accepted work. Identify missing information, inconsistencies and unresolved decisions. Report your understanding, current engineering baseline, outstanding work and recommended next action.

Do not modify either repository during initial recovery. Establish a shared understanding with Dave before resuming engineering work.
```

## Package-provider capability preflight (development)

Run `ansible-playbook -i inventory/hosts.yml package-provider.yml --check` or the same command without `--check` for read-only capability inspection in either mode. Default profile runtime checks the selected system Python, mandatory executables, observed reviewed DNF/libdnf5 and RPM versions, native bindings, an independently configured local release key and installed approved release key presence. To check specimen-generation and native transaction qualification prerequisites too, pass `-e fedora_provider_capability_profile=qualification`; yum and Python RPM signing calls are additionally required in this profile. No GUI, workstation-only software, Git or remote controller installation is required by the provider on a managed target. This does not qualify transaction behavior or authorise any package operations. It does not download packages/import keys; private temporary GPG inspection files are cleaned on normal completion. If Ansible cannot start because target system Python is absent, detect that at bootstrap before this play can execute. A missing/unsupported prerequisite blocks the selected profile with a safe summary; remediation is a separately qualified bootstrap action, not an automatic installation. No existing playbooks are changed to consume this preflight yet. The build policy remains red until legacy base migration.

## Cache-only dependency plan qualification (development)

Run `ansible-playbook -i inventory/hosts.yml package-trust-plan.yml --check` to check the candidate provider prerequisites with no repository planning or publisher acquisition. Normal execution reuses existing publisher validation (including approved remote public-key sources where configured), then resolves the absent specimen hello using only already-enabled independently validated Fedora/updates repositories and local cached metadata. No RPM acquisition, transaction test, installation, removal, upgrade, or replay is implemented. Report exact install-only package identities, repository, metadata checksum/size and publisher snapshot digest/fingerprints; verify unchanged package and key listings under the project maintenance lock and hold the native system repository read lock during solver work. Cache absence, unsupported APIs or unexpected plan actions block instead of fetching or changing policy. Metadata can be stale; a plan digest is not an RPM signature or a transaction authorization. No new production integration. If a provider failure is reported, inspect its stage and safe reason before further action.

### Exact artifact qualification (development)

Run `ansible-playbook -i inventory/hosts.yml package-trust-artifacts.yml --check` or normal mode to explicitly qualify all RPMs from a fresh cached hello dependency plan (no installation). Normal downloads only exact native plan objects under shared/native locks, validates strong metadata digests and each isolated publisher signature/empty-keyring rejection and signed NEVRA, reports evidence and removes staged files. No transaction test or run, live key import, persistent authorization or artifact export. Cache-only resolution precedes permitted package/mirror retrieval; check mode skips acquisition. Do not run package-changing base/site; legacy PKG-001 still blocks.

### Exact local native transaction test (development)

Explicit `ansible-playbook -i inventory/hosts.yml package-trust-install-test.yml --check` skips acquisition and test. Normal repeats P3 then tests the exact verified private RPM set using a fresh native local-only solver (no available repositories), requires equivalent install actions/reasons/path/SHA256, and calls only native Transaction.test with tsflags=test under a native system write lock and shared maintenance lock. The live keyring must already accept the files; no supplied additional key sources. Verify unchanged installed package/key identities and artifacts, then remove staging. No actual installation or authorization; PKG-001 remains blocked until controlled apply and legacy migration are qualified.

### Negative native transaction qualification (development)

Explicit `ansible-playbook -i inventory/hosts.yml package-trust-negative-test.yml --check` checks qualification prerequisites without generating fixtures or running transactions. Normal repeats P3/P4 and tests unsigned, unapproved-signer and tampered variants of the exact hello specimen with the genuine dependency closure, using the same native test-only interface. Requires independent RPM rejection and exact native signature error; unexpected acceptance or generic errors block. Temporary files only, no live key import, no package installation or authorization. This diagnostic uses optional specimen-generation capabilities; it is not a minimal-server runtime prerequisite.

### One-shot real specimen install qualification (development)

`ansible-playbook -i inventory/hosts.yml package-trust-install-specimen.yml --check` is read-only. Normal execution requires explicitly passing `-e specimen_approved_plan_sha256=31daea6f1eb6598a358b63f9a2c2e7359b320da363d538a91ef5d6929cd30e8a` and only permits this previously accepted Fedora 45 x86_64 two-RPM hello/info plan. Reacquire and verify exact artifacts, run positive native test and recheck plan, signatures, lock and installed state; then use native run on that same local-only resolved transaction and validate exact installed additions plus unchanged keys. This is a real installation, not check mode. Do not interrupt or automatically retry if it reports uncertain state. No reusable authorization or generic package install interface; existing build policy still blocks legacy base/site. This one-shot specimen must be absent: after success the previous absent-specimen qualifications deliberately refuse until an approved cleanup or alternate specimen is developed.

### Reusable package request preview (development)

Use `ansible-playbook -i inventory/hosts.yml package-request-preview.yml -e '{"fedora_package_request":{"schema":1,"operation":"ensure_present","packages":["hello","tree"]}}'` (or add --check for syntax/intent/capability checking only). Normal produces an exact verified native test-only preview for missing package roots and their dependencies, or a no-op for already present literal names. Existing installed package provenance is explicitly unassessed; no adoption, no upgrades/removals, no file/URL specs, no key imports, no actual install, no general authorization. Currently Fedora/updates and reviewed provider build, exact bounded artifact set; full safe diagnostics available at -v. Production apply, audit ledger and base migration remain outstanding. The versioned intent is transport-neutral for later Ansible module and interactive CLI use.

### Explicitly approved package request apply (development)

Use a fresh normal package-request-preview.yml with an explicit schema-1 intent; review its approval_sha256 (different from plan_sha256). Only to apply, use package-request-apply.yml with the same request and `-e fedora_approved_request_sha256=...` using that exact digest. Check mode skips acquisition and actual install; normal nonempty requests reverify fresh closure, package/key state, exact bytes and reasons, then only matching explicit approval may call native run on the same positively tested local transaction. Already-present requests no-op with no approval. Changes since preview cause refusal; request intent alone is not consent to new closure. Do not interrupt or automatically retry actual RPM write. Standalone development qualification only; no durable provenance receipt, interactive deployment, automatic maintenance or legacy base migration yet.

### Protected local transaction receipts (development)

Run `ansible-playbook -i inventory/hosts.yml package-trust-receipts.yml` (or --check) for read-only structural receipt inspection. On approved nonempty general apply only, the provider creates/checks root-owned private directories below /var/lib/fedora-setup/package-trust/receipts, publishes a durable no-overwrite start record before native run, and records verified or uncertain outcome afterwards. Report new receipt ID and both record statuses. Preview and no-op do not create records. Unresolved/invalid receipt evidence blocks further changing requests; inspect rather than remove files or blindly retry. Absent storage is an empty evidence store, not proof that installed packages are trusted. Earlier P6/P8 installs are not retrospectively receipted. This is local evidence, not tamper-proof against root or a completed inventory drift auditor.

`package-trust-reconcile.yml` compares current RPM identities and key state to completed receipts without changing the host. It warns about differences but does not attribute them to a specific installer or retrospectively trust the original installation. Set `ANSIBLE_NOCOWS=1` for plain, screen-reader-friendly output if cowsay is installed.

`workstation-packages.yml` previews the versioned inventory package intent (common Fedora, desktop, accessibility) without installation. `-e workstation_package_action=apply` selects the explicitly approved path; supply `fedora_approved_request_sha256` only from a reviewed fresh preview when packages are absent. `site.yml` uses this same provider before dependent configuration, not direct DNF. Check mode does not resolve/install missing packages. Run `python3 -B scripts/test_build.py` before deployment.

Experimental `accessibility-speech.yml` previews the optional Piper runtime without changing the normal workstation package profile or current speech settings. Apply is explicit and requires the same reviewed provider approval digest if absent. Voice downloads and Orca/Speech Dispatcher integration are separate work.
