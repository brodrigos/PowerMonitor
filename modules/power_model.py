"""
PowerMonitor - Modelo de estimativa de consumo elétrico (AC / tomada)

Este é o coração do projeto: estimar a potência consumida pelo PC sem nenhum
equipamento de medição de corrente (sem alicate amperímetro, sem tomada
inteligente).

Por que o modelo antigo (watts = carga% * 100) errava muito:

1. Nenhum componente consome zero. Uma CPU de desktop fica entre ~5 e ~20 W em
   idle (domínio "package", o que o RAPL mede). Multiplicar a carga por 100 W
   mostra 0 W em idle e subestima em 2-3x em carga média.
2. A relação carga x potência é convexa, não linear. Com DVFS o consumo
   dinâmico cresce com V^2 * f, o que empiricamente dá potência ~ carga^1.5.
3. O PC não é só CPU e GPU: placa-mãe/chipset, RAM, SSDs/HDDs, fans, bomba de
   watercooler e periféricos somam 25-60 W em um desktop.
4. A tomada mede AC; a fonte converte com perda (80 PLUS Bronze ~85%, Gold
   ~90%, Platinum ~92%). Ignorar isso deixa o valor 10-18% abaixo do real.
5. Só dá para chegar "perto da realidade" com calibração: uma única leitura de
   referência (tomada inteligente emprestada, medidor de painel ou a
   estimativa do fabricante) corrige escala e offset do modelo. Veja
   `fit_calibration` e `--calibrate` em main.py.

O modelo combina três níveis, em ordem de confiança:
  - medição direta do SO (RAPL para CPU, NVML/nvidia-smi/hwmon para GPU);
  - modelo físico por componente (TDP, curva de carga, perdas da fonte);
  - calibração linear opcional contra uma medição externa.
"""

from __future__ import annotations

import copy

DESKTOP = 'desktop'
LAPTOP = 'laptop'

# Eficiência típica de fontes 80 PLUS por fração de carga (curva real: pior em
# carga muito baixa e no topo, melhor entre 40% e 60%).
PSU_EFFICIENCY = {
    '80plus':   {0.10: 0.74, 0.20: 0.81, 0.50: 0.85, 0.80: 0.84, 1.00: 0.81},
    'bronze':   {0.10: 0.76, 0.20: 0.83, 0.50: 0.86, 0.80: 0.85, 1.00: 0.82},
    'silver':   {0.10: 0.78, 0.20: 0.86, 0.50: 0.89, 0.80: 0.88, 1.00: 0.85},
    'gold':     {0.10: 0.80, 0.20: 0.87, 0.50: 0.90, 0.80: 0.89, 1.00: 0.87},
    'platinum': {0.10: 0.82, 0.20: 0.90, 0.50: 0.93, 0.80: 0.92, 1.00: 0.89},
    'titanium': {0.10: 0.90, 0.20: 0.92, 0.50: 0.94, 0.80: 0.93, 1.00: 0.91},
}

PSU_ALIASES = {
    '': '80plus',
    'none': '80plus',
    'white': '80plus',
    'standard': '80plus',
    '80plus': '80plus',
    '80pluswhite': '80plus',
    'bronze': 'bronze',
    '80plusbronze': 'bronze',
    'silver': 'silver',
    '80plussilver': 'silver',
    'gold': 'gold',
    '80plusgold': 'gold',
    'platinum': 'platinum',
    '80plusplatinum': 'platinum',
    'titanium': 'titanium',
    '80plustitanium': 'titanium',
}

DEFAULT_PROFILE = {
    'form_factor': DESKTOP,
    'cpu': {
        'name': None,
        'tdp_watts': 65.0,
        'idle_watts': None,
        'load_exponent': 1.5,
        'boost_factor': 1.0,
    },
    'gpu': {
        'name': None,
        'tdp_watts': 0.0,
        'idle_watts': None,
        'load_exponent': 1.4,
        'integrated': True,
    },
    'ram_gb': 16.0,
    'ssd_count': 1,
    'hdd_count': 0,
    'fan_count': 3,
    'aio_pump_watts': 0.0,
    'peripherals_watts': 0.0,
    'motherboard_watts': None,
    'psu': {'watts': 550.0, 'rating': '80plus'},
    'monitor_watts': 0.0,
}

# Consumos típicos dos componentes "esquecidos" pelos modelos simplistas.
RAM_WATTS_PER_GB = 0.35
SSD_IDLE_WATTS, SSD_LOAD_WATTS = 1.2, 5.0
HDD_IDLE_WATTS, HDD_LOAD_WATTS = 4.5, 8.0
FAN_WATTS = 2.5
MOTHERBOARD_WATTS = {DESKTOP: 15.0, LAPTOP: 4.0}
IO_REFERENCE_MB_S = 200.0
GPU_MIN_ACTIVE_FRACTION = 0.25

# TDP aproximado de GPUs comuns (W). Serve apenas como ponto de partida: o
# usuário pode (e deve) ajustar em Configurações.
GPU_TDP_HINTS = (
    ('rtx 5090', 575), ('rtx 5080', 360), ('rtx 5070 ti', 300), ('rtx 5070', 250),
    ('rtx 5060 ti', 180), ('rtx 5060', 145),
    ('rtx 4090', 450), ('rtx 4080', 320), ('rtx 4070 ti', 285), ('rtx 4070', 200),
    ('rtx 4060 ti', 160), ('rtx 4060', 115),
    ('rtx 3090', 350), ('rtx 3080', 320), ('rtx 3070', 220), ('rtx 3060 ti', 200),
    ('rtx 3060', 170), ('rtx 3050', 130),
    ('rtx 2080', 225), ('rtx 2070', 185), ('rtx 2060', 160),
    ('gtx 1080 ti', 250), ('gtx 1080', 180), ('gtx 1070', 150), ('gtx 1060', 120),
    ('gtx 1660', 120), ('gtx 1650', 75), ('gtx 1050', 75),
    ('rx 9070', 220), ('rx 7900 xtx', 355), ('rx 7900 xt', 315), ('rx 7800 xt', 263),
    ('rx 7700 xt', 245), ('rx 7600', 165), ('rx 6950', 335), ('rx 6900', 300),
    ('rx 6800 xt', 300), ('rx 6800', 250), ('rx 6750', 250), ('rx 6700', 180),
    ('rx 6600', 132), ('rx 6500', 100), ('rx 5700', 180), ('rx 580', 185),
    ('arc a770', 225), ('arc a750', 225), ('arc a580', 185),
    ('quadro rtx', 160), ('tesla', 250),
)

MODEL_DESCRIPTION = (
    'Potência AC estimada = (CPU + GPU + plataforma) / eficiência da fonte.\n'
    'CPU: leitura RAPL quando disponível, senão idle + (TDP - idle) * carga^1.5.\n'
    'GPU: NVML/nvidia-smi/hwmon quando disponível, senão idle + (TDP - idle) * carga^1.4.\n'
    'Plataforma: placa-mãe + RAM (0,35 W/GB) + discos + fans + periféricos.\n'
    'Calibração: AC_final = AC_modelo * escala + offset (opcional, ver --calibrate).'
)


def normalise_psu_rating(rating):
    """Converte variações de nome ("80+ Gold", "gold", "80PLUS Gold") na chave interna."""
    key = str(rating or '').strip().lower().replace('-', ' ').replace('_', ' ')
    key = key.replace('80+', '80plus').replace('80 plus', '80plus').replace(' ', '')
    return PSU_ALIASES.get(key, '80plus')


def psu_efficiency(rating='80plus', load_fraction=0.5):
    """Eficiência (0-1) da fonte para uma dada fração da potência nominal."""
    curve = PSU_EFFICIENCY.get(normalise_psu_rating(rating), PSU_EFFICIENCY['80plus'])
    fraction = min(max(float(load_fraction or 0.0), 0.05), 1.0)
    points = sorted(curve.items())
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if fraction <= x1:
            span = x1 - x0
            t = (fraction - x0) / span if span else 0.0
            return round(y0 + t * (y1 - y0), 4)
    return points[-1][1]


def _deep_merge(base, override):
    """Mescla dicionários preservando os valores padrão não informados."""
    if not isinstance(override, dict):
        return base
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
    return base


def guess_gpu_tdp(name):
    """TDP aproximado a partir do nome da GPU (fallback conservador: 150 W)."""
    text = str(name or '').lower()
    for token, tdp in GPU_TDP_HINTS:
        if token in text:
            return float(tdp)
    return 150.0


class PowerModel:
    """Converte carga dos componentes em potência DC e potência AC na tomada."""

    def __init__(self, profile=None, calibration=None):
        self.profile = _deep_merge(copy.deepcopy(DEFAULT_PROFILE), profile or {})
        self.calibration = {'scale': 1.0, 'offset_watts': 0.0}
        if calibration:
            self.set_calibration(calibration.get('scale'), calibration.get('offset_watts'))

    # ------------------------------------------------------------------ perfil
    def set_calibration(self, scale=None, offset_watts=None):
        if scale is not None:
            self.calibration['scale'] = min(max(float(scale), 0.5), 2.0)
        if offset_watts is not None:
            self.calibration['offset_watts'] = min(max(float(offset_watts), -200.0), 200.0)

    def set_profile_value(self, path, value):
        """Atualiza um valor do perfil, ex.: set_profile_value(('cpu', 'tdp_watts'), 125)."""
        node = self.profile
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node[path[-1]] = value

    @property
    def cpu_idle_watts(self):
        idle = self.profile['cpu'].get('idle_watts')
        if idle:
            return float(idle)
        tdp = float(self.profile['cpu'].get('tdp_watts') or 65.0)
        return round(max(4.0, 0.15 * tdp), 2)

    @property
    def gpu_idle_watts(self):
        idle = self.profile['gpu'].get('idle_watts')
        if idle:
            return float(idle)
        tdp = float(self.profile['gpu'].get('tdp_watts') or 0.0)
        if tdp <= 0:
            return 0.0
        return round(max(3.0, 0.10 * tdp), 2)

    # -------------------------------------------------------------- estimativa
    def _cpu_watts(self, cpu_percent, measured_watts):
        if measured_watts is not None:
            return round(float(measured_watts), 2), 'rapl'
        tdp = float(self.profile['cpu'].get('tdp_watts') or 65.0)
        peak = tdp * float(self.profile['cpu'].get('boost_factor') or 1.0)
        idle = self.cpu_idle_watts
        exponent = float(self.profile['cpu'].get('load_exponent') or 1.5)
        load = min(max(float(cpu_percent or 0.0) / 100.0, 0.0), 1.0)
        watts = idle + max(peak - idle, 0.0) * (load ** exponent)
        return round(watts, 2), 'model'

    def _gpu_watts(self, gpu_percent, measured_watts):
        if measured_watts is not None:
            return round(float(measured_watts), 2), 'sensor'
        if self.profile['gpu'].get('integrated'):
            # GPU integrada: o consumo já está dentro do pacote da CPU (RAPL) ou
            # é uma fração pequena do TDP da CPU.
            if self.profile['cpu'].get('tdp_watts'):
                return 0.0, 'integrated'
            return 0.0, 'none'
        tdp = float(self.profile['gpu'].get('tdp_watts') or 0.0)
        if tdp <= 0:
            return 0.0, 'none'
        idle = self.gpu_idle_watts
        exponent = float(self.profile['gpu'].get('load_exponent') or 1.4)
        load = min(max(float(gpu_percent or 0.0) / 100.0, 0.0), 1.0)
        fraction = load ** exponent
        if load > 0.02:
            # Carga de GPU é subestimada por "utilização": qualquer 3D sobe
            # clocks. Aplicar um piso evita números irreais em jogos.
            fraction = max(fraction, GPU_MIN_ACTIVE_FRACTION)
        watts = idle + max(tdp - idle, 0.0) * fraction
        return round(watts, 2), 'model'

    def _platform_watts(self, disk_io_mb_s=0.0):
        profile = self.profile
        form = profile.get('form_factor') or DESKTOP
        motherboard = profile.get('motherboard_watts')
        if motherboard is None:
            motherboard = MOTHERBOARD_WATTS.get(form, MOTHERBOARD_WATTS[DESKTOP])
        ram = float(profile.get('ram_gb') or 0.0) * RAM_WATTS_PER_GB
        io_active = min(max(float(disk_io_mb_s or 0.0) / IO_REFERENCE_MB_S, 0.0), 1.0)
        ssd = float(profile.get('ssd_count') or 0) * (SSD_IDLE_WATTS + (SSD_LOAD_WATTS - SSD_IDLE_WATTS) * io_active)
        hdd = float(profile.get('hdd_count') or 0) * (HDD_IDLE_WATTS + (HDD_LOAD_WATTS - HDD_IDLE_WATTS) * io_active)
        fans = float(profile.get('fan_count') or 0) * FAN_WATTS + float(profile.get('aio_pump_watts') or 0.0)
        peripherals = float(profile.get('peripherals_watts') or 0.0)
        total = motherboard + ram + ssd + hdd + fans + peripherals
        return round(total, 2)

    def estimate(self, cpu_percent=0.0, gpu_percent=0.0, disk_io_mb_s=0.0,
                 cpu_package_watts=None, gpu_watts=None, on_battery=False):
        """Estima a potência DC interna e a potência AC na tomada."""
        cpu_w, cpu_source = self._cpu_watts(cpu_percent, cpu_package_watts)
        gpu_w, gpu_source = self._gpu_watts(gpu_percent, gpu_watts)
        platform_w = self._platform_watts(disk_io_mb_s)

        dc_watts = cpu_w + gpu_w + platform_w

        if on_battery:
            # Sem fonte: a energia vem da bateria (que tem perdas próprias de
            # carga/descarga, não modeladas).
            efficiency = 1.0
            ac_watts = dc_watts
        else:
            psu_watts = float(self.profile['psu'].get('watts') or 0.0)
            if psu_watts <= 0:
                psu_watts = 550.0
            efficiency = psu_efficiency(self.profile['psu'].get('rating'), dc_watts / psu_watts)
            ac_watts = dc_watts / efficiency if efficiency else dc_watts

        # Potência AC sem a calibração: é o que a calibração automática usa como
        # variável independente (a tomada inteligente é o alvo).
        raw_ac_watts = ac_watts
        ac_watts = ac_watts * self.calibration['scale'] + self.calibration['offset_watts']
        ac_watts = max(0.0, ac_watts) + float(self.profile.get('monitor_watts') or 0.0)

        measured_cpu = cpu_source == 'rapl'
        measured_gpu = gpu_source == 'sensor'
        if measured_cpu and measured_gpu:
            confidence = 'alta'
        elif measured_cpu or measured_gpu:
            confidence = 'media'
        else:
            confidence = 'baixa'
        calibrated = (self.calibration['scale'] != 1.0 or self.calibration['offset_watts'] != 0.0)
        if calibrated and confidence == 'media':
            confidence = 'alta'

        return {
            'cpu_watts': cpu_w,
            'gpu_watts': gpu_w,
            'platform_watts': platform_w,
            'dc_watts': round(dc_watts, 2),
            'ac_watts': round(ac_watts, 2),
            'ac_watts_raw': round(raw_ac_watts, 2),
            'psu_efficiency': round(efficiency, 4),
            'monitor_watts': round(float(self.profile.get('monitor_watts') or 0.0), 2),
            'on_battery': bool(on_battery),
            'sources': {'cpu': cpu_source, 'gpu': gpu_source},
            'confidence': confidence,
            'calibrated': calibrated,
        }


def fit_calibration(points):
    """
    Ajusta escala e offset a partir de leituras reais.

    points: sequência de (watts_estimados, watts_medidos), com pelo menos 2
    pontos em cargas diferentes (ex.: idle e carga total).
    """
    pairs = [(float(a), float(b)) for a, b in points]
    if len(pairs) < 2:
        return None

    n = len(pairs)
    mean_x = sum(p[0] for p in pairs) / n
    mean_y = sum(p[1] for p in pairs) / n
    denominator = sum((p[0] - mean_x) ** 2 for p in pairs)
    if denominator == 0:
        return None
    scale = sum((p[0] - mean_x) * (p[1] - mean_y) for p in pairs) / denominator
    offset = mean_y - scale * mean_x
    scale = min(max(scale, 0.5), 2.0)

    predictions = [scale * x + offset for x, _ in pairs]
    ss_res = sum((y - yhat) ** 2 for (_, y), yhat in zip(pairs, predictions))
    ss_tot = sum((y - mean_y) ** 2 for _, y in pairs)
    r2 = 1.0 - ss_res / ss_tot if ss_tot else 0.0

    return {
        'scale': round(scale, 4),
        'offset_watts': round(offset, 2),
        'r2': round(max(min(r2, 1.0), 0.0), 4),
        'points': n,
    }
