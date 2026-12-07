"""
PowerMonitor - Exportação de dados (CSV, JSON, Excel e relatório em texto)

Correções:
- nada de `os.system("pip install ...")` em tempo de execução (falhava sem
  avisar, usava o pip errado e chamava a si mesmo em recursão infinita quando o
  pacote continuava ausente);
- erros retornam False com mensagem, em vez de imprimir e "sumir";
- colunas novas: potência AC (tomada), potência DC e a confiança do modelo.
"""

from __future__ import annotations

import contextlib
import csv
import json
from datetime import datetime

HEADERS = ['Timestamp', 'Potência AC (W)', 'Potência DC (W)', 'Precisão',
           'CPU %', 'GPU %', 'RAM %', 'Temp CPU (°C)', 'Medido na tomada (W)']


def _row(record):
    return [
        record.get('timestamp', ''),
        record.get('total_power_watts', ''),
        record.get('dc_watts', ''),
        record.get('accuracy', ''),
        record.get('cpu_percent', ''),
        record.get('gpu_percent', ''),
        record.get('ram_percent', ''),
        record.get('cpu_temp', ''),
        record.get('measured_watts', ''),
    ]


@contextlib.contextmanager
def _writable(target, newline=None):
    """Aceita um caminho ou um objeto já aberto (o servidor exporta na memória)."""
    if hasattr(target, 'write'):
        yield target
        return
    handle = open(target, 'w', newline=newline, encoding='utf-8')
    try:
        yield handle
    finally:
        handle.close()


class DataExporter:
    def __init__(self, data_source=None):
        """data_source: objeto com `get_history()` (o PowerMonitor serve)."""
        self.data_source = data_source
        self.last_error = None

    def _resolve(self, data):
        if data is not None:
            return data
        if self.data_source is not None and hasattr(self.data_source, 'get_history'):
            return self.data_source.get_history()
        return []

    def export_to_csv(self, filepath, data=None):
        records = self._resolve(data)
        if not records:
            self.last_error = 'Nenhum dado para exportar'
            return False
        try:
            with _writable(filepath, newline='') as handle:
                writer = csv.writer(handle)
                writer.writerow(HEADERS)
                for record in records:
                    writer.writerow(_row(record))
            return True
        except OSError as exc:
            self.last_error = f'Erro ao exportar CSV: {exc}'
            return False

    def export_to_json(self, filepath, data=None):
        records = self._resolve(data)
        if not records:
            self.last_error = 'Nenhum dado para exportar'
            return False
        try:
            with _writable(filepath) as handle:
                json.dump(records, handle, indent=2, ensure_ascii=False)
            return True
        except OSError as exc:
            self.last_error = f'Erro ao exportar JSON: {exc}'
            return False

    def export_to_excel(self, filepath, data=None):
        records = self._resolve(data)
        if not records:
            self.last_error = 'Nenhum dado para exportar'
            return False
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
        except ImportError:
            self.last_error = 'openpyxl não instalado: execute "pip install openpyxl"'
            return False

        try:
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = 'Consumo de Energia'

            header_font = Font(bold=True, color='FFFFFF', size=12)
            header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
            header_align = Alignment(horizontal='center', vertical='center')

            for column, header in enumerate(HEADERS, 1):
                cell = sheet.cell(row=1, column=column, value=header)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_align

            for row, record in enumerate(records, 2):
                for column, value in enumerate(_row(record), 1):
                    sheet.cell(row=row, column=column, value=value)

            for column in sheet.columns:
                letter = column[0].column_letter
                length = max((len(str(cell.value)) for cell in column if cell.value is not None), default=8)
                sheet.column_dimensions[letter].width = min(length + 2, 50)

            workbook.save(filepath)
            return True
        except Exception as exc:      # openpyxl levanta erros variados
            self.last_error = f'Erro ao exportar Excel: {exc}'
            return False

    def generate_report(self, filepath, data=None, stats=None):
        records = self._resolve(data)
        lines = [
            'RELATÓRIO DE CONSUMO DE ENERGIA',
            f'Gerado em: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
            '',
        ]
        if stats:
            lines += [
                'ESTATÍSTICAS',
                f'  Amostras coletadas: {stats.get("total_samples", 0)}',
                f'  Potência média: {stats.get("avg_power_watts", 0)} W (AC)',
                f'  Potência máxima: {stats.get("max_power_watts", 0)} W',
                f'  Potência mínima: {stats.get("min_power_watts", 0)} W',
                f'  Potência atual: {stats.get("current_power_watts", 0)} W',
                f'  Energia consumida: {stats.get("total_energy_kwh", 0)} kWh',
                f'  Confiança da medição: {stats.get("accuracy", "baixa")}',
                '',
                'RECURSOS DO SISTEMA',
                f'  CPU médio: {stats.get("avg_cpu_percent", 0)}%',
                f'  GPU médio: {stats.get("avg_gpu_percent", 0)}%',
                f'  RAM médio: {stats.get("avg_ram_percent", 0)}%',
                '',
            ]
        if records:
            lines.append('ÚLTIMOS REGISTROS')
            for record in records[-10:]:
                lines.append(
                    f'  [{record.get("timestamp", "")}] '
                    f'{record.get("total_power_watts", 0)} W AC | '
                    f'CPU {record.get("cpu_percent", 0)}% | '
                    f'RAM {record.get("ram_percent", 0)}%'
                )
        try:
            with open(filepath, 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(lines) + '\n')
            return True
        except OSError as exc:
            self.last_error = f'Erro ao gerar relatório: {exc}'
            return False
