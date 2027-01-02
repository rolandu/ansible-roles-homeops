# borgmatic_backup

Install inventory-selected Borg and Borgmatic versions in a dedicated Python
virtual environment, render one native Borgmatic configuration mapping, and
optionally schedule Borgmatic through `/etc/cron.d`.

This role is intentionally narrow. It does not model Borgmatic's configuration
schema. Sources, repositories, retention, hooks, database dumps, monitoring,
and other Borgmatic features belong directly in `borgmatic_backup_config`.

The role runs with administrative privileges and backups run as root. Use
`become: true` in the caller playbook.

## Boundaries

The role does not:

- manage SSH keys, SSH configuration, or known-host entries;
- provision backup storage accounts or servers;
- initialize, migrate, or delete repositories;
- execute a backup during convergence;
- calculate fleet schedule slots;
- install another operational wrapper around Borgmatic.

Use `rolandu.homeops.ssh_root_client` separately for root's outbound SSH
identity and trusted server configuration. Provision and initialize backup
repositories manually.

## Configuration

`borgmatic_backup_config` is required and must be a non-empty mapping. It is
serialized directly with `to_nice_yaml` into the managed configuration file:

```yaml
borgmatic_backup_config:
  repositories:
    - path: ssh://backup/./borg
      label: offsite
  source_directories:
    - /srv
    - /etc
    - /var
    - /home
    - /root
  exclude_patterns:
    - /var/log
    - /var/cache
    - /var/tmp
    - /var/lib/docker
    - /var/lib/containerd
    - /var/lib/containers
  encryption_passphrase: "{{ vault_borgmatic_passphrase }}"
  compression: auto,zstd
  keep_daily: 7
  keep_weekly: 4
  keep_monthly: 12
  keep_yearly: 3
  checks:
    - name: repository
      frequency: 1 month
    - name: archives
      frequency: 1 month
```

Multiple repositories use Borgmatic's native repository list and are processed
according to Borgmatic's behavior. Give repositories labels so operators can
select one through `--repository`.

Repository entries should use Borgmatic's native mapping form, for example
`{path: ssh://backup/./borg, label: offsite}`. The role does not normalize
shorthand repository strings; callers should pass the exact structure they
want written to Borgmatic's configuration.

The role only validates that the top-level value is a non-empty mapping.
Borgmatic remains the source of truth for its supported keys and semantics.
This allows new Borgmatic features, including native hooks and monitoring
integrations, without changing the role.

The configuration may contain secrets. Keep them in Ansible Vault. The render
task suppresses output and diffs, the configuration directory is mode `'0700'`,
and the configuration file is mode `'0600'`.

## Variables

### Installation

- `borgmatic_backup_borg_version`: exact Borg version installed from PyPI.
- `borgmatic_backup_borgmatic_version`: exact Borgmatic version installed from
  PyPI.
- `borgmatic_backup_python`: Python used to create the virtual environment.
- `borgmatic_backup_install_root`: installation root below `app_root_dir`.
- `borgmatic_backup_venv_path`: managed Python virtual environment; defaults
  to the installation root for compatibility with existing installations.
- `borgmatic_backup_install_packages`: install target distribution
  prerequisites when `true`.
- `borgmatic_backup_packages`: overrideable Debian/Ubuntu prerequisite list.
- `borgmatic_backup_borg_path`: stable Borg symlink.
- `borgmatic_backup_borgmatic_path`: stable Borgmatic symlink.

### Configuration and logging

- `borgmatic_backup_config`: required native Borgmatic mapping.
- `borgmatic_backup_config_dir`: protected configuration directory.
- `borgmatic_backup_config_path`: managed YAML file immediately below the
  configuration directory.
- `borgmatic_backup_lock_file`: host-wide cron lock file.
- `borgmatic_backup_log_file`: dedicated scheduled-run log.
- `borgmatic_backup_log_mode`: log mode, default `'0640'`.
- `borgmatic_backup_logrotate_file`: managed logrotate policy.

### Scheduling

- `borgmatic_backup_schedule_enabled`: install the cron entry when `true`;
  defaults to `false`.
- `borgmatic_backup_cron_file`: managed file below `/etc/cron.d`.
- `borgmatic_backup_cron`: `minute`, `hour`, `day`, `month`, and `weekday`.
- `borgmatic_backup_run_arguments`: list of Borgmatic action arguments for the
  scheduled invocation. An empty list runs Borgmatic's configured default action
  sequence.

Cron invokes the managed Borgmatic binary directly, prefixed by `flock -n`.
Action arguments are placed before the managed `--config` flag to avoid
ambiguous parsing on Borgmatic versions where `--config` can consume multiple
values. Concurrent scheduled invocations fail instead of overlapping. Output is
appended to the dedicated log and managed by logrotate.

### Teardown

- `borgmatic_backup_teardown`: remove role-managed local state when `true`.

Teardown removes the virtual environment, stable command links, configuration,
cron, logrotate policy, and local log. It does not uninstall distribution
packages, invoke Borg/Borgmatic, or modify any referenced local or remote
repository.

## Example

```yaml
---
- name: Configure Borgmatic backups
  hosts: backup_hosts
  gather_facts: true
  become: true

  roles:
    - role: rolandu.homeops.borgmatic_backup
      vars:
        borgmatic_backup_config:
          repositories:
            - path: ssh://backup/./borg
              label: offsite
          source_directories:
            - /srv
            - /etc
          encryption_passphrase: "{{ vault_borgmatic_passphrase }}"
        borgmatic_backup_schedule_enabled: false
```

## Operator commands from the controller

This role does not ship an operational wrapper for Borgmatic commands. Use a
normal Ansible ad-hoc command from the caller repository, or a caller-local
script that wraps the same pattern:

```bash
ansible server01 \
  -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic config validate --config /etc/borgmatic/config.yaml' \
  -b
```

Run these commands against one host at a time unless you intentionally want to
operate on multiple repositories/hosts. The command module runs the binary
directly; shell operators such as pipes, redirects, globbing, and environment
assignment are not interpreted.

Additional examples:

```bash
# Initialize one manually provisioned repository.
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic repo-create --encryption repokey-blake2 --repository offsite --config /etc/borgmatic/config.yaml' \
  -b

# Dry-run creation, then create an archive.
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic --dry-run create --repository offsite --config /etc/borgmatic/config.yaml' \
  -b
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic create --repository offsite --stats --config /etc/borgmatic/config.yaml' \
  -b

# Inspect and check the repository.
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic repo-list --repository offsite --config /etc/borgmatic/config.yaml' \
  -b
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic check --repository offsite --config /etc/borgmatic/config.yaml' \
  -b

# Restore the latest archive into an existing destination.
ansible server01 -m ansible.builtin.command \
  -a '/usr/local/bin/borgmatic extract --repository offsite --archive latest --destination /tmp/borg-restore --config /etc/borgmatic/config.yaml' \
  -b
```

Consult the help for the installed Borgmatic version before running destructive
or repository-modifying actions. Do not put secrets in command arguments; use
the protected configuration or Borgmatic credential commands.

## Optional manual repository mounting

```yaml
borgmatic_backup_mount_enabled: false
borgmatic_backup_mount_dir: /mnt/borgmatic
```

The flag must be a YAML boolean. With it disabled, the role adds no mount
packages, probes or directory changes. Enabling it provisions capability and
an empty root-owned directory with mode `'0700'`; convergence never mounts,
initializes or checks repository availability.

Both backup roles choose the same distribution runtime automatically:
installed FUSE3 wins; a genuine FUSE2 runtime is preserved; otherwise FUSE3
is installed. Installed package versions, helper ownership and helper versions
must agree. `libfuse2` alone and a transitional package named `fuse` do not
prove a FUSE2 runtime. Unknown or inconsistent helpers fail for operator repair.
APT uses `force_apt_get` and refuses package removals; there is no fallback to
another stack after installation errors. The roles do not create custom helper
symlinks or change `fuse.conf`. Distribution FUSE3 supplies the `fusermount` compatibility command.

The directory must be a normalized absolute non-root path. Existing symlinks
(including parents), non-directories, nonempty directories and active mounts
at or below it are rejected before mount package changes. It must not overlap
sources, local repositories or role-owned paths in either direction; existing
source/repository aliases are resolved. Protected paths must use normalized
absolute spellings, and dangling aliases are rejected. Remote repository locations are not
local paths. Uncheckable dynamic or relative paths fail with mounting enabled.
Choose a dedicated path outside every source tree; exclusions do not waive
this rule. The probe receives only paths, never the secret-bearing native
configuration.

Disabling the flag or running teardown preserves the directory and installed
packages and never unmounts. Mounts are manual sessions, not services, boot
mounts or cron jobs. Unmount before backup maintenance (especially prune or
compact), changing versions, reconverging with mounting enabled, or teardown.
Keep credentials in the protected configuration and secret files, not command
arguments. Inspect the installed command's help for version-specific flags.

Archived absolute symlinks can lead out of the mount to the live host; inspect
symlink targets before following them or copying their contents. See the
[worked checks and extension guide](../../tests/backup_mount/README.md).

Borg additionally installs `pkg-config` and the selected headers:
`libfuse3-dev` with `borgbackup[pyfuse3]`, or `libfuse-dev` with
`borgbackup[llfuse]`. The Borg version pin and managed virtual environment are
unchanged. With `borgmatic_backup_install_packages: false`, provide the
selected runtime, matching headers and existing build prerequisites yourself;
the role still manages the pinned Python packages and mount binding. The OS,
Python and binding must support that pin: installation failure requires fixing
prerequisites or selecting a separately tested version, never an automatic
version change. The target probe requires Python 3.8 or newer.

Enabled safety validation rejects `patterns` and `patterns_from`, which can
introduce additional source roots, and ambiguous `file://` repository syntax.
Use literal absolute `source_directories` and absolute local repository paths;
normal exclusion patterns remain supported.

Run the native [mount/unmount workflow](https://torsion.org/borgmatic/how-to/extract-a-backup/#mount-a-filesystem)
on the backup host as root, selecting a configured repository label:

```bash
sudo /usr/local/bin/borgmatic mount --repository offsite --archive latest \
  --mount-point /mnt/borgmatic --config /etc/borgmatic/config.yaml
sudo ls /mnt/borgmatic
# Browse/copy the required files from the read-only archive.
sudo /usr/local/bin/borgmatic umount --mount-point /mnt/borgmatic \
  --config /etc/borgmatic/config.yaml
```

Borg normally daemonizes the mount; it can remain mounted after the command
returns. Always issue the explicit unmount when finished.

## Independent recovery material

After initialization, use a separate caller-owned export workflow for each
independently initialized repository, even when repositories share a passphrase.
For Borg 1.x, [native `borg key export`](https://borgbackup.readthedocs.io/en/1.4.4/usage/key.html#borg-key-export)
preserves the key's passphrase encryption; recovery also needs the passphrase
used when that copy was exported. Use the existing protected Borgmatic
configuration through its [arbitrary Borg command interface](https://torsion.org/borgmatic/how-to/run-arbitrary-borg-commands/),
select one repository, and export to a file rather than task output. A
caller-owned `ansible.builtin.fetch` task can retrieve that file without
printing its contents. This role does not export recovery material or require
repository availability during convergence.

Record the repository ID, location, and export date alongside each copy. Use
mode `'0700'` for recovery directories and `'0600'` for files on both the source
host and controller; suppress secret-bearing task logs and diffs. Retain the
export independently of the source host, controller, and repository it unlocks.
Keep its passphrase separately in Ansible Vault, with Vault recovery access
available after those systems are lost.

Refresh retained exports after passphrase or key changes. Retired exports can
still unlock the same repository with their old passphrases: a
[passphrase change](https://borgbackup.readthedocs.io/en/1.4.4/usage/key.html#borg-key-change-passphrase)
does not replace the underlying repository key. Recovery material does not
contain backup data; retain and test the repository backups separately.

## Upgrade process

Borg and Borgmatic version defaults live in `defaults/main.yml`. Inventory may
override either value per host. To stage an upgrade:

1. Override both values as needed on one test host.
2. Apply the role with scheduling disabled.
3. Validate the configuration through the collection command playbook.
4. Run a real backup, repository check, archive listing, and canary restore.
5. Promote the tested values to group inventory or update the role defaults.
6. Remove the temporary host override and continue the rollout.

Configuration deployment or command success alone does not prove a usable
backup. Do not enable scheduling until the repository has been initialized, a
backup has completed, and known canary data has been restored and compared.
