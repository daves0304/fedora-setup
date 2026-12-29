#!/usr/bin/env python3
"""Read-only, fail-closed static check of checked-out Ansible YAML."""
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode


ROOT = Path(__file__).resolve().parents[1]
COMMAND_MODULES = {"command", "shell", "raw", "script"}


def scalars(node, active=None):
    """Walk YAML values (including aliases) without constructing custom tags."""
    active = set() if active is None else active
    if id(node) in active:
        raise ValueError("recursive YAML alias")
    active.add(id(node))
    try:
        if isinstance(node, ScalarNode):
            yield node.value
        elif isinstance(node, MappingNode):
            for key, value in node.value:
                yield from scalars(key, active)
                yield from scalars(value, active)
        elif isinstance(node, SequenceNode):
            for value in node.value:
                yield from scalars(value, active)
    finally:
        active.remove(id(node))


def short_name(name):
    return name.rsplit(".", 1)[-1]


def inspect_yaml(path, source, policy):
    """Return line-numbered findings for direct module and command invocations."""
    allowed = any(path.startswith(root) for root in policy["approved_role_roots"])
    restricted = set(policy["restricted_modules"])
    executables = "|".join(re.escape(x) for x in policy["restricted_executables"])
    # Match whole command tokens, including paths, quoted argv and shell strings.
    # Do not match names such as dnf5-offline-transaction.service.
    binary = re.compile(r"(?<![\w.-])(?:" + executables + r")(?![\w.-])")
    findings = set()

    def record(node, description):
        if not allowed:
            findings.add((node.start_mark.line + 1, description))

    def check_action(module, node, arguments):
        short = short_name(module)
        if short in restricted:
            record(node, "restricted module " + module)
        elif short in COMMAND_MODULES:
            for value in arguments:
                match = binary.search(value)
                if match:
                    record(node, "restricted command " + match.group())
                    break

    def walk(node, active, ancestry=()):
        if id(node) in active:
            raise ValueError("recursive YAML alias")
        active.add(id(node))
        try:
            if isinstance(node, MappingNode):
                task_args = [value for key, value in node.value
                             if isinstance(key, ScalarNode) and key.value == "args"]
                extra = [part for value in task_args for part in scalars(value)]
                for key, value in node.value:
                    if isinstance(key, ScalarNode):
                        name = key.value
                        if name in {"action", "local_action"}:
                            if isinstance(value, ScalarNode):
                                pieces = value.value.split(None, 1)
                                if pieces:
                                    check_action(pieces[0], key, pieces[1:] + extra)
                            elif isinstance(value, MappingNode):
                                for field, module in value.value:
                                    if (isinstance(field, ScalarNode)
                                            and field.value in {"module", "__ansible_module__"}
                                            and isinstance(module, ScalarNode)):
                                        check_action(module.value, key, [*scalars(value), *extra])
                        else:
                            # A narrow data-only exception: the reviewed DNF ABI version
                            # list is not an Ansible action. Anything outside this exact
                            # inventory location and shape remains subject to PKG-001.
                            abi_version_data = (
                                path == "inventory/group_vars/fedora.yml"
                                and len(ancestry) == 2
                                and ancestry[0] == "fedora_provider_reviewed_versions"
                                and re.fullmatch(r"[0-9]+", ancestry[1])
                                and name == "dnf"
                                and isinstance(value, SequenceNode)
                                and bool(value.value)
                                and all(isinstance(item, ScalarNode)
                                        and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", item.value)
                                        for item in value.value)
                            )
                            if not abi_version_data:
                                check_action(name, key, [*scalars(value), *extra] if short_name(name) in COMMAND_MODULES else ())
                    walk(value, active, ancestry + (key.value if isinstance(key, ScalarNode) else "",))
            elif isinstance(node, SequenceNode):
                for child in node.value:
                    walk(child, active, ancestry + ("[]",))
        finally:
            active.remove(id(node))

    for document in yaml.compose_all(source, Loader=yaml.SafeLoader):
        if document is not None:
            walk(document, set())
    return sorted(findings)


def main():
    try:
        policy = json.loads((ROOT / "policy/package_operations.json").read_text())
        paths = subprocess.check_output(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
        ).decode().split("\0")
        failures = 0
        count = 0
        for path in sorted(set(paths)):
            if not path.endswith((".yml", ".yaml")):
                continue
            # Inventory/variable YAML is scanned too; literal values alone are not actions.
            target = ROOT / path
            if target.is_symlink() or not target.is_file():
                raise ValueError(f"missing or symlinked YAML: {path}")
            count += 1
            for line, message in inspect_yaml(path, target.read_text(), policy):
                print(f"{policy['rule_id']} {path}:{line}: {message}", file=sys.stderr)
                failures += 1
        if not count:
            raise ValueError("no YAML files discovered")
        if failures:
            print(f"FAIL: build policy: {failures} violation(s); {count} YAML files scanned.",
                  file=sys.stderr)
            return 1
        print(f"PASS: build policy; {count} YAML files scanned.")
        return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        print(f"FAIL: build policy could not complete: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
