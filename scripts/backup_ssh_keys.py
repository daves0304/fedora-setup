#!/usr/bin/python3
"""Create and verify a controller-only Ansible Vault SSH key backup."""
import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import io
import os
from pathlib import Path
import pwd
import re
import resource
import secrets
import shlex
import stat
import sys
import tarfile
import tempfile
import warnings

VAULT_ID = "controller-key-backup"
MANAGEMENT_KEY = "ansible-management-ed25519"
KEY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
HOST_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
MAX_KEY_BYTES = 128 * 1024
MAX_BACKUP_BYTES = 16 * 1024 * 1024


def key_name(value):
    if not KEY_NAME.fullmatch(value) or value.endswith(".pub"):
        raise ValueError("select a private key basename under ~/.ssh, without .pub")
    return value


def require_private_dir(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError(f"directory must be owned by the current user with mode 0700: {path}")


def read_owned_file(path, private=True, limit=MAX_KEY_BYTES):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        mode = stat.S_IMODE(info.st_mode)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or mode & (0o077 if private else 0o022)
                or info.st_size > limit):
            raise ValueError(f"unsafe ownership, permissions, type or size: {path.name}")
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError(f"invalid file size: {path.name}")
    return data


def collect_keys(ssh_dir, names):
    require_private_dir(ssh_dir)
    if len(names) < 2 or len(names) > 16 or len(set(names)) != len(names):
        raise ValueError("select distinct Dave and management keys (2–16 key pairs)")
    result = {}
    for name in names:
        key_name(name)
        private = read_owned_file(ssh_dir / name)
        public = read_owned_file(ssh_dir / (name + ".pub"), private=False)
        # Avoid accidentally backing up unrelated arbitrary files.
        if not re.match(rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----\r?\n", private):
            raise ValueError(f"not a supported private key file: {name}")
        fields = public.strip().split(None, 2)
        if (len(fields) < 2 or not fields[0].startswith((b"ssh-", b"ecdsa-", b"sk-"))
                or len(public.splitlines()) != 1):
            raise ValueError(f"not an SSH public key file: {name}.pub")
        result[name] = private
        result[name + ".pub"] = public
    return result


def archive_keys(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o644 if name.endswith(".pub") else 0o600
            archive.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


def inspect_archive(plaintext):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(plaintext), mode="r:") as archive:
        for member in archive:
            name = member.name
            base = name[:-4] if name.endswith(".pub") else name
            key_name(base)
            expected_mode = 0o644 if name.endswith(".pub") else 0o600
            if (name in files or not member.isfile() or member.mode != expected_mode
                    or not 0 < member.size <= MAX_KEY_BYTES or len(files) >= 32):
                raise ValueError("unexpected or unsafe archive member")
            stream = archive.extractfile(member)
            files[name] = stream.read()
    if not files or any((name[:-4] if name.endswith(".pub") else name + ".pub")
                        not in files for name in files):
        raise ValueError("backup does not contain complete key pairs")
    return files


def ask_password(confirm, prompt=getpass.getpass):
    with warnings.catch_warnings():
        # Refuse getpass fallback that could echo the password.
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            first = prompt("Vault passphrase (hidden): ")
            if not first or first != first.strip():
                print("Use a non-empty passphrase without outer whitespace.", file=sys.stderr)
                continue
            if not confirm:
                return first.encode("utf-8")
            second = prompt("Repeat Vault passphrase (hidden): ")
            if first == second:
                return first.encode("utf-8")
            print("Passphrases do not match; try again.", file=sys.stderr)


def vault_engine(password):
    # Use the installed ansible-core Vault implementation, not custom crypto.
    # Keep plaintext archive and password in memory, not in command arguments,
    # environment variables, or temporary plaintext files.
    try:
        from ansible.parsing.vault import VaultLib, VaultSecret
    except ImportError as exc:
        raise ValueError("system Python cannot import ansible-core Vault; stop and investigate") from exc
    secret = VaultSecret(password)
    return VaultLib([(VAULT_ID, secret)]), secret


def encrypt_backup(plaintext, password):
    engine, secret = vault_engine(password)
    try:
        ciphertext = engine.encrypt(plaintext, secret=secret, vault_id=VAULT_ID)
        if not ciphertext.startswith(b"$ANSIBLE_VAULT;") or engine.decrypt(ciphertext) != plaintext:
            raise ValueError("Vault round-trip did not match")
    except Exception as exc:
        raise ValueError("Vault encryption or round-trip verification failed; no backup published") from exc
    return ciphertext


def decrypt_backup(ciphertext, password):
    engine, _ = vault_engine(password)
    try:
        if not ciphertext.startswith(b"$ANSIBLE_VAULT;"):
            raise ValueError("not a Vault file")
        return engine.decrypt(ciphertext)
    except Exception as exc:
        raise ValueError("Vault verification failed; check passphrase and file integrity") from exc


def publish(directory, name, ciphertext):
    require_private_dir(directory)
    destination = directory / name
    fd, temporary = tempfile.mkstemp(prefix=".pending-vault-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(ciphertext)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish without replacing a previous backup.
        os.link(temporary, destination)
        os.unlink(temporary)
        dir_fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return destination


def mac_command(user, host, source):
    if not HOST_NAME.fullmatch(host) or not KEY_NAME.fullmatch(user):
        raise ValueError("supply a Mac-reachable Fedora hostname or IPv4 address")
    remote = shlex.quote(f"{user}@{host}:{source}")
    target_dir = '"$HOME/.ssh/fedora-setup-backups"'
    target = f'"$HOME/.ssh/fedora-setup-backups/{source.name}"'
    return (f"mkdir -p {target_dir} && chmod 700 {target_dir} && "
            f"test ! -e {target} && test ! -L {target} && "
            f"(umask 077; scp {remote} {target}) && chmod 600 {target} && "
            f"shasum -a 256 {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    backup = sub.add_parser("backup", help="select and encrypt controller key pairs")
    backup.add_argument("--dave-key", action="append", required=True,
                        help="Dave's private key basename under ~/.ssh; repeat for additional keys")
    backup.add_argument("--management-key", default=MANAGEMENT_KEY,
                        help="controller management private key basename under ~/.ssh")
    backup.add_argument("--host", required=True, help="Fedora hostname or IPv4 reachable from Mac")
    verify = sub.add_parser("verify", help="decrypt in memory and validate archive without extracting")
    verify.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        if os.getuid() == 0 or os.getuid() != os.geteuid():
            raise ValueError("run as the controller operator, without sudo")
        if not sys.stdin.isatty():
            raise ValueError("run interactively in a terminal for hidden passphrase prompts")
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        identity = pwd.getpwuid(os.getuid())
        ssh_dir = Path(identity.pw_dir) / ".ssh"
        if args.action == "backup":
            if not HOST_NAME.fullmatch(args.host):
                raise ValueError("supply a Mac-reachable Fedora hostname or IPv4 address")
            files = collect_keys(ssh_dir, [*args.dave_key, args.management_key])
            print("Selected key files:", ", ".join(sorted(files)))
            plaintext = archive_keys(files)
            if inspect_archive(plaintext) != files:
                raise ValueError("archive verification failed")
            password = ask_password(confirm=True)
            ciphertext = encrypt_backup(plaintext, password)
            if len(ciphertext) > MAX_BACKUP_BYTES:
                raise ValueError("encrypted backup exceeds size limit")
            directory = ssh_dir / "fedora-setup-backups"
            directory.mkdir(mode=0o700, exist_ok=True)
            name = ("ssh-keys-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    + "-" + secrets.token_hex(4) + ".tar.vault")
            destination = publish(directory, name, ciphertext)
            print("PASS: encrypted backup round-trip verified; mode 0600.")
            print(f"Vault: {destination}")
            print(f"SHA256: {hashlib.sha256(ciphertext).hexdigest()}")
            print("Run this one-liner on your Mac (verify SSH host identity and compare SHA256):")
            print(mac_command(identity.pw_name, args.host, destination))
        else:
            ciphertext = read_owned_file(args.file.expanduser(), limit=MAX_BACKUP_BYTES)
            files = inspect_archive(decrypt_backup(ciphertext, ask_password(confirm=False)))
            print("PASS: decrypted backup contains complete key pairs; no files extracted.")
            print("Files:", ", ".join(sorted(files)))
            print(f"SHA256: {hashlib.sha256(ciphertext).hexdigest()}")
        return 0
    except (KeyboardInterrupt, EOFError):
        print("Cancelled; no plaintext backup written.", file=sys.stderr)
        return 130
    except (OSError, ValueError, tarfile.TarError, getpass.GetPassWarning) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
