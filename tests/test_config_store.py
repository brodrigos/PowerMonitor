"""Testes da persistência de configuração (data/config.json).

Executar: python -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import _build_monitor  # noqa: E402
from modules.config_store import update_config  # noqa: E402
from modules.power_model import psu_efficiency  # noqa: E402


class PsuSettingsPersistenceTests(unittest.TestCase):
    """Regressão: a fonte (potência e selo 80 PLUS) era ignorada ao reiniciar."""

    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.config_path = os.path.join(tempdir.name, 'config.json')

    def _restarted_monitor(self, path=None):
        """Reinício do app: `_build_monitor` é o que main.py executa ao abrir;
        a UI faz exatamente as mesmas duas chamadas (load_config +
        apply_to_monitor) em `_apply_user_config`."""
        return _build_monitor(path or self.config_path)

    def test_psu_watts_and_rating_survive_restart(self):
        update_config({'profile': {'psu': {'watts': 850.0, 'rating': 'gold'}}},
                      path=self.config_path)

        monitor = self._restarted_monitor()

        self.assertEqual(monitor.model.profile['psu'],
                         {'watts': 850.0, 'rating': 'gold'})
        # A eficiência realmente usada no cálculo passa a ser a do selo salvo.
        estimate = monitor.model.estimate(cpu_percent=50.0)
        self.assertAlmostEqual(estimate['psu_efficiency'],
                               psu_efficiency('gold', estimate['dc_watts'] / 850.0),
                               places=3)

    def test_other_profile_fields_still_survive_restart(self):
        update_config({'profile': {'cpu': {'tdp_watts': 125.0},
                                   'gpu': {'tdp_watts': 220.0},
                                   'monitor_watts': 27.0}},
                      path=self.config_path)

        profile = self._restarted_monitor().model.profile

        self.assertEqual(profile['cpu']['tdp_watts'], 125.0)
        self.assertEqual(profile['gpu']['tdp_watts'], 220.0)
        self.assertEqual(profile['monitor_watts'], 27.0)

    def test_missing_config_keeps_defaults(self):
        missing = os.path.join(os.path.dirname(self.config_path), 'nao_existe.json')
        self.assertEqual(self._restarted_monitor(missing).model.profile['psu'],
                         {'watts': 550.0, 'rating': '80plus'})


if __name__ == '__main__':
    unittest.main()
