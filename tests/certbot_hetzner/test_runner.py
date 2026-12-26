"""Offline role contract and rendered Bash tests using temporary dummy tools only."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, StrictUndefined


ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / "roles/certbot_hetzner"
TASKS = yaml.safe_load((ROLE / "tasks/main.yml").read_text())
ENVIRONMENT = Environment(undefined=StrictUndefined, keep_trailing_newline=True)
ENVIRONMENT.filters["quote"] = lambda value: shlex.quote(str(value))
TEMPLATE = ENVIRONMENT.from_string(
    (ROLE / "templates/certbot-hetzner-run.sh.j2").read_text()
)
LINEAGE = {"domain": "*.example.com", "certname": "wildcard.example.com"}


def task(name):
    return next(item for item in TASKS if item["name"] == name)


def lineage_is_valid(item):
    """Evaluate the role's real entry assertions without running Ansible."""
    return all(
        ENVIRONMENT.compile_expression(expression)(item=item)
        for expression in task("Validate certbot lineages entries")["ansible.builtin.assert"]["that"]
    )


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="certbot-role-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.records = self.root / "certbot.jsonl"
        self.state_calls = self.root / "state.jsonl"
        self.runner = self.root / "runner.sh"
        self.values = {
            "app_root_dir": str(self.root),
            "hcloud_zone": "example.com",
            "hcloud_token": "dummy-token-'-$()-never-a-real-credential",
            "hcloud_ttl": 60,
            "grace_seconds": 60,
            "certbot_email": "admin@example.com",
            "certbot_auth_hook_path": str(self.bin / "dns-hook"),
            "certbot_config_dir": str(self.root / "state/config"),
            "certbot_work_dir": str(self.root / "state/work"),
            "certbot_logs_dir": str(self.root / "state/logs"),
            "certbot_shared_group": "certificates",
            "certbot_dir_mode": "2770",
            "certbot_file_mode": "0660",
            "certbot_deploy_hook": "",
            "certbot_lineages": [dict(LINEAGE)],
        }
        self.write_tool("dns-hook", "#!/bin/sh\nexit 0\n")
        self.write_tool("certbot", """#!/usr/bin/env python3
import json, os, sys
with open(os.environ['TEST_CERTBOT_RECORDS'], 'a') as target:
    target.write(json.dumps({'argv': sys.argv[1:], 'env': {
        key: os.environ[key] for key in (
            'HCLOUD_ZONE', 'HCLOUD_TOKEN', 'HCLOUD_TTL', 'GRACE_SECONDS'
        )}}) + '\\n')
args = sys.argv[1:]
if args[args.index('--cert-name') + 1] == os.environ.get('TEST_FAIL_CERTNAME'):
    sys.exit(42)
""")
        # Record state operations. mkdir is limited to this fixture's paths;
        # ownership/find stubs never change any real files or permissions.
        for name in ("mkdir", "chown", "find"):
            self.write_tool(name, """#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
name = Path(sys.argv[0]).name
with open(os.environ['TEST_STATE_CALLS'], 'a') as target:
    target.write(json.dumps([name] + sys.argv[1:]) + '\\n')
if name == 'mkdir':
    subprocess.run(['/bin/mkdir'] + sys.argv[1:], check=True)
""")

    def write_tool(self, name, contents):
        path = self.bin / name
        path.write_text(contents)
        path.chmod(0o750)

    def run_runner(self, **overrides):
        self.runner.write_text(TEMPLATE.render(**self.values))
        environment = os.environ.copy()
        for name in ("DRYRUN", "RECONFIGURE", "FORCE_RENEW", "CERTNAME", "TEST_FAIL_CERTNAME"):
            environment.pop(name, None)
        environment.update({
            "TEST_CERTBOT_RECORDS": str(self.records),
            "TEST_STATE_CALLS": str(self.state_calls),
            **overrides,
        })
        return subprocess.run(
            ["bash", str(self.runner)], env=environment,
            text=True, capture_output=True, check=False,
        )

    def calls(self):
        return [json.loads(line) for line in self.records.read_text().splitlines()] if self.records.exists() else []

    def expected_argv(self, lineage=LINEAGE, *, reconfigure=False, dryrun=False, force=False, hook=""):
        mode_args = ["--no-reuse-key"] if reconfigure else ["--keep-until-expiring"]
        if force:
            mode_args = ["--force-renewal", "--no-reuse-key"]
        args = [
            "reconfigure" if reconfigure else "certonly",
            "--config-dir", self.values["certbot_config_dir"],
            "--work-dir", self.values["certbot_work_dir"],
            "--logs-dir", self.values["certbot_logs_dir"],
            *mode_args,
            "--manual", "--preferred-challenges", "dns",
            "--manual-auth-hook", self.values["certbot_auth_hook_path"] + " auth",
            "--manual-cleanup-hook", self.values["certbot_auth_hook_path"] + " cleanup",
            "--cert-name", lineage["certname"],
            "--email", "admin@example.com", "--agree-tos", "--no-eff-email", "--non-interactive",
        ]
        if dryrun:
            args += ["--dry-run"]
        if hook:
            args += ["--deploy-hook", hook]
        for key in ("key_type", "elliptic_curve"):
            if key in lineage:
                args += ["--" + key.replace("_", "-"), lineage[key]]
        if not reconfigure:
            args += ["-d", lineage["domain"]]
        return args

    def test_omitted_profile_preserves_original_certonly_argv(self):
        """C01: Default fixture invokes the old due-only argv without key flags."""
        result = self.run_runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[0]["argv"], self.expected_argv())

    def test_mixed_profiles_remain_per_lineage_and_sequential(self):
        """C02: Four valid profiles produce independent native argv in input order."""
        lineages = [
            dict(LINEAGE),
            {**LINEAGE, "certname": "rsa.example.com", "key_type": "rsa"},
            {**LINEAGE, "certname": "p256.example.com", "key_type": "ecdsa", "elliptic_curve": "secp256r1"},
            {**LINEAGE, "certname": "p384.example.com", "key_type": "ecdsa", "elliptic_curve": "secp384r1"},
        ]
        self.values["certbot_lineages"] = lineages
        result = self.run_runner()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call["argv"] for call in self.calls()], [self.expected_argv(item) for item in lineages])

    def test_rendered_shell_syntax_accepts_quoted_inputs(self):
        """C03: Shell metacharacters in dummy names/settings remain literal arguments."""
        item = {"domain": "*.example.com", "certname": "literal-'-$()-name"}
        self.values["certbot_lineages"] = [item]
        self.values["certbot_email"] = "literal-'-$()@example.com"
        self.runner.write_text(TEMPLATE.render(**self.values))
        subprocess.run(["bash", "-n", str(self.runner)], check=True)
        result = self.run_runner(CERTNAME=item["certname"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(item["certname"], self.calls()[0]["argv"])
        self.assertIn(self.values["certbot_email"], self.calls()[0]["argv"])

    def test_dryrun_keeps_existing_certonly_behavior(self):
        """C04: DRYRUN=1 adds only --dry-run to due-only certonly behavior."""
        result = self.run_runner(DRYRUN="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls()[0]["argv"], self.expected_argv(dryrun=True))

    def test_reconfigure_uses_exact_argv_and_dummy_dns_environment(self):
        """C05: Reconfigure passes profile/hooks/dirs/env and resets retained-key policy."""
        item = {**LINEAGE, "key_type": "ecdsa", "elliptic_curve": "secp384r1"}
        self.values["certbot_lineages"] = [item]
        result = self.run_runner(RECONFIGURE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        call = self.calls()[0]
        self.assertEqual(call["argv"], self.expected_argv(item, reconfigure=True))
        self.assertEqual(call["env"], {
            "HCLOUD_ZONE": "example.com", "HCLOUD_TOKEN": self.values["hcloud_token"],
            "HCLOUD_TTL": "60", "GRACE_SECONDS": "60",
        })
        self.assertNotIn(self.values["hcloud_token"], result.stdout + result.stderr)

    def test_reconfigure_defaults_to_all_lineages_sequentially(self):
        """C06: With no selector, reconfigure processes both configured names in order."""
        lineages = [dict(LINEAGE), {**LINEAGE, "certname": "second.example.com", "key_type": "rsa"}]
        self.values["certbot_lineages"] = lineages
        result = self.run_runner(RECONFIGURE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call["argv"] for call in self.calls()], [self.expected_argv(item, reconfigure=True) for item in lineages])

    def test_selector_limits_each_mode_to_one_configured_lineage(self):
        """C07: All four modes select only the exact configured name (4 instances)."""
        item = {**LINEAGE, "certname": "second.example.com"}
        self.values["certbot_lineages"] = [dict(LINEAGE), item]
        for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}, {"FORCE_RENEW": "1"}):
            with self.subTest(mode=mode):
                self.records.unlink(missing_ok=True)
                result = self.run_runner(CERTNAME=item["certname"], **mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([call["argv"] for call in self.calls()], [self.expected_argv(
                    item, dryrun="DRYRUN" in mode, reconfigure="RECONFIGURE" in mode, force="FORCE_RENEW" in mode,
                )])

    def test_unknown_selector_fails_before_state_or_certbot(self):
        """C08: Unknown CERTNAME fails before mkdir/ownership or Certbot (4 instances)."""
        for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}, {"FORCE_RENEW": "1"}):
            with self.subTest(mode=mode):
                result = self.run_runner(CERTNAME="unknown.example.com", **mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CERTNAME must match", result.stderr)
                self.assertFalse(self.state_calls.exists())
                self.assertFalse((self.root / "state").exists())
                self.assertEqual(self.calls(), [])

    def test_conflicting_modes_fail_before_state_or_certbot(self):
        """C09: Enabled operator modes conflict before touching state (4 instances)."""
        for mode in (
            {"DRYRUN": "1", "RECONFIGURE": "1"},
            {"FORCE_RENEW": "1", "DRYRUN": "1"},
            {"FORCE_RENEW": "1", "RECONFIGURE": "1"},
            {"FORCE_RENEW": "1", "DRYRUN": "1", "RECONFIGURE": "1"},
        ):
            with self.subTest(mode=mode):
                result = self.run_runner(**mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot be combined", result.stderr)
                self.assertFalse(self.state_calls.exists())
                self.assertFalse((self.root / "state").exists())
                self.assertEqual(self.calls(), [])

    def test_invalid_mode_values_fail_before_state_or_certbot(self):
        """C10: Nonboolean/empty operator controls fail before state operations (7 instances)."""
        for mode in (
            {"DRYRUN": "yes"}, {"RECONFIGURE": "2"}, {"DRYRUN": ""}, {"RECONFIGURE": ""},
            {"FORCE_RENEW": "yes"}, {"FORCE_RENEW": "2"}, {"FORCE_RENEW": ""},
        ):
            with self.subTest(mode=mode):
                result = self.run_runner(**mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("must be 0 or 1", result.stderr)
                self.assertFalse(self.state_calls.exists())
                self.assertFalse((self.root / "state").exists())
                self.assertEqual(self.calls(), [])

    def test_failure_stops_later_lineages_and_preserves_existing_certificate(self):
        """C11: A failed first invocation stops iteration and leaves fixture bytes unchanged (4 modes)."""
        certificate = Path(self.values["certbot_config_dir"]) / "live/example.com/cert.pem"
        certificate.parent.mkdir(parents=True)
        certificate.write_text("dummy-existing-certificate\n")
        self.values["certbot_lineages"] = [dict(LINEAGE), {**LINEAGE, "certname": "second.example.com"}]
        for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}, {"FORCE_RENEW": "1"}):
            with self.subTest(mode=mode):
                self.records.unlink(missing_ok=True)
                result = self.run_runner(TEST_FAIL_CERTNAME=LINEAGE["certname"], **mode)
                self.assertEqual(result.returncode, 42)
                self.assertEqual(len(self.calls()), 1)
                self.assertEqual(certificate.read_text(), "dummy-existing-certificate\n")

    def test_only_explicit_force_mode_forces_issuance(self):
        """C12: Only force mode adds force-renewal; no mode adds run-deploy-hooks (4 instances)."""
        for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}, {"FORCE_RENEW": "1"}):
            with self.subTest(mode=mode):
                self.records.unlink(missing_ok=True)
                result = self.run_runner(**mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = self.calls()[0]["argv"]
                self.assertEqual("--force-renewal" in args, "FORCE_RENEW" in mode)
                self.assertNotIn("--run-deploy-hooks", args)
                if "FORCE_RENEW" in mode:
                    self.assertIn("--no-reuse-key", args)
                    self.assertNotIn("--keep-until-expiring", args)
                    self.assertNotIn("--dry-run", args)
                if "RECONFIGURE" in mode:
                    for flag in ("-d", "--dry-run", "--keep-until-expiring"):
                        self.assertNotIn(flag, args)

    def test_optional_deploy_hook_is_one_native_argument_in_each_mode(self):
        """C13: Empty/trusted hooks are omitted/passed literally in all four modes (8 instances)."""
        for hook in ("", "systemctl reload example.service # dummy-'-$()"):
            self.values["certbot_deploy_hook"] = hook
            for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}, {"FORCE_RENEW": "1"}):
                with self.subTest(hook=hook, mode=mode):
                    self.records.unlink(missing_ok=True)
                    result = self.run_runner(**mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.calls()[0]["argv"], self.expected_argv(
                        hook=hook, dryrun="DRYRUN" in mode, reconfigure="RECONFIGURE" in mode, force="FORCE_RENEW" in mode,
                    ))
                    self.assertNotIn("--run-deploy-hooks", self.calls()[0]["argv"])

    def test_forced_renewal_uses_exact_argv_and_dummy_dns_environment(self):
        """C22: Forced certonly adds force/no-reuse and retains literal profile/hooks/dirs/env (3 instances)."""
        for profile in ({}, {"key_type": "rsa"}, {"key_type": "ecdsa", "elliptic_curve": "secp384r1"}):
            with self.subTest(profile=profile):
                self.records.unlink(missing_ok=True)
                item = {**LINEAGE, **profile}
                self.values["certbot_lineages"] = [item]
                result = self.run_runner(FORCE_RENEW="1")
                self.assertEqual(result.returncode, 0, result.stderr)
                call = self.calls()[0]
                self.assertEqual(call["argv"], self.expected_argv(item, force=True))
                self.assertEqual(call["env"], {
                    "HCLOUD_ZONE": "example.com", "HCLOUD_TOKEN": self.values["hcloud_token"],
                    "HCLOUD_TTL": "60", "GRACE_SECONDS": "60",
                })
                self.assertNotIn(self.values["hcloud_token"], result.stdout + result.stderr)

    def test_explicitly_disabled_force_keeps_existing_modes_unchanged(self):
        """C23: FORCE_RENEW=0 preserves normal, dry-run and reconfigure argv (3 instances)."""
        for mode in ({}, {"DRYRUN": "1"}, {"RECONFIGURE": "1"}):
            with self.subTest(mode=mode):
                self.records.unlink(missing_ok=True)
                result = self.run_runner(FORCE_RENEW="0", **mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls()[0]["argv"], self.expected_argv(
                    dryrun="DRYRUN" in mode, reconfigure="RECONFIGURE" in mode,
                ))


class RoleContractTests(unittest.TestCase):
    def test_base_packages_use_explicit_os_family_fact(self):
        """C24: Actual package selector renders Debian/RedHat choices without injected aliases (2 instances)."""
        environment = Environment(undefined=StrictUndefined)
        environment.filters["ternary"] = lambda condition, yes, no: yes if condition else no
        selector = environment.from_string(
            task("Ensure base tools are present (jq, dig)")["ansible.builtin.package"]["name"]
        )
        for family, expected in (("Debian", ["jq", "dnsutils"]), ("RedHat", ["jq", "bind-utils"])):
            with self.subTest(family=family):
                self.assertEqual(yaml.safe_load(selector.render(ansible_facts={"os_family": family})), expected)

    def test_hcloud_path_uses_explicit_env_fact_and_preserves_fallback(self):
        """C25: Actual PATH expression handles custom/missing/empty facts without aliases (4 instances)."""
        path_template = ENVIRONMENT.from_string(task("Check installed hcloud version from PATH")["environment"]["PATH"])
        fallback = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        for facts, expected in (
            ({"env": {"PATH": "/opt/example-tools:/usr/bin"}}, "/opt/example-tools:/usr/bin"),
            ({}, fallback),
            ({"env": {}}, fallback),
            ({"env": {"PATH": ""}}, ""),
        ):
            with self.subTest(facts=facts):
                self.assertEqual(
                    path_template.render(app_root_dir="/opt/example", ansible_facts=facts),
                    "/opt/example/bin:" + expected,
                )

    def test_hcloud_version_probe_runs_read_only_in_check_mode(self):
        """C19: Real probe shell reads stub matching/outdated/missing tools without mutations (3 instances)."""
        probe = task("Check installed hcloud version from PATH")
        self.assertIs(probe["check_mode"], False)
        self.assertIs(probe["changed_when"], False)
        self.assertIs(probe["failed_when"], False)
        version_template = ENVIRONMENT.from_string(
            task("Record installed hcloud version")["ansible.builtin.set_fact"]["hcloud_installed_version"]
        )
        for version in ("1.61.0", "1.60.0", None):
            with self.subTest(version=version), tempfile.TemporaryDirectory(prefix="hcloud-probe-") as temporary:
                directory = Path(temporary)
                if version is not None:
                    binary = directory / "hcloud"
                    binary.write_text(
                        "#!/bin/sh\n"
                        'test "$#" -eq 1 && test "$1" = version || exit 2\n'
                        f"printf '%s\\n' {shlex.quote('hcloud ' + version + ' (dummy build)')}\n"
                    )
                    binary.chmod(0o750)
                before = {path.name: path.read_bytes() for path in directory.iterdir()}
                result = subprocess.run(
                    [probe["args"]["executable"], "-c", probe["ansible.builtin.shell"]],
                    env={"PATH": str(directory)}, text=True, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(version_template.render(hcloud_version_cmd={"stdout": result.stdout}), version or "")
                self.assertEqual({path.name: path.read_bytes() for path in directory.iterdir()}, before)

    def test_hcloud_check_mode_skips_tasks_that_require_new_artifacts(self):
        """C20: Matching/missing/outdated versions keep download prediction but skip unpack/chmod (3 instances)."""
        for installed in ("1.61.0", "", "1.60.0"):
            with self.subTest(installed=installed):
                values = {"hcloud_installed_version": installed, "hcloud_version": "1.61.0", "ansible_check_mode": True}
                download = task("Download hcloud CLI tarball")
                self.assertEqual(ENVIRONMENT.compile_expression(download["when"])(**values), installed != "1.61.0")
                for name in ("Unpack hcloud binary", "Ensure hcloud binary is executable"):
                    entry = task(name)
                    self.assertFalse(all(ENVIRONMENT.compile_expression(condition)(**values) for condition in entry["when"]))
                    self.assertNotIn("check_mode", entry)
                    self.assertNotIn("ignore_errors", entry)
                    self.assertNotIn("failed_when", entry)

    def test_hcloud_normal_mode_preserves_install_and_upgrade_conditions(self):
        """C21: Normal runs still unpack/chmod missing or outdated tools and skip matching versions (3 instances)."""
        for installed in ("1.61.0", "", "1.60.0"):
            with self.subTest(installed=installed):
                values = {"hcloud_installed_version": installed, "hcloud_version": "1.61.0", "ansible_check_mode": False}
                for name in ("Unpack hcloud binary", "Ensure hcloud binary is executable"):
                    enabled = all(ENVIRONMENT.compile_expression(condition)(**values) for condition in task(name)["when"])
                    self.assertEqual(enabled, installed != "1.61.0")

    def test_valid_lineage_profiles_pass_entry_assertions(self):
        """C14: Omitted, RSA, ECDSA-default, P256 and P384 profiles validate (5 instances)."""
        for profile in ({}, {"key_type": "rsa"}, {"key_type": "ecdsa"},
                        {"key_type": "ecdsa", "elliptic_curve": "secp256r1"},
                        {"key_type": "ecdsa", "elliptic_curve": "secp384r1"}):
            with self.subTest(profile=profile):
                self.assertTrue(lineage_is_valid({**LINEAGE, **profile}))

    def test_invalid_types_and_profile_combinations_fail_entry_assertions(self):
        """C15: Invalid item/string/key/curve types and combinations fail early (17 instances)."""
        invalid = [
            None, "example.com", [], {},
            {**LINEAGE, "domain": 3}, {**LINEAGE, "certname": False},
            {**LINEAGE, "domain": ""}, {**LINEAGE, "certname": ""},
            *({**LINEAGE, "key_type": value} for value in (None, True, [], "ed25519")),
            *({**LINEAGE, "key_type": "ecdsa", "elliptic_curve": value} for value in (None, [], "secp521r1")),
            {**LINEAGE, "elliptic_curve": "secp384r1"},
            {**LINEAGE, "key_type": "rsa", "elliptic_curve": "secp384r1"},
        ]
        for item in invalid:
            with self.subTest(item=item):
                self.assertFalse(lineage_is_valid(item))

    def test_deploy_hook_validation_rejects_nonstrings_without_logging(self):
        """C16: Hook accepts strings only and validation hides potentially sensitive values (5 instances)."""
        assertion = task("Validate optional deploy hook")
        expression = ENVIRONMENT.compile_expression(assertion["ansible.builtin.assert"]["that"][0])
        for value in ("", "trusted-command", None, [], True):
            with self.subTest(value=value):
                self.assertEqual(expression(certbot_deploy_hook=value), isinstance(value, str))
        self.assertTrue(assertion["no_log"])

    def test_runner_render_suppresses_secret_output_and_preserves_permissions(self):
        """C17: Token-bearing rendering hides task/diff output while keeping root-only script mode."""
        render = task("Render certbot runner script")
        self.assertTrue(render["no_log"])
        self.assertIs(render["diff"], False)
        self.assertEqual(
            {key: render["ansible.builtin.template"][key] for key in ("owner", "group", "mode")},
            {"owner": "root", "group": "root", "mode": "0750"},
        )

    def test_routine_role_only_renders_and_keeps_cron_and_sharing_contract(self):
        """C18: Routine tasks contain no Certbot command; original cron/default sharing modes remain."""
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        self.assertEqual(defaults["certbot_cron_schedule"], "22 3,15 * * *")
        self.assertEqual(defaults["certbot_dir_mode"], "2770")
        self.assertEqual(defaults["certbot_file_mode"], "0660")
        self.assertEqual(defaults["certbot_deploy_hook"], "")
        cron = task("Install cron for scheduled renew")["ansible.builtin.copy"]
        self.assertEqual(cron["dest"], "/etc/cron.d/certbot-hcloud-renew")
        self.assertIn("{{ certbot_cron_schedule }} root {{ certbot_runner_script_path }}", cron["content"])
        self.assertNotIn("RECONFIGURE", cron["content"])
        self.assertNotIn("DRYRUN", cron["content"])
        self.assertNotIn("FORCE_RENEW", cron["content"])
        self.assertNotIn("--force-renewal", cron["content"])
        for entry in TASKS:
            for module in ("ansible.builtin.command", "ansible.builtin.shell"):
                self.assertNotIn("certbot ", str(entry.get(module, "")))
        validation = TASKS.index(task("Validate certbot lineages entries"))
        first_package = next(i for i, entry in enumerate(TASKS) if "ansible.builtin.package" in entry)
        self.assertLess(validation, first_package)


if __name__ == "__main__":
    unittest.main()
