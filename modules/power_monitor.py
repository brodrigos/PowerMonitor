"""
PowerMonitor - Coleta de dados e estimativa de consumo energético

Responsabilidades:
- ler carga de CPU/GPU/RAM/disco e temperatura;
- converter isso em potência (W) usando `power_model.PowerModel`, aproveitando
  leituras reais do sistema (`sensors.SensorHub`) quando existirem;
- integrar energia (kWh) com o tempo real entre amostras (não com um intervalo
  fixo assumido);
- manter histórico limitado em memória e persistir em SQLite
  (`modules/storage.py`), com totais por mês e por dia que sobrevivem ao
  descarte das amostras antigas.

Tudo é thread-safe: o coletor roda em background e as leituras (API web/UI)
usam `get_history()`/`get_statistics()`, que devolvem cópias.
"""

from __future__ import annotations

import json
import os
import platform
import sqlite3
import threading
import time
from datetime import datetime, timedelta

import psutil

from modules.alert_system import AlertSystem
from modules.auto_calibration import AutoCalibrator
from modules.paths import data_file
from modules.power_model import PowerModel, guess_gpu_tdp
from modules.sensors import SensorHub
from modules.smart_plug import DEFAULT_PLUG, SmartPlug
from modules.storage import HistoryStore
from modules.temperature import CpuTemperature
from modules.version import __version__

MONTH_FORMAT = '%Y-%m'
DAY_FORMAT = '%Y-%m-%d'
HOUR_FORMAT = '%Y-%m-%dT%H'

# Símbolo padrão por moeda; o código ISO é o que manda na formatação do
# dashboard (`Intl.NumberFormat`), o símbolo é só uma ajuda para o terminal.
CURRENCY_SYMBOLS = {
    'USD': '$', 'EUR': '€', 'GBP': '£', 'BRL': 'R$', 'JPY': '¥', 'CNY': '¥',
    'INR': '₹', 'KRW': '₩', 'RUB': '₽', 'CHF': 'CHF', 'CAD': 'CA$', 'AUD': 'AU$',
}

DEFAULT_COST = {'price_per_kwh': 0.0, 'currency': {'code': 'USD', 'symbol': '$'}}


def _new_bucket(key):
    """Um período (hora, dia ou mês) zerado do relatório persistido."""
    return {
        'key': key, 'energy_kwh': 0.0, 'samples': 0, 'power_sum': 0.0,
        'cpu_sum': 0.0, 'gpu_sum': 0.0, 'ram_sum': 0.0,
        'max_power_watts': None, 'min_power_watts': None,
        'temp_sum': 0.0, 'temp_count': 0, 'seconds': 0.0,
        # Custo acumulado no preço vigente de cada intervalo e a moeda usada:
        # mudar o preço depois não reescreve o passado.
        'cost': 0.0, 'currency': None,
    }


def _bucket_state(record):
    """`(datetime, watts)` de um registro, para integrar o próximo intervalo."""
    if not isinstance(record, dict):
        return None
    try:
        return (datetime.fromisoformat(str(record.get('timestamp'))),
                float(record.get('total_power_watts') or 0.0))
    except (TypeError, ValueError):
        return None


def _add_to_bucket(buckets, record, previous, max_gap, date_format, cost=None):
    """Soma uma amostra ao total persistido do mês/dia dela.

    A energia é integrada por trapézio entre amostras consecutivas, com o
    mesmo limite de lacuna de `_accumulate_energy` (períodos sem coleta não
    entram na conta), e cada intervalo é contabilizado no período da amostra
    mais nova. `date_format` é `'%Y-%m'` (mês) ou `'%Y-%m-%d'` (dia). Devolve o
    estado `(datetime, watts)` do próximo intervalo.

    `buckets` é o dicionário `{'AAAA-MM': {…}}` gravado junto do histórico: os
    totais sobrevivem ao descarte das amostras antigas por `max_records`.

    `cost` é `{'price_per_kwh': float, 'code': 'USD'}` do momento: cada
    intervalo soma ao custo do período com o preço que valia então, então um
    reajuste de tarifa (ou troca de moeda) não altera meses passados.
    """
    state = _bucket_state(record)
    if state is None:
        return previous
    stamp, watts = state
    key = stamp.strftime(date_format)
    bucket = buckets.get(key)
    if bucket is None:
        bucket = buckets[key] = _new_bucket(key)

    bucket['samples'] = int(bucket.get('samples') or 0) + 1
    bucket['power_sum'] = float(bucket.get('power_sum') or 0.0) + watts
    for field in ('cpu_percent', 'gpu_percent', 'ram_percent'):
        try:
            value = float(record.get(field) or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        bucket[field.replace('_percent', '_sum')] = (
            float(bucket.get(field.replace('_percent', '_sum')) or 0.0) + value)
    top = bucket.get('max_power_watts')
    bucket['max_power_watts'] = watts if top is None else max(float(top), watts)
    bottom = bucket.get('min_power_watts')
    bucket['min_power_watts'] = watts if bottom is None else min(float(bottom), watts)

    temperature = record.get('cpu_temp')
    if temperature is not None:
        try:
            bucket['temp_sum'] = float(bucket.get('temp_sum') or 0.0) + float(temperature)
            bucket['temp_count'] = int(bucket.get('temp_count') or 0) + 1
        except (TypeError, ValueError):
            pass

    if previous is not None:
        elapsed = (stamp - previous[0]).total_seconds()
        if 0 < elapsed <= max_gap:
            average = (previous[1] + watts) / 2.0
            added = average * elapsed / 3_600_000.0
            bucket['energy_kwh'] = float(bucket.get('energy_kwh') or 0.0) + added
            bucket['seconds'] = float(bucket.get('seconds') or 0.0) + elapsed
            price = float((cost or {}).get('price_per_kwh') or 0.0)
            if price > 0:
                bucket['cost'] = float(bucket.get('cost') or 0.0) + added * price
                bucket['currency'] = (cost or {}).get('code')
    return state


def _bucket_weight(bucket):
    """Quão representativo é o total de um período, no merge entre processos."""
    return (float(bucket.get('seconds') or 0.0),
            int(bucket.get('samples') or 0),
            float(bucket.get('energy_kwh') or 0.0))


def _normalize_buckets(payload):
    """Valida um bloco de totais lido do disco (o arquivo pode estar editado)."""
    buckets = {}
    if not isinstance(payload, dict):
        return buckets
    for key, bucket in payload.items():
        if not isinstance(bucket, dict):
            continue
        name = str(bucket.get('key') or bucket.get('month') or bucket.get('day') or key)
        if len(name) not in (7, 10, 13) or name[4] != '-':
            continue
        clean = _new_bucket(name)
        for field in ('energy_kwh', 'power_sum', 'cpu_sum', 'gpu_sum',
                      'ram_sum', 'temp_sum', 'seconds'):
            try:
                clean[field] = float(bucket.get(field) or 0.0)
            except (TypeError, ValueError):
                clean[field] = 0.0
        for field in ('samples', 'temp_count'):
            try:
                clean[field] = max(0, int(bucket.get(field) or 0))
            except (TypeError, ValueError):
                clean[field] = 0
        for field in ('max_power_watts', 'min_power_watts'):
            try:
                value = bucket.get(field)
                clean[field] = None if value is None else float(value)
            except (TypeError, ValueError):
                clean[field] = None
        try:
            clean['cost'] = max(0.0, float(bucket.get('cost') or 0.0))
        except (TypeError, ValueError):
            clean['cost'] = 0.0
        currency = str(bucket.get('currency') or '').strip().upper()
        clean['currency'] = currency if len(currency) == 3 else None
        buckets[name] = clean
    return buckets


def _normalize_cost(payload):
    """Valida o bloco de custo: preço do kWh e moeda (qualquer código ISO)."""
    payload = payload if isinstance(payload, dict) else {}
    currency = payload.get('currency') if isinstance(payload.get('currency'), dict) else {}
    code = str(currency.get('code') or 'USD').strip().upper()
    if len(code) != 3 or not code.isalpha():
        code = 'USD'
    symbol = str(currency.get('symbol') or '').strip() or CURRENCY_SYMBOLS.get(code, code)
    try:
        price = max(0.0, float(payload.get('price_per_kwh') or 0.0))
    except (TypeError, ValueError):
        price = 0.0
    return {'price_per_kwh': price, 'currency': {'code': code, 'symbol': symbol}}



DEFAULT_CONFIG = {
    'sample_interval': 3,
    # Ao rodar de um executável, `data/` fica ao lado do .exe. O histórico vive
    # em SQLite; um `storage_file` .json de versões anteriores é importado uma
    # vez e o arquivo original fica intocado.
    'storage_file': data_file('consumption_history.db'),
    # Limite de horas guardadas (não de amostras): 10.000 h ≈ 13 meses.
    'max_records': 10000,
    'persist_every': 20,
    # Retenção das horas e alertas em dias (0 = guardar tudo). Os totais
    # por dia e mês nunca são apagados.
    'retention_days': 0,
    'profile': None,
    'calibration': {'scale': 1.0, 'offset_watts': 0.0},
    # Custo da energia em qualquer moeda (código ISO 4217): o padrão é USD e o
    # preço fica em 0 até o usuário informar, para o app não inventar valores.
    'cost': {'price_per_kwh': 0.0, 'currency': {'code': 'USD', 'symbol': '$'}},
    'plug': dict(DEFAULT_PLUG),
    'auto_calibration': None,
    'alerts_enabled': True,
    'alerts': None,
}

# TDP nominal de modelos comuns (especificação do fabricante). O TDP é o
# parâmetro que mais afeta a estimativa, e a família sozinha não basta: um
# Ryzen 7 3800X é 105 W enquanto um Ryzen 7 3700X é 65 W.
CPU_TDP_TABLE = (
    ('9950x', 170.0), ('9900x', 120.0), ('9700x', 65.0), ('9600x', 65.0),
    ('7950x', 170.0), ('7900x', 170.0), ('7800x3d', 120.0), ('7700x', 105.0),
    ('7700', 65.0), ('7600x', 105.0), ('7600', 65.0), ('7500f', 65.0),
    ('5950x', 105.0), ('5900x', 105.0), ('5800x3d', 105.0), ('5800x', 105.0),
    ('5700x3d', 105.0), ('5700x', 65.0), ('5700g', 65.0), ('5700', 65.0),
    ('5600x3d', 105.0), ('5600x', 65.0), ('5600', 65.0), ('5600g', 65.0),
    ('5500', 65.0),
    ('3950x', 105.0), ('3900x', 105.0), ('3800x', 105.0), ('3700x', 65.0),
    ('3600x', 95.0), ('3600', 65.0), ('3500', 65.0), ('3400g', 65.0),
    ('2950x', 180.0), ('2700x', 105.0), ('2700', 65.0), ('2600', 65.0),
    ('2400g', 65.0), ('1700', 65.0), ('1600', 65.0),
    ('14900k', 125.0), ('14700k', 125.0), ('14600k', 125.0),
    ('13900k', 125.0), ('13700k', 125.0), ('13600k', 125.0),
    ('13400', 65.0), ('14400', 65.0),
    ('12900k', 125.0), ('12700k', 125.0), ('12600k', 125.0),
    ('12700', 65.0), ('12400', 65.0), ('12100', 60.0),
    ('11900k', 125.0), ('11700', 125.0), ('10900k', 125.0), ('10850k', 125.0),
    ('10700', 65.0), ('10400', 65.0), ('9900k', 95.0), ('9700k', 95.0),
    ('8700', 65.0), ('8400', 65.0), ('7700k', 91.0), ('6700k', 91.0),
)

# Família: usado somente quando o modelo exato não está na tabela acima.
CPU_FAMILY_HINTS = (
    ('threadripper', 180.0), ('ryzen 9', 105.0), ('ryzen 7', 65.0),
    ('ryzen 5', 65.0), ('ryzen 3', 45.0), ('xeon', 120.0),
    ('i9-', 125.0), ('i7-', 95.0), ('i5-', 65.0), ('i3-', 55.0),
    ('pentium', 35.0), ('celeron', 35.0), ('athlon', 45.0),
    ('apple m', 35.0),
)


def cpu_model_name():
    """Nome comercial da CPU, quando o SO informa."""
    if platform.system() == 'Linux':
        try:
            with open('/proc/cpuinfo', 'r', encoding='utf-8', errors='ignore') as handle:
                for line in handle:
                    if line.lower().startswith('model name'):
                        return line.split(':', 1)[1].strip()
        except OSError:
            pass
    name = platform.processor() or platform.machine() or 'CPU desconhecida'
    return name.strip() or 'CPU desconhecida'


def guess_cpu_tdp(name, laptop=False):
    """TDP aproximado a partir do nome da CPU; ajustável nas Configurações."""
    text = str(name or '').lower()
    tdp = None
    for token, watts in CPU_TDP_TABLE:
        if token in text:
            tdp = watts
            break
    if tdp is None:
        for token, watts in CPU_FAMILY_HINTS:
            if token in text:
                tdp = watts
                break

    if laptop:
        if 'hx' in text:
            tdp = min(tdp or 55.0, 55.0)
        elif 'hs' in text or 'h' in text:
            tdp = min(tdp or 45.0, 45.0)
        elif any(suffix in text for suffix in ('u', 'y', 'g1', 'g4', 'g7')):
            tdp = 15.0
        else:
            tdp = min(tdp or 45.0, 45.0)

    if tdp is None:
        tdp = 45.0 if laptop else 65.0
    return float(tdp)


def count_disks():
    """Conta SSDs e HDDs; no Linux usa /sys/block para diferenciar."""
    ssd = hdd = 0
    block_root = '/sys/block'
    if os.path.isdir(block_root):
        try:
            for device in os.listdir(block_root):
                if device.startswith(('loop', 'ram', 'zram', 'sr', 'dm-', 'md')):
                    continue
                try:
                    with open(os.path.join(block_root, device, 'queue', 'rotational'), 'r') as handle:
                        rotational = handle.read().strip()
                except OSError:
                    continue
                if rotational == '1':
                    hdd += 1
                else:
                    ssd += 1
        except OSError:
            pass

    if ssd + hdd == 0:
        try:
            partitions = [p for p in psutil.disk_partitions(all=False)
                          if p.fstype and p.fstype not in ('squashfs', 'tmpfs', 'devtmpfs', 'overlay', 'autofs')]
        except Exception:
            partitions = []
        ssd = max(1, min(len(partitions) or 1, 4))
    # Limite defensivo: containers e VMs enumeram dispositivos do host.
    return {'ssd': min(ssd, 6), 'hdd': min(hdd, 4)}


def build_profile(overrides=None, sensor=None):
    """Monta o perfil de hardware usado pelo modelo de potência."""
    notes = []

    battery = None
    try:
        battery = psutil.sensors_battery()
    except Exception:
        pass
    form_factor = 'laptop' if battery is not None else 'desktop'

    cpu_name = cpu_model_name()
    cpu_tdp = guess_cpu_tdp(cpu_name, laptop=form_factor == 'laptop')
    notes.append(f'TDP da CPU estimado em {cpu_tdp:.0f} W a partir de "{cpu_name}". '
                 'Ajuste em Configurações para maior precisão.')

    gpu = {'name': None, 'tdp_watts': 0.0, 'integrated': True}
    info = sensor.gpu_info() if sensor is not None else {'name': None}
    if info.get('name'):
        gpu_tdp = guess_gpu_tdp(info['name'])
        gpu = {'name': info['name'], 'tdp_watts': gpu_tdp, 'integrated': False}
        notes.append(f'TDP da GPU estimado em {gpu_tdp:.0f} W ("{info["name"]}").')
    else:
        notes.append('Nenhuma GPU dedicada detectada: GPU integrada contabilizada no pacote da CPU.')

    disks = count_disks()
    profile = {
        'form_factor': form_factor,
        'cpu': {'name': cpu_name, 'tdp_watts': cpu_tdp},
        'gpu': gpu,
        'ram_gb': round(psutil.virtual_memory().total / (1024 ** 3), 1),
        'ssd_count': disks['ssd'],
        'hdd_count': disks['hdd'],
        'fan_count': 3 if form_factor == 'desktop' else 2,
        'psu': ({'watts': 550.0, 'rating': '80plus'} if form_factor == 'desktop'
                else {'watts': 0.0, 'rating': 'none'}),
        'motherboard_watts': None,
        'monitor_watts': 0.0,
        'peripherals_watts': 0.0,
        'aio_pump_watts': 0.0,
        'notes': notes,
    }
    if overrides:
        _merge(profile, overrides)
    return profile


def _merge(base, override):
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


class PowerMonitor:
    def __init__(self, config=None, calibration_sink=None):
        # Cópia profunda: `_merge` altera os dicionários aninhados, e um
        # DEFAULT_CONFIG compartilhado faria a configuração de uma instância
        # vazar para as próximas (custo, plug, alertas).
        self.config = _merge(json.loads(json.dumps(DEFAULT_CONFIG)), config or {})
        self.lock = threading.RLock()
        self.energy_kwh = 0.0
        self.start_time = datetime.now()
        self.running = False
        self.stop_event = threading.Event()

        self._cpu_primed = False
        self._last_record = None
        self._last_disk = None
        self._samples_since_save = 0
        # Somente agregados são persistidos: uma linha por hora, uma por dia
        # e uma por mês. `hourly` alimenta o gráfico/tabela do dashboard e não
        # guarda as amostras cruas.
        self.hourly = {}
        self.monthly = {}
        self.daily = {}
        self._last_bucket_state = None
        self._discard_disk = False
        self.last_error = None

        # Custo da energia: preço do kWh em qualquer moeda (padrão USD).
        self.cost = _normalize_cost(self.config.get('cost'))
        self._last_calibration_apply = None
        # Quem persiste a calibração (main.py/servidor passa `update_config`),
        # para este módulo não depender de onde a configuração é gravada.
        self.calibration_sink = calibration_sink

        self.sensor = SensorHub()
        self.temperature = CpuTemperature()
        self.profile = build_profile(self.config.get('profile'), self.sensor)
        self.model = PowerModel(self.profile, self.config.get('calibration'))
        self.alert_system = (AlertSystem(self.config.get('alerts'))
                             if self.config.get('alerts_enabled', True) else None)

        self.store = HistoryStore(self.db_path)
        # O sistema de alertas grava no mesmo banco: alerta e resultado do
        # webhook sobrevivem ao reinício do serviço.
        if self.alert_system is not None:
            self.alert_system.store = self.store
        self.plug = SmartPlug(self.config.get('plug'))
        self.calibrator = AutoCalibrator(self.config.get('auto_calibration'))

        self._ensure_storage_dir()

    # ------------------------------------------------------------------ infra
    def _ensure_storage_dir(self):
        directory = os.path.dirname(self.db_path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)

    @property
    def db_path(self):
        """Arquivo SQLite; um `storage_file` .json de versão antiga continua valendo."""
        path = str(self.config['storage_file'])
        if path.lower().endswith('.json'):
            return path[:-5] + '.db'
        return path

    @property
    def legacy_storage_file(self):
        """JSON de versões anteriores, importado uma única vez para o banco."""
        configured = str(self.config['storage_file'])
        if configured.lower().endswith('.json'):
            return configured
        return os.path.join(os.path.dirname(self.db_path), 'consumption_history.json')

    def _import_legacy(self, path):
        """Agrega o JSON antigo (version 2/3 ou lista pura) nos baldes.

        O arquivo original fica onde está: nada é apagado do disco. As
        amostras cruas são usadas só para calcular hora/dia/mês; não são
        gravadas no banco.
        """
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.last_error = f'Arquivo antigo ilegível ({exc}); nada foi importado.'
            return
        if isinstance(payload, dict):
            records = [r for r in (payload.get('records') or []) if isinstance(r, dict)]
            try:
                energy = float(payload.get('energy_kwh') or 0.0)
            except (TypeError, ValueError):
                energy = 0.0
            monthly = _normalize_buckets(payload.get('monthly'))
            daily = _normalize_buckets(payload.get('daily'))
            hourly = _normalize_buckets(payload.get('hourly'))
        else:
            records = [r for r in (payload if isinstance(payload, list) else [])
                       if isinstance(r, dict)]
            energy, monthly, daily, hourly = 0.0, {}, {}, {}
        try:
            hourly = self._merge_maps(hourly, self._rebuild_buckets(records, HOUR_FORMAT))
            daily = self._merge_maps(daily, self._rebuild_buckets(records, DAY_FORMAT))
            monthly = self._merge_maps(monthly, self._rebuild_buckets(records, MONTH_FORMAT))
            self.store.save(
                energy_kwh=energy, max_records=int(self.config['max_records']),
                buckets={'hour': hourly, 'day': daily, 'month': monthly},
                weight=_bucket_weight)
            self.store.clear_samples()
            self.store.set_meta('migrated_from', {
                'path': path, 'records': len(records),
                'at': datetime.now().isoformat(timespec='seconds')})
        except sqlite3.Error as exc:
            self.last_error = f'Falha ao migrar o histórico antigo: {exc}'
            return
        self.last_error = None

    def _load_history(self):
        try:
            self.store.ensure()
            legacy = self.legacy_storage_file
            # A importação roda uma única vez: depois dela a tabela `samples`
            # fica vazia de propósito, então `count_samples()` não distingue
            # "nunca importado" de "já importado". Sem a marca, o JSON antigo
            # seria reimportado a cada início e traria de volta horas que a
            # retenção (ou `max_records`) já tinha descartado.
            if (self.store.count_samples() == 0
                    and not self.store.get_meta('migrated_from')
                    and os.path.exists(legacy)):
                self._import_legacy(legacy)

            # Bancos da versão anterior ainda têm a tabela `samples`. Agrega
            # uma única vez, apaga as linhas cruas e passa a viver só dos
            # baldes de hora/dia/mês.
            raw_records = self.store.load_samples()
            energy = self.store.energy_kwh
            hourly = self.store.load_buckets('hour')
            daily = self.store.load_buckets('day')
            monthly = self.store.load_buckets('month')
            if raw_records:
                hourly = self._merge_maps(hourly, self._rebuild_buckets(raw_records, HOUR_FORMAT))
                daily = self._merge_maps(daily, self._rebuild_buckets(raw_records, DAY_FORMAT))
                monthly = self._merge_maps(monthly, self._rebuild_buckets(raw_records, MONTH_FORMAT))
                self.store.save(energy_kwh=energy,
                                max_records=int(self.config['max_records']),
                                buckets={'hour': hourly, 'day': daily, 'month': monthly},
                                weight=_bucket_weight)
                self.store.clear_samples()
                self.store.set_meta('samples_migrated_at',
                                    datetime.now().isoformat(timespec='seconds'))
                energy = self.store.energy_kwh
                hourly = self.store.load_buckets('hour')
                daily = self.store.load_buckets('day')
                monthly = self.store.load_buckets('month')
        except sqlite3.Error as exc:
            self.last_error = f'Histórico ilegível ({exc}); começando um novo.'
            return

        self.energy_kwh = float(energy or 0.0)
        self.hourly = hourly
        self.daily = daily
        self.monthly = monthly
        self._last_record = None
        # Não integra o intervalo entre a última amostra antes do reinício e a
        # primeira depois dele: o buraco é maior que o limite tolerado.
        self._last_bucket_state = None

    @staticmethod
    def _merge_maps(stored, rebuilt):
        """Mantém o balde que cobre mais tempo entre disco e reconstrução."""
        for key, bucket in rebuilt.items():
            current = stored.get(key)
            if current is None or _bucket_weight(bucket) > _bucket_weight(current):
                stored[key] = bucket
        return stored

    def _rebuild_buckets(self, records, date_format):
        buckets = {}
        state = None
        max_gap = self._max_gap()
        for record in records:
            state = _add_to_bucket(buckets, record, state, max_gap, date_format)
        return buckets

    def _save_history(self):
        """Grava somente energia e agregados de hora/dia/mês.

        A interface e o serviço do Windows podem apontar para a mesma pasta
        (`POWERMONITOR_DATA_DIR`). A energia nunca regride e, para os totais,
        fica o período que cobre mais tempo — somar dois processos que
        coletaram o mesmo intervalo duplicaria a energia.
        """
        self._ensure_storage_dir()
        with self.lock:
            energy = self.energy_kwh
            hourly = {key: dict(bucket) for key, bucket in self.hourly.items()}
            monthly = {key: dict(bucket) for key, bucket in self.monthly.items()}
            daily = {key: dict(bucket) for key, bucket in self.daily.items()}
            discard = self._discard_disk      # vem de reset_history()
            self._discard_disk = False

        try:
            result = self.store.save(
                energy_kwh=energy,
                max_records=int(self.config['max_records']),
                buckets={'hour': hourly, 'month': monthly, 'day': daily},
                weight=_bucket_weight, reset=discard)
        except sqlite3.Error as exc:
            self.last_error = f'Erro ao salvar histórico: {exc}'
            return

        with self.lock:
            self.energy_kwh = float(result.get('energy_kwh') or 0.0)
            if not discard:
                self.hourly = result['buckets'].get('hour') or self.hourly
                self.monthly = result['buckets'].get('month') or self.monthly
                self.daily = result['buckets'].get('day') or self.daily
        self._samples_since_save = 0
        self._maybe_prune()

    # ---------------------------------------------------------------- retenção
    def _maybe_prune(self):
        """Aplica a retenção no máximo uma vez por dia.

        Apagar amostras antigas não afeta os relatórios: a energia por mês/dia
        vem dos buckets, que ficam. `VACUUM` devolve o espaço ao sistema.
        """
        try:
            days = int(self.config.get('retention_days') or 0)
        except (TypeError, ValueError):
            return
        if days <= 0:
            return
        hoje = datetime.now().strftime(DAY_FORMAT)
        try:
            ultima = self.store.get_meta('last_prune')
        except sqlite3.Error:
            return
        if isinstance(ultima, str) and ultima.startswith(hoje):
            return
        try:
            self.prune(days)
            self.store.set_meta('last_prune', datetime.now().isoformat(timespec='seconds'))
        except sqlite3.Error as exc:
            self.last_error = f'Falha na retenção do histórico: {exc}'

    def prune(self, retention_days=None, vacuum=True):
        """Apaga horas e alertas mais antigos que `retention_days`.

        Dias, meses e a energia acumulada ficam: são o relatório permanente.
        Devolve `{'hours': n, 'alerts': n, 'vacuumed': bool}`.
        """
        try:
            days = int(retention_days if retention_days is not None
                       else self.config.get('retention_days') or 0)
        except (TypeError, ValueError):
            days = 0
        if days <= 0:
            return {'hours': 0, 'alerts': 0, 'vacuumed': False}
        cut = (datetime.now() - timedelta(days=days)).isoformat(timespec='seconds')
        cut_hour = cut[:13]
        removed = self.store.prune(hours_before=cut, samples_before=cut,
                                   alerts_before=cut)
        with self.lock:
            self.hourly = {key: bucket for key, bucket in self.hourly.items()
                           if key >= cut_hour}
        vacuumed = False
        if vacuum and (removed['hours'] or removed['samples'] or removed['alerts']):
            try:
                self.store.vacuum()
                vacuumed = True
            except sqlite3.Error as exc:
                self.last_error = f'Falha ao compactar o banco: {exc}'
        return {'hours': removed['hours'], 'alerts': removed['alerts'],
                'vacuumed': vacuumed}

    # ------------------------------------------------------------------ leitura
    def _cpu_percent(self):
        if not self._cpu_primed:
            psutil.cpu_percent(interval=None)   # primeira chamada sempre retorna 0
            self._cpu_primed = True
            return 0.0
        return psutil.cpu_percent(interval=None)

    def _cpu_temperature(self):
        # `psutil.sensors_temperatures()` não existe no Windows; quem resolve
        # os dois sistemas é o `CpuTemperature` (LHM HTTP, WMI ou ACPI).
        return self.temperature.read()

    def _disk_io_rate(self):
        try:
            counters = psutil.disk_io_counters()
        except Exception:
            counters = None
        now = time.monotonic()
        if counters is None:
            return {'read_mb': 0.0, 'write_mb': 0.0, 'mb_s': 0.0}

        read_mb = counters.read_bytes / (1024 ** 2)
        write_mb = counters.write_bytes / (1024 ** 2)
        mb_s = 0.0
        if self._last_disk is not None:
            previous_time, previous_read, previous_write = self._last_disk
            elapsed = now - previous_time
            if elapsed > 0:
                delta = (counters.read_bytes - previous_read) + (counters.write_bytes - previous_write)
                mb_s = max(0.0, delta / (1024 ** 2) / elapsed)
        self._last_disk = (now, counters.read_bytes, counters.write_bytes)
        return {'read_mb': round(read_mb, 2), 'write_mb': round(write_mb, 2), 'mb_s': round(mb_s, 2)}

    def get_ram_usage(self):
        ram = psutil.virtual_memory()
        return {
            'ram_percent': ram.percent,
            'ram_used_gb': round(ram.used / (1024 ** 3), 2),
            'ram_total_gb': round(ram.total / (1024 ** 3), 2),
        }

    def get_battery_info(self):
        try:
            battery = psutil.sensors_battery()
        except Exception:
            return None
        if battery is None:
            return None
        seconds = battery.secsleft
        if seconds in (None, psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) or battery.power_plugged:
            remaining = None
        else:
            remaining = f'{seconds // 3600}h{seconds % 3600 // 60:02d}'
        return {'plugged': battery.power_plugged, 'percent': battery.percent, 'time_remaining': remaining}

    def get_network_io(self):
        try:
            net_io = psutil.net_io_counters()
        except Exception:
            return {'sent_mb': 0.0, 'recv_mb': 0.0}
        return {
            'sent_mb': round(net_io.bytes_sent / (1024 ** 2), 2),
            'recv_mb': round(net_io.bytes_recv / (1024 ** 2), 2),
        }

    def get_system_uptime(self):
        uptime = datetime.now() - datetime.fromtimestamp(psutil.boot_time())
        days = uptime.days
        hours, remainder = divmod(uptime.seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return {'days': days, 'hours': hours, 'minutes': minutes, 'seconds': seconds,
                'total_seconds': round(uptime.total_seconds(), 0)}

    def get_process_list(self, top_n=10):
        """Processos que mais consomem CPU. Requer duas leituras (priming) para
        cpu_percent ser diferente de zero, feito em `start()`/`_prime_processes`."""
        processes = []
        for process in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent']):
            try:
                info = process.info
                processes.append({
                    'pid': info['pid'],
                    'name': info['name'] or f'pid {info["pid"]}',
                    'cpu_percent': round(info['cpu_percent'] or 0.0, 1),
                    'memory_percent': round(info['memory_percent'] or 0.0, 1),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        processes.sort(key=lambda item: item['cpu_percent'], reverse=True)
        return processes[:top_n]

    def _prime_processes(self):
        for process in psutil.process_iter(['pid', 'cpu_percent']):
            try:
                process.cpu_percent(None)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    # ------------------------------------------------------------------- amostra
    def collect_sample(self):
        """Coleta uma amostra completa e a adiciona ao histórico."""
        timestamp = datetime.now().isoformat(timespec='seconds')
        cpu_percent = self._cpu_percent()
        ram_usage = self.get_ram_usage()
        disk_io = self._disk_io_rate()
        battery = self.get_battery_info()

        cpu_package_watts = self.sensor.cpu_package_watts()
        gpu = self.sensor.gpu_info()
        gpu_load = gpu.get('load') if gpu else None
        on_battery = bool(battery and battery.get('plugged') is False)

        estimate = self.model.estimate(
            cpu_percent=cpu_percent,
            gpu_percent=gpu_load or 0.0,
            disk_io_mb_s=disk_io['mb_s'],
            cpu_package_watts=cpu_package_watts,
            gpu_watts=gpu.get('watts') if gpu else None,
            on_battery=on_battery,
        )

        temperature = self._cpu_temperature()
        plug_state = self.plug.sample()
        sample = {
            'timestamp': timestamp,
            'cpu_power': {
                'cpu_percent': round(cpu_percent, 1),
                'cpu_power_watts': estimate['cpu_watts'],
                'cpu_temp': temperature,
                'source': estimate['sources']['cpu'],
            },
            'gpu_power': {
                'gpu_load': round(gpu_load or 0.0, 1),
                'gpu_power': estimate['gpu_watts'],
                'name': gpu.get('name') if gpu else None,
                'source': estimate['sources']['gpu'],
            },
            'ram_usage': ram_usage,
            'battery': battery,
            'disk_io': {'read_mb': disk_io['read_mb'], 'write_mb': disk_io['write_mb']},
            'network_io': self.get_network_io(),
            'system_uptime': self.get_system_uptime(),
            'power': estimate,
            'total_power_watts': estimate['ac_watts'],
            'dc_watts': estimate['dc_watts'],
            'accuracy': estimate['confidence'],
        }

        record = {
            'timestamp': timestamp,
            'total_power_watts': estimate['ac_watts'],
            'dc_watts': estimate['dc_watts'],
            'cpu_percent': sample['cpu_power']['cpu_percent'],
            'gpu_percent': sample['gpu_power']['gpu_load'],
            'ram_percent': ram_usage['ram_percent'],
            'cpu_temp': temperature,
            'accuracy': estimate['confidence'],
        }
        if plug_state.get('watts') is not None:
            # A leitura da tomada entra na amostra e no histórico: serve para a
            # calibração automática e para conferir o modelo depois.
            record['measured_watts'] = round(float(plug_state['watts']), 2)
            sample['measured_watts'] = record['measured_watts']
        sample['smart_plug'] = plug_state

        with self.lock:
            self._accumulate_energy(record)
            self._register_buckets(record)
            self._last_record = record
            self._samples_since_save += 1
            should_persist = self._samples_since_save >= int(self.config.get('persist_every') or 20)

        if record.get('measured_watts') is not None:
            self._feed_calibration(estimate, record['measured_watts'])

        if should_persist:
            self._save_history()

        if self.alert_system is not None:
            self.alert_system.evaluate(sample)

        return sample

    def _accumulate_energy(self, record):
        """Integra kWh pelo tempo real entre amostras (trapézio).

        Buracos maiores que 4 intervalos (app fechado, suspensão) são ignorados:
        não há como saber o consumo no período sem dados.
        """
        previous = self._last_record
        if not previous:
            return
        try:
            delta_seconds = (datetime.fromisoformat(record['timestamp'])
                             - datetime.fromisoformat(previous['timestamp'])).total_seconds()
        except ValueError:
            return
        max_gap = max(10.0, 4.0 * float(self.config['sample_interval']))
        if 0 < delta_seconds <= max_gap:
            average_watts = (previous['total_power_watts'] + record['total_power_watts']) / 2.0
            self.energy_kwh += average_watts * delta_seconds / 3_600_000.0

    def _max_gap(self):
        """Lacuna tolerada entre amostras (4 intervalos, no mínimo 10 s)."""
        return max(10.0, 4.0 * float(self.config['sample_interval']))

    def _register_buckets(self, record):
        """Soma a amostra aos agregados de hora, dia e mês."""
        gap = self._max_gap()
        cost = {'price_per_kwh': self.price_per_kwh, 'code': self.currency['code']}
        state = _add_to_bucket(self.hourly, record, self._last_bucket_state,
                               gap, HOUR_FORMAT, cost)
        _add_to_bucket(self.monthly, record, self._last_bucket_state,
                       gap, MONTH_FORMAT, cost)
        _add_to_bucket(self.daily, record, self._last_bucket_state,
                       gap, DAY_FORMAT, cost)
        if state is not None:
            self._last_bucket_state = state

    # ------------------------------------------------------ calibração automática
    def _feed_calibration(self, estimate, measured_watts):
        """Alimenta a calibração automática com o par modelo × tomada.

        Aplica quando `AutoCalibrator` considera o ajuste confiável (pares,
        amplitude, R² e ganho mínimo) e no máximo uma vez por `apply_every`.
        """
        if self.calibrator is None or not self.calibrator.enabled:
            return None
        raw = estimate.get('ac_watts_raw')
        if raw is None:
            return None
        monitor_watts = float(self.model.profile.get('monitor_watts') or 0.0)
        self.calibrator.add_pair(raw, max(0.0, float(measured_watts) - monitor_watts))
        proposal = self.calibrator.propose(self.model.calibration)
        if not proposal:
            return None
        if not self.calibrator.can_apply(time.monotonic(), self._last_calibration_apply):
            return None
        self.model.set_calibration(proposal['scale'], proposal['offset_watts'])
        self.config['calibration'] = dict(self.model.calibration)
        self._last_calibration_apply = time.monotonic()
        self.calibrator.mark_applied(datetime.now().isoformat(timespec='seconds'))
        if self.calibration_sink is not None:
            try:
                self.calibration_sink(dict(self.model.calibration,
                                           source='smart_plug',
                                           r2=proposal['r2'],
                                           pairs=proposal['pairs']))
            except Exception as exc:      # gravar config não pode parar a coleta
                self.calibrator.last_error = f'{type(exc).__name__}: {exc}'
        return proposal

    # ------------------------------------------------------------------ ciclo
    def start(self):
        if self.running:
            return
        self.running = True
        self.stop_event.clear()
        self._load_history()
        self._prime_processes()
        self._cpu_percent()

    def request_stop(self):
        self.running = False
        self.stop_event.set()

    def stop(self):
        self.request_stop()
        self._save_history()

    def run_loop(self):
        """Loop de coleta contínuo (roda em thread de background)."""
        self.start()
        try:
            while self.running:
                try:
                    self.collect_sample()
                except Exception as exc:       # nunca deixa a thread morrer
                    self.last_error = f'{type(exc).__name__}: {exc}'
                self.stop_event.wait(max(0.5, float(self.config['sample_interval'])))
        finally:
            self._save_history()

    def run_once(self):
        return self.collect_sample()

    def run_periodic(self, callback=None):
        self.start()
        while self.running:
            sample = self.collect_sample()
            if callback:
                callback(sample)
            self.stop_event.wait(max(0.5, float(self.config['sample_interval'])))
        self.stop()

    # --------------------------------------------------------------- consultas
    def get_alerts(self, limit=50):
        """Alertas para a API: os gravados no banco (todas as execuções)."""
        if self.alert_system is None:
            return []
        return self.alert_system.history(limit)

    def _hourly_record(self, key, bucket):
        """Converte um balde horário no formato que o dashboard consome."""
        try:
            start = datetime.strptime(key, HOUR_FORMAT)
        except (TypeError, ValueError):
            return None
        samples = max(1, int(bucket.get('samples') or 0))
        energy = float(bucket.get('energy_kwh') or 0.0)
        temp_count = int(bucket.get('temp_count') or 0)
        return {
            'timestamp': start.isoformat(timespec='seconds'),
            'total_power_watts': round(float(bucket.get('power_sum') or 0.0) / samples, 2),
            'cpu_percent': round(float(bucket.get('cpu_sum') or 0.0) / samples, 1),
            'gpu_percent': round(float(bucket.get('gpu_sum') or 0.0) / samples, 1),
            'ram_percent': round(float(bucket.get('ram_sum') or 0.0) / samples, 1),
            'cpu_temp': (round(float(bucket.get('temp_sum') or 0.0) / temp_count, 1)
                         if temp_count else None),
            'accuracy': 'agregado',
            'energy_kwh': round(energy, 6),
            'cost': self._bucket_cost(bucket, energy),
            'currency': bucket.get('currency'),
            'samples': samples,
            'max_power_watts': round(float(bucket.get('max_power_watts') or 0.0), 2),
            'min_power_watts': round(float(bucket.get('min_power_watts') or 0.0), 2),
            'seconds': round(float(bucket.get('seconds') or 0.0), 2),
        }

    def get_history(self, limit=None):
        """Histórico por hora (não por amostra), do mais antigo ao mais novo."""
        with self.lock:
            buckets = sorted((key, dict(bucket)) for key, bucket in self.hourly.items())
        records = [record for key, bucket in buckets
                   for record in [self._hourly_record(key, bucket)] if record is not None]
        if limit:
            records = records[-int(limit):]
        return records

    def _bucket_cost(self, bucket, energy):
        """Custo do período no preço que valia nele.

        Períodos gravados antes do custo por intervalo (sem `currency`) caem
        no preço atual, como era antes; período com moeda gravada mantém o
        valor histórico mesmo que o preço tenha mudado depois.
        """
        if bucket.get('currency'):
            return round(float(bucket.get('cost') or 0.0), 6)
        return self._cost(energy)

    def _bucket_summary(self, buckets, key_field):
        summary = []
        for key in sorted(buckets):
            bucket = buckets[key]
            samples = int(bucket.get('samples') or 0) or 1
            temp_count = int(bucket.get('temp_count') or 0)
            energy = float(bucket.get('energy_kwh') or 0.0)
            summary.append({
                key_field: key,
                'energy_kwh': round(energy, 6),
                'cost': self._bucket_cost(bucket, energy),
                'currency': bucket.get('currency'),
                'avg_power_watts': round(float(bucket.get('power_sum') or 0.0) / samples, 2),
                'max_power_watts': round(float(bucket.get('max_power_watts') or 0.0), 2),
                'min_power_watts': round(float(bucket.get('min_power_watts') or 0.0), 2),
                'avg_cpu_temp': (round(float(bucket.get('temp_sum') or 0.0) / temp_count, 1)
                                 if temp_count else None),
                'samples': int(bucket.get('samples') or 0),
                'hours': round(float(bucket.get('seconds') or 0.0) / 3600.0, 2),
            })
        return summary

    def get_monthly_summary(self, months=None):
        """Relatório acumulado por mês (gráfico de barras do dashboard web).

        Os números vêm de `self.monthly`, somado a cada amostra em
        `_register_buckets` e gravado na tabela `buckets` — por isso cobrem toda
        a vida do app, mesmo que `max_records` já tenha descartado as amostras
        daqueles meses.

        A energia é integrada por trapézio entre amostras consecutivas, com o
        mesmo limite de lacuna de `_accumulate_energy`: períodos sem coleta
        (app fechado, suspensão) não entram na conta. Cada intervalo é
        contabilizado no mês da amostra mais nova.

        `months` limita aos N meses mais recentes (None = todos).
        """
        with self.lock:
            buckets = {key: dict(bucket) for key, bucket in self.monthly.items()}
        summary = self._bucket_summary(buckets, 'month')
        if months:
            summary = summary[-int(months):]
        return summary

    def get_daily_summary(self, days=None):
        """Relatório acumulado por dia (gráfico dos últimos N dias).

        Mesmas regras do mensal, com um período por dia (`AAAA-MM-DD`);
        `days` limita aos N dias mais recentes (None = todos).
        """
        with self.lock:
            buckets = {key: dict(bucket) for key, bucket in self.daily.items()}
        summary = self._bucket_summary(buckets, 'date')
        if days:
            summary = summary[-int(days):]
        return summary

    # -------------------------------------------------------------------- custo
    @property
    def price_per_kwh(self):
        return float(self.cost.get('price_per_kwh') or 0.0)

    @property
    def currency(self):
        return dict(self.cost.get('currency') or {'code': 'USD', 'symbol': '$'})

    def _cost(self, energy_kwh):
        """Custo da energia na moeda configurada; `None` sem preço definido."""
        if self.price_per_kwh <= 0:
            return None
        return round(float(energy_kwh or 0.0) * self.price_per_kwh, 6)

    def _total_cost(self, energy_kwh):
        """Custo de toda a energia contabilizada.

        Com custo por período gravado, soma os meses (cada um no preço da sua
        época). Sem esse registro — banco de versão antiga ou preço definido
        depois da coleta — usa o preço atual sobre o contador total.
        """
        with self.lock:
            buckets = [dict(bucket) for bucket in self.monthly.values()]
        if buckets and all(bucket.get('currency') for bucket in buckets):
            return round(sum(float(bucket.get('cost') or 0.0) for bucket in buckets), 6)
        return self._cost(energy_kwh)

    def set_cost(self, price_per_kwh=None, currency_code=None, currency_symbol=None):
        """Preço do kWh e moeda (código ISO 4217 de 3 letras; padrão USD)."""
        payload = {'price_per_kwh': self.price_per_kwh,
                   'currency': dict(self.currency)}
        if price_per_kwh is not None:
            payload['price_per_kwh'] = price_per_kwh
        if currency_code is not None:
            payload['currency']['code'] = currency_code
        if currency_symbol is not None:
            payload['currency']['symbol'] = currency_symbol
        self.cost = _normalize_cost(payload)
        self.config['cost'] = dict(self.cost)
        return dict(self.cost)

    def _today_summary(self):
        key = datetime.now().strftime(DAY_FORMAT)
        with self.lock:
            bucket = dict(self.daily.get(key) or {})
        energy = float(bucket.get('energy_kwh') or 0.0)
        return {
            'date': key,
            'energy_kwh': round(energy, 6),
            'cost': self._bucket_cost(bucket, energy),
            'currency': bucket.get('currency'),
            'hours': round(float(bucket.get('seconds') or 0.0) / 3600.0, 2),
            'samples': int(bucket.get('samples') or 0),
        }

    def reset_history(self):
        """Zera as horas, os totais de dia/mês e a energia — no banco também."""
        with self.lock:
            self.hourly = {}
            self.energy_kwh = 0.0
            self.monthly = {}
            self.daily = {}
            self._last_record = None
            self._last_bucket_state = None
            self._discard_disk = True     # o reset vale contra o que está no banco
        self._save_history()

    def add_records(self, records):
        """Agrega registros externos (ex.: CSV importado) em hora/dia/mês."""
        with self.lock:
            added = [r for r in records if isinstance(r, dict)]
            for record in added:
                self._register_buckets(record)
            # A importação é retroativa: o próximo intervalo continua sendo
            # medido a partir da última amostra viva, como em
            # `_accumulate_energy` (que usa `_last_record`).
            live = _bucket_state(self._last_record)
            if live is not None:
                self._last_bucket_state = live
        self._save_history()

    def get_statistics(self):
        with self.lock:
            hourly = sorted((key, dict(bucket)) for key, bucket in self.hourly.items())
            # Dias (e, na falta deles, meses) são permanentes: as médias e o
            # total de leituras não caem quando `max_records` corta horas.
            buckets = (sorted((key, dict(bucket)) for key, bucket in self.daily.items())
                       or hourly
                       or sorted((key, dict(bucket)) for key, bucket in self.monthly.items()))
            last_raw = dict(self._last_record) if self._last_record else None
            energy_kwh = self.energy_kwh

        sources = self.sensor.status()
        sources['temp'] = self.temperature.source or 'nenhuma'
        samples = sum(int(bucket.get('samples') or 0) for _, bucket in buckets)
        power_sum = sum(float(bucket.get('power_sum') or 0.0) for _, bucket in buckets)
        cpu_sum = sum(float(bucket.get('cpu_sum') or 0.0) for _, bucket in buckets)
        gpu_sum = sum(float(bucket.get('gpu_sum') or 0.0) for _, bucket in buckets)
        ram_sum = sum(float(bucket.get('ram_sum') or 0.0) for _, bucket in buckets)
        max_values = [float(bucket.get('max_power_watts')) for _, bucket in buckets
                      if bucket.get('max_power_watts') is not None]
        min_values = [float(bucket.get('min_power_watts')) for _, bucket in buckets
                      if bucket.get('min_power_watts') is not None]
        stats = {
            'version': __version__,
            'total_samples': samples,
            'session_start': self.start_time.isoformat(timespec='seconds'),
            'avg_power_watts': round(power_sum / samples, 2) if samples else 0.0,
            'max_power_watts': round(max(max_values), 2) if max_values else 0.0,
            'min_power_watts': round(min(min_values), 2) if min_values else 0.0,
            'current_power_watts': 0.0,
            'current_cpu_percent': 0.0,
            'current_gpu_percent': 0.0,
            'current_ram_percent': 0.0,
            'cpu_temp': None,
            'avg_cpu_percent': round(cpu_sum / samples, 2) if samples else 0.0,
            'avg_gpu_percent': round(gpu_sum / samples, 2) if samples else 0.0,
            'avg_ram_percent': round(ram_sum / samples, 2) if samples else 0.0,
            'total_energy_kwh': round(energy_kwh, 6),
            'currency': dict(self.cost['currency']),
            'price_per_kwh': round(self.price_per_kwh, 6),
            'total_cost': self._total_cost(energy_kwh),
            'today': self._today_summary(),
            'accuracy': 'agregado' if buckets else 'baixa',
            'sources': sources,
            'last_timestamp': None,
            'sample_interval': self.config['sample_interval'],
        }
        # A leitura atual vem da última amostra viva; depois de um reinício,
        # usa a média da última hora, que é o dado mais novo persistido.
        if last_raw:
            stats.update({
                'current_power_watts': round(last_raw.get('total_power_watts', 0.0), 2),
                'current_cpu_percent': last_raw.get('cpu_percent', 0.0),
                'current_gpu_percent': last_raw.get('gpu_percent', 0.0),
                'current_ram_percent': last_raw.get('ram_percent', 0.0),
                'cpu_temp': last_raw.get('cpu_temp'),
                'accuracy': last_raw.get('accuracy', 'baixa'),
                'last_timestamp': last_raw.get('timestamp'),
            })
        elif hourly:
            last = self._hourly_record(*hourly[-1])
            if last:
                stats.update({
                    'current_power_watts': last['total_power_watts'],
                    'current_cpu_percent': last['cpu_percent'],
                    'current_gpu_percent': last['gpu_percent'],
                    'current_ram_percent': last['ram_percent'],
                    'cpu_temp': last['cpu_temp'],
                    'last_timestamp': last['timestamp'],
                })
        return stats

    # -------------------------------------------------------------- ajustes
    def update_settings(self, sample_interval=None, calibration=None, profile_updates=None):
        if sample_interval:
            self.config['sample_interval'] = max(0.5, float(sample_interval))
        if calibration:
            self.model.set_calibration(calibration.get('scale'), calibration.get('offset_watts'))
            self.config['calibration'] = dict(self.model.calibration)
        for path, value in (profile_updates or {}).items():
            keys = path if isinstance(path, tuple) else tuple(path.split('.'))
            self.model.set_profile_value(keys, value)
        _merge(self.profile, self.model.profile)
        return self.model.profile

    def info(self):
        return {
            'profile': {key: value for key, value in self.profile.items() if key != 'notes'},
            'notes': self.profile.get('notes', []),
            'calibration': dict(self.model.calibration),
            'sources': self.sensor.status(),
            'temperature': self.temperature.status(),
            'psu_efficiency_at_50': self.model.profile['psu'],
            'version': __version__,
            'cost': dict(self.cost),
            'storage': self._storage_status(),
            'plug': self.plug.status(),
            'auto_calibration': self.calibrator.status(),
            'alerts': (self.alert_system.status() if self.alert_system else None),
            'last_error': self.last_error,
        }

    def _storage_status(self):
        try:
            return self.store.status()
        except sqlite3.Error as exc:
            return {'engine': 'sqlite', 'path': self.db_path, 'error': str(exc)}
