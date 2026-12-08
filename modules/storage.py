"""
PowerMonitor - Histórico persistido em SQLite

Antes o histórico era um JSON único (`consumption_history.json`) reescrito
inteiro a cada `persist_every` coletas: até 10.000 amostras, cerca de 1 MB a
cada minuto no intervalo padrão, com lock de arquivo para a interface e o
serviço não apagarem as amostras um do outro. Isso custava I/O constante,
crescia com a retenção e era frágil: energia e totais mensais eram mesclados
"no melhor esforço" na hora de gravar.

Agora o banco guarda somente **agregados**: uma linha por hora, uma por dia e
uma por mês (`buckets`), não uma linha por amostra.

- cada amostra atualiza o balde da hora/dia/mês em memória; periodicamente o
  processo grava esses baldes (energia, média/máx/mín, tempo coberto, custo),
  então o arquivo cresce no máximo uma linha por hora em vez de uma por
  coleta;
- WAL + `busy_timeout` deixam a leitura acontecer enquanto outra instância
  grava;
- migração: um banco antigo com a tabela `samples` é agregado nos baldes e as
  amostras cruas são apagadas; se não existe banco e há um
  `consumption_history.json` na mesma pasta, o conteúdo dele também é
  agregado — nada é apagado do disco.

O banco é um arquivo só (`consumption_history.db` + `-wal`/`-shm`), sem
servidor, sem dependência nova (o `sqlite3` vem com o Python).
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from datetime import datetime

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS samples (
    timestamp TEXT PRIMARY KEY,
    total_power_watts REAL,
    dc_watts REAL,
    cpu_percent REAL,
    gpu_percent REAL,
    ram_percent REAL,
    cpu_temp REAL,
    accuracy TEXT,
    measured_watts REAL,
    extra TEXT
);

CREATE INDEX IF NOT EXISTS samples_by_time ON samples(timestamp);

CREATE TABLE IF NOT EXISTS buckets (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    energy_kwh REAL NOT NULL DEFAULT 0,
    samples INTEGER NOT NULL DEFAULT 0,
    power_sum REAL NOT NULL DEFAULT 0,
    cpu_sum REAL NOT NULL DEFAULT 0,
    gpu_sum REAL NOT NULL DEFAULT 0,
    ram_sum REAL NOT NULL DEFAULT 0,
    max_power_watts REAL,
    min_power_watts REAL,
    temp_sum REAL NOT NULL DEFAULT 0,
    temp_count INTEGER NOT NULL DEFAULT 0,
    seconds REAL NOT NULL DEFAULT 0,
    -- Custo acumulado no preço vigente de cada intervalo: mudar o preço (ou a
    -- moeda) depois não reescreve o passado. Períodos gravados antes da
    -- coluna existir ficam com `currency` nulo e o custo é calculado com o
    -- preço atual, como antes.
    cost REAL NOT NULL DEFAULT 0,
    currency TEXT,
    PRIMARY KEY (kind, key)
);

-- Alertas disparados e o resultado da notificação externa: o serviço roda por
-- semanas, então "o que disparou ontem" e "o webhook estava fora do ar?"
-- precisam sobreviver ao reinício.
CREATE TABLE IF NOT EXISTS alerts (
    timestamp TEXT NOT NULL,
    type TEXT NOT NULL,
    message TEXT NOT NULL,
    severity TEXT,
    webhook_status TEXT,
    webhook_error TEXT,
    PRIMARY KEY (timestamp, type)
);

CREATE INDEX IF NOT EXISTS alerts_by_time ON alerts(timestamp);
"""

# Colunas de amostra que o app conhece; o resto (campos de versões anteriores,
# como `cpu_power_watts`) vai serializado em `extra` para não perder nada.
SAMPLE_COLUMNS = ('total_power_watts', 'dc_watts', 'cpu_percent', 'gpu_percent',
                  'ram_percent', 'cpu_temp', 'accuracy', 'measured_watts')

BUCKET_FIELDS = ('energy_kwh', 'samples', 'power_sum', 'cpu_sum', 'gpu_sum',
                 'ram_sum', 'max_power_watts', 'min_power_watts', 'temp_sum',
                 'temp_count', 'seconds', 'cost', 'currency')

# Colunas que a versão 2 acrescentou em `buckets`; bancos antigos ganham a
# coluna no primeiro acesso (SQLite não aceita ADD COLUMN IF NOT EXISTS).
MIGRATIONS = (
    ('buckets', 'cost', 'REAL NOT NULL DEFAULT 0'),
    ('buckets', 'currency', 'TEXT'),
    ('buckets', 'cpu_sum', 'REAL NOT NULL DEFAULT 0'),
    ('buckets', 'gpu_sum', 'REAL NOT NULL DEFAULT 0'),
    ('buckets', 'ram_sum', 'REAL NOT NULL DEFAULT 0'),
)


def bucket_from_row(row):
    """Linha de `buckets` -> dicionário no formato usado pelo PowerMonitor."""
    return {
        'key': row['key'],
        'energy_kwh': float(row['energy_kwh'] or 0.0),
        'samples': int(row['samples'] or 0),
        'power_sum': float(row['power_sum'] or 0.0),
        'cpu_sum': float(row['cpu_sum'] or 0.0),
        'gpu_sum': float(row['gpu_sum'] or 0.0),
        'ram_sum': float(row['ram_sum'] or 0.0),
        'max_power_watts': row['max_power_watts'],
        'min_power_watts': row['min_power_watts'],
        'temp_sum': float(row['temp_sum'] or 0.0),
        'temp_count': int(row['temp_count'] or 0),
        'seconds': float(row['seconds'] or 0.0),
        'cost': float(row['cost'] or 0.0),
        'currency': row['currency'],
    }


class HistoryStore:
    """Acesso ao banco de histórico. Um objeto por processo; thread-safe."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.RLock()
        self.last_error = None

    # ------------------------------------------------------------------ infra
    def _connect(self):
        directory = os.path.dirname(self.path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10.0,
                                     check_same_thread=False, isolation_level=None)
        connection.row_factory = sqlite3.Row
        # WAL: leitura não bloqueia gravação e duas instâncias (interface +
        # serviço) podem escrever no mesmo arquivo.
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute('PRAGMA synchronous=NORMAL')
        connection.execute('PRAGMA busy_timeout=5000')
        connection.executescript(SCHEMA)
        self._migrate(connection)
        connection.execute('PRAGMA user_version=%d' % SCHEMA_VERSION)
        return connection

    @staticmethod
    def _migrate(connection):
        """Acrescenta colunas novas a um banco criado por versão anterior."""
        for table, column, definition in MIGRATIONS:
            columns = {row['name'] for row in
                       connection.execute('PRAGMA table_info(%s)' % table).fetchall()}
            if column not in columns:
                connection.execute('ALTER TABLE %s ADD COLUMN %s %s'
                                   % (table, column, definition))

    @contextlib.contextmanager
    def _session(self):
        """Conexão de uso curto: cada operação abre e fecha a sua.

        Sem handle permanente, no Windows o arquivo do banco fica livre entre
        uma gravação e outra (um handle aberto impede apagar ou mover a pasta
        de dados, por exemplo ao desinstalar), e a interface e o serviço não
        disputam o arquivo enquanto um deles está ocioso.
        """
        with self._lock:
            connection = self._connect()
            try:
                yield connection
            finally:
                connection.close()

    def ensure(self):
        """Cria arquivo e schema se ainda não existirem (e fecha em seguida)."""
        with self._session():
            pass
        return self

    def close(self):
        """Compatibilidade: cada operação já fecha a própria conexão."""
        return None

    @contextlib.contextmanager
    def _write(self):
        with self._session() as connection:
            connection.execute('BEGIN IMMEDIATE')
            try:
                yield connection
            except BaseException:
                connection.execute('ROLLBACK')
                raise
            else:
                connection.execute('COMMIT')

    # ------------------------------------------------------------------- meta
    def _meta(self, connection, key, default=None):
        row = connection.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row['value'])
        except (TypeError, ValueError):
            return default

    def _set_meta(self, connection, key, value):
        connection.execute('INSERT INTO meta(key, value) VALUES(?, ?) '
                           'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (key, json.dumps(value)))

    def get_meta(self, key, default=None):
        with self._session() as connection:
            return self._meta(connection, key, default)

    def set_meta(self, key, value):
        with self._write() as connection:
            self._set_meta(connection, key, value)

    @property
    def energy_kwh(self):
        return float(self.get_meta('energy_kwh', 0.0) or 0.0)

    # ---------------------------------------------------------------- amostras
    @staticmethod
    def _record_to_row(record):
        extra = {key: value for key, value in record.items()
                 if key not in SAMPLE_COLUMNS and key != 'timestamp'}
        return (
            str(record.get('timestamp')),
            *[record.get(column) for column in SAMPLE_COLUMNS],
            json.dumps(extra, ensure_ascii=False) if extra else None,
        )

    @staticmethod
    def _row_to_record(row):
        record = {'timestamp': row['timestamp']}
        for column in SAMPLE_COLUMNS:
            if row[column] is not None:
                record[column] = row[column]
            else:
                record[column] = None
        if row['extra']:
            try:
                record.update(json.loads(row['extra']) or {})
            except (TypeError, ValueError):
                pass
        # Campos ausentes em vez de `None` deixam o JSON da API mais limpo e
        # mantêm a compatibilidade com o formato antigo.
        return {key: value for key, value in record.items() if value is not None}

    def insert_samples(self, records):
        """Insere as amostras novas; `timestamp` é a chave (duplicadas ignoram)."""
        records = [record for record in records if isinstance(record, dict)
                   and record.get('timestamp')]
        if not records:
            return 0
        inserted = 0
        with self._write() as connection:
            for record in records:
                cursor = connection.execute(
                    'INSERT OR IGNORE INTO samples(timestamp, total_power_watts, dc_watts, '
                    'cpu_percent, gpu_percent, ram_percent, cpu_temp, accuracy, '
                    'measured_watts, extra) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    self._record_to_row(record))
                inserted += cursor.rowcount if cursor.rowcount > 0 else 0
        return inserted

    def _trim(self, connection, max_records):
        if not max_records:
            return
        connection.execute(
            'DELETE FROM samples WHERE timestamp NOT IN '
            '(SELECT timestamp FROM samples ORDER BY timestamp DESC LIMIT ?)',
            (int(max_records),))
        # O limite histórico de amostras agora vale para as horas: dias e
        # meses são relatórios permanentes e não entram neste corte.
        connection.execute(
            "DELETE FROM buckets WHERE kind='hour' AND key NOT IN "
            "(SELECT key FROM buckets WHERE kind='hour' ORDER BY key DESC LIMIT ?)",
            (int(max_records),))

    def load_samples(self, limit=None):
        with self._session() as connection:
            if limit:
                rows = connection.execute(
                    'SELECT * FROM (SELECT * FROM samples ORDER BY timestamp DESC LIMIT ?) '
                    'ORDER BY timestamp ASC', (int(limit),)).fetchall()
            else:
                rows = connection.execute(
                    'SELECT * FROM samples ORDER BY timestamp ASC').fetchall()
            return [self._row_to_record(row) for row in rows]

    def count_samples(self):
        """Linhas cruas restantes (normalmente 0 após a migração)."""
        with self._session() as connection:
            return int(connection.execute('SELECT COUNT(*) AS total FROM samples')
                       .fetchone()['total'])

    def clear_samples(self):
        """Apaga as amostras cruas depois de agregá-las nos baldes."""
        with self._write() as connection:
            cursor = connection.execute('DELETE FROM samples')
        return max(0, cursor.rowcount)

    # ---------------------------------------------------------------- buckets
    def load_buckets(self, kind):
        with self._session() as connection:
            rows = connection.execute('SELECT * FROM buckets WHERE kind=? ORDER BY key',
                                      (kind,)).fetchall()
            return {row['key']: bucket_from_row(row) for row in rows}

    def _merge_bucket(self, connection, kind, bucket, weight):
        key = str(bucket.get('key') or '')
        if not key:
            return
        existing = connection.execute('SELECT * FROM buckets WHERE kind=? AND key=?',
                                      (kind, key)).fetchone()
        if existing is not None:
            current = bucket_from_row(existing)
            if weight(current) >= weight(bucket):
                return
        connection.execute(
            'INSERT INTO buckets(kind, key, energy_kwh, samples, power_sum, '
            'cpu_sum, gpu_sum, ram_sum, max_power_watts, min_power_watts, '
            'temp_sum, temp_count, seconds, cost, currency) '
            'VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) '
            'ON CONFLICT(kind, key) DO UPDATE SET energy_kwh=excluded.energy_kwh, '
            'samples=excluded.samples, power_sum=excluded.power_sum, '
            'cpu_sum=excluded.cpu_sum, gpu_sum=excluded.gpu_sum, '
            'ram_sum=excluded.ram_sum, '
            'max_power_watts=excluded.max_power_watts, '
            'min_power_watts=excluded.min_power_watts, temp_sum=excluded.temp_sum, '
            'temp_count=excluded.temp_count, seconds=excluded.seconds, '
            'cost=excluded.cost, currency=excluded.currency',
            (kind, key,
             float(bucket.get('energy_kwh') or 0.0),
             int(bucket.get('samples') or 0),
             float(bucket.get('power_sum') or 0.0),
             float(bucket.get('cpu_sum') or 0.0),
             float(bucket.get('gpu_sum') or 0.0),
             float(bucket.get('ram_sum') or 0.0),
             bucket.get('max_power_watts'),
             bucket.get('min_power_watts'),
             float(bucket.get('temp_sum') or 0.0),
             int(bucket.get('temp_count') or 0),
             float(bucket.get('seconds') or 0.0),
             float(bucket.get('cost') or 0.0),
             bucket.get('currency')))

    # ------------------------------------------------------------------ gravar
    def save(self, records=(), energy_kwh=None, max_records=None, buckets=None,
             weight=None, reset=False):
        """Grava a energia e os agregados de hora/dia/mês numa transação.

        - `records`: amostras cruas usadas apenas na migração de bancos
          antigos; o uso normal passa uma sequência vazia;
        - `energy_kwh`: contador vitalício; nunca regride (`max` com o disco);
        - `buckets`: `{'hour': {...}, 'day': {...}, 'month': {...}}`. Para cada
          chave fica o registro com maior "peso" (`weight`), porque somar dois
          processos que coletaram o mesmo intervalo duplicaria a energia;
        - `max_records`: limita as horas guardadas (dias/meses são permanentes);
        - `reset`: apaga amostras e baldes antes de gravar (usado por
          `reset_history`).

        Devolve `{'energy_kwh': float, 'buckets': {...}}` com o estado
        efetivamente gravado depois do merge e do limite.
        """
        weight = weight or (lambda bucket: (float(bucket.get('seconds') or 0.0),))
        buckets = buckets or {}
        with self._write() as connection:
            if reset:
                connection.execute('DELETE FROM samples')
                connection.execute('DELETE FROM buckets')
                self._set_meta(connection, 'energy_kwh', 0.0)

            for record in records:
                if not isinstance(record, dict) or not record.get('timestamp'):
                    continue
                connection.execute(
                    'INSERT OR IGNORE INTO samples(timestamp, total_power_watts, dc_watts, '
                    'cpu_percent, gpu_percent, ram_percent, cpu_temp, accuracy, '
                    'measured_watts, extra) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                    self._record_to_row(record))

            stored_energy = float(self._meta(connection, 'energy_kwh', 0.0) or 0.0)
            if energy_kwh is not None and float(energy_kwh) > stored_energy:
                stored_energy = float(energy_kwh)
                self._set_meta(connection, 'energy_kwh', stored_energy)

            for kind, mapping in buckets.items():
                for bucket in (mapping or {}).values():
                    self._merge_bucket(connection, kind, bucket, weight)

            # Depois do merge, para o novo balde também respeitar o limite.
            self._trim(connection, max_records)
            effective = {}
            for kind in buckets:
                rows = connection.execute('SELECT * FROM buckets WHERE kind=? ORDER BY key',
                                          (kind,)).fetchall()
                effective[kind] = {row['key']: bucket_from_row(row) for row in rows}

        return {'energy_kwh': stored_energy, 'buckets': effective}

    # ----------------------------------------------------------------- alertas
    def insert_alert(self, alert, status=None, error=None):
        """Grava (ou atualiza) um alerta e o estado da notificação."""
        alert = alert if isinstance(alert, dict) else {}
        stamp = str(alert.get('timestamp') or '')
        kind = str(alert.get('type') or '')
        if not stamp or not kind:
            return False
        with self._write() as connection:
            connection.execute(
                'INSERT INTO alerts(timestamp, type, message, severity, '
                'webhook_status, webhook_error) VALUES(?, ?, ?, ?, ?, ?) '
                'ON CONFLICT(timestamp, type) DO UPDATE SET '
                'message=excluded.message, severity=excluded.severity, '
                'webhook_status=COALESCE(excluded.webhook_status, alerts.webhook_status), '
                'webhook_error=excluded.webhook_error',
                (stamp, kind, str(alert.get('message') or ''), alert.get('severity'),
                 status, error))
        return True

    def set_alert_delivery(self, alert, status, error=None):
        """Atualiza só o resultado do envio (o alerta já está gravado)."""
        alert = alert if isinstance(alert, dict) else {}
        with self._write() as connection:
            connection.execute(
                'UPDATE alerts SET webhook_status=?, webhook_error=? '
                'WHERE timestamp=? AND type=?',
                (status, error, str(alert.get('timestamp') or ''),
                 str(alert.get('type') or '')))

    def load_alerts(self, limit=50):
        """Alertas gravados, do mais antigo para o mais novo."""
        with self._session() as connection:
            rows = connection.execute(
                'SELECT * FROM (SELECT * FROM alerts ORDER BY timestamp DESC, type DESC '
                'LIMIT ?) ORDER BY timestamp ASC, type ASC',
                (int(limit or 50),)).fetchall()
            return [{'timestamp': row['timestamp'], 'type': row['type'],
                     'message': row['message'], 'severity': row['severity'],
                     'webhook': {'status': row['webhook_status'],
                                 'error': row['webhook_error']}}
                    for row in rows]

    def count_alerts(self):
        with self._session() as connection:
            return int(connection.execute('SELECT COUNT(*) AS total FROM alerts')
                       .fetchone()['total'])

    # ------------------------------------------------------ retenção e espaço
    def prune(self, samples_before=None, alerts_before=None, keep_alerts=None,
              hours_before=None):
        """Apaga horas/amostras cruas e alertas antigos.

        `hours_before`/`alerts_before` são timestamps ISO (exclusivo abaixo
        deles); `samples_before` também limpa uma tabela `samples` legada.
        Dias e meses ficam: são o acumulado permanente. `keep_alerts` mantém
        somente os N alertas mais recentes. Devolve
        `{'hours': n, 'samples': n, 'alerts': n}`.
        """
        removed = {'hours': 0, 'samples': 0, 'alerts': 0}
        with self._write() as connection:
            cutoff_hour = str(hours_before or samples_before or '')[:13]
            if cutoff_hour:
                cursor = connection.execute(
                    "DELETE FROM buckets WHERE kind='hour' AND key < ?",
                    (cutoff_hour,))
                removed['hours'] = max(0, cursor.rowcount)
            if samples_before:
                cursor = connection.execute('DELETE FROM samples WHERE timestamp < ?',
                                            (str(samples_before),))
                removed['samples'] = max(0, cursor.rowcount)
            if alerts_before:
                cursor = connection.execute('DELETE FROM alerts WHERE timestamp < ?',
                                            (str(alerts_before),))
                removed['alerts'] += max(0, cursor.rowcount)
            if keep_alerts:
                cursor = connection.execute(
                    'DELETE FROM alerts WHERE rowid NOT IN '
                    '(SELECT rowid FROM alerts ORDER BY timestamp DESC, type DESC LIMIT ?)',
                    (int(keep_alerts),))
                removed['alerts'] += max(0, cursor.rowcount)
        return removed

    def vacuum(self):
        """Devolve ao sistema o espaço das amostras apagadas.

        `VACUUM` não pode rodar dentro de uma transação: aqui a conexão é de
        uso curto e em autocommit, com um checkpoint do WAL antes para o
        arquivo principal refletir o estado atual.
        """
        with self._session() as connection:
            connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            connection.execute('VACUUM')
        return self.status()

    # ------------------------------------------------------------------ estado
    def status(self):
        with self._session() as connection:
            size = 0
            try:
                size = os.path.getsize(self.path)
            except OSError:
                pass
            # Os dias são permanentes; as horas podem ser cortadas por
            # `max_records`, então o total de leituras não pode depender delas.
            aggregate_samples = int(connection.execute(
                "SELECT COALESCE(SUM(samples), 0) AS total FROM buckets WHERE kind='day'")
                .fetchone()['total'])
            return {
                'engine': 'sqlite',
                'path': self.path,
                'schema_version': connection.execute('PRAGMA user_version').fetchone()[0],
                # `samples` agora é o total de leituras representadas pelos
                # baldes, não linhas cruas; `raw_samples` deve ser 0.
                'samples': aggregate_samples,
                'raw_samples': int(connection.execute(
                    'SELECT COUNT(*) AS total FROM samples').fetchone()['total']),
                'hours': len(connection.execute('SELECT key FROM buckets WHERE kind=?'
                                                ' ORDER BY key', ('hour',)).fetchall()),
                'months': len(connection.execute('SELECT key FROM buckets WHERE kind=?'
                                                 ' ORDER BY key', ('month',)).fetchall()),
                'days': len(connection.execute('SELECT key FROM buckets WHERE kind=?'
                                               ' ORDER BY key', ('day',)).fetchall()),
                'alerts': int(connection.execute('SELECT COUNT(*) AS total FROM alerts')
                              .fetchone()['total']),
                'size_bytes': size,
                'generated_at': datetime.now().isoformat(timespec='seconds'),
            }
