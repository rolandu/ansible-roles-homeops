#!/usr/bin/python
"""Server-only PSK persistence. Return status, never key material.

Called by tasks/preshared_keys.yml; slurp results feed the two role templates.
The ordinary Python functions are also exercised by tests/wireguard/.
"""
import base64
import binascii
import fcntl
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

DOCUMENTATION = r'''
module: wireguard_peer_psks
short_description: Preserve and atomically create server-owned per-peer PSKs
description:
  - Internal persistence helper used by the WireGuard server role.
  - Generates keys on the managed server and returns no key material.
author:
  - rolandu
options:
  key_dir:
    description: Private server directory containing keys and managed markers.
    type: path
    required: true
  server_config:
    description: Existing server profile inspected for prior PSKs.
    type: path
    required: true
  client_dir:
    description: Existing generated client profile directory.
    type: path
    required: true
  peers:
    description: Role peer definitions with optional boolean preshared_key_enabled.
    type: list
    elements: dict
    required: true
  interface:
    description: Optional managed interface whose live PSKs must agree with persisted state.
    type: str
  generated_peer_keys:
    description: Read peer public identities from server-generated public key files.
    type: bool
    default: true
attributes:
  check_mode:
    support: full
    description: Inspect existing state and predict changes without creating files.
'''
EXAMPLES = r'''
- name: Preserve server-side preshared keys
  rolandu.homeops.wireguard_peer_psks:
    key_dir: /etc/wireguard/keys
    server_config: /etc/wireguard/wg0.conf
    client_dir: /opt/wireguard-clients
    peers: "{{ wireguard_peers }}"
'''
RETURN = r'''
restart_required:
  description: Whether an existing live interface needs its interrupted configuration restart.
  type: bool
  returned: always
changed:
  description: Whether keys, managed markers, permissions or live PSKs need reconciliation.
  type: bool
  returned: always
'''


class StateError(Exception):
    """Only fixed diagnostics and validated peer names may enter this exception."""


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise StateError("Refusing nonregular WireGuard state; recover it manually.")
    return True


def read_key(path):
    if not regular(path):
        return None
    try:
        value = path.read_text().strip()
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, UnicodeError, binascii.Error):
        raise StateError("Invalid persisted PSK; restore it from protected recovery.") from None
    if len(decoded) != 32 or not any(decoded) or base64.b64encode(decoded).decode() != value:
        raise StateError("Invalid persisted PSK; restore it from protected recovery.")
    return value


def profile_psks(path, public_key=None):
    if not regular(path):
        return []
    found, section = [], {}
    for line in path.read_text().splitlines() + ["[end]"]:
        line = line.strip()
        if line.startswith("["):
            if section.get("presharedkey") and (public_key is None or section.get("publickey") == public_key):
                found.append(section["presharedkey"])
            section = {}
        elif "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            section[key.strip().lower()] = value.strip()
    return found


def protect(path, check_mode):
    info = path.lstat()
    changed = stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != 0 or info.st_gid != 0
    if changed and not check_mode:
        os.chown(path, 0, 0)
        os.chmod(path, 0o600)
    return changed


def publish(path, value):
    """Fsync a private sibling, publish without replacement, then remove the sibling."""
    fd, temporary = tempfile.mkstemp(prefix=".psk-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(value + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)  # EEXIST is an error, never replace an existing key.
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        os.unlink(temporary)


def reconcile(key_dir, server_config, client_dir, peers, generated_peer_keys=True, check_mode=False):
    key_dir, server_config, client_dir = map(Path, (key_dir, server_config, client_dir))
    names = [peer.get("name", "") for peer in peers]
    if len(set(names)) != len(names) or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names):
        raise StateError("Peer names must be safe and unique.")
    if any(type(peer.get("preshared_key_enabled", True)) is not bool for peer in peers):
        raise StateError("preshared_key_enabled must be a boolean.")
    if key_dir.is_symlink() or (key_dir.exists() and not key_dir.is_dir()):
        raise StateError("Refusing an unsafe key directory.")
    if not key_dir.exists() and not check_mode:
        raise StateError("Create the private key directory before managing PSKs.")
    if check_mode:
        return reconcile_locked(key_dir, server_config, client_dir, peers, generated_peer_keys, True)
    lock_path = key_dir / ".preshared.lock"
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        return reconcile_locked(key_dir, server_config, client_dir, peers, generated_peer_keys, False)
    finally:
        os.close(descriptor)


def reconcile_locked(key_dir, server_config, client_dir, peers, generated_peer_keys, check_mode):
    pending = []
    # Preflight every enabled peer before creating any key or changing a profile.
    for peer in peers:
        if not peer.get("preshared_key_enabled", True):
            continue
        name = peer["name"]
        key = key_dir / ("peer_" + name + "_preshared.key")
        marker = key.with_suffix(".managed")
        value = read_key(key)
        marked = regular(marker)
        public_key = peer.get("public_key")
        public_path = key_dir / ("peer_" + name + "_public.key")
        if generated_peer_keys:
            public_key = public_path.read_text().strip() if regular(public_path) else None
        previous = profile_psks(client_dir / (name + ".conf"))
        # If identity is unavailable but the server has PSKs, attribution is ambiguous.
        previous += profile_psks(server_config, public_key)
        if value is None and (marked or previous):
            raise StateError("Missing PSK for peer " + name + "; restore protected state, do not regenerate.")
        if value is not None and any(prior != value for prior in previous):
            raise StateError("Inconsistent PSK for peer " + name + "; recover matching protected state.")
        pending.append((key, marker, value, marked))
    changed = False
    for key, marker, value, marked in pending:
        if value is None:
            changed = True
            if not check_mode:
                result = subprocess.run(["wg", "genpsk"], check=True, capture_output=True, text=True)
                # Validate before exclusive publication. stdout/stderr never leave this module.
                value = result.stdout.strip()
                try:
                    decoded = base64.b64decode(value, validate=True)
                except (ValueError, binascii.Error):
                    raise StateError("wg genpsk returned an invalid key.") from None
                if len(decoded) != 32 or not any(decoded) or base64.b64encode(decoded).decode() != value:
                    raise StateError("wg genpsk returned an invalid key.")
                publish(key, value)
        if not marked:
            changed = True
            if not check_mode:
                publish(marker, "managed")
        for path in (key, marker):
            if regular(path):
                changed = protect(path, check_mode) or changed
    return changed


def runtime_requires_restart(interface, key_dir, peers, generated_peer_keys=True):
    """Detect an interrupted handler without returning live or persisted secrets."""
    interfaces = subprocess.run(["wg", "show", "interfaces"], check=True, capture_output=True, text=True)
    if interface not in interfaces.stdout.split():
        return False  # The role will start a new interface from its rendered profile.
    result = subprocess.run(["wg", "show", interface, "preshared-keys"], check=True, capture_output=True, text=True)
    try:
        live = dict(line.split() for line in result.stdout.splitlines())
    except ValueError:
        raise StateError("Cannot inspect live WireGuard PSK state safely.") from None
    zero = base64.b64encode(bytes(32)).decode()
    live = {identity: None if value in ("(none)", zero) else value for identity, value in live.items()}
    expected = {}
    for peer in peers:
        name = peer["name"]
        if generated_peer_keys:
            public = Path(key_dir) / ("peer_" + name + "_public.key")
            if not regular(public):
                raise StateError("Missing peer public identity while inspecting live PSKs.")
            identity = public.read_text().strip()
        else:
            identity = peer["public_key"]
        expected[identity] = read_key(Path(key_dir) / ("peer_" + name + "_preshared.key")) if peer.get("preshared_key_enabled", True) else None
    return expected != live


def main():
    from ansible.module_utils.basic import AnsibleModule
    module = AnsibleModule(
        argument_spec=dict(
            key_dir=dict(type="path", required=True),
            server_config=dict(type="path", required=True),
            client_dir=dict(type="path", required=True),
            peers=dict(type="list", elements="dict", required=True),
            generated_peer_keys=dict(type="bool", default=True),
            interface=dict(type="str"),
        ), supports_check_mode=True,
    )
    try:
        settings = {key: value for key, value in module.params.items() if key != "interface"}
        changed = reconcile(**settings, check_mode=module.check_mode)
        restart_required = False
        if module.params["interface"] and not module.check_mode:
            restart_required = runtime_requires_restart(
                module.params["interface"], module.params["key_dir"], module.params["peers"], module.params["generated_peer_keys"]
            )
    except StateError as error:
        module.fail_json(msg=str(error))
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        module.fail_json(msg="Cannot safely manage WireGuard PSKs; check protected state and wg availability.")
    module.exit_json(changed=changed or restart_required, restart_required=restart_required)


if __name__ == "__main__":
    main()
