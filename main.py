"""
PowerMonitor Pro - Ponto de entrada

Uso:
    python main.py                 # interface gráfica (Tkinter)
    python main.py --web           # dashboard em http://localhost:9090 (aceita a rede)
    python main.py --web --port 8080            # outra porta
    python main.py --web --host 127.0.0.1       # só nesta máquina
    python main.py --once          # uma amostra no terminal (diagnóstico)
    python main.py --calibrate     # calibra o modelo com uma medição externa

Não instala nada automaticamente: a versão anterior rodava `pip install` dentro
do app (com o pip errado, sem tratar falha e, na interface, retornando erro
mesmo quando a instalação dava certo).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def missing_dependencies(include_tkinter=False):
    required = ['psutil']
    if include_tkinter:
        required.append('tkinter')
    return [name for name in required if importlib.util.find_spec(name) is None]


def _report_missing(missing, include_tkinter=False):
    print('[ERRO] Dependências ausentes: ' + ', '.join(missing))
    print('       Instale com: pip install -r requirements.txt')
    if include_tkinter and 'tkinter' in missing:
        print('       tkinter vem com o Python; no Linux: sudo apt install python3-tk')


def _build_monitor(config_path=None):
    """Monitor recém-criado já com a configuração do disco (partida do app)."""
    from modules.config_store import apply_to_monitor, load_config
    from modules.power_monitor import PowerMonitor

    monitor = PowerMonitor({'sample_interval': 1})
    apply_to_monitor(monitor, load_config(config_path))
    return monitor


def run_once():
    """Coleta uma amostra e imprime o detalhamento (útil para conferir o modelo)."""
    monitor = _build_monitor()
    monitor.start()
    time.sleep(1.2)     # deixa a janela do cpu_percent e do RAPL abrir
    sample = monitor.collect_sample()
    monitor.stop()

    summary = {
        'timestamp': sample['timestamp'],
        'cpu_percent': sample['cpu_power']['cpu_percent'],
        'gpu_percent': sample['gpu_power']['gpu_load'],
        'ram_percent': sample['ram_usage']['ram_percent'],
        'cpu_temp': sample['cpu_power']['cpu_temp'],
        'cpu_temp_fonte': monitor.temperature.status()['source'] or 'nenhuma',
        'cpu_watts': sample['power']['cpu_watts'],
        'gpu_watts': sample['power']['gpu_watts'],
        'platform_watts': sample['power']['platform_watts'],
        'dc_watts': sample['power']['dc_watts'],
        'psu_efficiency': sample['power']['psu_efficiency'],
        'ac_watts': sample['power']['ac_watts'],
        'fontes': sample['power']['sources'],
        'confianca': sample['power']['confidence'],
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def _average_estimate(monitor, seconds=8.0):
    samples = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        samples.append(monitor.collect_sample()['total_power_watts'])
        time.sleep(1.0)
    return sum(samples) / len(samples)


def run_calibration():
    """Ajusta escala/offset do modelo contra uma medição real (tomada/medidor)."""
    if not sys.stdin.isatty():
        print('[ERRO] --calibrate precisa de um terminal interativo.')
        return 1

    from modules.config_store import load_config, update_config

    monitor = _build_monitor()
    saved_calibration = dict(monitor.model.calibration)
    monitor.model.set_calibration(1.0, 0.0)   # calibra sobre o modelo "cru"
    monitor.start()

    print('Calibração do PowerMonitor')
    print('=' * 45)
    print('Você vai precisar de uma leitura real de potência (tomada inteligente,')
    print('medidor de painel ou uma estimativa confiável do consumo total).')
    print('A calibração usa 2 ou 3 pontos em cargas diferentes.\n')

    points = []
    steps = (
        ('ocioso', 'feche jogos e deixe o PC parado alguns minutos'),
        ('carga média', 'abra um jogo, compilação ou benchmark e mantenha rodando'),
    )
    for label, instruction in steps:
        input(f'> Estado "{label}": {instruction}. Pressione Enter para medir... ')
        estimated = _average_estimate(monitor, seconds=8)
        print(f'  Estimativa do modelo: {estimated:.1f} W')
        try:
            measured = float(input('  Valor medido na tomada (W): ').strip().replace(',', '.'))
        except ValueError:
            print('[ERRO] valor inválido; calibração cancelada.')
            monitor.stop()
            monitor.model.set_calibration(saved_calibration.get('scale'),
                                          saved_calibration.get('offset_watts'))
            return 1
        points.append((estimated, measured))

    from modules.power_model import fit_calibration

    fit = fit_calibration(points)
    if not fit:
        print('[ERRO] não foi possível ajustar (os dois pontos precisam ser diferentes).')
        monitor.stop()
        return 1

    monitor.model.set_calibration(fit['scale'], fit['offset_watts'])
    update_config({'calibration': {'scale': fit['scale'], 'offset_watts': fit['offset_watts']}})
    monitor.stop()

    print('\nCalibração concluída:')
    print(f'  escala = {fit["scale"]}, offset = {fit["offset_watts"]} W (R² = {fit["r2"]})')
    print('  Salvo em data/config.json. Os próximos valores já saem corrigidos.')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='powermonitor',
                                     description='PowerMonitor Pro - consumo elétrico estimado')
    parser.add_argument('--web', action='store_true', help='abre o servidor web em vez da interface gráfica')
    parser.add_argument('--host', default='0.0.0.0',
                        help='interface do servidor web (padrão: 0.0.0.0, aceita outro PC na rede; '
                             '127.0.0.1 restringe a esta máquina)')
    parser.add_argument('--port', type=int, default=9090, help='porta do servidor web (padrão: 9090)')
    parser.add_argument('--allow-cors', action='store_true', help='libera CORS para dashboards externos')
    parser.add_argument('--verbose', action='store_true', help='loga as requisições HTTP')
    parser.add_argument('--once', action='store_true', help='coleta uma amostra e imprime o detalhamento')
    parser.add_argument('--calibrate', action='store_true', help='calibra o modelo com uma medição externa')
    args = parser.parse_args(argv)

    missing = missing_dependencies(include_tkinter=not (args.web or args.once or args.calibrate))
    if missing:
        _report_missing(missing, include_tkinter=not args.web)
        return 1

    if args.once:
        return run_once()
    if args.calibrate:
        return run_calibration()
    if args.web:
        from server import PowerMonitorServer
        PowerMonitorServer(args.host, args.port, allow_cors=args.allow_cors,
                           verbose=args.verbose).serve_forever()
        return 0

    try:
        from ui.main import main as ui_main
    except ImportError as exc:
        print(f'[ERRO] Não foi possível carregar a interface gráfica: {exc}')
        print('       Use python main.py --web para o dashboard no navegador.')
        return 1

    ui_main()
    return 0


if __name__ == '__main__':
    sys.exit(main())
