# resticprofile_backup

Install a pinned [Resticprofile](https://creativeprojects.github.io/resticprofile/)
binary, install Restic from the target distribution, render one root-owned
configuration with one profile per backup target, and optionally schedule the
profiles as a sequential group through `/etc/cron.d`.

The role deliberately does not create or initialize remote repositories. Set
up the remote target, credentials, and SSH host-key trust separately, deploy
this role with scheduling disabled, initialize and test the repository, and
only then enable cron.

**This is an administrative role and assumes privileged execution
(`become: true`) works on the target.**

## Supported targets

- Debian and Ubuntu
- `x86_64`, `aarch64`, and `armv7l`

Resticprofile is downloaded from its official release using the no-self-update
build. The archive SHA-256 digest is pinned in role defaults. Restic, cron,
`flock`, and logrotate come from distribution packages.

## Backup targets

Every `resticprofile_targets` item requires a unique `name`, `repository`, and
`password`. A target can also provide its own
`environment`, `extra_config`, `gatus_endpoint_key`, and `gatus_token`:

```yaml
resticprofile_targets:
  - name: primary
    repository: sftp:backup-a@example.net:/repositories/server01
    password: "{{ vault_restic_primary_password }}"
    environment:
      RESTIC_CACHE_DIR: /var/cache/restic-primary
  - name: secondary
    repository: s3:s3.example.net/restic/server01
    password: "{{ vault_restic_secondary_password }}"
    environment:
      AWS_ACCESS_KEY_ID: "{{ vault_restic_s3_access_key }}"
      AWS_SECRET_ACCESS_KEY: "{{ vault_restic_s3_secret_key }}"
```

Each target gets a separate root-only password file and, when needed, a
separate root-only environment file. The cron wrapper invokes
`resticprofile_group_name` (default `all`), which runs the target profiles in
the configured order. They do not run concurrently.
`resticprofile_group_continue_on_error` defaults to `true`, so an unavailable
target does not prevent the remaining targets from being attempted; the group
command still exposes the failure.

Store all passwords and backend credentials in Ansible Vault.

## Backup policy

- `resticprofile_sources` defaults to `/srv`, `/etc`, `/var`, `/home`, and
  `/root`.
- `resticprofile_excludes` omits logs, caches, temporary files, and container
  runtime storage under `/var/lib`. `/srv/docker-data` remains included.
- `resticprofile_one_file_system` defaults to `false`, so explicitly listed
  sources include mounted filesystems below them.
- `resticprofile_tags` defaults to the inventory hostname.
- `resticprofile_retention` defaults to 7 daily, 4 weekly, 12 monthly, and 3
  yearly snapshots. Retention and pruning run after a successful backup.
- `resticprofile_extra_config` is recursively merged into every profile.
  A target's `extra_config` is applied afterward. Lists are appended.

File-level backups of active database files are not automatically
application-consistent. Add suitable dump/snapshot hooks before relying on the
backup for PostgreSQL, MariaDB/MySQL, or similar services.

## Scheduling

`resticprofile_schedule_enabled` defaults to `false`. When enabled,
`resticprofile_backup_cron` supplies the five cron time fields:

```yaml
resticprofile_schedule_enabled: true
resticprofile_backup_cron:
  minute: "30"
  hour: "12"
  day: "*"
  month: "*"
  weekday: "*"
```

An optional independent check schedule is controlled by
`resticprofile_check_schedule_enabled` and `resticprofile_check_cron`.

Cron calls a role-managed wrapper protected by `flock`. Concurrent invocations
fail instead of overlapping. Output is appended to
`/var/log/resticprofile-backup.log`, which has a managed logrotate policy.

## Gatus notifications

Set `resticprofile_gatus_enabled: true` and provide:

- `resticprofile_gatus_url`: Gatus base URL, for example
  `https://status.example.net`.
- `resticprofile_gatus_endpoint_key`: default external endpoint key.
- `resticprofile_gatus_token`: default bearer token; keep it in Ansible Vault.

Each target may override the endpoint key and token. Every target must have
effective values from either its overrides or the defaults. The role adds
Resticprofile's native `send-after` and `send-after-fail` HTTP hooks to the
backup command. A successful target backup reports `success=true`; a failed
one reports `success=false` with a fixed, non-sensitive failure summary.
Detailed errors remain in the protected backup log. Notifications are per
target, so one sequential group run can update several Gatus endpoints. See
the [Resticprofile HTTP hook
reference](https://creativeprojects.github.io/resticprofile/configuration/http_hooks/).

Resticprofile logs notification-delivery failures but does not change the
backup command's exit status for them. Monitor network reachability to Gatus
separately if notification delivery itself is critical.

## Installation and paths

- `resticprofile_version`: pinned Resticprofile release; read the current value
  from `defaults/main.yml`.
- `resticprofile_architecture_map` and `resticprofile_checksums`: release asset
  mappings and SHA-256 digests.
- `resticprofile_install_packages`: install distribution dependencies,
  default `true`.
- `resticprofile_packages`: package list.
- `resticprofile_install_root`: release and runner root, default
  `/opt/resticprofile`.
- `resticprofile_binary_path`: default `/usr/local/bin/resticprofile`.
- `resticprofile_config_dir`: default `/etc/resticprofile`.
- `resticprofile_config_path`: default `/etc/resticprofile/profiles.yaml`.
- Password and environment files are generated in
  `resticprofile_config_dir` with target-name suffixes.
- `resticprofile_log_file`: default `/var/log/resticprofile-backup.log`.
- `resticprofile_log_mode`: default `'0640'`.

All configuration, password, and environment files are owned by root and use
mode `'0600'`. Secret-bearing tasks suppress logging and diffs.

## Independent recovery material

After initialization, use a separate caller-owned workflow to preserve each
repository's original stored `config` and every `keys/<original-storage-id>`
file byte-for-byte, retaining their original names. For local or SFTP
repositories, copy those files directly with the corresponding filesystem or
SFTP tooling; other backends need their own verified object-copy workflow.
See Restic's [repository format](https://restic.readthedocs.io/en/stable/100_references.html#repository-format)
and [key format](https://restic.readthedocs.io/en/stable/100_references.html#keys-encryption-and-mac).
Multiple password-protected key objects may unlock the same repository master
key. `restic cat config` produces decoded JSON, and `restic cat masterkey`
exposes plaintext secrets; neither preserves the original encrypted recovery
metadata. This role does not export that metadata or require repository
availability during convergence.

Record the repository ID, location, and copy date alongside each retained set.
Use mode `'0700'` for recovery directories and `'0600'` for files, and suppress
secret-bearing task logs and diffs. Retain copies independently of the source
host, controller, and repository they unlock. Keep the corresponding passwords
separately in Ansible Vault, with Vault recovery access available after those
systems are lost.

Refresh the retained set after password or key changes. Retired key copies
remain usable with their old passwords to unlock the same master key, even
after removal from the live repository. Recovery metadata does not contain
backup data; retain and test the repository backups separately.

## Updating Resticprofile

The release and its integrity pins live together in `defaults/main.yml`:

- `resticprofile_version` selects the release.
- `resticprofile_checksums` pins the release asset for each supported
  architecture.

To upgrade, change the release, replace every architecture checksum with the
SHA-256 value for the matching new release asset, and run the role's static
validation and Docker scenario. Never carry checksums forward from an older
release. Roll the result out to one host with scheduling disabled and verify a
backup and canary restore before wider deployment.

## Teardown

Set `resticprofile_teardown: true` to remove the downloaded Resticprofile
binary, configuration, wrapper, cron, logrotate policy, cache, and local log.
The role does not uninstall distribution packages or modify/delete the remote
repository.

## Example

```yaml
---
- name: Configure secondary Restic backup
  hosts: backup_hosts
  become: true
  roles:
    - role: rolandu.homeops.resticprofile_backup
      vars:
        resticprofile_targets:
          - name: offsite
            repository: >-
              sftp:backup@example.net:/repositories/server01
            password: "{{ vault_resticprofile_password }}"
            environment:
              RESTIC_CACHE_DIR: /var/cache/restic
        resticprofile_schedule_enabled: false
```

## Manual workflow

Commands use the role-managed wrapper so configuration, credentials, locking,
and profile selection stay consistent. Without `--profile`, the wrapper runs
the configured group and therefore applies the command to every target.

Dry-run the backup command:

```bash
sudo /opt/resticprofile/bin/run-resticprofile backup --dry-run
```

Initialize a repository after manually provisioning the target:

```bash
sudo /opt/resticprofile/bin/run-resticprofile --profile offsite init
```

Run and inspect backups:

```bash
sudo /opt/resticprofile/bin/run-resticprofile backup
sudo /opt/resticprofile/bin/run-resticprofile snapshots
sudo /opt/resticprofile/bin/run-resticprofile check
```

Select one target when listing or restoring a particular repository:

```bash
sudo /opt/resticprofile/bin/run-resticprofile --profile offsite snapshots
sudo mkdir -p /tmp/restic-restore
sudo /opt/resticprofile/bin/run-resticprofile --profile offsite restore latest \
  --target /tmp/restic-restore
```

Do not enable scheduling until a real backup and restore have both succeeded.

## Optional manual repository mounting

```yaml
resticprofile_mount_enabled: false
resticprofile_mount_dir: /mnt/resticprofile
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

With `resticprofile_install_packages: false`, provide the selected runtime
and existing Restic prerequisites yourself. Mount support does not change the
Resticprofile version/checksums, Restic distribution package, profile merging,
credentials or schedules. The target probe requires Python 3.8 or newer.

The probe checks each effective profile after caller-wide and target-specific
`extra_config` overrides, including appended backup sources and overridden
repositories. Literal absolute sources and local repositories (including
`local:/absolute/path`) are supported. Indirect sources such as `files-from`,
stdin, inherited profiles and `repository-file` are uncheckable and rejected
when mounting is enabled.

Use the native [Resticprofile command](https://creativeprojects.github.io/resticprofile/usage/)
on the backup host as root. The scheduled wrapper deliberately rejects
`mount`; it retains its short-lived locked command interface. Select one
configured profile, for example `local`, rather than the sequential group:

```bash
sudo /usr/local/bin/resticprofile -c /etc/resticprofile/profiles.yaml \
  -n local mount /mnt/resticprofile
# Keep that foreground process running. In another terminal:
sudo ls /mnt/resticprofile/snapshots
# Browse/copy the required files from the read-only snapshots.
sudo fusermount -u /mnt/resticprofile
```

Restic keeps the mount in the foreground. Ctrl-C in that terminal also ends
the session; confirm it is unmounted before maintenance. Direct invocation
does not hold the role wrapper's scheduling lock for the mount's lifetime.
