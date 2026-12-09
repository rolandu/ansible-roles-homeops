"""Local template/task regressions; no inventory, credentials or managed hosts."""
import unittest
from pathlib import Path
import yaml
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[2]


class OpenVPNRegressions(unittest.TestCase):
    def test_gateway_gets_other_lans_but_never_a_route_to_its_own_lan(self):
        template = Environment().from_string((ROOT / 'roles/openvpn_server/templates/ccd-client.j2').read_text())
        networks = [{'gateway_network_ip': '192.0.2.0', 'gateway_network_netmask': '255.255.255.0'},
                    {'gateway_network_ip': '198.51.100.0', 'gateway_network_netmask': '255.255.255.0'}]
        for own, peer in [(0, 1), (1, 0)]:
            rendered = template.render(ovpn_client_type='gateway', ovpn_client_gateway_networks=[networks[own]],
                                       openvpn_gateway_networks=networks)
            self.assertIn('iroute ' + networks[own]['gateway_network_ip'], rendered)
            self.assertIn('push "route ' + networks[peer]['gateway_network_ip'], rendered)
            self.assertNotIn('push "route ' + networks[own]['gateway_network_ip'], rendered)
        rendered = template.render(ovpn_client_type='roaming', openvpn_gateway_networks=networks)
        self.assertEqual(rendered.count('push "route '), 2)

    def test_ca_environment_derives_both_password_channels_after_password_fact(self):
        tasks = yaml.safe_load((ROOT / 'roles/openvpn_server/tasks/server_instance.yml').read_text())
        password = next(i for i, t in enumerate(tasks) if 'openvpn_ca_passphrase' in t.get('set_fact', t.get('ansible.builtin.set_fact', {})))
        environment = next(i for i, t in enumerate(tasks) if 'openvpn_ca_build_env' in t.get('set_fact', t.get('ansible.builtin.set_fact', {})))
        self.assertGreater(environment, password)
        values = tasks[environment]['ansible.builtin.set_fact']['openvpn_ca_build_env']
        rendered = {k: Environment().from_string(v).render(openvpn_ca_passphrase='local-dummy') for k, v in values.items()}
        self.assertEqual(rendered, {'EASYRSA_PASSIN': 'pass:local-dummy', 'EASYRSA_PASSOUT': 'pass:local-dummy'})
        self.assertTrue(tasks[environment]['no_log'])

    def test_initial_crl_is_published_after_all_client_certificates(self):
        tasks = yaml.safe_load((ROOT / 'roles/openvpn_server/tasks/server_instance.yml').read_text())
        clients = next(i for i, t in enumerate(tasks) if t.get('name') == 'Build client certificates')
        crl = next(i for i, t in enumerate(tasks) if t.get('ansible.builtin.include_tasks') == 'crl_renewal.yml')
        self.assertLess(clients, crl)

    def test_fresh_service_is_started_and_handlers_flushed_before_verification(self):
        tasks = yaml.safe_load((ROOT / 'roles/openvpn_server/tasks/server_instance.yml').read_text())
        start = next(i for i, t in enumerate(tasks) if t.get('service', {}).get('state') == 'started')
        flush = next(i for i, t in enumerate(tasks) if i > start and t.get('ansible.builtin.meta') == 'flush_handlers')
        verify = next(i for i, t in enumerate(tasks) if 'Verify OpenVPN service is active' in t.get('name', ''))
        self.assertLess(start, flush)
        self.assertLess(flush, verify)


if __name__ == '__main__':
    unittest.main()
