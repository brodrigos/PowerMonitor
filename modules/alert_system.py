"""
PowerMonitor - Sistema de alertas

Recebe as amostras já coletadas pelo PowerMonitor (`evaluate`) em vez de fazer
o seu próprio loop com psutil. Isso evita duas threads disputando
`psutil.cpu_percent()` (que mede uma janela desde a última chamada, ou seja,
cada consumidor estragava a medição do outro) e permite alertar sobre a
potência estimada, que antes era configurada mas nunca verificada.
"""

from __future__ import annotations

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
}


class AlertSystem:
    def __init__(self, config=None):
        self.config = dict(DEFAULT_CONFIG)
        self.config.update(config or {})
        self.alerts = []
        self._last_triggered = {}
        self._power_streak = 0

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
        return alert

    def _is_duplicate(self, alert_type):
        last = self._last_triggered.get(alert_type)
        if not last:
            return False
        cooldown = float(self.config.get('alert_cooldown') or 0)
        return (datetime.now() - last).total_seconds() < cooldown

    # ------------------------------------------------------------------ consulta
    def get_alerts(self, limit=50):
        return self.alerts[-limit:]

    def clear_alerts(self):
        self.alerts = []
        self._last_triggered = {}
        self._power_streak = 0

    def update_config(self, new_config):
        self.config.update(new_config or {})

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
