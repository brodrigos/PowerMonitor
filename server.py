"""
PowerMonitor Pro - Servidor Web (API + dashboard)

Correções em relação à versão anterior:
- o coletor roda em uma única thread iniciada por `start()`; antes,
  `get_monitor()` chamava `_monitor_thread()` de dentro do handler HTTP, que
  entrava num `while` infinito e travava a requisição para sempre;
- `ThreadingHTTPServer` em vez de `TCPServer` (um cliente lento não bloqueia
  mais a API);
- sem globais compartilhados: o monitor vive no servidor;
- bind padrão em 0.0.0.0, para o dashboard ser consultado de outro PC na
  mesma rede (ou pelo Tailscale); `--host 127.0.0.1` restringe a esta máquina,
  porque a API não tem autenticação e expõe os processos do sistema. CORS
  desligado por padrão;
- estado e histórico vêm de uma fonte única (`PowerMonitor`), e não de uma
  segunda conta de estatísticas que divergia da primeira.
"""

from __future__ import annotations

import argparse
import http.server
import io
import json
import os
import socket
import socketserver
import sys
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.config_store import apply_to_monitor, load_config, update_config
from modules.data_exporter import DataExporter
from modules.paths import app_dir, resource_dir
from modules.power_monitor import PowerMonitor


def _iso_day(value):
    """Valida uma data `AAAA-MM-DD`; devolve a própria string ou None."""
    text = str(value or '').strip()
    if not text:
        return None
    try:
        datetime.strptime(text, '%Y-%m-%d')
    except ValueError:
        return None
    return text


def filter_records(records, days=0, start=None, end=None):
    """Filtra amostras por intervalo de datas ou pelos últimos `days` dias.

    `start`/`end` são inclusivos (dia inteiro). Sem intervalo e com `days` <= 0
    devolve tudo, para a exportação poder cobrir todo o histórico.
    """
    records = list(records or [])
    if start or end:
        selected = []
        for record in records:
            day = str(record.get('timestamp') or '')[:10]
            if not day:
                continue
            if start and day < start:
                continue
            if end and day > end:
                continue
            selected.append(record)
        return selected
    if days and int(days) > 0:
        cutoff = (datetime.now() - timedelta(days=int(days))).isoformat(timespec='seconds')
        return [record for record in records
                if str(record.get('timestamp') or '') >= cutoff]
    return records


def _local_ipv4_addresses():
    """IPv4 desta máquina na rede local, para mostrar o endereço de acesso."""
    addresses = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            address = info[4][0]
            if address not in addresses and not address.startswith('127.'):
                addresses.append(address)
    except OSError:
        pass
    if not addresses:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(('8.8.8.8', 80))
                address = probe.getsockname()[0]
                if address and not address.startswith('127.'):
                    addresses.append(address)
        except OSError:
            pass
    return addresses


class PowerMonitorHandler(http.server.BaseHTTPRequestHandler):
    server_version = 'PowerMonitor/2.0'
    protocol_version = 'HTTP/1.1'   # toda resposta envia Content-Length

    # ------------------------------------------------------------------ rotas
    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path.rstrip('/') or '/'

        if route == '/':
            return self._serve_file('index.html', 'text/html; charset=utf-8')
        if route == '/api/stats':
            return self._send_json(self.monitor.get_statistics())
        if route == '/api/history':
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get('limit') or ['0'])[0])
            except ValueError:
                limit = 0
            return self._send_json(self.monitor.get_history(limit or None))
        if route == '/api/monthly':
            query = parse_qs(parsed.query)
            try:
                months = int((query.get('months') or ['0'])[0])
            except ValueError:
                months = 0
            return self._send_json(self.monitor.get_monthly_summary(months or None))
        if route == '/api/daily':
            query = parse_qs(parsed.query)
            try:
                days = int((query.get('days') or ['0'])[0])
            except ValueError:
                days = 0
            return self._send_json(self.monitor.get_daily_summary(days or None))
        if route == '/api/plug':
            return self._send_json({
                'smart_plug': self.monitor.plug.status(),
                'auto_calibration': self.monitor.calibrator.status(),
                'calibration': dict(self.monitor.model.calibration),
            })
        if route == '/api/processes':
            return self._send_json(self.monitor.get_process_list(10))
        if route == '/api/info':
            return self._send_json(self.monitor.info())
        if route == '/api/alerts':
            query = parse_qs(parsed.query)
            alerts = self.monitor.get_alerts(50)
            # `meta=1` acrescenta o estado do webhook e do armazenamento, para o
            # dashboard mostrar quando a notificação externa falhou; sem isso a
            # resposta continua sendo a mesma lista de antes.
            if (query.get('meta') or ['0'])[0] in ('1', 'true', 'yes'):
                status = (self.monitor.alert_system.status()
                          if self.monitor.alert_system else None)
                return self._send_json({'alerts': alerts,
                                        'webhook': (status or {}).get('webhook'),
                                        'storage': self.monitor._storage_status()})
            return self._send_json(alerts)
        if route == '/api/collect':
            sample = self.monitor.collect_sample()
            return self._send_json({
                'status': 'collected',
                'timestamp': sample['timestamp'],
                'total_power_watts': sample['total_power_watts'],
                'cpu_power': sample['cpu_power']['cpu_power_watts'],
                'gpu_power': sample['gpu_power']['gpu_power'],
                'accuracy': sample['accuracy'],
            })
        if route == '/api/export':
            return self._export(parsed)
        if route == '/vendor/chart.umd.min.js':
            # Chart.js embutido: o dashboard abre sem internet e sem depender
            # de CDN (arquivo em `vendor/`, também dentro do executável).
            return self._serve_file('vendor/chart.umd.min.js',
                                    'application/javascript; charset=utf-8')
        if route == '/favicon.ico':
            return self._send_body(b'', 'image/x-icon', status=204)

        return self._send_json({'error': 'rota não encontrada', 'path': parsed.path}, status=404)

    def do_POST(self):
        return self._send_json({'error': 'métodos de escrita não são suportados'}, status=405)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Content-Length', '0')
        self.send_header('Allow', 'GET, OPTIONS')
        self._cors_headers()
        self.end_headers()

    # ---------------------------------------------------------------- helpers
    @property
    def monitor(self):
        return self.server.monitor

    def _cors_headers(self):
        if getattr(self.server, 'allow_cors', False):
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')

    def _send_body(self, body, content_type, status=200, cache='no-store', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        if cache:
            self.send_header('Cache-Control', cache)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self._cors_headers()
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self._send_body(body, 'application/json; charset=utf-8', status=status)

    def _serve_file(self, filename, content_type):
        # Em executável, o index.html vem embutido (resource_dir); ao lado do .exe
        # fica a cópia que o usuário pode editar.
        for base in (app_dir(), resource_dir()):
            try:
                with open(os.path.join(base, filename), 'rb') as handle:
                    body = handle.read()
            except OSError:
                continue
            return self._send_body(body, content_type)
        return self._send_body(f'{filename} não encontrado'.encode(), 'text/plain; charset=utf-8', status=404)

    def _export(self, parsed):
        """Baixa o histórico em CSV/JSON direto do dashboard (leitura apenas)."""
        query = parse_qs(parsed.query)
        fmt = (query.get('format') or ['csv'])[0].strip().lower()
        if fmt not in ('csv', 'json'):
            return self._send_json({'error': 'format inválido (use csv ou json)'}, status=400)
        try:
            days = int((query.get('days') or ['30'])[0])
        except ValueError:
            return self._send_json({'error': 'days inválido'}, status=400)
        raw_start = (query.get('start') or [''])[0]
        raw_end = (query.get('end') or [''])[0]
        start, end = _iso_day(raw_start), _iso_day(raw_end)
        if raw_start and start is None:
            return self._send_json({'error': 'start inválido (use AAAA-MM-DD)'}, status=400)
        if raw_end and end is None:
            return self._send_json({'error': 'end inválido (use AAAA-MM-DD)'}, status=400)
        if start and end and start > end:
            return self._send_json({'error': 'start depois de end'}, status=400)

        records = filter_records(self.monitor.get_history(), days=days,
                                 start=start, end=end)
        if not records:
            return self._send_json({'error': 'nenhuma amostra no período'}, status=404)

        buffer = io.StringIO()
        exporter = DataExporter(self.monitor)
        ok = (exporter.export_to_csv(buffer, data=records) if fmt == 'csv'
              else exporter.export_to_json(buffer, data=records))
        if not ok:
            return self._send_json({'error': exporter.last_error or 'falha na exportação'},
                                   status=500)

        content_type = ('text/csv; charset=utf-8' if fmt == 'csv'
                        else 'application/json; charset=utf-8')
        if start or end:
            suffix = f"{start or 'inicio'}_a_{end or 'hoje'}"
        else:
            suffix = datetime.now().strftime('%Y-%m-%d')
        filename = f'powermonitor-{suffix}.{fmt}'
        return self._send_body(buffer.getvalue().encode('utf-8'), content_type,
                               headers={'Content-Disposition':
                                        f'attachment; filename="{filename}"'})

    def log_message(self, format_string, *args):
        if getattr(self.server, 'verbose', False):
            sys.stderr.write('%s - %s\n' % (self.address_string(), format_string % args))


class _ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class PowerMonitorServer:
    def __init__(self, host='0.0.0.0', port=9090, config=None,
                 allow_cors=False, verbose=False):
        self.host = host
        self.port = port
        self.allow_cors = allow_cors
        self.verbose = verbose
        self.monitor_config = dict(config or {})
        self.monitor = None
        self.httpd = None
        self._thread = None
        self._collector = None
        self._started = False
        self._lock = threading.Lock()

    def start(self):
        with self._lock:
            if self._started:
                return self

            user_config = load_config()
            merged = dict(user_config)
            merged.update(self.monitor_config)
            self.monitor = PowerMonitor(
                {'sample_interval': merged.get('sample_interval', 3)},
                calibration_sink=lambda calibration: update_config(
                    {'calibration': calibration}))
            apply_to_monitor(self.monitor, user_config)
            apply_to_monitor(self.monitor, self.monitor_config)

            self._collector = threading.Thread(target=self.monitor.run_loop,
                                               name='power-collector', daemon=True)
            self._collector.start()

            self.httpd = _ThreadingServer((self.host, self.port), PowerMonitorHandler)
            self.httpd.monitor = self.monitor
            self.httpd.allow_cors = self.allow_cors
            self.httpd.verbose = self.verbose

            self._thread = threading.Thread(target=self.httpd.serve_forever,
                                            name='power-http', daemon=True)
            self._thread.start()
            self._started = True

            display_host = 'localhost' if self.host in ('0.0.0.0', '127.0.0.1', '::', '') else self.host
            print(f'PowerMonitor Pro em http://{display_host}:{self.port}')
            if self.host in ('0.0.0.0', ''):
                for address in _local_ipv4_addresses():
                    print(f'  outro PC na mesma rede: http://{address}:{self.port}')
                print('  Tailscale: use o IP 100.x desta máquina (tailscale ip -4) na mesma porta.')
                print('ATENÇÃO: o dashboard não tem autenticação; qualquer máquina que alcance '
                      'esta porta lê os dados do sistema. Use --host 127.0.0.1 para restringir.')
                print('  Se outro PC não conectar, libere a porta no firewall do Windows (README).')
            return self

    def stop(self):
        with self._lock:
            if not self._started:
                return
            if self.monitor:
                self.monitor.request_stop()
            if self.httpd:
                self.httpd.shutdown()
                self.httpd.server_close()
            if self.monitor:
                self.monitor.stop()
            self._started = False

    def serve_forever(self):
        self.start()
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            print('\nEncerrando...')
        finally:
            self.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description='PowerMonitor Pro - servidor web')
    parser.add_argument('--host', default='0.0.0.0',
                        help='interface de escuta (padrão: 0.0.0.0, aceita outro PC na rede; '
                             '127.0.0.1 restringe a esta máquina)')
    parser.add_argument('--port', type=int, default=9090, help='porta (padrão: 9090)')
    parser.add_argument('--allow-cors', action='store_true',
                        help='permite qualquer origem ler a API (necessário só para dashboards externos)')
    parser.add_argument('--verbose', action='store_true', help='loga cada requisição')
    args = parser.parse_args(argv)

    PowerMonitorServer(args.host, args.port, allow_cors=args.allow_cors,
                       verbose=args.verbose).serve_forever()
    return 0


if __name__ == '__main__':
    sys.exit(main())
