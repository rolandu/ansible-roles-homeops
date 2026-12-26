# Certbot runner offline regressions

Run from the collection root with Python 3, Jinja2 and PyYAML installed:

```bash
python3 -B -m unittest discover -s tests/certbot_hetzner -v
XDG_CACHE_HOME="$PWD/.ansible-tmp/cache" ANSIBLE_LOCAL_TEMP="$PWD/.ansible-tmp/local" ansible-lint --offline roles/certbot_hetzner
git diff --check
```

The suite renders the real Jinja template and evaluates the role's real lineage assertions without running Ansible. Every runner execution uses fresh temporary directories and dummy credentials. Certbot, DNS hook, ownership and permission tools are local stubs; no real Certbot, ACME, DNS, inventory, managed hosts, Docker or private deployment context is used. The mkdir stub delegates only the fixture's directory creation to `/bin/mkdir`.

Each test docstring exposes its case identity (C01–C25), setup/action and expected result, with assertions adjacent to the action. There are 25 unittest methods and 91 expanded cases when parameterized subtests are counted individually; the mixed-lineage cases additionally verify ordered invocations in one run. Coverage includes omitted and mixed profiles, invalid input types/combinations, shell syntax and quoting, all runner modes, exact reconfigure/forced-renewal argv and DNS environment, selectors, pre-state rejection, failure short-circuiting, unchanged certificate fixture bytes, secret diff suppression, unchanged schedule/sharing defaults, optional deploy-hook argument handling, hcloud check-mode artifact handling, explicit fact lookups for package and PATH selection, and the absence of forcing in default, dry-run, reconfigure or cron operation.

Worked local run: execute the commands above; unittest should finish with `Ran 25 tests` and `OK`. To isolate a failure, use its visible test name, for example:

```bash
python3 -B -m unittest discover -s tests/certbot_hetzner -v -k reconfigure
```

On an argv failure, compare the expected list with the captured stub list and check the actual template branch; on an assertion failure, inspect the role's entry validation expression. A case that fails before state changes should have no Certbot records or state-operation records. Fixtures are deleted after each test, so rerun the failing case under a debugger if its temporary state is needed. Tests intentionally retain only dummy tokens in memory and temporary files.

These checks cannot establish runtime convergence idempotence, real Certbot parsing or renewal-config persistence, DNS propagation, staging success, production issuance, filesystem ownership effects, actual deploy-hook execution, or the certificate served by a consumer. The operator validates those on the controller and target using the role's documented manual commands; successful stub tests alone are not integration evidence.

The hcloud regressions run the actual read-only probe shell with temporary matching, outdated and absent stub binaries, then evaluate the real YAML task conditions for check and normal modes. They verify that check mode keeps download prediction while avoiding tasks that require a newly downloaded archive or unpacked executable. They do not execute Ansible modules, download an archive, or prove a complete role check-mode run; controller validation remains an operator check.

The fact regressions render the actual package selector and probe PATH expressions with `ansible_facts` dictionaries and no top-level injected fact aliases. They verify Debian/RedHat packages, custom PATH, missing env/PATH fallback and preservation of an explicitly empty PATH. Runtime warning output still requires operator validation with Ansible on the controller.
