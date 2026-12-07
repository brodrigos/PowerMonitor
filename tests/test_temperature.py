"""Testes do leitor de temperatura (sem hardware real).

Executar: python -m unittest discover -s tests -v
"""

import json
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
    parse_lhm_data,
    parse_lhm_value,
    parse_windows_output,
    pick_lhm_sensor,
)


def entry(current):
    return types.SimpleNamespace(current=current)


def lhm_tree(value_cpu='65,5 °C', value_gpu='71,0 °C', with_ids=True):
    """Árvore no formato do data.json do LibreHardwareMonitor."""
    def sensor(text, sensor_id, value):
        node = {'Text': text, 'Type': 'Temperature', 'Value': value}
        if with_ids:
            node['SensorId'] = sensor_id
        return node

    return {
        'Text': 'Sensor',
        'Children': [{
            'Text': 'Gigabyte X570',
            'Children': [
                {'Text': 'AMD Ryzen 7 5800X', 'Children': [
                    {'Text': 'Temperatures', 'Children': [
                        sensor('Core (Tctl/Tdie)', '/amdcpu/0/temperature/2',
                               '45,0 °C'),
                        sensor('CPU Package', '/amdcpu/0/temperature/0', value_cpu),
                    ]},
                ]},
                {'Text': 'NVIDIA GeForce RTX 3070', 'Children': [
                    {'Text': 'Temperatures', 'Children': [
                        sensor('GPU Core', '/gpu-nvidia/0/temperature/0', value_gpu),
                    ]},
                ]},
            ],
        }],
    }


class AcpiTests(unittest.TestCase):
    def test_tenths_kelvin(self):
        # 2982 -> 25,05 °C
        self.assertAlmostEqual(acpi_tenths_kelvin_to_celsius('2982'), 25.1, places=1)

    def test_invalid_values_are_ignored(self):
        for raw in ('0', '-1', '9999', 'abc', None):
            self.assertIsNone(acpi_tenths_kelvin_to_celsius(raw))


class LhmValueTests(unittest.TestCase):
    def test_localized_string_with_unit(self):
        self.assertEqual(parse_lhm_value('45,0 °C'), 45.0)
        self.assertEqual(parse_lhm_value('45.0 °C'), 45.0)

    def test_plain_number_from_newer_lhm(self):
        self.assertEqual(parse_lhm_value(65.5), 65.5)

    def test_invalid(self):
        for raw in ('N/A', '', None, 500.0, -3.0, True):
            self.assertIsNone(parse_lhm_value(raw))


class LhmTreeTests(unittest.TestCase):
    def test_prefers_cpu_package_and_ignores_gpu(self):
        self.assertEqual(parse_lhm_data(lhm_tree()), 65.5)

    def test_numeric_values(self):
        self.assertEqual(parse_lhm_data(lhm_tree(value_cpu=66.0, value_gpu=80.0)), 66.0)

    def test_without_sensor_ids_uses_hardware_name(self):
        tree = lhm_tree(with_ids=False)
        # Sem SensorId, o grupo "AMD Ryzen..." não diz "CPU"; o fallback usa o
        # nome do sensor (CPU Package/Core) e continua ignorando a GPU.
        self.assertEqual(parse_lhm_data(tree), 65.5)

    def test_gpu_only_returns_none(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'GPU', 'Children': [{'Text': 'Temperatures', 'Children': [
                {'Text': 'GPU Core', 'Type': 'Temperature',
                 'SensorId': '/gpu-nvidia/0/temperature/0', 'Value': '70,0 °C'},
            ]}],
        }]}
        self.assertIsNone(parse_lhm_data(tree))

    def test_non_temperature_sensors_are_ignored(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'CPU', 'Children': [{'Text': 'Powers', 'Children': [
                {'Text': 'CPU Package', 'Type': 'Power',
                 'SensorId': '/amdcpu/0/power/0', 'Value': '65,0 W'},
            ]}],
        }]}
        self.assertIsNone(parse_lhm_data(tree))

    def test_empty_tree(self):
        self.assertIsNone(parse_lhm_data({}))
        self.assertIsNone(parse_lhm_data(None))

    def test_ohm_power_sensor_is_not_temperature(self):
        """OpenHardwareMonitor não manda Type/SensorId; 65 W não é 65 °C."""
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'QuadCore Intel Core i7', 'Children': [
                {'Text': 'Temperatures', 'Children': [
                    {'Text': 'CPU Package', 'Value': '31,0 °C'}]},
                {'Text': 'Powers', 'Children': [
                    {'Text': 'CPU Package', 'Value': '65,0 W'}]},
            ],
        }]}
        self.assertEqual(parse_lhm_data(tree), 31.0)

    def test_ohm_numeric_inside_temperatures_group(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'CPU', 'Children': [{'Text': 'Temperatures', 'Children': [
                {'Text': 'CPU Package', 'Value': 31.0}]}],
        }]}
        self.assertEqual(parse_lhm_data(tree), 31.0)

    def test_ohm_numeric_without_any_temperature_signal_is_rejected(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'CPU', 'Children': [{'Text': 'Sensors', 'Children': [
                {'Text': 'CPU Package', 'Value': 65.0}]}],
        }]}
        self.assertIsNone(parse_lhm_data(tree))

    def test_ohm_power_only_returns_none(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'CPU', 'Children': [{'Text': 'Powers', 'Children': [
                {'Text': 'CPU Package', 'Value': '65,0 W'}]}],
        }]}
        self.assertIsNone(parse_lhm_data(tree))

    def test_ohm_generic_motherboard_temperature_is_not_cpu(self):
        tree = {'Text': 'Sensor', 'Children': [{
            'Text': 'Motherboard', 'Children': [{'Text': 'Temperatures', 'Children': [
                {'Text': 'Temperature #1', 'Value': '30,0 °C'}]}],
        }]}
        self.assertIsNone(parse_lhm_data(tree))


class LhmHttpTests(unittest.TestCase):
    def test_reads_data_json(self):
        payload = json.dumps(lhm_tree()).encode('utf-8')

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                return payload

        with mock.patch.object(temperature.urllib.request, 'urlopen',
                               return_value=Response()):
            self.assertEqual(temperature._fetch_lhm_http(), 65.5)

    def test_server_off_returns_none(self):
        with mock.patch.object(temperature.urllib.request, 'urlopen',
                               side_effect=OSError('recusado')):
            self.assertIsNone(temperature._fetch_lhm_http())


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
            reader = CpuTemperature(system='Windows', http_reader=lambda timeout: None)
            self.assertEqual(reader.read(), 66.0)
            self.assertEqual(reader.source, 'lhm')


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
    def make(self, output, clock=None, http=None):
        calls = []

        def runner(script, timeout):
            calls.append((script, timeout))
            return output

        reader = CpuTemperature(system='Windows', runner=runner,
                                http_reader=http or (lambda timeout: None),
                                cache_seconds=15.0, retry_seconds=60.0,
                                clock=clock or (lambda: 0.0))
        return reader, calls

    def test_uses_wmi_output(self):
        reader, calls = self.make('LHM|CPU Package|66.0\n')
        self.assertEqual(reader.read(), 66.0)
        self.assertEqual(len(calls), 1)
        self.assertIn('LibreHardwareMonitor', calls[0][0])
        self.assertIn('MSAcpi_ThermalZoneTemperature', calls[0][0])

    def test_http_from_lhm_wins_and_skips_powershell(self):
        reader, calls = self.make('LHM|CPU Package|66.0\n',
                                  http=lambda timeout: 61.5)
        self.assertEqual(reader.read(), 61.5)
        self.assertEqual(reader.source, 'lhm')
        self.assertEqual(calls, [])          # não subiu PowerShell

    def test_falls_back_to_wmi_when_http_is_off(self):
        reader, calls = self.make('ACPI|Zona|3042\n')
        self.assertEqual(reader.read(), 31.1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(reader.source, 'acpi')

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

        reader = CpuTemperature(system='Windows', runner=boom,
                                http_reader=lambda timeout: None)
        self.assertIsNone(reader.read())
        self.assertFalse(reader.status()['available'])

    def test_probe_updates_status(self):
        reader, _ = self.make('ACPI|Zona|3042\n')
        status = reader.status(probe=True)
        self.assertTrue(status['available'])
        self.assertEqual(status['source'], 'acpi')


if __name__ == '__main__':
    unittest.main()
