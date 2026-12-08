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
import math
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
from modules.power_model import normalise_psu_rating
from modules.power_monitor import PowerMonitor
from modules.version import __version__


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


WEB_PSU_RATINGS = ('80plus', 'bronze', 'silver', 'gold', 'platinum', 'titanium')
WEB_PLUG_TYPES = ('shelly', 'tasmota', 'generic')
WEBHOOK_FORMATS = ('generic', 'discord', 'slack', 'telegram')


def _number(value, label, minimum=None, maximum=None, integer=False):
    """Converte e valida um número vindo do formulário web."""
    if isinstance(value, bool) or value is None or str(value).strip() == '':
        raise ValueError(f'{label}: informe um número.')
    try:
        number = float(str(value).strip().replace(',', '.'))
    except (TypeError, ValueError):
        raise ValueError(f'{label}: informe um número.')
    if not math.isfinite(number):
        raise ValueError(f'{label}: número inválido.')
    if minimum is not None and number < minimum:
        raise ValueError(f'{label}: mínimo {minimum}.')
    if maximum is not None and number > maximum:
        raise ValueError(f'{label}: máximo {maximum}.')
    if integer:
        if number != int(number):
            raise ValueError(f'{label}: use um número inteiro.')
        return int(number)
    return number


def _boolean(value, label):
    """Aceita booleano do JSON e também as formas que um formulário manda."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ('true', '1', 'sim', 'yes', 'on'):
        return True
    if text in ('false', '0', 'nao', 'não', 'no', 'off'):
        return False
    raise ValueError(f'{label}: use verdadeiro ou falso.')


def _http_url(value, label, required=False):
    text = str(value or '').strip()
    if not text:
        if required:
            raise ValueError(f'{label}: informe uma URL.')
        return ''
    parsed = urlparse(text)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError(f'{label}: use uma URL http:// ou https://.')
    return text


def _deep_copy(value):
    return json.loads(json.dumps(value))


def _config_payload(monitor):
    """Estado que o dashboard precisa para preencher as duas janelas."""
    alerts = {}
    if monitor.alert_system is not None:
        alerts = _deep_copy(monitor.alert_system.config)
        webhook = dict(alerts.get('webhook') or {})
        token_set = bool(str(webhook.get('telegram_bot_token') or '').strip())
        url_set = bool(str(webhook.get('url') or '').strip())
        # Nem o token nem a URL do webhook voltam para o navegador: a API não
        # tem login e qualquer máquina na rede poderia usá-los. O formulário
        # mantém o valor atual quando o campo é enviado vazio; a URL só é
        # apagada com a opção explícita de remover.
        webhook['telegram_bot_token'] = ''
        webhook['telegram_bot_token_set'] = token_set
        webhook['url'] = ''
        webhook['url_set'] = url_set
        alerts['webhook'] = webhook
    profile = _deep_copy(monitor.profile)
    psu = profile.get('psu') if isinstance(profile, dict) else None
    if isinstance(psu, dict):
        # O formulário só conhece as chaves canônicas; uma configuração antiga
        # com "80+ Gold" continua abrindo com a opção Gold selecionada.
        psu['rating'] = normalise_psu_rating(psu.get('rating'))
    cost = dict(monitor.cost)
    cost['price_per_kwh'] = round(float(cost.get('price_per_kwh') or 0), 6)
    return {
        'version': __version__,
        'sample_interval': monitor.config.get('sample_interval'),
        'retention_days': monitor.config.get('retention_days', 0),
        'cost': cost,
        'profile': profile,
        'calibration': dict(monitor.model.calibration),
        'plug': dict(monitor.plug.config),
        'alerts': alerts,
        'storage': monitor._storage_status(),
    }


def _validate_web_config(monitor, data):
    """Valida o JSON do formulário e devolve (atualizações, erros).

    Só as chaves enviadas são alteradas; o resto da configuração fica como
    está. Os erros são acumulados para o formulário mostrar todos de uma vez.
    """
    updates = {}
    errors = []

    def number(target, key, value, label, minimum=None, maximum=None, integer=False):
        try:
            target[key] = _number(value, label, minimum, maximum, integer)
        except ValueError as exc:
            errors.append(str(exc))

    if 'sample_interval' in data:
        target = {}
        number(target, 'sample_interval', data['sample_interval'],
               'Intervalo de amostragem', 0.5, 3600)
        updates.update(target)

    if 'retention_days' in data:
        target = {}
        number(target, 'retention_days', data['retention_days'],
               'Retenção', 0, 36500, integer=True)
        updates.update(target)

    raw_cost = data.get('cost')
    if raw_cost is not None:
        if not isinstance(raw_cost, dict):
            errors.append('Custo: envie um objeto com price_per_kwh e currency.')
        else:
            cost = {}
            if 'price_per_kwh' in raw_cost:
                number(cost, 'price_per_kwh', raw_cost['price_per_kwh'],
                       'Preço do kWh', 0, 1000)
            raw_currency = raw_cost.get('currency')
            code = None
            if isinstance(raw_currency, dict):
                code = raw_currency.get('code')
            elif raw_currency is not None:
                code = raw_currency
            if code is not None:
                code = str(code).strip().upper()
                if len(code) != 3 or not code.isalpha():
                    errors.append('Moeda: use o código ISO de 3 letras (ex.: USD).')
                else:
                    cost['currency'] = {'code': code, 'symbol': ''}
            if cost:
                updates['cost'] = cost

    raw_profile = data.get('profile')
    if raw_profile is not None:
        if not isinstance(raw_profile, dict):
            errors.append('Perfil: envie um objeto.')
        else:
            profile = {}
            sections = (
                ('cpu', (('tdp_watts', 'TDP da CPU', 0, 5000),)),
                ('gpu', (('tdp_watts', 'TDP da GPU', 0, 5000),)),
                ('psu', (('watts', 'Potência da fonte', 0, 10000),)),
            )
            for section, fields in sections:
                raw_section = raw_profile.get(section)
                if raw_section is None:
                    continue
                if not isinstance(raw_section, dict):
                    errors.append(f'Perfil {section}: envie um objeto.')
                    continue
                for key, label, minimum, maximum in fields:
                    if key in raw_section:
                        number(profile.setdefault(section, {}), key,
                               raw_section[key], label, minimum, maximum)
                if section == 'psu' and 'rating' in raw_section:
                    rating = str(raw_section['rating'] or '').strip().lower()
                    if rating not in WEB_PSU_RATINGS:
                        errors.append('Selo da fonte: use ' + ', '.join(WEB_PSU_RATINGS) + '.')
                    else:
                        profile.setdefault('psu', {})['rating'] = rating
            if 'monitor_watts' in raw_profile:
                number(profile, 'monitor_watts', raw_profile['monitor_watts'],
                       'Potência do monitor', 0, 2000)
            if profile:
                updates['profile'] = profile

    raw_calibration = data.get('calibration')
    if raw_calibration is not None:
        if not isinstance(raw_calibration, dict):
            errors.append('Calibração: envie um objeto.')
        else:
            calibration = {}
            if 'scale' in raw_calibration:
                number(calibration, 'scale', raw_calibration['scale'],
                       'Escala de calibração', 0.5, 2.0)
            if 'offset_watts' in raw_calibration:
                number(calibration, 'offset_watts', raw_calibration['offset_watts'],
                       'Offset de calibração', -200, 200)
            if calibration:
                updates['calibration'] = calibration

    raw_plug = data.get('plug')
    if raw_plug is not None:
        if not isinstance(raw_plug, dict):
            errors.append('Tomada: envie um objeto.')
        else:
            plug = dict(monitor.plug.config)
            if 'url' in raw_plug:
                try:
                    plug['url'] = _http_url(raw_plug['url'], 'Tomada (URL)')
                except ValueError as exc:
                    errors.append(str(exc))
            if 'type' in raw_plug:
                kind = str(raw_plug['type'] or '').strip().lower()
                if kind not in WEB_PLUG_TYPES:
                    errors.append('Tomada: use ' + ', '.join(WEB_PLUG_TYPES) + '.')
                else:
                    plug['type'] = kind
            plug['enabled'] = bool(str(plug.get('url') or '').strip())
            updates['plug'] = plug

    raw_alerts = data.get('alerts')
    if raw_alerts is not None:
        if not isinstance(raw_alerts, dict):
            errors.append('Alertas: envie um objeto.')
        else:
            current = {}
            if monitor.alert_system is not None:
                current = _deep_copy(monitor.alert_system.config)
            alerts = dict(current)
            if 'enabled' in raw_alerts:
                try:
                    alerts['enabled'] = _boolean(raw_alerts['enabled'], 'Alertas ativos')
                except ValueError as exc:
                    errors.append(str(exc))
            numeric = (
                ('max_power_watts', 'Potência máxima', 0, 100000, False),
                ('max_temperature', 'Temperatura máxima', 0, 150, False),
                ('max_cpu_percent', 'CPU máxima', 0, 100, False),
                ('max_ram_percent', 'RAM máxima', 0, 100, False),
                ('alert_cooldown', 'Intervalo entre alertas', 0, 86400, False),
                ('power_sustained_samples', 'Amostras consecutivas', 1, 100, True),
                ('max_alerts', 'Máximo de alertas', 1, 10000, True),
            )
            for key, label, minimum, maximum, integer in numeric:
                if key in raw_alerts:
                    number(alerts, key, raw_alerts[key], label,
                           minimum, maximum, integer)
            raw_webhook = raw_alerts.get('webhook')
            if raw_webhook is not None:
                if not isinstance(raw_webhook, dict):
                    errors.append('Webhook: envie um objeto.')
                else:
                    webhook = dict(alerts.get('webhook') or {})
                    if 'format' in raw_webhook:
                        fmt = str(raw_webhook['format'] or '').strip().lower()
                        if fmt not in WEBHOOK_FORMATS:
                            errors.append('Webhook: formato inválido.')
                        else:
                            webhook['format'] = fmt
                    clear_url = False
                    if 'clear_url' in raw_webhook:
                        try:
                            clear_url = _boolean(raw_webhook['clear_url'], 'Remover URL')
                        except ValueError as exc:
                            errors.append(str(exc))
                    if clear_url:
                        webhook['url'] = ''
                    elif 'url' in raw_webhook:
                        try:
                            url = _http_url(raw_webhook['url'], 'Webhook (URL)')
                        except ValueError as exc:
                            errors.append(str(exc))
                        else:
                            # Vazio mantém a URL já gravada; para apagar, o
                            # formulário manda clear_url=true.
                            if url:
                                webhook['url'] = url
                    if 'timeout' in raw_webhook:
                        timeout = {}
                        number(timeout, 'timeout', raw_webhook['timeout'],
                               'Timeout do webhook', 1, 60)
                        webhook.update(timeout)
                    if 'telegram_chat_id' in raw_webhook:
                        webhook['telegram_chat_id'] = str(
                            raw_webhook['telegram_chat_id'] or '').strip()
                    if 'telegram_bot_token' in raw_webhook:
                        token = str(raw_webhook['telegram_bot_token'] or '').strip()
                        if token:
                            webhook['telegram_bot_token'] = token
                        # Vazio preserva o token que já estava gravado.
                    alerts['webhook'] = webhook
            updates['alerts'] = alerts

    return updates, errors


def _profile_paths(profile):
    """Achata o perfil para o formato aceito por `PowerMonitor.update_settings`."""
    paths = {}
    for key, value in (profile or {}).items():
        if isinstance(value, dict):
            for child, child_value in value.items():
                paths[f'{key}.{child}'] = child_value
        else:
            paths[key] = value
    return paths


def _apply_web_config(monitor, updates):
    if 'sample_interval' in updates:
        monitor.update_settings(sample_interval=updates['sample_interval'])
    if 'retention_days' in updates:
        monitor.config['retention_days'] = int(updates['retention_days'])
    if 'calibration' in updates:
        monitor.update_settings(calibration=updates['calibration'])
    if 'profile' in updates:
        monitor.update_settings(profile_updates=_profile_paths(updates['profile']))
    if 'cost' in updates:
        cost = updates['cost']
        currency = cost.get('currency') or {}
        monitor.set_cost(cost.get('price_per_kwh'), currency.get('code'), '')
    if 'plug' in updates:
        monitor.plug.update_config(updates['plug'])
        monitor.config['plug'] = dict(monitor.plug.config)
    if 'alerts' in updates and monitor.alert_system is not None:
        monitor.alert_system.update_config(updates['alerts'])


def _persist_web_config(monitor, updates):
    """Monta só o que foi alterado, já normalizado pelo monitor."""
    payload = {}
    if 'sample_interval' in updates:
        payload['sample_interval'] = updates['sample_interval']
    if 'retention_days' in updates:
        payload['retention_days'] = updates['retention_days']
    if 'calibration' in updates:
        payload['calibration'] = dict(monitor.model.calibration)
    if 'profile' in updates:
        payload['profile'] = updates['profile']
    if 'cost' in updates:
        payload['cost'] = dict(monitor.cost)
    if 'plug' in updates:
        payload['plug'] = dict(monitor.plug.config)
    if 'alerts' in updates:
        payload['alerts'] = updates['alerts']
    return payload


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
            return self._serve_index()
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
        if route == '/api/config':
            if self.monitor is None:
                return self._send_json({'error': 'monitor indisponível'}, status=503)
            return self._send_json(_config_payload(self.monitor))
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
        parsed = urlparse(self.path)
        route = parsed.path.rstrip('/') or '/'
        if route == '/api/config':
            return self._save_config()
        return self._send_json({'error': 'métodos de escrita não são suportados'}, status=405)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Content-Length', '0')
        self.send_header('Allow', 'GET, POST, OPTIONS')
        self._cors_headers()
        self.end_headers()

    # ---------------------------------------------------------------- helpers
    @property
    def monitor(self):
        return self.server.monitor

    def _cors_headers(self):
        if getattr(self.server, 'allow_cors', False):
            self.send_header('Access-Control-Allow-Origin', '*')
            # CORS é para dashboards externos lerem a API; escrita continua
            # só na mesma origem (o POST não aparece no preflight).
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

    def _read_json(self):
        """Lê um corpo JSON pequeno; o formulário web é o único cliente."""
        content_type = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if content_type != 'application/json':
            raise ValueError('Envie JSON com Content-Type: application/json.')
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except (TypeError, ValueError):
            raise ValueError('Content-Length inválido.')
        if length <= 0:
            raise ValueError('Corpo vazio.')
        if length > 1_000_000:
            raise ValueError('Corpo grande demais.')
        try:
            data = json.loads(self.rfile.read(length).decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('JSON inválido.')
        if not isinstance(data, dict):
            raise ValueError('O JSON deve ser um objeto.')
        return data

    def _save_config(self):
        """Aplica e persiste as configurações enviadas pelo dashboard."""
        if self.monitor is None:
            return self._send_json({'error': 'monitor indisponível'}, status=503)
        # O CORS não anuncia POST no preflight, então um navegador de outra
        # origem não consegue enviar JSON para cá. Não comparamos Origin com
        # Host: atrás de um proxy (como o preview) eles são diferentes, e a
        # API sem login já é documentada como confiável só na rede local.
        try:
            data = self._read_json()
        except ValueError as exc:
            return self._send_json({'error': str(exc)}, status=400)

        updates, errors = _validate_web_config(self.monitor, data)
        if errors:
            return self._send_json({'error': 'Configuração inválida.',
                                    'fields': errors}, status=400)
        if not updates:
            return self._send_json({'error': 'Nenhuma configuração enviada.'}, status=400)

        try:
            _apply_web_config(self.monitor, updates)
            update_config(_persist_web_config(self.monitor, updates))
        except (OSError, TypeError, ValueError) as exc:
            return self._send_json({'error': f'Falha ao salvar: {exc}'}, status=500)

        payload = _config_payload(self.monitor)
        payload['ok'] = True
        return self._send_json(payload)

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

    def _serve_index(self):
        """Serve o dashboard com a versão já no HTML.

        O JS continua atualizando o título depois de /api/stats, mas a versão
        aparece mesmo antes da primeira resposta (ou se a API falhar).
        """
        for base in (app_dir(), resource_dir()):
            try:
                with open(os.path.join(base, 'index.html'), 'r', encoding='utf-8') as handle:
                    body = handle.read()
            except OSError:
                continue
            body = body.replace('<title>PowerMonitor Pro</title>',
                                f'<title>PowerMonitor Pro v{__version__}</title>')
            body = body.replace('id="appVersion">v—<',
                                f'id="appVersion">v{__version__}<')
            return self._send_body(body.encode('utf-8'), 'text/html; charset=utf-8')
        return self._send_body('index.html não encontrado'.encode(),
                               'text/plain; charset=utf-8', status=404)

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
                # O dashboard é a interface principal: grava cada amostra no
                # SQLite em vez de esperar o lote de 20 usado pela CLI/GUI.
                # Assim o histórico não se perde se o serviço for interrompido.
                {'sample_interval': merged.get('sample_interval', 3),
                 'persist_every': 1},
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
            print(f'PowerMonitor Pro {__version__} em http://{display_host}:{self.port}')
            print(f'  histórico SQLite: {self.monitor.db_path}')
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
