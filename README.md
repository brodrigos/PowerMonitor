# PowerMonitor Pro

Monitoramento de consumo elétrico de um PC **sem equipamento de medição de corrente** — sem alicate amperímetro e sem tomada inteligente obrigatória.

O objetivo do projeto é responder, com o menor erro possível: *quanto este computador está consumindo da tomada agora e quantos kWh já gastou?*

## Capturas de tela

Dashboard com potência AC, carga de CPU/GPU/RAM, energia da sessão, precisão informada e o gráfico das últimas amostras:

![Dashboard do PowerMonitor com potência, energia e gráfico em tempo real](screenshots/dashboard.png)

Dashboard web (`python main.py --web`), que serve a mesma leitura no navegador via API HTTP — inclui o gráfico de barras da energia acumulada por mês:

![Dashboard web do PowerMonitor aberto no navegador](screenshots/dashboard_web.png)

Histórico persistido em disco — recarregado ao abrir o app e filtrável:

![Aba Histórico com as amostras salvas](screenshots/historico.png)

Configurações do modelo (TDP, fonte, calibração):

![Diálogo de Configurações do modelo](screenshots/configuracoes.png)

## Como a potência é estimada

Modelo em `modules/power_model.py`, leituras reais em `modules/sensors.py`.

```
AC (tomada) = (CPU + GPU + plataforma) / eficiência da fonte + monitor
```

Cada parte, em ordem de confiança:

| Componente | Fonte preferida (medição real) | Fallback (modelo) |
|---|---|---|
| CPU | RAPL: `/sys/class/powercap/intel-rapl:0/energy_uj` (delta de energia / tempo) | `idle + (TDP − idle) · carga^1.5` |
| GPU dedicada | NVML via `nvidia-smi --query-gpu=power.draw` ou hwmon `power1_average` (AMD) | `idle + (TDP − idle) · carga^1.4`, com piso de 25% quando há carga |
| Placa-mãe, RAM, discos, fans | contagem real de SSDs/HDDs (`/sys/block/.../rotational`), RAM total | 15 W (desktop) / 4 W (notebook), 0,35 W por GB de RAM, 1,2–5 W por SSD, 4,5–8 W por HDD, 2,5 W por fan, bomba de AIO opcional |
| Fonte (DC → AC) | selo 80 PLUS informado pelo usuário | curva 80 PLUS: 80–86% (Bronze), 88–90% (Gold), 91–93% (Platinum) conforme a carga |
| Calibração | 2+ leituras de tomada (`--calibrate`) | escala 1.0, offset 0 |

Por que isso importa: um modelo linear ingênuo (`watts = carga% × 100`) mostra **0 W com o PC ocioso** — quando um desktop real fica entre 35 e 70 W — e ignora que a fonte perde 10–18% na conversão. Os erros se acumulam no mesmo sentido (subestima), então o valor final ficava muito longe da realidade.

Há três níveis de confiança informados pelo app:

- **alta (±8%)**: leitura RAPL da CPU e/ou NVML da GPU, ou modelo calibrado contra uma medição;
- **média (±15%)**: uma das duas fontes medidas;
- **baixa (±25%)**: apenas modelo físico (caso típico no Windows, sem NVML nem RAPL).

### Calibração (o caminho para "o mais próximo da realidade")

Com uma única leitura externa (uma tomada inteligente emprestada, um medidor de painel, ou até a etiqueta do fabricante) o erro cai muito:

```bash
python main.py --calibrate
```

O app mede o modelo em repouso e em carga, pede o valor real em cada ponto e ajusta `AC_final = AC_modelo × escala + offset` por mínimos quadrados (mostrando o R²). O resultado vai para `data/config.json` e passa a valer para CLI, interface e servidor (o serviço lê a configuração ao iniciar: reinicie-o com `restart` para aplicar uma mudança feita com ele no ar).

Também dá para ajustar à mão em **Configurações**: TDP da CPU/GPU, potência e selo da fonte, monitor e os coeficientes de calibração. O TDP da CPU é o parâmetro que mais muda o resultado.

## Instalação

```bash
pip install -r requirements.txt     # ou: python install.py
```

Python 3.9+. `tkinter` vem com o Python (no Linux: `sudo apt install python3-tk`).

## Uso

```bash
python main.py                 # interface gráfica (Tkinter)
python main.py --web           # dashboard em http://localhost:9090 (aceita outro PC na rede)
python main.py --web --port 8080                  # outra porta
python main.py --web --host 127.0.0.1             # só nesta máquina
python main.py --once          # uma amostra com o detalhamento do cálculo
python main.py --calibrate     # calibração guiada
python test_console.py         # verificação rápida de todo o fluxo
python -m unittest discover -s tests -v
```

### Serviço do Windows (dashboard sem janela)

Para deixar o dashboard sempre no ar, sem nenhuma janela aberta, existe um serviço nativo do Windows (`service_windows.py`). Ele roda o mesmo servidor do `--web`; a interface Tkinter não entra no serviço porque um serviço não tem sessão de usuário.

Pré-requisito no Windows: `pip install -r requirements-windows.txt` (traz o `pywin32`).

```bat
python package_service.py      :: gera dist\PowerMonitorService\PowerMonitorService.exe
cd dist\PowerMonitorService
PowerMonitorService.exe install    :: instala com início automático
PowerMonitorService.exe start      :: sobe agora em http://localhost:9090 (e no IP da máquina)
PowerMonitorService.exe stop
PowerMonitorService.exe remove     :: desinstala
```

`install`, `start`, `stop`, `restart` e `remove` precisam de um prompt **como Administrador** — sem ele o Windows responde `Access is denied`. O instalador portátil detecta isso e reabre sozinho elevado pelo UAC. `status` e `debug` funcionam sem elevação. Sem gerar o `.exe`, dá para instalar direto do código:

```bat
python service_windows.py install
python service_windows.py status   :: instalado? em execução?
python service_windows.py debug    :: primeiro plano, útil para ver o erro no console
```

Se o serviço não subir, o motivo fica em `data\logs\service.log` e no Visualizador de Eventos (origem `PowerMonitorService`). O comando `status` retorna código 0 apenas quando o serviço está realmente em execução (parado ou inexistente devolve erro), o que permite usar em scripts.

O desinstalador remove o serviço e o programa, mas **preserva `data\`** (histórico e configuração). No instalador `.exe`, a interface e o serviço compartilham a mesma pasta de dados (`{app}\data`, indicada em `{app}\service\data_dir.txt`), então TDP, calibração e histórico configurados na GUI valem também para o serviço. Como os dois podem salvar ao mesmo tempo, o histórico é mesclado por `timestamp` (com lock de arquivo) em vez de um sobrescrever o outro.

Host e porta do serviço vêm de `data/config.json` (`"web": {"host": "0.0.0.0", "port": 8080}`), graváveis no próprio comando: `PowerMonitorService.exe install --host 0.0.0.0 --port 8080`. As variáveis `POWERMONITOR_HOST` e `POWERMONITOR_PORT` têm precedência. O padrão é `0.0.0.0:9090`: o dashboard atende a rede local e o Tailscale sem configuração; `--host 127.0.0.1` restringe a esta máquina. A API não tem autenticação. Logs em `data/logs/service.log` (no instalador `.exe`, `{app}\data\logs\service.log`).

### Temperatura da CPU

A temperatura aparece no cartão **Temperatura**, na tabela do histórico e na API (`cpu_temp`). A fonte depende do sistema:

| Sistema | Fonte | Observação |
|---|---|---|
| Linux/macOS | `psutil.sensors_temperatures()` (`coretemp`, `k10temp`, `zenpower`, ...) | depende de o driver do kernel expor os sensores |
| Windows com LibreHardwareMonitor **0.9.5+** | servidor web do LHM: `http://127.0.0.1:8085/data.json` | leitura real do pacote da CPU; ligue em **Options > Remote web server > Run** (vem desligado) |
| Windows com LHM **até 0.9.4** ou OpenHardwareMonitor | WMI `root\LibreHardwareMonitor` / `root\OpenHardwareMonitor` | o LHM removeu o provider WMI na 0.9.5 |
| Windows sem monitor de hardware | `MSAcpi_ThermalZoneTemperature` (`root\WMI`), consultado por PowerShell/CIM | existe por padrão, mas em muitas placas é a zona térmica do gabinete, não o die da CPU |

O `psutil` não implementa `sensors_temperatures()` no Windows (só Linux, macOS e FreeBSD): a versão anterior caía no `except` e gravava `cpu_temp: null` em todas as amostras. Para a leitura exata do processador no Windows, abra o [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) como administrador e ligue o servidor web em **Options > Remote web server > Run** — o app lê o `data.json` sozinho. Sem nenhuma fonte, o dashboard mostra `N/A` em vez de inventar um número.

Para conferir qual fonte está em uso: `python main.py --once` mostra `cpu_temp` e `cpu_temp_fonte`; `GET /api/info` traz o mesmo diagnóstico em `temperature`.

### Instalador

O release traz um **instalador portátil**: extraia o ZIP com o botão direito → *Extrair Tudo* e rode o `instalar.bat` da pasta extraída (executá-lo de dentro do ZIP não funciona, porque o Windows extrai só o script para uma pasta temporária — o instalador detecta isso e avisa). Ao escolher instalar o serviço, o script se reabre elevado pelo UAC e só anuncia sucesso depois de `status` confirmar que o serviço está em execução. Ele copia o app para `%LOCALAPPDATA%\PowerMonitor`, instala as dependências, pergunta se quer registrar o dashboard como serviço do Windows e cria o atalho no Menu Iniciar. Requer Python 3.9+ no PATH; `desinstalar.bat` remove o serviço, a pasta e o atalho.

Para um instalador `.exe` tradicional, `installer/PowerMonitor.iss` (Inno Setup 6) empacota os dois executáveis do PyInstaller — a interface (`package.py`) e o serviço (`package_service.py`) — com a tarefa opcional de instalar o serviço, e avisa ao final se o serviço não ficou em execução. Ele precisa ser compilado **no Windows**, porque PyInstaller e pywin32 não fazem cross-compile:

```bat
python package.py
python package_service.py
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\PowerMonitor.iss
python installer\make_zip.py
```

Os dois arquivos de instalação são gerados automaticamente pelo workflow a cada tag `v*`, junto com a suíte de testes. O workflow também tem um job **ponta a ponta no Windows** que instala o `.exe` como serviço, inicia, exige `status` = 0, chama `/api/stats` até responder 200 e então para e remove o serviço — é o que prova que o serviço realmente sobe, e não só que o contrato do pywin32 está certo.

### API HTTP

| Rota | Conteúdo |
|---|---|
| `GET /` | dashboard (`index.html`) |
| `GET /api/stats` | estatísticas atuais (potência AC/DC, médias, kWh, precisão, fontes) |
| `GET /api/history?limit=N` | histórico de amostras |
| `GET /api/monthly?months=N` | relatório acumulado por mês: kWh, potência média/pico, temperatura média e amostras (os totais ficam gravados no arquivo de histórico, então sobrevivem ao descarte das amostras antigas) |
| `GET /api/processes` | processos com maior uso de CPU |
| `GET /api/info` | perfil de hardware detectado, notas e calibração |
| `GET /api/collect` | força uma amostra imediata |

O relatório mensal não é recalculado a partir das amostras retidas: cada coleta soma a energia e as médias no mês correspondente, e esse acumulado é gravado junto do histórico (`monthly` no `consumption_history.json`). Assim o gráfico de barras cobre todos os meses desde a primeira coleta, mesmo que o histórico em memória guarde só as 10.000 amostras mais recentes — quando o app fica parado, os intervalos sem coleta não entram na conta (o mesmo limite de lacuna da integração de energia).

O servidor escuta em `0.0.0.0` por padrão, para ser consultado de outro PC. Ele expõe nomes de processos e dados do sistema **sem autenticação**: use só em rede confiável (a sua casa, o Tailscale) e `--host 127.0.0.1` quando não precisar de acesso remoto. CORS fica desligado a menos que `--allow-cors` seja passado (evita que qualquer site aberto no navegador leia a API local).

### Acessar de outro PC (rede local ou Tailscale)

O dashboard sobe em todas as interfaces e o console mostra o endereço da máquina na rede, por exemplo `outro PC na mesma rede: http://192.168.0.10:9090`. Descubra o IP com `ipconfig` (Windows) ou `ip -4 addr` (Linux) e abra `http://IP:9090` no outro PC. Pelo Tailscale, use o IP `100.x` (`tailscale ip -4`) ou o nome MagicDNS, com os dois aparelhos na mesma tailnet.

Se o outro PC não conectar:

- no Windows, libere a porta no firewall (prompt como Administrador): `netsh advfirewall firewall add rule name="PowerMonitor 9090" dir=in action=allow protocol=TCP localport=9090`;
- confirme que o app está no ar no PC servidor (`http://localhost:9090` nele mesmo) e que ninguém mais usa a porta (`netstat -ano | findstr :9090`);
- no Tailscale, confira `tailscale status` e se o acesso pela rede local está liberado nas configurações da tailnet (Shields Up bloqueia).

## Estrutura

```
PowerMonitor/
├── main.py                  # CLI: GUI, servidor, amostra única, calibração
├── server.py                # API HTTP + dashboard (ThreadingHTTPServer)
├── service_windows.py       # serviço do Windows (pywin32) do dashboard
├── package_service.py       # build do .exe do serviço (PyInstaller)
├── index.html               # dashboard web
├── modules/
│   ├── power_model.py       # modelo físico, eficiência da fonte, calibração
│   ├── sensors.py           # RAPL, NVML/nvidia-smi, hwmon AMD
│   ├── temperature.py       # temperatura (psutil; LHM HTTP/WMI ou ACPI no Windows)
│   ├── power_monitor.py     # coleta, energia (kWh), histórico, perfil detectado
│   ├── alert_system.py      # limites de potência/temperatura/CPU/RAM
│   ├── data_exporter.py     # CSV, JSON, Excel, relatório em texto
│   ├── paths.py             # data/ e recursos quando roda como .exe
│   └── config_store.py      # configuração única (data/config.json)
├── ui/main.py               # interface Tkinter com gráfico
├── tests/                   # modelo, histórico, serviço, caminhos e temperatura
└── data/                    # histórico e configuração (gerados em execução)
```

## Precisão: o que ainda não é medido

- Placa-mãe, RAM e fans usam valores típicos, não sensores (a maioria das placas não expõe esses dados ao SO).
- Em Windows não há RAPL: a potência da CPU é modelada pelo TDP. GPUs NVIDIA continuam medidas via NVML.
- A temperatura no Windows vem do servidor web do LibreHardwareMonitor (quando ligado) ou do ACPI; o LHM 0.9.5+ não publica mais no WMI, e a zona ACPI pode representar a placa-mãe e não o die da CPU (algumas máquinas não a expõem).
- Perdas de VRM, RGB, USB e watercooler customizado entram como `peripherals_watts` (Configurações).
- Em notebook com bateria, a potência é calculada sem perdas de fonte e sem perdas de carga da bateria.
- Buracos de coleta (app fechado, suspensão) não geram energia — o kWh acumulado é a soma das amostras reais.

## Licença

MIT.
