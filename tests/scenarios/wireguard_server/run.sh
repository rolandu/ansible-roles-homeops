#!/usr/bin/env bash
set -euo pipefail

scenario_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "${scenario_dir}/../../.." && pwd)"
work_dir="${repo_root}/.ansible-tmp/scenarios/wireguard_server"
image_name="homeops-ansible-ubuntu-ssh-target:22.04"
container_name="homeops-wireguard-server-$$"
controller_key="${work_dir}/controller_key"
inventory_file="${work_dir}/inventory.ini"
artifacts_dir="${work_dir}/artifacts"

# Set HOMEOPS_TEST_KEEP_CONTAINER=1 when debugging to inspect the container
# after a failed run.
cleanup() {
  if [[ "${HOMEOPS_TEST_KEEP_CONTAINER:-0}" != "1" ]]; then
    docker rm -f "${container_name}" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

require_command() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "ERROR: required command not found: $1" >&2
    exit 127
  fi
}

require_command docker
require_command ssh
require_command ssh-keygen
require_command ansible-playbook

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker is not reachable by the current user." >&2
  echo "Run this after Docker access is available, or use sudo:" >&2
  echo "  sudo ${BASH_SOURCE[0]}" >&2
  exit 1
fi

mkdir -p "${work_dir}" "${artifacts_dir}"
rm -rf "${artifacts_dir:?}/"*
rm -f "${controller_key}" "${controller_key}.pub" "${inventory_file}"

docker build \
  -t "${image_name}" \
  -f "${repo_root}/tests/scenarios/_common/ubuntu-ssh-target/Dockerfile" \
  "${repo_root}/tests/scenarios/_common/ubuntu-ssh-target"

# This controller key is only the test harness bootstrap key. The role under
# test generates a different keypair inside /home/ansibletest/.ssh.
ssh-keygen -q -t ed25519 -N "" -C "homeops-test-controller" -f "${controller_key}"

docker run -d --name "${container_name}" -p 127.0.0.1::22 "${image_name}" >/dev/null

# Seed the bootstrap public key directly with Docker so the first Ansible SSH
# connection can happen before the role under test has made any changes.
docker exec "${container_name}" install -d -m 0700 -o ansibletest -g ansibletest /home/ansibletest/.ssh
docker cp "${controller_key}.pub" "${container_name}:/tmp/controller_key.pub"
docker exec "${container_name}" sh -c "cat /tmp/controller_key.pub > /home/ansibletest/.ssh/authorized_keys"
docker exec "${container_name}" chown ansibletest:ansibletest /home/ansibletest/.ssh/authorized_keys
docker exec "${container_name}" chmod 0600 /home/ansibletest/.ssh/authorized_keys

ssh_port="$(docker inspect \
  --format '{{ (index (index .NetworkSettings.Ports "22/tcp") 0).HostPort }}' \
  "${container_name}")"

# Wait until sshd is accepting the bootstrap key. The final ssh command after
# the loop gives a clear failure if the container never became reachable.
for _ in {1..30}; do
  if ssh \
    -o BatchMode=yes \
    -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null \
    -i "${controller_key}" \
    -p "${ssh_port}" \
    ansibletest@127.0.0.1 true >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

ssh \
  -o BatchMode=yes \
  -o StrictHostKeyChecking=no \
  -o UserKnownHostsFile=/dev/null \
  -i "${controller_key}" \
  -p "${ssh_port}" \
  ansibletest@127.0.0.1 true >/dev/null

cat > "${inventory_file}" <<EOF
[wireguard_server_targets]
ssh-keygen-target ansible_host=127.0.0.1 ansible_port=${ssh_port} ansible_user=ansibletest ansible_ssh_private_key_file=${controller_key} ansible_python_interpreter=/usr/bin/python3
EOF

export ANSIBLE_HOST_KEY_CHECKING=False
export ANSIBLE_LOCAL_TEMP="${repo_root}/.ansible-tmp/local"
export ANSIBLE_REMOTE_TEMP="/tmp/ansible-remote"
# Load exactly the collection layout used by callers, including plugins/modules.
mkdir -p "${work_dir}/collections/ansible_collections/rolandu"
ln -sfn "${repo_root}" "${work_dir}/collections/ansible_collections/rolandu/homeops"
export ANSIBLE_COLLECTIONS_PATHS="${work_dir}/collections:${ANSIBLE_COLLECTIONS_PATHS:-/usr/share/ansible/collections}"
export ANSIBLE_COLLECTIONS_PATH="$ANSIBLE_COLLECTIONS_PATHS"
export HOMEOPS_TEST_ARTIFACTS_DIR="${artifacts_dir}"
# Force color because the idempotence run is piped through tee, which otherwise
# makes Ansible think it is not writing to an interactive terminal.
unset NO_COLOR
export ANSIBLE_FORCE_COLOR="${ANSIBLE_FORCE_COLOR:-1}"

mkdir -p "${ANSIBLE_LOCAL_TEMP}"

# Disposable target privilege bootstrap; only this container receives sudo access.
docker exec "${container_name}" sh -c 'printf "%s\n" "ansibletest ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/ansibletest && chmod 0440 /etc/sudoers.d/ansibletest'
# Check mode on a fresh target must work without creating any identities/PSKs.
ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml" --check
if docker exec "${container_name}" test -e /etc/wireguard/keys; then
  echo "ERROR: fresh check mode created server keys." >&2
  exit 1
fi
ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml" --diff
ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml" | tee "${work_dir}/idempotence.log"
if ! grep -Eq "changed=0 .*failed=0" "${work_dir}/idempotence.log"; then
  echo "ERROR: second converge was not idempotent." >&2
  exit 1
fi
ansible-playbook -i "${inventory_file}" "${scenario_dir}/verify.yml"
# Exports are disposable; key persistence must survive rebuilding them.
docker exec "${container_name}" rm -rf /opt/wireguard-clients
rm -rf "${artifacts_dir:?}/wireguard-clients"
ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml"
ansible-playbook -i "${inventory_file}" "${scenario_dir}/verify.yml"
# Migrate the opt-out peer using the same real role, preserving the first peer.
ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml" -e test_laptop_psk=true
ansible-playbook -i "${inventory_file}" "${scenario_dir}/verify.yml" -e test_laptop_psk=true
# Remove a managed key. Failure must not create a replacement or touch profiles.
docker exec "${container_name}" mv /etc/wireguard/keys/peer_phone_preshared.key /etc/wireguard/keys/peer_phone_preshared.saved
if ansible-playbook -i "${inventory_file}" "${scenario_dir}/converge.yml" -e test_laptop_psk=true > "${work_dir}/missing-key.log" 2>&1; then
  echo "ERROR: lost managed key was accepted." >&2
  exit 1
fi
if docker exec "${container_name}" test -e /etc/wireguard/keys/peer_phone_preshared.key; then
  echo "ERROR: lost managed key was silently replaced." >&2
  exit 1
fi
docker exec "${container_name}" mv /etc/wireguard/keys/peer_phone_preshared.saved /etc/wireguard/keys/peer_phone_preshared.key
ansible-playbook -i "${inventory_file}" "${scenario_dir}/verify.yml" -e test_laptop_psk=true
# Assert generated credentials never entered Ansible output, including --diff.
python3 - "${artifacts_dir}/wireguard-clients/scenario" "${work_dir}" <<'PYSCAN'
from pathlib import Path
import sys
exports, work = map(Path, sys.argv[1:])
logs = ''.join(p.read_text() for p in work.glob('*.log'))
# The caller may also capture stdout elsewhere; idempotence/negative logs are
# checked here, while rendering/copy/fetch explicitly disable secret diffs.
for profile in exports.glob('*.conf'):
    for line in profile.read_text().splitlines():
        if line.startswith(('PrivateKey = ', 'PresharedKey = ')):
            assert line.split(' = ', 1)[1] not in logs, 'Credential appeared in scenario log'
PYSCAN
printf '%s\n' 'PASS: fresh check, mixed/default rendering, unchanged repeat, protected exports, export recovery, peer migration, missing-key recovery.'
