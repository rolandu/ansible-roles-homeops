# Optional backup mount checks

Run from the collection root with the controller's Ansible Python interpreter:

```bash
PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest discover -s tests/backup_mount -v
ANSIBLE_LOCAL_TEMP="$PWD/.ansible-tmp/local" \
ANSIBLE_REMOTE_TEMP="$PWD/.ansible-tmp/remote" \
ANSIBLE_ROLES_PATH="$PWD/roles" \
ansible-playbook -i localhost, tests/backup_mount/validate.yml
```

The Python suite uses temporary directories under `.ansible-tmp`, real
filesystem aliases and Ansible's template engine. Package/helper fixtures
exercise FUSE3, genuine FUSE2, library-only/transitional packages, unknown
helpers, missing headers and role ordering. It neither installs packages nor
mounts. The localhost playbook includes the actual role entrypoints with
invalid inputs and requires rejection before mutation (`changed=0`). It uses
no external inventory, privilege escalation, credentials or managed host.
Expected task failures are caught and asserted by the fixture.

For a worked case, inspect
`DirectorySafety.test_active_mount_at_or_below_is_rejected_before_path_access`.
It supplies a mount-table entry and makes any filesystem inspection fail the
test; the expected outcome is a controlled active-mount rejection before
inspection. `EffectivePaths.test_restic_effective_overrides_follow_native_merge`
shows how to add a caller/target override case and assert the resulting paths.
Every test has a short expected-behavior docstring.

If a test fails, run its class/method directly with `unittest` and inspect the
assertion. Investigate template merge failures separately from package/helper
selection failures. Use synthetic paths and marker credentials; never pass a
real native configuration to the helper. Unexpected helper failures emit a
fixed diagnostic without supplied path or subprocess contents. Ansible must
be importable by the chosen Python; templates are explicitly trusted test
sources for modern Ansible's trust model.

Run these commands using the supported controller environment before rollout.
Docker scenarios exercise enablement, idempotence, package ownership/matching
Borg binding, caller-supplied packages, disable and teardown preservation.
They require Docker access and artifact/package downloads.

Actual mount/browse/read-only/unmount checks are separate, explicit opt-in:

```bash
HOMEOPS_TEST_FUSE=1 tests/scenarios/borgmatic_backup/run.sh
HOMEOPS_TEST_FUSE=1 tests/scenarios/resticprofile_backup/run.sh
# Preserve an existing FUSE2 runtime instead of selecting FUSE3:
HOMEOPS_TEST_FUSE=1 HOMEOPS_TEST_FUSE2=1 tests/scenarios/borgmatic_backup/run.sh
HOMEOPS_TEST_FUSE=1 HOMEOPS_TEST_FUSE2=1 tests/scenarios/resticprofile_backup/run.sh
```

`HOMEOPS_TEST_FUSE=1` passes `/dev/fuse`, `SYS_ADMIN` and an unconfined AppArmor
profile to the disposable container. Only enable it on a test host where this
is acceptable. It also checks refusal to reconverge an active mount and verifies
the mount remains active before explicit unmount. Imports, fixtures and the
default container run do not prove an actual mount works.
