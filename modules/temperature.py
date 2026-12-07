"""
PowerMonitor - temperatura da CPU (inclusive no Windows)

`psutil.sensors_temperatures()` só existe em Linux, macOS e FreeBSD. No
Windows a função nem é definida, então `_cpu_temperature()` caía no `except` e
gravava `None` em todas as amostras — era por isso que a temperatura não
aparecia no dashboard.

Aqui a leitura tem dois caminhos:

- Linux/macOS: psutil (`coretemp`, `k10temp`, `zenpower`, ...), como antes;
- Windows: WMI. Primeiro o namespace de um monitor de hardware aberto
  (LibreHardwareMonitor/OpenHardwareMonitor), que é a única fonte com a
  temperatura real do pacote da CPU; se ele não estiver rodando, cai para
  `MSAcpi_ThermalZoneTemperature` (`root\\WMI`), que existe por padrão mas em
  muitas placas representa a zona térmica do gabinete, não o die da CPU.

As consultas no Windows usam PowerShell/CIM (`Get-CimInstance`), presente em
qualquer Windows suportado, sem instalar mais nada. Cada chamada sobe um
processo e pode levar de um a três segundos; por isso o valor é cacheado por
`WINDOWS_CACHE_SECONDS` (as amostras entre duas leituras reaproveitam o último
valor) e uma fonte ausente só é procurada de novo depois de
`WINDOWS_RETRY_SECONDS`.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import threading
import time

import psutil

# Ordem de preferência no Linux/macOS: pacote da CPU antes de zonas ACPI.
PSUTIL_KEYS = ('coretemp', 'k10temp', 'zenpower', 'cpu_thermal', 'acpitz')

# Temperaturas fora desta faixa são ruído de driver, não CPU.
MIN_CELSIUS = 0.0
MAX_CELSIUS = 130.0

# No Windows cada leitura sobe um processo do PowerShell; a temperatura muda
# devagar, então 60 s não atrasam o dashboard e evitam gastar CPU à toa.
WINDOWS_CACHE_SECONDS = 60.0
# Fonte ausente é reconsultada de vez em quando, para pegar o caso de o
# LibreHardwareMonitor ter sido aberto depois do app.
WINDOWS_RETRY_SECONDS = 120.0

# `Sensor` do LibreHardwareMonitor/OpenHardwareMonitor. O script para no
# primeiro namespace que tiver temperatura de CPU; a ACPI só é consultada se
# nenhum monitor de hardware estiver aberto. Cada consulta tem o seu try/catch
# e o script termina com `exit 0`: uma fonte indisponível não pode apagar o
# resultado da outra nem derrubar a leitura inteira.
_WINDOWS_SCRIPT = """
$ErrorActionPreference = 'SilentlyContinue'
$found = $false
foreach ($ns in @('root/LibreHardwareMonitor', 'root/OpenHardwareMonitor')) {
  try {
    $sensors = @(Get-CimInstance -Namespace $ns -ClassName Sensor -ErrorAction Stop)
  } catch { $sensors = @() }
  foreach ($sensor in $sensors) {
    if ($sensor.SensorType -eq 'Temperature' -and $null -ne $sensor.Value) {
      $value = $sensor.Value.ToString([System.Globalization.CultureInfo]::InvariantCulture)
      'LHM|' + $sensor.Name + '|' + $value
      $found = $true
    }
  }
  if ($found) { break }
}
if (-not $found) {
  try {
    $zones = @(Get-CimInstance -Namespace root/WMI -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop)
  } catch { $zones = @() }
  foreach ($zone in $zones) {
    if ($null -ne $zone.CurrentTemperature) {
      $value = $zone.CurrentTemperature.ToString([System.Globalization.CultureInfo]::InvariantCulture)
      'ACPI|' + $zone.InstanceName + '|' + $value
    }
  }
}
exit 0
""".strip()


def acpi_tenths_kelvin_to_celsius(raw):
    """`MSAcpi_ThermalZoneTemperature` vem em décimos de Kelvin."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    celsius = value / 10.0 - 273.15
    if not MIN_CELSIUS < celsius < MAX_CELSIUS:
        return None
    return round(celsius, 1)


def _plausible(celsius):
    return celsius is not None and MIN_CELSIUS < float(celsius) < MAX_CELSIUS


def pick_lhm_sensor(entries):
    """Escolhe a temperatura da CPU dentre os sensores do LibreHardwareMonitor.

    `entries` é uma lista de `(nome, valor_em_celsius)`. Prefere
    `CPU Package`/`Tctl`/`Tdie`; depois qualquer núcleo; por último outra
    leitura de CPU. Sensores de GPU, disco, bateria e placa-mãe ficam de fora.
    """
    ignored = ('gpu', 'ssd', 'hdd', 'drive', 'battery', 'motherboard',
               'chipset', 'vrm', 'ambient')
    cpu_entries = []
    for name, value in entries:
        if value is None or not _plausible(value):
            continue
        label = str(name or '').lower()
        if any(word in label for word in ignored):
            continue
        cpu_entries.append((label, float(value)))
    if not cpu_entries:
        return None

    for wanted in ('package', 'tctl', 'tdie', 'cpu'):
        matches = [value for label, value in cpu_entries if wanted in label]
        if matches:
            return round(max(matches), 1)
    return round(max(value for _, value in cpu_entries), 1)


def parse_windows_output(text):
    """Interpreta as linhas `FONTE|nome|valor` produzidas pelo PowerShell.

    Devolve `(celsius, fonte, detalhe)`; `fonte` é `'lhm'`, `'acpi'` ou None.
    """
    lhm_entries = []
    acpi_values = []
    for line in str(text or '').splitlines():
        parts = line.strip().split('|', 2)
        if len(parts) != 3:
            continue
        kind, name, raw = (part.strip() for part in parts)
        if kind == 'LHM':
            try:
                value = float(raw)
            except ValueError:
                continue
            lhm_entries.append((name, value))
        elif kind == 'ACPI':
            celsius = acpi_tenths_kelvin_to_celsius(raw)
            if celsius is not None:
                acpi_values.append(celsius)

    value = pick_lhm_sensor(lhm_entries)
    if value is not None:
        return value, 'lhm', 'LibreHardwareMonitor (WMI)'
    if acpi_values:
        return round(max(acpi_values), 1), 'acpi', 'ACPI (MSAcpi_ThermalZoneTemperature)'
    return None, None, None


def _run_powershell(script, timeout):
    executable = shutil.which('powershell') or shutil.which('pwsh')
    if not executable:
        return ''
    creation_flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        result = subprocess.run(
            [executable, '-NoProfile', '-NonInteractive', '-Command', script],
            capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL, creationflags=creation_flags,
        )
    except (OSError, subprocess.SubprocessError):
        return ''
    # O código de saída não importa: o script termina com `exit 0`, mas se uma
    # consulta opcional falhar o PowerShell ainda pode devolver 1. O que vale é
    # o que saiu no stdout (as linhas LHM/ACPI já lidas).
    return result.stdout or ''


class CpuTemperature:
    """Leitor com cache; `read()` sempre devolve °C ou None, nunca levanta."""

    def __init__(self, cache_seconds=WINDOWS_CACHE_SECONDS,
                 retry_seconds=WINDOWS_RETRY_SECONDS, timeout=10.0,
                 system=None, runner=None, clock=None):
        self.cache_seconds = cache_seconds
        self.retry_seconds = retry_seconds
        self.timeout = timeout
        self._system = system or platform.system()
        self._runner = runner or _run_powershell
        self._clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._value = None
        self._source = None
        self._detail = None
        self._last_attempt = None

    # ------------------------------------------------------------------ leitura
    def read(self):
        with self._lock:
            if self._system == 'Windows':
                return self._read_windows()
            return self._read_psutil()

    def _read_psutil(self):
        try:
            temperatures = psutil.sensors_temperatures()
        except Exception as exc:      # AttributeError no Windows, OSError...
            return self._store(None, None, f'psutil sem sensores de temperatura: {exc}')
        if not temperatures:
            return self._store(None, None,
                               'nenhum sensor de temperatura exposto pelo sistema')

        for key in PSUTIL_KEYS:
            entries = temperatures.get(key)
            if not entries:
                continue
            values = [entry.current for entry in entries if entry.current is not None]
            if values:
                return self._store(round(max(values), 1), f'psutil:{key}', f'sensor {key}')

        for key, entries in temperatures.items():
            for entry in entries or []:
                if entry.current and _plausible(entry.current):
                    return self._store(round(float(entry.current), 1),
                                       f'psutil:{key}', f'sensor {key}')

        return self._store(None, None,
                           'sensores encontrados, mas sem valor de temperatura')

    def _read_windows(self):
        now = self._clock()
        if self._last_attempt is not None:
            # Fonte ausente (None) é reconsultada com menos frequência.
            ttl = self.cache_seconds if self._source else self.retry_seconds
            if now - self._last_attempt < ttl:
                return self._value
        self._last_attempt = now
        self._detail = None

        try:
            output = self._runner(_WINDOWS_SCRIPT, self.timeout)
        except Exception as exc:      # subprocess estourado, runner de teste...
            output = ''
            self._detail = f'consulta WMI falhou: {exc}'
        value, source, detail = parse_windows_output(output)
        if value is None:
            return self._store(None, None,
                               self._detail or 'nenhuma fonte de temperatura no Windows; '
                                               'abra o LibreHardwareMonitor para ler a CPU')
        return self._store(value, source, detail)

    def _store(self, value, source, detail):
        self._value = value
        self._source = source
        self._detail = detail
        return value

    # -------------------------------------------------------------- diagnóstico
    @property
    def source(self):
        with self._lock:
            return self._source

    def status(self, probe=False):
        """Estado atual sem I/O (ou com uma leitura, se `probe=True`)."""
        if probe:
            self.read()
        with self._lock:
            return {
                'source': self._source,
                'available': self._value is not None,
                'detail': self._detail,
            }
