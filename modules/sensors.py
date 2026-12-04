"""
PowerMonitor - Leitores de potência reais disponíveis no sistema

Sem alicate e sem tomada inteligente ainda é possível *medir* (não estimar)
parte do consumo, quando o hardware/OS expõe contadores de energia:

- CPU (Intel/AMD): RAPL em /sys/class/powercap/intel-rapl:*/energy_uj.
  Em muitos sistemas é preciso rodar como root (kernel >= 5.10 restringe a
  leitura). Quando não há permissão, o modelo físico assume.
- GPU NVIDIA: NVML via `nvidia-smi --query-gpu=power.draw` (funciona em
  Windows e Linux) — é leitura de wattímetro interno da placa.
- GPU AMD: hwmon `power1_average` (microwatts) em /sys/class/hwmon/hwmonX.

Todas as leituras falham de forma silenciosa e retornam None, para que o
monitoramento nunca quebre em máquinas sem esses recursos.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time

RAPL_ROOT = '/sys/class/powercap'
HWMON_ROOT = '/sys/class/hwmon'


def _read_text(path):
    try:
        with open(path, 'r', encoding='utf-8', errors='ignore') as handle:
            return handle.read().strip()
    except OSError:
        return None


def _to_float(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


class SensorHub:
    """Detecta uma vez quais fontes de medição existem e as consulta."""

    def __init__(self, gpu_min_interval=1.5):
        self._gpu_min_interval = gpu_min_interval
        self._rapl_checked = False
        self._rapl_path = None
        self._rapl_max_range = None
        self._rapl_previous = None

        self._gpu_checked = False
        self._gpu_kind = None          # 'nvidia-smi' | 'hwmon-amd' | None
        self._gpu_name = None
        self._gpu_path = None
        self._gpu_last_read = 0.0
        self._gpu_cache = None

    # ------------------------------------------------------------------- CPU
    def _probe_rapl(self):
        self._rapl_checked = True
        for base in sorted(glob.glob(os.path.join(RAPL_ROOT, 'intel-rapl:*'))):
            name = _read_text(os.path.join(base, 'name')) or ''
            if not name.startswith('package'):
                continue
            energy_path = os.path.join(base, 'energy_uj')
            if _read_text(energy_path) is None:
                continue  # sem permissão de leitura
            self._rapl_path = energy_path
            self._rapl_max_range = _to_float(_read_text(os.path.join(base, 'max_energy_range_uj')))
            return

    def cpu_package_watts(self):
        """Potência do pacote da CPU em W, ou None se não houver RAPL acessível."""
        if not self._rapl_checked:
            self._probe_rapl()
        if not self._rapl_path:
            return None

        raw = _read_text(self._rapl_path)
        if raw is None:
            self._rapl_path = None
            return None

        energy = _to_float(raw)
        if energy is None:
            return None

        now = time.monotonic()
        previous = self._rapl_previous
        self._rapl_previous = (now, energy)
        if previous is None:
            return None  # primeira leitura é só referência

        elapsed = now - previous[0]
        if elapsed <= 0:
            return None
        delta = energy - previous[1]
        if delta < 0 and self._rapl_max_range:
            delta += self._rapl_max_range  # contador estourou e voltou a zero
        if delta < 0:
            return None
        return round(delta / 1_000_000.0 / elapsed, 2)

    @property
    def cpu_source(self):
        if not self._rapl_checked:
            self._probe_rapl()
        return 'rapl' if self._rapl_path else 'model'

    # ------------------------------------------------------------------- GPU
    def _probe_gpu(self):
        self._gpu_checked = True

        if shutil.which('nvidia-smi'):
            info = self._read_nvidia()
            if info is not None:
                self._gpu_kind = 'nvidia-smi'
                self._gpu_name = info.get('name')
                self._gpu_cache = info
                self._gpu_last_read = time.monotonic()
                return

        for hwmon in sorted(glob.glob(os.path.join(HWMON_ROOT, 'hwmon*'))):
            if (_read_text(os.path.join(hwmon, 'name')) or '').lower() != 'amdgpu':
                continue
            for candidate in ('power1_average', 'power1_input'):
                path = os.path.join(hwmon, candidate)
                if _read_text(path) is not None:
                    self._gpu_kind = 'hwmon-amd'
                    self._gpu_path = path
                    self._gpu_name = 'AMD GPU'
                    return

    def _read_nvidia(self):
        query = 'name,utilization.gpu,power.draw'
        try:
            result = subprocess.run(
                ['nvidia-smi', f'--query-gpu={query}', '--format=csv,noheader,nounits'],
                capture_output=True, text=True, timeout=4,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if result.returncode != 0 or not result.stdout.strip():
            return None

        line = result.stdout.strip().splitlines()[0]
        parts = [part.strip() for part in line.split(',')]
        if len(parts) < 3:
            return None
        watts = _to_float(parts[2])
        if watts is None or watts <= 0:
            return None  # laptops/drivers antigos devolvem [N/A]
        return {'name': parts[0], 'load': _to_float(parts[1]), 'watts': watts, 'source': 'sensor'}

    def _read_amd(self):
        watts = None
        for candidate in (self._gpu_path, os.path.join(os.path.dirname(self._gpu_path or ''), 'power1_input')):
            if not candidate:
                continue
            raw = _to_float(_read_text(candidate))
            if raw is not None and raw > 0:
                watts = raw / 1_000_000.0  # hwmon expõe microwatts
                break
        load = _to_float(_read_text(os.path.join(os.path.dirname(self._gpu_path or ''), 'device', 'gpu_busy_percent')))
        if watts is None:
            return None
        return {'name': self._gpu_name, 'load': load, 'watts': round(watts, 2), 'source': 'sensor'}

    def gpu_info(self):
        """Retorna {'name','load','watts','source'} ou None se não houver GPU detectável."""
        if not self._gpu_checked:
            self._probe_gpu()
        if self._gpu_kind is None:
            return {'name': None, 'load': None, 'watts': None, 'source': 'none'}

        now = time.monotonic()
        if self._gpu_cache is not None and now - self._gpu_last_read < self._gpu_min_interval:
            return self._gpu_cache

        if self._gpu_kind == 'nvidia-smi':
            info = self._read_nvidia()
        else:
            info = self._read_amd()

        if info is None:
            info = {'name': self._gpu_name, 'load': None, 'watts': None, 'source': 'none'}
        self._gpu_cache = info
        self._gpu_last_read = now
        return info

    # ------------------------------------------------------------ diagnóstico
    def status(self):
        if not self._rapl_checked:
            self._probe_rapl()
        if not self._gpu_checked:
            self._probe_gpu()
        return {
            'cpu': 'rapl' if self._rapl_path else 'modelo',
            'gpu': self._gpu_kind or 'modelo',
            'gpu_name': self._gpu_name,
        }
