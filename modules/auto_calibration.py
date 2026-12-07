"""
PowerMonitor - Calibração automática com base em uma tomada inteligente

O `--calibrate` pede duas leituras na mão e vale para aquele momento. Quando há
uma tomada inteligente lendo a potência real o tempo todo, dá para ajustar
escala e offset continuamente — desde que o ajuste seja conservador:

- só com pares suficientes (`min_pairs`) e em cargas variadas (amplitude
  mínima em watts), senão o ajuste "aprende" um único ponto;
- só quando o R² do ajuste é alto (`min_r2`);
- só quando ele reduz de fato o erro médio em relação à calibração atual
  (`min_gain`);
- no máximo uma vez por `apply_every` segundos.

Sem essas travas a calibração automática fica pior que a manual: dois pontos
próximos em carga baixa produzem uma reta instável que estraga todo o resto.
"""

from __future__ import annotations

from modules.power_model import fit_calibration

DEFAULT_CONFIG = {
    'enabled': True,
    'min_pairs': 120,
    'min_r2': 0.90,
    'min_gain': 0.05,       # 5% de melhora no erro médio absoluto
    'min_spread_watts': 40.0,
    'max_pairs': 2000,
    'apply_every': 3600.0,
}


class AutoCalibrator:
    def __init__(self, config=None):
        self.config = dict(DEFAULT_CONFIG)
        self.config.update(config or {})
        self.pairs = []
        self.last_pair = None
        self.last_applied = None
        self.last_proposal = None
        self.last_error = None

    @property
    def enabled(self):
        return bool(self.config.get('enabled', True))

    def update_config(self, config):
        self.config.update(config or {})

    def add_pair(self, model_watts, measured_watts):
        """Acumula um par (estimativa crua, medição real), descartando ruído."""
        try:
            model_watts = float(model_watts)
            measured_watts = float(measured_watts)
        except (TypeError, ValueError):
            return None
        if model_watts <= 0 or measured_watts < 0:
            return None
        self.pairs.append((model_watts, measured_watts))
        limit = int(self.config.get('max_pairs') or 2000)
        if len(self.pairs) > limit:
            self.pairs = self.pairs[-limit:]
        self.last_pair = {'model_watts': round(model_watts, 2),
                          'measured_watts': round(measured_watts, 2)}
        return self.last_pair

    def _error(self, scale, offset, pairs=None):
        pairs = pairs if pairs is not None else self.pairs
        if not pairs:
            return 0.0
        return sum(abs(y - (x * scale + offset)) for x, y in pairs) / len(pairs)

    def propose(self, current=None):
        """Devolve o ajuste proposto, ou `None` se ainda não vale a pena."""
        if not self.enabled:
            return None
        if len(self.pairs) < int(self.config.get('min_pairs') or 120):
            return None

        xs = [pair[0] for pair in self.pairs]
        spread = max(xs) - min(xs)
        if spread < float(self.config.get('min_spread_watts') or 40.0):
            return None

        fit = fit_calibration(self.pairs)
        if not fit or fit['r2'] < float(self.config.get('min_r2') or 0.9):
            return None

        current = current or {'scale': 1.0, 'offset_watts': 0.0}
        current_scale = float(current.get('scale') or 1.0)
        current_offset = float(current.get('offset_watts') or 0.0)
        error_current = self._error(current_scale, current_offset)
        if error_current <= 0:
            return None       # a calibração atual já acerta tudo: não há ganho
        error_new = self._error(fit['scale'], fit['offset_watts'])
        gain = 1.0 - error_new / error_current
        if gain < float(self.config.get('min_gain') or 0.05):
            return None

        self.last_proposal = {
            'scale': fit['scale'],
            'offset_watts': fit['offset_watts'],
            'r2': fit['r2'],
            'pairs': fit['points'],
            'spread_watts': round(spread, 2),
            'mean_error_watts': round(error_new, 2),
            'mean_error_before_watts': round(error_current, 2),
            'gain': round(gain, 4),
        }
        return self.last_proposal

    def mark_applied(self, timestamp):
        self.last_applied = timestamp

    def can_apply(self, now, last_apply_epoch):
        if last_apply_epoch is None:
            return True
        return (now - last_apply_epoch) >= float(self.config.get('apply_every') or 3600.0)

    def status(self):
        return {
            'enabled': self.enabled,
            'pairs': len(self.pairs),
            'min_pairs': int(self.config.get('min_pairs') or 120),
            'min_r2': float(self.config.get('min_r2') or 0.9),
            'last_pair': self.last_pair,
            'last_proposal': self.last_proposal,
            'last_applied': self.last_applied,
            'last_error': self.last_error,
        }
