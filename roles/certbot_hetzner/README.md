# certbot_hetzner

Install Certbot with a Hetzner DNS-01 helper, deploy the hcloud CLI, and set up a cron job to renew certificates defined in `certbot_lineages`.

The role installs required tools, deploys scripts under `/opt/certbot-scripts` by default, stores certbot state/certificates under `/srv/certificates` by default, and registers a cron entry for periodic renewals.

Routine role convergence installs and renders configuration; it does not invoke Certbot, issue certificates, or contact ACME. Certificate operations happen only when the runner is called manually or by cron.

**This is an administrative role and it assumes privileged execution (`become: true`) works on the target host.**

## Defaults and Validation

All role defaults are defined in `defaults/main.yml`.

The role fails fast when required settings are missing or invalid:

- required: `hcloud_zone`, `hcloud_token`, `certbot_email`, `certbot_lineages`
- required path/group settings are validated for non-empty absolute paths and valid modes
- each lineage item must include non-empty string `domain` and `certname`
- optional lineage `key_type` must be `rsa` or `ecdsa`; `elliptic_curve` must be `secp256r1` or `secp384r1` and requires explicit `key_type: ecdsa`
- `certbot_deploy_hook` must be a string

The generated runner script also validates required runtime settings before calling certbot.

## Role Variables

- `hcloud_version` (string, default: `1.61.0`): pinned hcloud CLI version managed by the role.
- `hcloud_download_url` (string): tarball URL for the hcloud CLI release asset.

- `certbot_scripts_dir` (string, default: `/opt/certbot-scripts`): directory for role-managed scripts.
- `certbot_runner_script_path` (string, default: `{{ certbot_scripts_dir }}/certbot-hetzner-run.sh`): top-level certbot runner path.
- `certbot_auth_hook_path` (string, default: `{{ certbot_scripts_dir }}/certbot-dns-hook-hetzner.sh`): Hetzner DNS hook path used by certbot.

- `certbot_certificates_dir` (string, default: `/srv/certificates`): certificate/state root.
- `certbot_config_dir` (string, default: `{{ certbot_certificates_dir }}`): certbot `--config-dir`.
- `certbot_work_dir` (string, default: `{{ certbot_certificates_dir }}/work`): certbot `--work-dir`.
- `certbot_logs_dir` (string, default: `{{ certbot_certificates_dir }}/logs`): certbot `--logs-dir`.
- `certbot_cron_log_file` (string, default: `{{ certbot_logs_dir }}/certbot-script.log`): cron log target.
- `certbot_cron_schedule` (string, default: `22 3,15 * * *`): full cron schedule expression.

- `certbot_shared_group` (string, default: `certificates`): group granted shared read/write certificate access.
- `certbot_dir_mode` (string, default: `2770`): mode for certificate directories (`setgid` keeps group inheritance).
- `certbot_file_mode` (string, default: `0660`): mode for certificate files.

- `hcloud_zone` (string, required): Hetzner DNS zone name or ID.
- `hcloud_token` (string, required): Hetzner API token with DNS write permissions.
- `hcloud_ttl` (int, default: `60`): TTL for `_acme-challenge` TXT records.
- `grace_seconds` (int, default: `hcloud_ttl`): extra wait after TXT propagation to allow caches to expire.

- `certbot_email` (string, required): email for Certbot registration.
- `certbot_deploy_hook` (string, default: empty): optional trusted command passed as one native `--deploy-hook` argument. Certbot runs it after successful production issuance or renewal, using its native `RENEWED_LINEAGE` and `RENEWED_DOMAINS` environment. It executes with the runner's privileges, normally root; supply only trusted commands. The role makes no service assumptions, and the operator verifies that the command activates the new certificate successfully.
- `certbot_lineages` (list[dict], required): domains to issue/renew. Each item needs `domain` and `certname`, with optional `key_type` and `elliptic_curve` as above. Omitting both adds no key arguments and preserves the previous runner argv. Setting only `key_type: ecdsa` leaves the curve to Certbot's policy. RSA key size remains under Certbot's native policy.

Each lineage receives its own safely quoted `--key-type` and `--elliptic-curve` arguments. Existing renewal settings are not rewritten during role convergence. For an existing lineage, use the explicit reconfigure operation below to test and persist a new profile before returning to the ordinary schedule, or choose the explicit one-time forced production renewal after successful staging validation. Both operations clear a retained `reuse_key` policy with `--no-reuse-key`, allowing generation of a key matching the selected profile.

The role upgrades `hcloud` when the version found in `PATH` differs from `hcloud_version`, and installs the managed binary under `{{ app_root_dir }}/bin`.

In Ansible check mode, the read-only `hcloud version` probe still runs. A matching version skips the upgrade tasks. A missing or outdated version previews the download, but extraction and executable-permission tasks are skipped because check mode does not create their archive or binary inputs. This preview does not validate archive extraction or an actual upgrade; those require a normal role run.

The role also removes legacy script names it used to manage; that cleanup task is tagged `cleanup`.

## Manual Commands

Commands below reference current role defaults:

- runner: `/opt/certbot-scripts/certbot-hetzner-run.sh`
- DNS hook: `/opt/certbot-scripts/certbot-dns-hook-hetzner.sh`
- certbot config/work/log dirs: `/srv/certificates`, `/srv/certificates/work`, `/srv/certificates/logs`

Dry run via runner (recommended):

```bash
sudo DRYRUN=1 /opt/certbot-scripts/certbot-hetzner-run.sh
```

`DRYRUN=1` still exercises the renewal path. Certbot may report `Certificate not due for renewal, but simulating renewal for dry run`, which is expected. It contacts ACME staging and DNS; it does not save a production certificate or persist a changed renewal profile.

Real run via runner:

```bash
sudo /opt/certbot-scripts/certbot-hetzner-run.sh
```

With `FORCE_RENEW` unset or `0`, the ordinary runner and cron retain `--keep-until-expiring` and never add `--force-renewal`. For unchanged domains and key type, existing certificates renew when due. Certbot's native behavior can renew immediately when an explicit `key_type` differs from the active certificate's key type; plan RSA/ECDSA migrations separately from a same-type curve change.

After successful staging validation, explicitly renew one selected lineage now, even if it is not due:

```bash
sudo FORCE_RENEW=1 CERTNAME=wildcard.example.com /opt/certbot-scripts/certbot-hetzner-run.sh
```

`FORCE_RENEW=1` is an opt-in one-time production issuance operation controlled by the operator. It invokes `certonly` with `--force-renewal --no-reuse-key` instead of `--keep-until-expiring`, using the same profile, domains, DNS hooks/environment, state directories and optional deploy hook. Certbot generates a fresh key, saves the new production certificate and renewal settings on success, and runs its configured deploy hook. The successful renewal persists `reuse_key = False`; a separate reconfigure operation is unnecessary solely to reset retained-key policy. Production issuance counts against CA rate limits. Do not repeat a successful forced renewal merely to test it; inspect the certificate and activation result, then return to the ordinary schedule. The role never schedules `FORCE_RENEW`; do not add it to cron or the runner's persistent environment.

After rendering a changed profile, staging-test and persist it for one existing lineage:

```bash
sudo RECONFIGURE=1 CERTNAME=wildcard.example.com /opt/certbot-scripts/certbot-hetzner-run.sh
```

`RECONFIGURE=1` requires Certbot 2.3 or newer (the invocation is checked against the Certbot 2.9 source). It calls `certbot reconfigure` with the configured certificate name, key profile, config/work/log directories, DNS hooks and DNS environment. Certbot contacts staging and DNS, and writes the new renewal settings only after its test succeeds; it does not deploy the temporary staging certificate or replace the active production certificate. The runner supplies `--no-reuse-key` and omits domains, `--keep-until-expiring`, `--dry-run`, and forced renewal flags in this mode. Reconfigure uses the existing lineage's certificate domains, so it cannot change the certificate's domain set.

`CERTNAME` optionally selects an exact configured `certname` in normal, dry-run, reconfigure or forced-renewal mode. Omit it to process all configured lineages sequentially; the first failure stops the run, and earlier successes remain applied. Omitting it with `FORCE_RENEW=1` forces every configured lineage, so select a name for a one-lineage operation. An unknown selector or any combination of enabled `DRYRUN`, `RECONFIGURE` and `FORCE_RENEW` modes fails before certificate state is touched or Certbot is called. All three controls default to `0` when unset and accept only `0` or `1` when set. Reconfigure must target an existing lineage; Certbot reports a missing lineage as an error.

The optional deploy hook is passed in every mode so successful reconfiguration can save it for future renewal. The runner never supplies `--run-deploy-hooks`, so Certbot's normal dry-run and reconfigure behavior does not execute deployment hooks. Verify activation on a real successful production issuance and check the served certificate separately.

Inspect current certificate and renewal status:

```bash
sudo certbot certificates \
  --config-dir /srv/certificates \
  --work-dir /srv/certificates/work \
  --logs-dir /srv/certificates/logs
```

Running `certbot renew` directly is not equivalent to the role-managed runner. The Hetzner DNS hook depends on environment variables such as `HCLOUD_ZONE`, `HCLOUD_TOKEN`, `HCLOUD_TTL`, and `GRACE_SECONDS`, which the runner exports before invoking certbot.

Compatibility references: [Certbot 2.9 reconfigure implementation](https://github.com/certbot/certbot/blob/v2.9.0/certbot/certbot/_internal/main.py#L1564-L1661), [renewal configuration guide](https://github.com/certbot/certbot/blob/v2.9.0/certbot/docs/using.rst#modifying-the-renewal-configuration-of-existing-certificates), [`--no-reuse-key` parser semantics](https://github.com/certbot/certbot/blob/v2.9.0/certbot/certbot/_internal/cli/__init__.py#L218-L224), [forced renewal and fresh-key handling](https://github.com/certbot/certbot/blob/v2.9.0/certbot/certbot/_internal/renewal.py#L283-L374), and [successful issuance configuration persistence](https://github.com/certbot/certbot/blob/v2.9.0/certbot/certbot/_internal/storage.py#L1065-L1134). Offline regression instructions and runtime limits are in [the focused test README](../../tests/certbot_hetzner/README.md).

## Example

```yaml
- hosts: my_certbot_machine
  roles:
    - role: certbot_hetzner
      vars:
        certbot_shared_group: certificates
        hcloud_zone: "example.com"
        hcloud_token: "{{ vault_hcloud_token }}"
        certbot_email: admin@example.com
        certbot_lineages:
          - { domain: "example.com", certname: "example.com" }
          - domain: "*.example.com"
            certname: "wildcard.example.com"
            key_type: ecdsa
            elliptic_curve: secp384r1
```
