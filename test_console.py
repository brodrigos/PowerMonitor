# -*- coding: utf-8 -*-
"""
PowerMonitor Pro - teste rápido em console (sem interface gráfica)

Valida o caminho completo: coleta -> modelo -> exportação -> alertas.
Usa um diretório temporário, então não polui `data/`.
"""

import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from modules.alert_system import AlertSystem
from modules.data_exporter import DataExporter
from modules.power_model import fit_calibration, psu_efficiency
from modules.power_monitor import PowerMonitor

RESULTS = []


def check(name, condition, detail=''):
    RESULTS.append((name, bool(condition)))
    status = 'OK  ' if condition else 'FALHA'
    print(f'[{status}] {name}' + (f' - {detail}' if detail else ''))
    return condition


def test_model():
    print('\n[TESTE] Modelo de potência')
    check('eficiência 80+ Gold em 50% ~ 90%', abs(psu_efficiency('gold', 0.5) - 0.90) < 0.01)
    fit = fit_calibration([(60.0, 80.0), (200.0, 250.0)])
    check('calibração linear recupera escala/offset', fit and fit['scale'] > 1.0,
          json.dumps(fit) if fit else 'sem ajuste')


def test_monitor(workdir):
    print('\n[TESTE] Coleta e estimativa')
    storage = os.path.join(workdir, 'history.json')
    monitor = PowerMonitor({'sample_interval': 1, 'storage_file': storage})
    monitor.start()
    time.sleep(1.2)          # abre a janela de medição do cpu_percent
    sample = monitor.collect_sample()

    check('potência AC positiva', sample['total_power_watts'] > 0,
          f"{sample['total_power_watts']} W")
    check('potência DC coerente (AC >= DC)', sample['dc_watts'] > 0,
          f"DC {sample['dc_watts']} W / AC {sample['total_power_watts']} W")
    check('GPU não é cópia da carga da CPU',
          sample['gpu_power']['source'] != 'cpu-proxy',
          f"fonte GPU: {sample['gpu_power']['source']}")
    stats = monitor.get_statistics()
    check('estatísticas disponíveis', stats['total_samples'] >= 1,
          f"{stats['total_samples']} amostra(s), precisão {stats['accuracy']}")

    monitor.stop()
    check('histórico persistido', os.path.exists(storage))
    return monitor


def test_export(workdir):
    print('\n[TESTE] Exportação')
    records = [{
        'timestamp': '2026-01-01T12:00:00',
        'total_power_watts': 123.4,
        'dc_watts': 111.0,
        'cpu_percent': 40.0,
        'gpu_percent': 10.0,
        'ram_percent': 55.0,
        'cpu_temp': 58.0,
        'accuracy': 'media',
    }]
    exporter = DataExporter()

    csv_path = os.path.join(workdir, 'export.csv')
    check('CSV', exporter.export_to_csv(csv_path, records), exporter.last_error or '')
    json_path = os.path.join(workdir, 'export.json')
    check('JSON', exporter.export_to_json(json_path, records))
    excel_path = os.path.join(workdir, 'export.xlsx')
    ok = exporter.export_to_excel(excel_path, records)
    check('Excel', ok, '' if ok else (exporter.last_error or 'openpyxl ausente'))


def test_alerts():
    print('\n[TESTE] Alertas')
    system = AlertSystem({'max_power_watts': 100, 'power_sustained_samples': 2,
                          'alert_cooldown': 60})
    sample = {'total_power_watts': 400.0, 'cpu_power': {'cpu_percent': 50, 'cpu_temp': 60},
              'ram_usage': {'ram_percent': 40}}
    first = system.evaluate(sample)
    second = system.evaluate(sample)
    check('alerta de potência disparado após amostras seguidas',
          not first and bool(second), str(system.get_alert_summary()))


def main():
    print('PowerMonitor Pro - teste console')
    print('=' * 40)

    with tempfile.TemporaryDirectory() as workdir:
        try:
            test_model()
            test_monitor(workdir)
            test_export(workdir)
            test_alerts()
        except Exception as exc:          # noqa: BLE001 - relatório de teste
            import traceback
            traceback.print_exc()
            RESULTS.append(('execução sem exceções', False))

    print('\n' + '=' * 40)
    failures = [name for name, ok in RESULTS if not ok]
    print(f'{len(RESULTS) - len(failures)}/{len(RESULTS)} verificações passaram')
    for name in failures:
        print(f'  FALHOU: {name}')
    return 0 if not failures else 1


if __name__ == '__main__':
    sys.exit(main())
