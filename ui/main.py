"""
PowerMonitor - Interface gráfica (Tkinter)

Correções em relação à versão anterior:
- `monitor_loop` chamava `time.sleep()` sem importar `time`: o NameError caía
  no `except`, que só escrevia no status, e o loop virava um busy loop que
  travava a interface sem nunca coletar amostras. Agora a coleta roda em uma
  thread própria que se comunica por fila (nada de tocar em widgets fora da
  thread principal);
- o gráfico prometido no dashboard agora é desenhado de verdade (matplotlib
  opcional, com aviso claro se não estiver instalado);
- filtro do histórico passou a filtrar de fato (antes chamava tag_configure com
  id de item, o que não faz nada);
- importação de CSV deixou de ser um botão que mentia ("importado" sem ler
  nada) e exportação reutiliza `DataExporter`;
- configurações usam o mesmo arquivo do servidor/CLI (data/config.json) e
  incluem TDP da CPU/GPU, fonte e calibração — o que realmente muda a precisão.
"""

from __future__ import annotations

import csv
import os
import queue
import sys
import threading
import time
import tkinter as tk
from collections import deque
from datetime import datetime
from tkinter import filedialog, messagebox, ttk

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from modules.config_store import apply_to_monitor, load_config, update_config
from modules.data_exporter import DataExporter
from modules.power_monitor import PowerMonitor

try:
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    HAS_MATPLOTLIB = True
except Exception:      # dependência opcional
    HAS_MATPLOTLIB = False

BG = '#1e1e2e'
PANEL = '#252537'
FG = '#ffffff'
MUTED = '#9aa4b2'
GOOD = '#00ff96'
WARN = '#ffb020'
BAD = '#ff4d4d'

PSU_RATINGS = ('80plus', 'bronze', 'silver', 'gold', 'platinum', 'titanium')


def _color_for_load(value, warn=70, bad=90):
    if value >= bad:
        return BAD
    if value >= warn:
        return WARN
    return GOOD


class PowerMonitorApp:
    def __init__(self, root):
        self.root = root
        root.title('⚡ PowerMonitor Pro')
        root.geometry('1180x800')
        root.minsize(1000, 700)
        try:
            root.configure(bg=BG)
        except tk.TclError:
            pass

        self.monitor = PowerMonitor({'sample_interval': 3})
        # A calibração automática (tomada inteligente) grava no mesmo config.json.
        self.monitor.calibration_sink = lambda calibration: update_config(
            {'calibration': calibration})
        self.exporter = DataExporter(self.monitor)
        self.queue = queue.Queue()
        self.worker = None
        self._worker_stop = threading.Event()
        self._chart_data = deque(maxlen=180)
        self._sample_counter = 0
        self.value_labels = {}

        self._setup_styles()
        self._setup_ui()
        self._apply_user_config()
        self._refresh_history_view()

        self.add_status_message('Pronto. Clique em "Iniciar" para coletar amostras.')
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.root.after(300, self._pump)

    # ------------------------------------------------------------------ estilo
    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use('clam')
        except tk.TclError:
            pass
        style.configure('TFrame', background=BG)
        style.configure('Card.TFrame', background=PANEL)
        style.configure('TLabel', background=BG, foreground=FG, font=('Segoe UI', 10))
        style.configure('Muted.TLabel', background=BG, foreground=MUTED, font=('Segoe UI', 9))
        style.configure('TButton', font=('Segoe UI', 10))
        style.configure('TNotebook', background=BG, borderwidth=0)
        style.configure('TNotebook.Tab', padding=(14, 8), font=('Segoe UI', 10))

    # --------------------------------------------------------------------- UI
    def _setup_ui(self):
        main_frame = ttk.Frame(self.root)
        main_frame.pack(fill='both', expand=True, padx=12, pady=8)

        controls = ttk.Frame(main_frame)
        controls.pack(fill='x', pady=(0, 8))

        self.start_btn = ttk.Button(controls, text='▶ Iniciar', command=self.start_monitoring)
        self.start_btn.pack(side='left', padx=3)
        self.stop_btn = ttk.Button(controls, text='⏸ Parar', command=self.stop_monitoring, state='disabled')
        self.stop_btn.pack(side='left', padx=3)
        ttk.Button(controls, text='📤 Exportar', command=self.export_data).pack(side='left', padx=3)
        ttk.Button(controls, text='⚠️ Alertas', command=self.show_alert_settings).pack(side='left', padx=3)
        ttk.Button(controls, text='⚙️ Configurações', command=self.show_settings).pack(side='left', padx=3)

        self.status_label = tk.Label(controls, text='Parado', bg=BG, fg=WARN, font=('Segoe UI', 10))
        self.status_label.pack(side='left', padx=16)

        notebook = ttk.Notebook(main_frame)
        notebook.pack(fill='both', expand=True)

        self.dashboard_tab = ttk.Frame(notebook)
        notebook.add(self.dashboard_tab, text='📊 Dashboard')
        self._setup_dashboard()

        self.processes_tab = ttk.Frame(notebook)
        notebook.add(self.processes_tab, text='📋 Processos')
        self._setup_processes_tab()

        self.history_tab = ttk.Frame(notebook)
        notebook.add(self.history_tab, text='📈 Histórico')
        self._setup_history_tab()

        self.reports_tab = ttk.Frame(notebook)
        notebook.add(self.reports_tab, text='📄 Relatórios')
        self._setup_reports_tab()

        status_bar = ttk.Frame(main_frame)
        status_bar.pack(fill='x', pady=(8, 0))
        self.status_text = tk.Text(status_bar, height=4, bg='#0d1117', fg='#e6edf3',
                                   font=('Consolas', 9), state='disabled', wrap='word',
                                   relief='flat')
        scrollbar = ttk.Scrollbar(status_bar, orient='vertical', command=self.status_text.yview)
        self.status_text.configure(yscrollcommand=scrollbar.set)
        self.status_text.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

    def _setup_dashboard(self):
        cards = ttk.Frame(self.dashboard_tab)
        cards.pack(fill='x', padx=6, pady=6)

        specs = (
            ('power', '⚡ Potência (AC)', 'tomada'),
            ('cpu', '🖥️ CPU', 'carga'),
            ('gpu', '🎮 GPU', 'carga'),
            ('ram', '💾 RAM', 'uso'),
            ('energy', '🔋 Energia', 'sessão'),
            ('accuracy', '🎯 Precisão', 'modelo'),
        )
        for index, (key, title, caption) in enumerate(specs):
            frame = ttk.Frame(cards, style='Card.TFrame', padding=12)
            frame.grid(row=0, column=index, sticky='nsew', padx=4)
            cards.columnconfigure(index, weight=1)
            tk.Label(frame, text=title, bg=PANEL, fg=MUTED,
                     font=('Segoe UI', 9)).pack(anchor='w')
            value = tk.Label(frame, text='--', bg=PANEL, fg=FG, font=('Segoe UI', 22, 'bold'))
            value.pack(anchor='w', pady=4)
            tk.Label(frame, text=caption, bg=PANEL, fg=MUTED, font=('Segoe UI', 8)).pack(anchor='w')
            self.value_labels[key] = value

        chart_frame = ttk.Frame(self.dashboard_tab)
        chart_frame.pack(fill='both', expand=True, padx=6, pady=6)

        if HAS_MATPLOTLIB:
            self.figure = Figure(figsize=(8, 3.2), dpi=100, facecolor=PANEL)
            self.axes = self.figure.add_subplot(111)
            self.axes.set_facecolor(PANEL)
            self.axes2 = self.axes.twinx()
            self.chart_canvas = FigureCanvasTkAgg(self.figure, master=chart_frame)
            self.chart_canvas.get_tk_widget().pack(fill='both', expand=True)
            self._draw_chart()
        else:
            tk.Label(chart_frame, bg=PANEL, fg=MUTED,
                     text='Gráfico indisponível: instale matplotlib (pip install matplotlib)',
                     font=('Segoe UI', 11)).pack(fill='both', expand=True)

    def _setup_processes_tab(self):
        frame = ttk.Frame(self.processes_tab)
        frame.pack(fill='both', expand=True, padx=6, pady=6)

        columns = ('pid', 'name', 'cpu', 'mem')
        self.process_tree = ttk.Treeview(frame, columns=columns, show='headings', height=18)
        for column, title, width in (('pid', 'PID', 90), ('name', 'Processo', 420),
                                     ('cpu', 'CPU %', 100), ('mem', 'RAM %', 100)):
            self.process_tree.heading(column, text=title)
            self.process_tree.column(column, width=width, anchor='w' if column == 'name' else 'center')
        self.process_tree.pack(fill='both', expand=True)
        ttk.Button(frame, text='🔄 Atualizar', command=self._update_process_list).pack(pady=6)

    def _setup_history_tab(self):
        frame = ttk.Frame(self.history_tab)
        frame.pack(fill='both', expand=True, padx=6, pady=6)

        filters = ttk.Frame(frame)
        filters.pack(fill='x', pady=(0, 6))
        ttk.Label(filters, text='Filtrar:').pack(side='left')
        self.filter_var = tk.StringVar()
        entry = ttk.Entry(filters, textvariable=self.filter_var, width=32)
        entry.pack(side='left', padx=6)
        entry.bind('<Return>', lambda _event: self.filter_history())
        ttk.Button(filters, text='🔍 Filtrar', command=self.filter_history).pack(side='left')
        ttk.Button(filters, text='✖ Limpar filtro',
                   command=lambda: (self.filter_var.set(''), self.filter_history())).pack(side='left', padx=6)

        columns = ('time', 'power', 'dc', 'cpu', 'gpu', 'ram', 'temp')
        self.history_tree = ttk.Treeview(frame, columns=columns, show='headings', height=16)
        for column, title, width in (('time', 'Horário', 130), ('power', 'AC (W)', 90),
                                     ('dc', 'DC (W)', 90), ('cpu', 'CPU %', 80),
                                     ('gpu', 'GPU %', 80), ('ram', 'RAM %', 80),
                                     ('temp', 'Temp °C', 80)):
            self.history_tree.heading(column, text=title)
            self.history_tree.column(column, width=width, anchor='center')
        self.history_tree.pack(fill='both', expand=True)

        actions = ttk.Frame(frame)
        actions.pack(fill='x', pady=6)
        ttk.Button(actions, text='🗑️ Limpar histórico', command=self.clear_history).pack(side='left')
        ttk.Button(actions, text='📥 Importar CSV', command=self.import_csv).pack(side='left', padx=6)

    def _setup_reports_tab(self):
        frame = ttk.Frame(self.reports_tab)
        frame.pack(fill='both', expand=True, padx=6, pady=6)
        self.report_text = tk.Text(frame, bg='#0d1117', fg='#e6edf3', font=('Consolas', 10),
                                   relief='flat', wrap='word', height=20)
        self.report_text.pack(fill='both', expand=True)
        self.report_text.insert('end', 'As estatísticas aparecem aqui após a coleta.\n')
        self.report_text.config(state='disabled')
        ttk.Button(frame, text='📄 Gerar relatório', command=self.generate_report).pack(pady=6)

    # ------------------------------------------------------------------ config
    def _apply_user_config(self):
        config = load_config()
        try:
            apply_to_monitor(self.monitor, config)
        except Exception as exc:
            self.add_status_message(f'Configuração ignorada ({exc}); usando padrões.')
            return

        profile = self.monitor.profile
        cpu_tdp = profile.get('cpu', {}).get('tdp_watts', 0)
        gpu = profile.get('gpu', {})
        gpu_text = f"{gpu.get('name') or 'integrada'} ({gpu.get('tdp_watts', 0):.0f} W)"
        self.add_status_message(
            f"Perfil: {profile.get('cpu', {}).get('name')} ~{cpu_tdp:.0f} W | GPU: {gpu_text} | "
            f"fontes: CPU {self.monitor.sensor.status()['cpu']}, GPU {self.monitor.sensor.status()['gpu']}"
        )

    # ------------------------------------------------------------------ coleta
    def start_monitoring(self):
        if self.monitor.running:
            return
        try:
            self.monitor.start()
        except Exception as exc:
            messagebox.showerror('Erro', f'Não foi possível iniciar: {exc}')
            return

        # `start()` recarrega o histórico do disco: mostra o que já estava salvo.
        self._refresh_history_view()
        self._worker_stop.clear()
        self.worker = threading.Thread(target=self._collect_loop, name='power-ui-collector', daemon=True)
        self.worker.start()
        self.start_btn.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.status_label.config(text='Coletando', fg=GOOD)
        self.add_status_message('Monitoramento iniciado.')

    def stop_monitoring(self):
        self._worker_stop.set()
        self.monitor.stop()
        self.start_btn.config(state='normal')
        self.stop_btn.config(state='disabled')
        self.status_label.config(text='Parado', fg=WARN)
        self.add_status_message('Monitoramento parado; histórico salvo.')

    def _collect_loop(self):
        """Thread de coleta: nunca toca em widgets, só enfileira resultados."""
        while not self._worker_stop.is_set():
            started = time.monotonic()
            try:
                sample = self.monitor.collect_sample()
                self.queue.put(('sample', sample))
            except Exception as exc:
                self.queue.put(('error', f'Erro na coleta: {type(exc).__name__}: {exc}'))
            elapsed = time.monotonic() - started
            self._worker_stop.wait(max(1.0, self.monitor.config['sample_interval'] - elapsed))

    def _pump(self):
        latest = None
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            if kind == 'sample':
                latest = payload
            else:
                self.add_status_message(payload)

        if latest is not None:
            self._render_sample(latest)
        self.root.after(300, self._pump)

    def _render_sample(self, sample):
        self._sample_counter += 1
        stats = self.monitor.get_statistics()

        power = sample['total_power_watts']
        self.value_labels['power'].config(text=f'{power:.0f} W',
                                          fg=GOOD if power < 150 else WARN if power < 350 else BAD)
        cpu = sample['cpu_power']['cpu_percent']
        self.value_labels['cpu'].config(text=f'{cpu:.0f}%', fg=_color_for_load(cpu))
        gpu = sample['gpu_power']['gpu_load']
        self.value_labels['gpu'].config(text=f'{gpu:.0f}%', fg=_color_for_load(gpu))
        ram = sample['ram_usage']['ram_percent']
        self.value_labels['ram'].config(text=f'{ram:.0f}%', fg=_color_for_load(ram, 75, 90))
        self.value_labels['energy'].config(text=f'{stats["total_energy_kwh"]:.4f} kWh',
                                           fg=FG)
        confidence = {'alta': 'Alta (±8%)', 'media': 'Média (±15%)', 'baixa': 'Baixa (±25%)',
                      'agregado': 'Média por hora'}
        self.value_labels['accuracy'].config(
            text=confidence.get(stats['accuracy'], stats['accuracy']),
            fg=(GOOD if stats['accuracy'] == 'alta'
                else WARN if stats['accuracy'] in ('media', 'agregado') else BAD),
        )

        self._chart_data.append((sample['timestamp'][11:19], power, cpu))
        self._draw_chart()
        self._append_history_row(sample)

        if self._sample_counter % 3 == 0:
            self._update_process_list()
        if self._sample_counter % 5 == 0:
            self._render_report(stats)

    def _append_history_row(self, sample):
        values = (
            sample['timestamp'][11:19],
            f'{sample["total_power_watts"]:.1f}',
            f'{sample.get("dc_watts", 0):.1f}',
            f'{sample["cpu_power"]["cpu_percent"]:.0f}',
            f'{sample["gpu_power"]["gpu_load"]:.0f}',
            f'{sample["ram_usage"]["ram_percent"]:.0f}',
            '--' if sample['cpu_power']['cpu_temp'] is None else f'{sample["cpu_power"]["cpu_temp"]:.0f}',
        )
        self.history_tree.insert('', 0, values=values)
        rows = self.history_tree.get_children()
        if len(rows) > 300:
            self.history_tree.delete(*rows[300:])

    def _draw_chart(self):
        if not HAS_MATPLOTLIB:
            return
        self.axes.clear()
        self.axes2.clear()
        if self._chart_data:
            labels = [point[0] for point in self._chart_data]
            powers = [point[1] for point in self._chart_data]
            cpus = [point[2] for point in self._chart_data]
            positions = list(range(len(labels)))
            self.axes.plot(positions, powers, color='#ffb020', linewidth=2, label='Potência (W)')
            self.axes.fill_between(positions, powers, color='#ffb020', alpha=0.15)
            self.axes2.plot(positions, cpus, color='#00b4ff', linewidth=1.2, label='CPU (%)')
            self.axes2.set_ylim(0, 100)
            step = max(1, len(labels) // 6)
            self.axes.set_xticks(positions[::step])
            self.axes.set_xticklabels(labels[::step], color=MUTED, fontsize=7)
        else:
            self.axes.text(0.5, 0.5, 'Aguardando amostras...', ha='center', va='center',
                           color=MUTED, transform=self.axes.transAxes)

        for axis in (self.axes, self.axes2):
            axis.tick_params(colors=MUTED, labelsize=8)
            axis.grid(True, color='#3a3a4f', linewidth=0.5, alpha=0.6)
            for spine in axis.spines.values():
                spine.set_color('#3a3a4f')
        self.axes.set_ylabel('Potência AC (W)', color='#ffb020', fontsize=9)
        self.axes2.set_ylabel('CPU (%)', color='#00b4ff', fontsize=9)
        self.figure.tight_layout()
        self.chart_canvas.draw_idle()

    def _update_process_list(self):
        try:
            processes = self.monitor.get_process_list(15)
        except Exception as exc:
            self.add_status_message(f'Erro ao listar processos: {exc}')
            return
        self.process_tree.delete(*self.process_tree.get_children())
        for process in processes:
            self.process_tree.insert('', 'end', values=(
                process['pid'], process['name'],
                f'{process["cpu_percent"]:.1f}', f'{process["memory_percent"]:.1f}',
            ))

    # ----------------------------------------------------------------- histórico
    def _refresh_history_view(self, filter_text=''):
        self.history_tree.delete(*self.history_tree.get_children())
        records = list(reversed(self.monitor.get_history(1000)))
        for record in records:
            values = (
                str(record.get('timestamp', ''))[11:19],
                f'{record.get("total_power_watts", 0):.1f}',
                '--' if record.get('dc_watts') is None else f'{record.get("dc_watts", 0):.1f}',
                f'{record.get("cpu_percent", 0):.0f}',
                f'{record.get("gpu_percent", 0):.0f}',
                f'{record.get("ram_percent", 0):.0f}',
                '--' if record.get('cpu_temp') is None else f'{record.get("cpu_temp"):.0f}',
            )
            if filter_text and filter_text not in ' '.join(values).lower():
                continue
            self.history_tree.insert('', 'end', values=values)

    def filter_history(self):
        self._refresh_history_view(self.filter_var.get().strip().lower())

    def clear_history(self):
        if not messagebox.askyesno('Confirmar', 'Apagar todo o histórico salvo?'):
            return
        self.monitor.reset_history()
        self._chart_data.clear()
        self._refresh_history_view()
        self._draw_chart()
        self.add_status_message('Histórico apagado.')

    def import_csv(self):
        path = filedialog.askopenfilename(title='Selecionar CSV',
                                          filetypes=[('Arquivos CSV', '*.csv'), ('Todos', '*.*')])
        if not path:
            return
        records = []
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore', newline='') as handle:
                rows = list(csv.reader(handle))
        except OSError as exc:
            messagebox.showerror('Erro', f'Não foi possível abrir: {exc}')
            return

        for row in rows:
            if len(row) < 2:
                continue
            timestamp = row[0].strip()
            if not timestamp[:4].isdigit():
                continue        # cabeçalho
            try:
                record = {
                    'timestamp': timestamp,
                    'total_power_watts': float(row[1]),
                    'dc_watts': float(row[2]) if len(row) > 2 and row[2].strip() else None,
                    'cpu_percent': float(row[4]) if len(row) > 4 and row[4].strip() else 0.0,
                    'gpu_percent': float(row[5]) if len(row) > 5 and row[5].strip() else 0.0,
                    'ram_percent': float(row[6]) if len(row) > 6 and row[6].strip() else 0.0,
                }
            except ValueError:
                continue
            records.append(record)

        if not records:
            messagebox.showwarning('Importar CSV', 'Nenhum registro válido encontrado '
                                                   '(esperado: timestamp, potência, ...).')
            return

        self.monitor.add_records(records)
        self._refresh_history_view()
        self.add_status_message(f'{len(records)} registros importados de {os.path.basename(path)}.')

    def export_data(self):
        if not self.monitor.get_history():
            messagebox.showinfo('Exportar', 'Não há dados para exportar ainda.')
            return
        path = filedialog.asksaveasfilename(title='Salvar dados', defaultextension='.csv',
                                            filetypes=[('CSV', '*.csv'), ('JSON', '*.json')])
        if not path:
            return
        ok = (self.exporter.export_to_json(path) if path.lower().endswith('.json')
              else self.exporter.export_to_csv(path))
        if ok:
            self.add_status_message(f'Dados exportados para {path}.')
            messagebox.showinfo('Exportar', 'Dados exportados com sucesso.')
        else:
            messagebox.showerror('Erro', self.exporter.last_error or 'Falha na exportação.')

    def _render_report(self, stats):
        cost = stats.get('total_cost')
        money = (f"{self.monitor.currency['symbol']} {cost:.2f}".strip()
                 if cost is not None else 'sem preço do kWh configurado')
        text = (
            'RELATÓRIO DE CONSUMO\n'
            f'  Leituras: {stats["total_samples"]}\n'
            f'  Potência média: {stats["avg_power_watts"]:.1f} W (AC)\n'
            f'  Potência atual: {stats["current_power_watts"]:.1f} W\n'
            f'  Máxima / mínima: {stats["max_power_watts"]:.1f} W / {stats["min_power_watts"]:.1f} W\n'
            f'  Energia da sessão: {stats["total_energy_kwh"]:.4f} kWh\n'
            f'  Custo da energia: {money}\n'
            f'  Precisão declarada: {stats["accuracy"]}\n\n'
            'RECURSOS\n'
            f'  CPU média: {stats["avg_cpu_percent"]:.0f}%\n'
            f'  GPU média: {stats["avg_gpu_percent"]:.0f}%\n'
            f'  RAM média: {stats["avg_ram_percent"]:.0f}%\n\n'
            'MODELO\n'
            f'  TDP CPU: {self.monitor.model.profile["cpu"]["tdp_watts"]:.0f} W\n'
            f'  TDP GPU: {self.monitor.model.profile["gpu"]["tdp_watts"]:.0f} W\n'
            f'  Fonte: {self.monitor.model.profile["psu"]["watts"]:.0f} W '
            f'{self.monitor.model.profile["psu"]["rating"]}\n'
            f'  Calibração: escala {self.monitor.model.calibration["scale"]}, '
            f'offset {self.monitor.model.calibration["offset_watts"]} W\n'
        )
        self.report_text.config(state='normal')
        self.report_text.delete('1.0', 'end')
        self.report_text.insert('end', text)
        self.report_text.config(state='disabled')

    def generate_report(self):
        stats = self.monitor.get_statistics()
        if not stats['total_samples']:
            messagebox.showinfo('Relatório', 'Nenhuma amostra coletada ainda.')
            return
        self._render_report(stats)
        path = os.path.join(PROJECT_ROOT, 'data', f'report_{datetime.now():%Y%m%d_%H%M%S}.txt')
        if self.exporter.generate_report(path, stats=stats):
            self.add_status_message(f'Relatório salvo em {path}.')
        else:
            self.add_status_message(self.exporter.last_error or 'Falha ao salvar relatório.')

    # ------------------------------------------------------------- configurações
    def show_alert_settings(self):
        window = tk.Toplevel(self.root)
        window.title('Limites de alerta')
        window.geometry('380x250')
        window.configure(bg=BG)
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill='both', expand=True)

        alerts = (self.monitor.alert_system.config if self.monitor.alert_system else {})

        ttk.Label(frame, text='Potência máxima (W):').pack(anchor='w', pady=(6, 2))
        power_var = tk.StringVar(value=str(alerts.get('max_power_watts', 250)))
        ttk.Entry(frame, textvariable=power_var).pack(fill='x')

        ttk.Label(frame, text='Temperatura máxima (°C):').pack(anchor='w', pady=(6, 2))
        temp_var = tk.StringVar(value=str(alerts.get('max_temperature', 85)))
        ttk.Entry(frame, textvariable=temp_var).pack(fill='x')

        def save():
            try:
                values = {'max_power_watts': float(power_var.get().replace(',', '.')),
                          'max_temperature': float(temp_var.get().replace(',', '.'))}
            except ValueError:
                messagebox.showerror('Erro', 'Informe números válidos.')
                return
            if self.monitor.alert_system:
                self.monitor.alert_system.update_config(values)
            update_config({'alerts': values})
            self.add_status_message('Limites de alerta atualizados.')
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=14)
        ttk.Button(buttons, text='Salvar', command=save).pack(side='right', padx=4)
        ttk.Button(buttons, text='Cancelar', command=window.destroy).pack(side='right')

    def show_settings(self):
        window = tk.Toplevel(self.root)
        window.title('Configurações do modelo')
        window.geometry('460x520')
        window.minsize(460, 520)
        window.configure(bg=BG)
        frame = ttk.Frame(window, padding=16)
        frame.pack(fill='both', expand=True)

        profile = self.monitor.model.profile
        fields = []

        def add_field(label, value, hint=''):
            ttk.Label(frame, text=label).pack(anchor='w', pady=(8, 0))
            variable = tk.StringVar(value=str(value))
            ttk.Entry(frame, textvariable=variable).pack(fill='x')
            if hint:
                tk.Label(frame, text=hint, bg=BG, fg=MUTED, font=('Segoe UI', 8),
                         wraplength=400, justify='left').pack(anchor='w')
            fields.append(variable)
            return variable

        interval_var = add_field('Intervalo de amostragem (s)',
                                 self.monitor.config['sample_interval'])
        cpu_tdp_var = add_field('TDP da CPU (W)', f"{profile['cpu']['tdp_watts']:.0f}",
                                'Ex.: 65, 95, 125. É o parâmetro que mais afeta a precisão.')
        gpu_tdp_var = add_field('TDP da GPU (W)', f"{profile['gpu']['tdp_watts']:.0f}",
                                'Deixe 0 se usar GPU integrada.')
        psu_watts_var = add_field('Potência da fonte (W)', f"{profile['psu']['watts']:.0f}")
        monitor_watts_var = add_field('Monitor (W)', f"{profile.get('monitor_watts', 0):.0f}",
                                      '0 se quiser medir apenas o gabinete.')

        ttk.Label(frame, text='Selo 80 PLUS da fonte').pack(anchor='w', pady=(8, 0))
        rating_var = tk.StringVar(value=str(profile['psu'].get('rating', '80plus')))
        ttk.Combobox(frame, textvariable=rating_var, values=PSU_RATINGS,
                     state='readonly').pack(fill='x')

        scale_var = add_field('Calibração: escala', self.monitor.model.calibration['scale'],
                              'Use python main.py --calibrate para ajustar automaticamente.')
        offset_var = add_field('Calibração: offset (W)',
                               self.monitor.model.calibration['offset_watts'])
        cost_var = add_field('Preço do kWh', self.monitor.price_per_kwh,
                             'Em qualquer moeda; 0 mantém o custo desligado.')
        currency_var = add_field('Moeda (código ISO)', self.monitor.currency['code'],
                                 'Ex.: USD (padrão), EUR, BRL, GBP, JPY.')
        plug_url_var = add_field('Tomada inteligente (URL)',
                                 self.monitor.plug.config.get('url') or '',
                                 'Opcional: Shelly/Tasmota usada para calibrar o modelo '
                                 'sozinho. Ex.: http://192.168.0.50/status')
        plug_type_var = add_field('Formato da tomada',
                                  self.monitor.plug.config.get('type') or 'shelly',
                                  'shelly, tasmota ou generic.')

        def save():
            try:
                interval = max(0.5, float(interval_var.get().replace(',', '.')))
                updates = {
                    'cpu.tdp_watts': float(cpu_tdp_var.get().replace(',', '.')),
                    'gpu.tdp_watts': float(gpu_tdp_var.get().replace(',', '.')),
                    'psu.watts': float(psu_watts_var.get().replace(',', '.')),
                    'monitor_watts': float(monitor_watts_var.get().replace(',', '.')),
                    'psu.rating': rating_var.get(),
                }
                calibration = {
                    'scale': float(scale_var.get().replace(',', '.')),
                    'offset_watts': float(offset_var.get().replace(',', '.')),
                }
                price = max(0.0, float(cost_var.get().replace(',', '.') or 0.0))
                currency = currency_var.get().strip().upper() or 'USD'
                plug_url = plug_url_var.get().strip()
                plug_type = plug_type_var.get().strip().lower() or 'shelly'
            except ValueError:
                messagebox.showerror('Erro', 'Preencha todos os campos com números.')
                return

            self.monitor.update_settings(sample_interval=interval, calibration=calibration,
                                         profile_updates=updates)
            cost = self.monitor.set_cost(price, currency, '')
            plug = {'enabled': bool(plug_url), 'url': plug_url, 'type': plug_type}
            self.monitor.plug.update_config(plug)
            self.monitor.config['plug'] = dict(plug)
            update_config({
                'sample_interval': interval,
                'calibration': calibration,
                'cost': cost,
                'plug': plug,
                'profile': {
                    'cpu': {'tdp_watts': updates['cpu.tdp_watts']},
                    'gpu': {'tdp_watts': updates['gpu.tdp_watts']},
                    'psu': {'watts': updates['psu.watts'], 'rating': updates['psu.rating']},
                    'monitor_watts': updates['monitor_watts'],
                },
            })
            self.add_status_message('Configurações salvas em data/config.json.')
            window.destroy()

        buttons = ttk.Frame(frame)
        buttons.pack(fill='x', pady=16)
        ttk.Button(buttons, text='Salvar', command=save).pack(side='right', padx=4)
        ttk.Button(buttons, text='Cancelar', command=window.destroy).pack(side='right')

        # A altura fixa de 520 px cortava os botões Salvar/Cancelar: cresce
        # até o conteúdo (mantendo 520 como piso) em vez de cortar o formulário.
        window.update_idletasks()
        window.geometry(f'460x{max(520, window.winfo_reqheight())}')

    # ------------------------------------------------------------------- status
    def add_status_message(self, message):
        if not hasattr(self, 'status_text'):
            return
        timestamp = datetime.now().strftime('%H:%M:%S')
        self.status_text.config(state='normal')
        self.status_text.insert('end', f'[{timestamp}] {message}\n')
        self.status_text.see('end')
        self.status_text.config(state='disabled')

    def on_close(self):
        self._worker_stop.set()
        try:
            self.monitor.stop()
        finally:
            self.root.destroy()


def main():
    root = tk.Tk()
    PowerMonitorApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
