"""
PowerMonitor - Sistema de alertas

Recebe as amostras já coletadas pelo PowerMonitor (`evaluate`) em vez de fazer
o seu próprio loop com psutil. Isso evita duas threads disputando
`psutil.cpu_percent()` (que mede uma janela desde a última chamada, ou seja,
cada consumidor estragava a medição do outro) e permite alertar sobre a
potência estimada, que antes era configurada mas nunca verificada.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime

DEFAULT_CONFIG = {
    'max_power_watts': 250.0,
    'max_temperature': 85.0,
    'max_cpu_percent': 95.0,
    'max_ram_percent': 92.0,
    'alert_cooldown': 300.0,   # segundos de silêncio por tipo de alerta
    'max_alerts': 200,
    'enabled': True,
    'power_sustained_samples': 3,  # amostras consecutivas acima do limite
    # Notificação externa: o dashboard sem janela (serviço) não tem ninguém
    # olhando, então o alerta precisa sair da máquina.
    'webhook': {
        'url': '',              # Discord/Slack/endpoint genérico (HTTP POST JSON)
        'format': 'generic',    # discord | slack | telegram | generic
        'timeout': 5.0,
        'telegram_bot_token': '',
        'telegram_chat_id': '',
    },
}


def _post_json(url, payload, timeout=5.0):
    """POST JSON minimo, sem dependência nova (usado pelo webhook)."""
    import urllib.request

    data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(url, data=data, method='POST',
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=float(timeout or 5.0)) as response:
        return response.status


class AlertSystem:
    def __init__(self, config=None, sender=None, background=True, store=None):
        self.config = dict(DEFAULT_CONFIG)
        self.config.update(config or {})
        # `store` é o `HistoryStore` do PowerMonitor: com ele o alerta e o
        # resultado do webhook sobrevivem ao reinício (o serviço roda por
        # semanas e a lista em memória não conta o que aconteceu ontem).
        self.store = store
        self.alerts = []
        self._last_triggered = {}
        self._power_streak = 0
        # `sender` existe para os testes: fora deles o padrão é HTTP POST.
        self._sender = sender or _post_json
        self.background = background
        self.last_webhook_error = None
        self.last_webhook_at = None

    # ------------------------------------------------------------------ entrada
    def evaluate(self, sample):
        """Avalia uma amostra completa do PowerMonitor e dispara alertas."""
        if not self.config.get('enabled', True):
            return []

        triggered = []
        power = sample.get('total_power_watts') or 0.0
        max_power = float(self.config.get('max_power_watts') or 0)

        if max_power > 0 and power > max_power:
            self._power_streak += 1
        else:
            self._power_streak = 0

        if max_power > 0 and self._power_streak >= int(self.config.get('power_sustained_samples') or 1):
            alert = self._trigger(
                'power_high',
                f'Consumo em ~{power:.0f} W (limite: {max_power:.0f} W)',
                'warning',
            )
            if alert:
                triggered.append(alert)

        cpu_percent = sample.get('cpu_power', {}).get('cpu_percent') or 0
        if cpu_percent > float(self.config.get('max_cpu_percent') or 101):
            alert = self._trigger('cpu_high', f'CPU em {cpu_percent:.0f}%', 'warning')
            if alert:
                triggered.append(alert)

        ram_percent = sample.get('ram_usage', {}).get('ram_percent') or 0
        if ram_percent > float(self.config.get('max_ram_percent') or 101):
            alert = self._trigger('ram_high', f'RAM em {ram_percent:.0f}%', 'warning')
            if alert:
                triggered.append(alert)

        temperature = sample.get('cpu_power', {}).get('cpu_temp')
        if temperature and temperature > float(self.config.get('max_temperature') or 101):
            alert = self._trigger('temp_high', f'CPU a {temperature:.0f}°C', 'critical')
            if alert:
                triggered.append(alert)

        return triggered

    # ----------------------------------------------------------------- internos
    def _trigger(self, alert_type, message, severity='warning'):
        if self._is_duplicate(alert_type):
            return None

        alert = {
            'timestamp': datetime.now().isoformat(timespec='seconds'),
            'type': alert_type,
            'message': message,
            'severity': severity,
        }
        self.alerts.append(alert)
        self._last_triggered[alert_type] = datetime.now()
        limit = int(self.config.get('max_alerts') or 200)
        if len(self.alerts) > limit:
            self.alerts = self.alerts[-limit:]
        print(f'[ALERTA] [{severity.upper()}] {message}')
        self._persist(alert, 'pending' if self._webhook_configured() else 'skipped')
        self._notify(alert)
        return alert

    def _webhook_configured(self):
        """Há para onde mandar? (telegram precisa de bot e chat)."""
        webhook = self.webhook_config()
        fmt = str(webhook.get('format') or 'generic').lower()
        if fmt == 'telegram':
            return bool(str(webhook.get('telegram_bot_token') or '').strip()
                        and str(webhook.get('telegram_chat_id') or '').strip())
        return bool(str(webhook.get('url') or '').strip())

    def _persist(self, alert, status, error=None):
        """Grava o alerta com o estado do envio; nunca derruba a coleta."""
        if self.store is None:
            return
        try:
            self.store.insert_alert(alert, status, error)
        except Exception as exc:      # banco travado não pode parar o monitor
            self.last_webhook_error = f'falha ao gravar alerta: {exc}'

    # ----------------------------------------------------------------- webhook
    def webhook_config(self):
        webhook = self.config.get('webhook')
        return dict(webhook) if isinstance(webhook, dict) else {}

    def _webhook_request(self, alert, webhook):
        """Monta `(url, payload)` para o formato configurado."""
        text = (f"[PowerMonitor] {alert['severity'].upper()}: {alert['message']} "
                f"({alert['timestamp']})")
        fmt = str(webhook.get('format') or 'generic').lower()
        if fmt == 'telegram':
            token = str(webhook.get('telegram_bot_token') or '').strip()
            chat_id = str(webhook.get('telegram_chat_id') or '').strip()
            if not token or not chat_id:
                return None, None
            return (f'https://api.telegram.org/bot{token}/sendMessage',
                    {'chat_id': chat_id, 'text': text})
        url = str(webhook.get('url') or '').strip()
        if not url:
            return None, None
        if fmt == 'discord':
            return url, {'content': text}
        if fmt == 'slack':
            return url, {'text': text}
        return url, {'text': text, 'severity': alert['severity'], 'type': alert['type'],
                     'timestamp': alert['timestamp'], 'source': 'powermonitor'}

    def _notify(self, alert):
        """Envia o alerta em segundo plano (nunca segura a coleta)."""
        webhook = self.webhook_config()
        url, payload = self._webhook_request(alert, webhook)
        if not url:
            return None
        timeout = webhook.get('timeout') or 5.0
        if self.background:
            threading.Thread(target=self._post, args=(alert, url, payload, timeout),
                             name='alert-webhook', daemon=True).start()
            return None
        return self._post(alert, url, payload, timeout)

    def _post(self, alert, url, payload, timeout):
        try:
            self._sender(url, payload, timeout)
            self.last_webhook_error = None
            status = 'sent'
        except Exception as exc:
            self.last_webhook_error = f'{type(exc).__name__}: {exc}'
            status = 'failed'
        self.last_webhook_at = datetime.now().isoformat(timespec='seconds')
        self._persist(alert, status, self.last_webhook_error)
        return self.last_webhook_error

    def _is_duplicate(self, alert_type):
        last = self._last_triggered.get(alert_type)
        if not last:
            return False
        cooldown = float(self.config.get('alert_cooldown') or 0)
        return (datetime.now() - last).total_seconds() < cooldown

    # ------------------------------------------------------------------ consulta
    def get_alerts(self, limit=50):
        return self.alerts[-limit:]

    def history(self, limit=50):
        """Alertas gravados no banco (inclui os de execuções anteriores)."""
        if self.store is not None:
            try:
                return self.store.load_alerts(limit)
            except Exception:
                pass
        return self.get_alerts(limit)

    def clear_alerts(self):
        self.alerts = []
        self._last_triggered = {}
        self._power_streak = 0

    def update_config(self, new_config):
        self.config.update(new_config or {})

    def status(self):
        """Estado para `GET /api/info` (webhook configurado, erro, último envio)."""
        webhook = self.webhook_config()
        fmt = str(webhook.get('format') or 'generic').lower()
        configured = bool(str(webhook.get('url') or '').strip())
        if fmt == 'telegram':
            configured = bool(webhook.get('telegram_bot_token') and webhook.get('telegram_chat_id'))
        stored = None
        if self.store is not None:
            try:
                stored = self.store.count_alerts()
            except Exception:
                stored = None
        return {
            'enabled': bool(self.config.get('enabled', True)),
            'count': len(self.alerts),
            'stored': stored,
            'last': self.alerts[-1] if self.alerts else None,
            'webhook': {
                'configured': configured,
                'format': webhook.get('format') or None,
                'last_error': self.last_webhook_error,
                'last_at': self.last_webhook_at,
            },
        }

    def get_alert_summary(self):
        if not self.alerts:
            return 'Nenhum alerta registrado nesta sessão.'
        counts = {}
        for alert in self.alerts:
            counts[alert['type']] = counts.get(alert['type'], 0) + 1
        lines = [f'Total de alertas: {len(self.alerts)}']
        for alert_type, count in sorted(counts.items()):
            lines.append(f'  {alert_type}: {count}')
        return '\n'.join(lines)
