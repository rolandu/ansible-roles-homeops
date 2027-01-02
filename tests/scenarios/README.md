# Docker Scenario Tests

These scenarios run selected roles against temporary Docker containers over
real SSH. They are intentionally small and role-specific rather than one shared
inventory for every role.

Each scenario follows the same lifecycle:

1. Build an SSH target image for the scenario.
2. Start one temporary container.
3. Generate a temporary controller SSH key.
4. Install that controller public key into the container with `docker exec`.
5. Write a temporary Ansible inventory under `.ansible-tmp/`.
6. Run `converge.yml` once to apply the role.
7. Run `converge.yml` again and require `changed=0` for idempotence.
8. Run `verify.yml` to assert the final remote and controller-side state.
9. Remove the container unless `HOMEOPS_TEST_KEEP_CONTAINER=1` is set.

The temporary controller key is test harness bootstrap material. It is what lets
Ansible SSH into the container before the role under test has done anything.

The target image intentionally uses Ubuntu 22.04 rather than 24.04. The
controller-side Ansible package used by this repo can fail against Python 3.12
targets with `ansible.module_utils.six.moves` import errors; Ubuntu 22.04 keeps
the target Python at a compatible version.

The `docker_compose_project` scenario is the exception: it uses a privileged
Docker-in-Docker target based on Alpine 3.19/Python 3.11. Its Docker daemon is
isolated inside the disposable target and the host Docker socket is never
mounted.

## Scenarios

Run the SSH key generation scenario:

```bash
tests/scenarios/ssh_user_keys_generate/run.sh
```

This verifies that `ssh_user_keys_generate` creates a keypair for the current
SSH connection user and exports the public key to the controller artifact
directory.

Run the authorized key installation scenario:

```bash
tests/scenarios/ssh_user_keys_install/run.sh
```

This verifies that `ssh_user_keys_install` writes `authorized_keys` for the
current SSH connection user from both inline keys and controller-side key files.
The bootstrap controller key is included in the desired key list so Ansible can
reconnect for the idempotence and verification phases.

Run the full SSH users scenario:

```bash
tests/scenarios/ssh_users/run.sh
```

This verifies that `ssh_users` manages declared local groups before users,
creates a managed user, appends supplementary groups, writes authorized keys,
leaves unrelated groups alone, removes explicitly absent groups, and remains
idempotent.

Run the automatic security updates scenario:

```bash
tests/scenarios/automatic_updates_debian_ubuntu/run.sh
```

This verifies that `automatic_updates_debian_ubuntu` installs the native update
packages, writes security-only unattended-upgrades origins, configures reboot
and service restart behavior, logs apt-listchanges output, and remains
idempotent.

Run the OpenVPN client watchdog scenario:

```bash
tests/scenarios/openvpn_client/run.sh
```

This verifies the optional NetworkManager watchdog resources, root-only script
permissions, cron schedule, idempotence, timestamped healthy and repair logs,
suppression of raw command output, DNS and ping failure repair paths,
per-connection locking, and safe disable cleanup. Command stubs keep the
scenario local to the disposable container; it does not contact a VPN server.

Run the Docker Compose project scenario:

```bash
tests/scenarios/docker_compose_project/run.sh
```

This verifies caller-owned templates and files, idempotence, sensitive file
permissions, recreation, validation before old-definition down, renamed
service removal, data preservation, update locking and failure ordering,
disable cleanup, and non-destructive teardown against the nested Docker daemon.

Run the Resticprofile backup scenario:

```bash
tests/scenarios/resticprofile_backup/run.sh
```

This verifies the pinned Resticprofile installation, two secure target
profiles and their sequential group, cron and logrotate files, idempotence, a
local canary backup to both repositories, a targeted restore, and explicit
teardown. It also renders per-target Gatus hooks and verifies that an
unreachable Gatus endpoint does not replace the backup result. The scenario
downloads packages and release artifacts only when an operator chooses to run
it.

Run the Borgmatic backup scenario:

```bash
tests/scenarios/borgmatic_backup/run.sh
```

This verifies the virtual-environment installation, secure native Borgmatic
configuration rendering, stable command links, direct `flock`-protected cron
execution, logging, and idempotence. It validates the generic collection
command playbook, then explicitly initializes a temporary local repository,
backs up and restores a canary, checks exclusions, and proves that role
teardown leaves repository data intact. SSH is used only by the Ansible test
harness; Borg transfers data between two paths inside the disposable
container.

## WireGuard server persistence

```bash
python3 -m unittest discover -s tests/wireguard -v
tests/scenarios/wireguard_server/run.sh
```

The [role walkthrough](../../roles/wireguard_server/README.md#worked-verification-and-extension) covers the default-on/mixed-peer worked example, extension and failure investigation. This scenario uses a disposable SSH target with WireGuard service and forwarding disabled; it tests real generation/templates/exports without changing the controller VPN or claiming handshake coverage.

## Requirements

The current user must be able to access Docker. If Docker was just installed or
your user was just added to the `docker` group, log out and back in before
running these scripts.

## Optional backup repository mounts

Both backup scenarios first converge with mounting disabled, then enable it,
check an inactive root-only directory and Borg's pinned mount binding, repeat
for idempotence, exercise caller-provided OS packages, disable and teardown
while preserving the directory. `HOMEOPS_TEST_FUSE2=1` preinstalls genuine FUSE2
to exercise preservation instead of fresh FUSE3 selection.

The default SSH target has no FUSE device/capabilities. Actual mount, canary
browse, write refusal, active-mount rejection and unmount checks require
`HOMEOPS_TEST_FUSE=1`. This explicitly grants `/dev/fuse`, `SYS_ADMIN` and an
unconfined AppArmor profile to the disposable target. See the
[offline checks and worked examples](../backup_mount/README.md) for commands,
coverage and failure investigation. Without this opt-in, import and directory
checks are capability checks only.
