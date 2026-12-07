"""Testes do leitor de temperatura (sem hardware real).

Executar: python -m unittest discover -s tests -v
"""

import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules import temperature  # noqa: E402
from modules.temperature import (  # noqa: E402
    CpuTemperature,
    acpi_tenths_kelvin_to_celsius,
    parse_windows_output,
    pick_lhm_sensor,
)


def entry(current):
    return types.SimpleNamespace(current=current)


class AcpiTests(unittest.TestCase):
    def test_tenths_kelvin(self):
        # 2982 -> 25,05 °C
        self.assertAlmostEqual(acpi_tenths_kelvin_to_celsius('2982'), 25.1, places=1)

    def test_invalid_values_are_ignored(self):
        for raw in ('0', '-1', '9999', 'abc', None):
            self.assertIsNone(acpi_tenths_kelvin_to_celsius(raw))


class LineParsingTests(unittest.TestCase):
    def test_prefers_cpu_package_over_gpu_and_cores(self):
        value, source, _ = parse_windows_output(
            'LHM|GPU Core|61.0\n'
            'LHM|CPU Core #1|55.0\n'
            'LHM|CPU Package|72.5\n'
        )
        self.assertEqual(value, 72.5)
        self.assertEqual(source, 'lhm')

    def test_ignores_gpu_temperature(self):
        value, source, _ = parse_windows_output('LHM|GPU Core|61.0\n')
        self.assertIsNone(value)
        self.assertIsNone(source)

    def test_falls_back_to_acpi(self):
        value, source, _ = parse_windows_output('ACPI|Thermal Zone|2982\n')
        self.assertAlmostEqual(value, 25.1, places=1)
        self.assertEqual(source, 'acpi')

    def test_acpi_uses_hottest_valid_zone(self):
        value, _, _ = parse_windows_output(
            'ACPI|Zona 1|2982\n'
            'ACPI|Zona 2|3102\n'
            'ACPI|Zona 3|0\n'
        )
        self.assertAlmostEqual(value, 37.1, places=1)

    def test_empty_output(self):
        self.assertEqual(parse_windows_output(''), (None, None, None))
        self.assertEqual(parse_windows_output('lixo\nsem pipes'), (None, None, None))

    def test_lhm_wins_over_acpi(self):
        value, source, _ = parse_windows_output(
            'LHM|CPU Package|70.0\nACPI|Zona|2982\n')
        self.assertEqual(value, 70.0)
        self.assertEqual(source, 'lhm')

    def test_pick_lhm_sensor_prefers_package(self):
        self.assertEqual(pick_lhm_sensor([('core #1', 50.0), ('package', 68.0)]), 68.0)


class PowerShellLayerTests(unittest.TestCase):
    def test_keeps_stdout_when_exit_code_is_not_zero(self):
        """O script termina com exit 0, mas uma consulta pode falhar depois."""
        result = types.SimpleNamespace(returncode=1, stdout='LHM|CPU Package|66.0\n')
        with mock.patch.object(temperature.shutil, 'which', return_value='powershell'), \
                mock.patch.object(temperature.subprocess, 'run', return_value=result):
            reader = CpuTemperature(system='Windows')
            self.assertEqual(reader.read(), 66.0)
            self.assertEqual(reader.source, 'lhm')

    def test_script_short_circuits_acpi(self):
        self.assertIn('if (-not $found)', temperature._WINDOWS_SCRIPT)
        self.assertIn('exit 0', temperature._WINDOWS_SCRIPT)


class PsutilTests(unittest.TestCase):
    def test_reads_coretemp(self):
        fake = {'coretemp': [entry(45.0), entry(52.5)], 'acpitz': [entry(30.0)]}
        reader = CpuTemperature(system='Linux')
        with mock.patch.object(temperature.psutil, 'sensors_temperatures',
                               create=True, return_value=fake):
            self.assertEqual(reader.read(), 52.5)
        self.assertEqual(reader.source, 'psutil:coretemp')

    def test_without_sensors_returns_none(self):
        reader = CpuTemperature(system='Linux')
        with mock.patch.object(temperature.psutil, 'sensors_temperatures',
                               create=True, return_value={}):
            self.assertIsNone(reader.read())
        status = reader.status()
        self.assertFalse(status['available'])
        self.assertIsNone(status['source'])

    def test_missing_function_does_not_raise(self):
        """No Windows psutil nem define sensors_temperatures."""
        reader = CpuTemperature(system='Linux')
        with mock.patch.object(temperature.psutil, 'sensors_temperatures',
                               create=True, side_effect=AttributeError('sem atributo')):
            self.assertIsNone(reader.read())


class WindowsReaderTests(unittest.TestCase):
    def make(self, output, clock=None):
        calls = []

        def runner(script, timeout):
            calls.append((script, timeout))
            return output

        reader = CpuTemperature(system='Windows', runner=runner,
                                cache_seconds=15.0, retry_seconds=60.0,
                                clock=clock or (lambda: 0.0))
        return reader, calls

    def test_uses_wmi_output(self):
        reader, calls = self.make('LHM|CPU Package|66.0\n')
        self.assertEqual(reader.read(), 66.0)
        self.assertEqual(len(calls), 1)
        self.assertIn('LibreHardwareMonitor', calls[0][0])
        self.assertIn('MSAcpi_ThermalZoneTemperature', calls[0][0])

    def test_caches_readings(self):
        now = [0.0]
        reader, calls = self.make('LHM|CPU Package|66.0\n', clock=lambda: now[0])
        reader.read()
        now[0] = 5.0          # dentro do cache de 15 s
        self.assertEqual(reader.read(), 66.0)
        self.assertEqual(len(calls), 1)
        now[0] = 16.0
        reader.read()
        self.assertEqual(len(calls), 2)

    def test_retries_missing_source_less_often(self):
        now = [0.0]
        reader, calls = self.make('', clock=lambda: now[0])
        self.assertIsNone(reader.read())
        now[0] = 20.0         # abaixo dos 60 s de retry
        self.assertIsNone(reader.read())
        self.assertEqual(len(calls), 1)
        now[0] = 61.0
        reader.read()
        self.assertEqual(len(calls), 2)

    def test_runner_failure_is_silent(self):
        def boom(script, timeout):
            raise OSError('powershell sumiu')

        reader = CpuTemperature(system='Windows', runner=boom)
        self.assertIsNone(reader.read())
        self.assertFalse(reader.status()['available'])

    def test_probe_updates_status(self):
        reader, _ = self.make('ACPI|Zona|3042\n')
        status = reader.status(probe=True)
        self.assertTrue(status['available'])
        self.assertEqual(status['source'], 'acpi')


if __name__ == '__main__':
    unittest.main()
