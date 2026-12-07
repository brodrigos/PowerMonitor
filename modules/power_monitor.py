"""
PowerMonitor - Coleta de dados e estimativa de consumo energético

Responsabilidades:
- ler carga de CPU/GPU/RAM/disco e temperatura;
- converter isso em potência (W) usando `power_model.PowerModel`, aproveitando
  leituras reais do sistema (`sensors.SensorHub`) quando existirem;
- integrar energia (kWh) com o tempo real entre amostras (não com um intervalo
  fixo assumido);
- manter histórico limitado em memória e persistir de forma atômica.

Tudo é thread-safe: o coletor roda em background e as leituras (API web/UI)
usam `get_history()`/`get_statistics()`, que devolvem cópias.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import tempfile
import threading
import time
from datetime import datetime

import psutil

from modules.alert_system import AlertSystem
from modules.paths import data_file
from modules.power_model import PowerModel, guess_gpu_tdp
from modules.sensors import SensorHub
from modules.temperature import CpuTemperature

@contextlib.contextmanager
def _file_lock(path):
    """Lock entre processos para o arquivo de histórico (GUI + serviço)."""
    handle = open(path + '.lock', 'a+')
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == 'nt':
                handle.seek(0)
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _merge_records(mine, disk, max_records):
    """União por `timestamp` + conteúdo, mantendo ordem cronológica."""
    def key(record):
        return json.dumps(record, sort_keys=True, separators=(',', ':'))

    merged = {}
    for record in list(disk) + list(mine):
        merged.setdefault(key(record), record)
    ordered = sorted(merged.values(),
                     key=lambda r: (str(r.get('timestamp') or ''),
                                    key(r)))
    return ordered[-max_records:]


def _new_month_bucket(key):
    """Um mês zerado do relatório mensal persistido."""
    return {
        'month': key, 'energy_kwh': 0.0, 'samples': 0, 'power_sum': 0.0,
        'max_power_watts': None, 'min_power_watts': None,
        'temp_sum': 0.0, 'temp_count': 0, 'seconds': 0.0,
    }


def _month_state(record):
    """`(datetime, watts)` de um registro, para integrar o próximo intervalo."""
    if not isinstance(record, dict):
        return None
    try:
        return (datetime.fromisoformat(str(record.get('timestamp'))),
                float(record.get('total_power_watts') or 0.0))
    except (TypeError, ValueError):
        return None


def _add_to_monthly(buckets, record, previous, max_gap):
    """Soma uma amostra aos totais persistidos do mês dela.

    A energia é integrada por trapézio entre amostras consecutivas, com o
    mesmo limite de lacuna de `_accumulate_energy` (períodos sem coleta não
    entram na conta), e cada intervalo é contabilizado no mês da amostra mais
    nova. Devolve o estado `(datetime, watts)` do próximo intervalo.

    `buckets` é o dicionário `{'AAAA-MM': {…}}` gravado junto do histórico: os
    totais sobrevivem ao descarte das amostras antigas por `max_records`.
    """
    state = _month_state(record)
    if state is None:
        return previous
    stamp, watts = state
    month = stamp.strftime('%Y-%m')
    bucket = buckets.get(month)
    if bucket is None:
        bucket = buckets[month] = _new_month_bucket(month)

    bucket['samples'] = int(bucket.get('samples') or 0) + 1
    bucket['power_sum'] = float(bucket.get('power_sum') or 0.0) + watts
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
            bucket['energy_kwh'] = (float(bucket.get('energy_kwh') or 0.0)
                                    + average * elapsed / 3_600_000.0)
            bucket['seconds'] = float(bucket.get('seconds') or 0.0) + elapsed
    return state


def _monthly_weight(bucket):
    """Quão representativo é o total de um mês, no merge entre processos."""
    return (float(bucket.get('seconds') or 0.0),
            int(bucket.get('samples') or 0),
            float(bucket.get('energy_kwh') or 0.0))


def _normalize_monthly(payload):
    """Valida o bloco `monthly` lido do disco (o arquivo pode estar editado)."""
    buckets = {}
    if not isinstance(payload, dict):
        return buckets
    for key, bucket in payload.items():
        if not isinstance(bucket, dict):
            continue
        month = str(bucket.get('month') or key)
        if len(month) != 7 or month[4] != '-':
            continue
        clean = _new_month_bucket(month)
        for field in ('energy_kwh', 'power_sum', 'temp_sum', 'seconds'):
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
        buckets[month] = clean
    return buckets


def _merge_monthly(mine, disk):
    """União por mês dos totais de dois processos que gravam o mesmo arquivo.

    Somar não serve (cada processo já integra o mesmo intervalo quando os
    dois coletam); fica o mês que cobre mais tempo, e não campo a campo, para
    `power_sum / samples` continuar coerente.
    """
    merged = {}
    for source in (_normalize_monthly(disk), _normalize_monthly(mine)):
        for month, bucket in source.items():
            current = merged.get(month)
            if current is None or _monthly_weight(bucket) > _monthly_weight(current):
                merged[month] = dict(bucket)
    return merged


DEFAULT_CONFIG = {
    'sample_interval': 3,
    # Ao rodar de um executável, `data/` fica ao lado do .exe
    'storage_file': data_file('consumption_history.json'),
    'max_records': 10000,
    'persist_every': 20,
    'profile': None,
    'calibration': {'scale': 1.0, 'offset_watts': 0.0},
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
    def __init__(self, config=None):
        self.config = _merge(dict(DEFAULT_CONFIG), config or {})
        self.lock = threading.RLock()
        self.history = []
        self.energy_kwh = 0.0
        self.start_time = datetime.now()
        self.running = False
        self.stop_event = threading.Event()

        self._cpu_primed = False
        self._last_record = None
        self._last_disk = None
        self._samples_since_save = 0
        self._disk_energy_kwh = None
        # Totais mensais persistidos com o histórico (gráfico de barras do
        # dashboard): existem independentemente das amostras retidas.
        self.monthly = {}
        self._disk_monthly = {}
        self._last_month_state = None
        self._discard_disk = False
        self.last_error = None

        self.sensor = SensorHub()
        self.temperature = CpuTemperature()
        self.profile = build_profile(self.config.get('profile'), self.sensor)
        self.model = PowerModel(self.profile, self.config.get('calibration'))
        self.alert_system = (AlertSystem(self.config.get('alerts'))
                             if self.config.get('alerts_enabled', True) else None)

        self._ensure_storage_dir()

    # ------------------------------------------------------------------ infra
    def _ensure_storage_dir(self):
        directory = os.path.dirname(self.config['storage_file'])
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)

    def _load_history(self):
        path = self.config['storage_file']
        if not os.path.exists(path):
            return
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
        except (json.JSONDecodeError, OSError) as exc:
            self.last_error = f'Histórico ilegível ({exc}); começando um novo.'
            return

        stored_monthly = None
        if isinstance(payload, dict):
            records = payload.get('records') or []
            self.energy_kwh = float(payload.get('energy_kwh') or 0.0)
            stored_monthly = payload.get('monthly')
        else:                       # formato antigo: lista pura
            records = payload if isinstance(payload, list) else []
        self.history = [r for r in records if isinstance(r, dict)]
        max_records = int(self.config['max_records'])
        if len(self.history) > max_records:
            self.history = self.history[-max_records:]
        self._last_record = self.history[-1] if self.history else None
        self._disk_energy_kwh = self.energy_kwh

        if isinstance(stored_monthly, dict) and stored_monthly:
            # Totais já acumulados: cobrem toda a vida do app, inclusive os
            # meses cujas amostras `max_records` já descartou.
            self.monthly = _normalize_monthly(stored_monthly)
        else:
            # Arquivo anterior ao `monthly`: reconstrói a partir das amostras
            # retidas (é o máximo que dá para recuperar sem os totais).
            self.monthly = {}
            state = None
            for record in self.history:
                state = _add_to_monthly(self.monthly, record, state, self._max_gap())
        self._last_month_state = _month_state(self._last_record)
        self._disk_monthly = dict(self.monthly)

    def _read_disk_records(self, path):
        """Lê de novo o arquivo no disco; guarda energia e marca para o merge."""
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(payload, dict):
            self._disk_energy_kwh = float(payload.get('energy_kwh') or 0.0)
            self._disk_monthly = _normalize_monthly(payload.get('monthly'))
            records = payload.get('records') or []
        else:
            self._disk_monthly = {}
            records = payload if isinstance(payload, list) else []
        return [r for r in records if isinstance(r, dict)]

    def _save_history(self):
        """Grava o histórico preservando o que outro processo escreveu.

        A interface e o serviço do Windows podem apontar para a mesma pasta
        (`POWERMONITOR_DATA_DIR`). Cada um tem a sua cópia em memória, então
        salvar por cima apagaria as amostras do outro; aqui relemos o arquivo
        sob um lock de arquivo e mesclamos por `timestamp` antes de trocar.
        """
        path = self.config['storage_file']
        max_records = int(self.config['max_records'])
        try:
            self._ensure_storage_dir()
            with self.lock:
                records = list(self.history[-max_records:])
                energy = self.energy_kwh
                monthly = {month: dict(bucket) for month, bucket in self.monthly.items()}
                discard = self._discard_disk      # vem de reset_history()
                self._discard_disk = False

            with _file_lock(path):
                disk = self._read_disk_records(path)
                if not discard:
                    if disk:
                        records = _merge_records(records, disk, max_records)
                    energy = max(energy, self._disk_energy_kwh or 0.0)
                    monthly = _merge_monthly(monthly, self._disk_monthly)
                payload = {
                    'version': 3,
                    'saved_at': datetime.now().isoformat(timespec='seconds'),
                    'energy_kwh': round(energy, 6),
                    'monthly': monthly,
                    'records': records,
                }
                descriptor, temporary = tempfile.mkstemp(
                    prefix=os.path.basename(path) + '.', suffix='.tmp',
                    dir=os.path.dirname(path) or '.')
                try:
                    with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                        json.dump(payload, handle, separators=(',', ':'))
                    os.replace(temporary, path)   # atômico: nunca deixa JSON pela metade
                except BaseException:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
                    raise
            with self.lock:
                self.history = records
                self.energy_kwh = energy
                self.monthly = monthly
            self._samples_since_save = 0
        except OSError as exc:
            self.last_error = f'Erro ao salvar histórico: {exc}'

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

        with self.lock:
            self._accumulate_energy(record)
            self._register_monthly(record)
            self.history.append(record)
            max_records = int(self.config['max_records'])
            if len(self.history) > max_records:
                self.history = self.history[-max_records:]
            self._last_record = record
            self._samples_since_save += 1
            should_persist = self._samples_since_save >= int(self.config.get('persist_every') or 20)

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

    def _register_monthly(self, record):
        """Soma a amostra aos totais mensais persistidos (`self.monthly`)."""
        self._last_month_state = _add_to_monthly(
            self.monthly, record, self._last_month_state, self._max_gap())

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
    def get_history(self, limit=None):
        with self.lock:
            if limit:
                return list(self.history[-int(limit):])
            return list(self.history)

    def get_monthly_summary(self, months=None):
        """Relatório acumulado por mês (gráfico de barras do dashboard web).

        Os números vêm de `self.monthly`, somado a cada amostra em
        `_register_monthly` e gravado em `energy_kwh`/`monthly` do arquivo de
        histórico — por isso cobrem toda a vida do app, mesmo que `max_records`
        já tenha descartado as amostras daqueles meses.

        A energia é integrada por trapézio entre amostras consecutivas, com o
        mesmo limite de lacuna de `_accumulate_energy`: períodos sem coleta
        (app fechado, suspensão) não entram na conta. Cada intervalo é
        contabilizado no mês da amostra mais nova.

        `months` limita aos N meses mais recentes (None = todos).
        """
        with self.lock:
            buckets = {month: dict(bucket) for month, bucket in self.monthly.items()}

        summary = []
        for key in sorted(buckets):
            bucket = buckets[key]
            samples = int(bucket.get('samples') or 0) or 1
            temp_count = int(bucket.get('temp_count') or 0)
            summary.append({
                'month': key,
                'energy_kwh': round(float(bucket.get('energy_kwh') or 0.0), 6),
                'avg_power_watts': round(float(bucket.get('power_sum') or 0.0) / samples, 2),
                'max_power_watts': round(float(bucket.get('max_power_watts') or 0.0), 2),
                'min_power_watts': round(float(bucket.get('min_power_watts') or 0.0), 2),
                'avg_cpu_temp': (round(float(bucket.get('temp_sum') or 0.0) / temp_count, 1)
                                 if temp_count else None),
                'samples': int(bucket.get('samples') or 0),
                'hours': round(float(bucket.get('seconds') or 0.0) / 3600.0, 2),
            })
        if months:
            summary = summary[-int(months):]
        return summary

    def reset_history(self):
        """Zera amostras, energia e totais mensais — no arquivo também."""
        with self.lock:
            self.history = []
            self.energy_kwh = 0.0
            self.monthly = {}
            self._last_record = None
            self._last_month_state = None
            self._discard_disk = True     # o reset vale contra o que está no disco
        self._save_history()

    def add_records(self, records):
        """Anexa registros externos (ex.: CSV importado) ao histórico."""
        with self.lock:
            added = [r for r in records if isinstance(r, dict)]
            self.history.extend(added)
            self.history = self.history[-int(self.config['max_records']):]
            for record in added:
                self._register_monthly(record)
            # A importação é retroativa: o próximo intervalo continua sendo
            # medido a partir da última amostra viva, como em
            # `_accumulate_energy` (que usa `_last_record`, não o histórico).
            live = _month_state(self._last_record)
            if live is not None:
                self._last_month_state = live
        self._save_history()

    def get_statistics(self):
        with self.lock:
            history = list(self.history)
            energy_kwh = self.energy_kwh

        sources = self.sensor.status()
        sources['temp'] = self.temperature.source or 'nenhuma'
        stats = {
            'total_samples': len(history),
            'session_start': self.start_time.isoformat(timespec='seconds'),
            'avg_power_watts': 0.0,
            'max_power_watts': 0.0,
            'min_power_watts': 0.0,
            'current_power_watts': 0.0,
            'current_cpu_percent': 0.0,
            'current_gpu_percent': 0.0,
            'current_ram_percent': 0.0,
            'cpu_temp': None,
            'avg_cpu_percent': 0.0,
            'avg_gpu_percent': 0.0,
            'avg_ram_percent': 0.0,
            'total_energy_kwh': round(energy_kwh, 6),
            'accuracy': 'baixa',
            'sources': sources,
            'last_timestamp': None,
            'sample_interval': self.config['sample_interval'],
        }
        if not history:
            return stats

        powers = [record.get('total_power_watts', 0.0) for record in history]
        count = len(powers)
        last = history[-1]
        stats.update({
            'avg_power_watts': round(sum(powers) / count, 2),
            'max_power_watts': round(max(powers), 2),
            'min_power_watts': round(min(powers), 2),
            'current_power_watts': round(last.get('total_power_watts', 0.0), 2),
            'current_cpu_percent': last.get('cpu_percent', 0.0),
            'current_gpu_percent': last.get('gpu_percent', 0.0),
            'current_ram_percent': last.get('ram_percent', 0.0),
            'cpu_temp': last.get('cpu_temp'),
            'avg_cpu_percent': round(sum(r.get('cpu_percent', 0.0) for r in history) / count, 2),
            'avg_gpu_percent': round(sum(r.get('gpu_percent', 0.0) for r in history) / count, 2),
            'avg_ram_percent': round(sum(r.get('ram_percent', 0.0) for r in history) / count, 2),
            'accuracy': last.get('accuracy', 'baixa'),
            'last_timestamp': last.get('timestamp'),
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
            'last_error': self.last_error,
        }
