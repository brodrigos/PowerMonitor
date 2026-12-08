# PowerMonitor Pro

Monitoramento de consumo elétrico de um PC **sem equipamento de medição de corrente** — sem alicate amperímetro e sem tomada inteligente obrigatória.

O objetivo do projeto é responder, com o menor erro possível: *quanto este computador está consumindo da tomada agora e quantos kWh já gastou?*

## Capturas de tela

Dashboard com potência AC, carga de CPU/GPU/RAM, energia da sessão, precisão informada e o gráfico da potência média por hora:

![Dashboard do PowerMonitor com potência, energia e gráfico em tempo real](screenshots/dashboard.png)

Dashboard web (`python main.py --web`), que serve a mesma leitura no navegador via API HTTP — inclui o gráfico de barras da energia acumulada por mês:

![Dashboard web do PowerMonitor aberto no navegador](screenshots/dashboard_web.png)

Histórico persistido em disco — recarregado ao abrir o app e filtrável:

![Aba Histórico com as horas salvas](screenshots/historico.png)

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

Também dá para ajustar à mão em **Configurações**: TDP da CPU/GPU, potência e selo da fonte, monitor, os coeficientes de calibração, o preço do kWh com a moeda e a URL da tomada inteligente. O TDP da CPU é o parâmetro que mais muda o resultado.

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
python main.py --price-per-kwh 0.17 --currency USD   # custo da energia (qualquer moeda)
python main.py --plug-url http://192.168.0.50/status # tomada inteligente p/ calibrar
python main.py --version       # versão instalada
python test_console.py         # verificação rápida de todo o fluxo
python -m unittest discover -s tests -v
```

### Configuração e alertas pelo dashboard

O dashboard web é a interface completa do app: os botões **⚙️ Configurações** e **⚠️ Alertas** no cabeçalho gravam em `data/config.json` e valem imediatamente para o servidor.

Em **Configurações** ficam o intervalo de amostragem, a retenção, o perfil (TDP da CPU/GPU, fonte e selo 80 PLUS, monitor), a calibração, o **preço do kWh com a moeda** (USD por padrão: `0.17` significa US$ 0,17/kWh) e a tomada inteligente. Em **Alertas** ficam os limites de potência, temperatura, CPU e RAM, o cooldown, as amostras consecutivas e o webhook (Discord, Slack, Telegram ou genérico). O token do Telegram e a URL do webhook não voltam pela API; deixe o campo vazio para manter o que já está gravado e use **Remover a URL do webhook** para apagá-la.

O histórico e os alertas continuam no SQLite (`data/consumption_history.db`). A linha "Histórico em sqlite" no rodapé de Configurações mostra o arquivo, as leituras somadas e quantas horas, dias e meses estão gravados. A API não tem autenticação: faça essas alterações em uma rede confiável.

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

No instalador `.exe`, o desinstalador remove o serviço e o programa, mas **preserva `data\`** (histórico e configuração); o serviço usa `{app}\data`, indicada em `{app}\service\data_dir.txt`, e a mesma pasta é usada pela interface quando ela é rodada do código-fonte. Assim, TDP, calibração e histórico configurados em uma valem para a outra. Já o `desinstalar.bat` do ZIP apaga `%LOCALAPPDATA%\PowerMonitor` inteira, incluindo `data\`: copie o histórico antes, se quiser mantê-lo. Como os dois podem salvar ao mesmo tempo, o histórico fica em SQLite com uma linha por hora: cada processo soma as suas leituras no balde da hora, em vez de um sobrescrever o outro.

Host e porta do serviço vêm de `data/config.json` (`"web": {"host": "0.0.0.0", "port": 8080}`), graváveis no próprio comando: `PowerMonitorService.exe install --host 0.0.0.0 --port 8080`. As variáveis `POWERMONITOR_HOST` e `POWERMONITOR_PORT` têm precedência. O padrão é `0.0.0.0:9090`: o dashboard atende a rede local e o Tailscale sem configuração; `--host 127.0.0.1` restringe a esta máquina. A API não tem autenticação. Logs em `data/logs/service.log` (no instalador `.exe`, `{app}\data\logs\service.log`).

### Temperatura da CPU

A temperatura aparece no cartão **Temperatura**, na tabela do histórico e na API (`cpu_temp`). A fonte depende do sistema:

| Sistema | Fonte | Observação |
|---|---|---|
| Linux/macOS | `psutil.sensors_temperatures()` (`coretemp`, `k10temp`, `zenpower`, ...) | depende de o driver do kernel expor os sensores |
| Windows com LibreHardwareMonitor **0.9.5+** | servidor web do LHM: `http://127.0.0.1:8085/data.json` | leitura real do pacote da CPU; ligue em **Options > Remote web server > Run** (vem desligado) |
| Windows com LHM **até 0.9.4** ou OpenHardwareMonitor | WMI `root\LibreHardwareMonitor` / `root\OpenHardwareMonitor` | o LHM removeu o provider WMI na 0.9.5 |
| Windows sem monitor de hardware | `MSAcpi_ThermalZoneTemperature` (`root\WMI`), consultado por PowerShell/CIM | existe por padrão, mas em muitas placas é a zona térmica do gabinete, não o die da CPU |

O `psutil` não implementa `sensors_temperatures()` no Windows (só Linux, macOS e FreeBSD): a versão anterior caía no `except` e gravava `cpu_temp: null` em todas as leituras. Para a leitura exata do processador no Windows, abra o [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) como administrador e ligue o servidor web em **Options > Remote web server > Run** — o app lê o `data.json` sozinho. Sem nenhuma fonte, o dashboard mostra `N/A` em vez de inventar um número.

Para conferir qual fonte está em uso: `python main.py --once` mostra `cpu_temp` e `cpu_temp_fonte`; `GET /api/info` traz o mesmo diagnóstico em `temperature`.

### Instalador

O release traz um **instalador portátil**: extraia o ZIP com o botão direito → *Extrair Tudo* e rode o `instalar.bat` da pasta extraída (executá-lo de dentro do ZIP não funciona, porque o Windows extrai só o script para uma pasta temporária — o instalador detecta isso e avisa). Por padrão ele registra o dashboard como serviço do Windows, reabre elevado pelo UAC e só anuncia sucesso depois de `status` confirmar que o serviço está em execução; nesse caso cria um atalho de URL para `http://127.0.0.1:9090` no Menu Iniciar. Ele copia o app para `%LOCALAPPDATA%\PowerMonitor` e instala as dependências. Se o serviço não for instalado, o dashboard pode ser aberto manualmente com `python main.py --web`. Requer Python 3.9+ no PATH; `desinstalar.bat` remove o serviço, a pasta e o atalho.

Para um instalador `.exe` tradicional, `installer/PowerMonitor.iss` (Inno Setup 6) empacota **somente o serviço** (`package_service.py`), que serve o dashboard; a interface `PowerMonitor.exe` não é instalada. O instalador exige o serviço, avisa ao final se ele não ficou em execução e abre o dashboard no navegador (em instalação silenciosa, não abre). Ele precisa ser compilado **no Windows**, porque PyInstaller e pywin32 não fazem cross-compile:

```bat
python package_service.py
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer\PowerMonitor.iss
python installer\make_zip.py
```

Os dois arquivos de instalação são gerados automaticamente pelo workflow a cada tag `v*`, junto com a suíte de testes. O workflow também tem um job **ponta a ponta no Windows** que instala o `.exe` como serviço, inicia, exige `status` = 0, chama `/api/stats` até responder 200 e então para e remove o serviço — é o que prova que o serviço realmente sobe, e não só que o contrato do pywin32 está certo. O job do instalador compila o Inno e o instala em silêncio: confere que `PowerMonitor.exe` não existe, que o serviço responde na 9090, que o atalho aponta para o dashboard e que o desinstalador remove o serviço.

### Publicar uma versão

Um comando faz o fluxo completo — versão nos dois arquivos, testes, commit, tag, push, espera do CI, notas e remoção da versão anterior —, para nunca sobrar mais de uma opção de download:

```bash
export GITHUB_TOKEN=...          # token com permissão de escrita no repositório
python scripts/release.py        # próxima patch (1.0.17 -> 1.0.18)
python scripts/release.py 1.1.0  # versão explícita
python scripts/release.py --dry-run --notes destaques.md
```

O script exige árvore limpa, roda a suíte local **antes** do push, cria a tag anotada, aguarda o workflow `instalador` terminar com sucesso, escreve as notas (commits desde o release anterior, lista dos arquivos e o texto opcional de `--notes`) e então apaga os releases e tags antigos. No fim ele confere pela API que restaram exatamente um release e uma tag; se a conferência falhar, sai com erro em vez de fingir sucesso.

O workflow começa pelo job `guardas`, que compara a tag com `modules/version.py` e com o `AppVersion` do instalador (`scripts/check_version.py`): uma tag `vX.Y.Z` com número divergente falha antes de gastar tempo montando instaladores. Além do `.exe` e do ZIP portátil, o job `pacote-linux` gera e anexa o `.deb` ao mesmo release — por isso o script considera o release completo só depois que o CI inteiro passa.

### Dashboard responsivo

Os cartões, o preço do kWh no subtítulo e a página inteira são verificados automaticamente em 1280, 768, 390 e 360 px (`tests/dashboard/check_layout.mjs`, workflow `layout`): o teste falha se algum valor ou subtítulo for cortado, se os cartões tiverem alturas diferentes ou se aparecer rolagem horizontal, inclusive com valores longos como `€ 123.456,78`. Para rodar localmente: `cd tests/dashboard && npm ci && npx playwright install chromium && npm test`.

A barra de exportação do dashboard aceita um intervalo (campos *De/Até*): sem datas baixa os últimos 30 dias; com uma ou as duas datas, `GET /api/export` recebe `start`/`end` e devolve exatamente o período.

### API HTTP

| Rota | Conteúdo |
|---|---|
| `GET /` | dashboard (`index.html`) |
| `GET /api/stats` | estatísticas atuais (potência AC/DC, médias, kWh, custo com a moeda, energia e custo de hoje, precisão, fontes) |
| `GET /api/history?limit=N` | histórico agregado por hora (média de potência/CPU/GPU/RAM, energia, pico e mínimo) |
| `GET /api/monthly?months=N` | relatório por mês: kWh, custo, potência média/pico, temperatura média e amostras |
| `GET /api/daily?days=N` | relatório por dia, com os mesmos campos (gráfico dos últimos 30 dias no dashboard) |
| `GET /api/export?format=csv\|json&days=N` | baixa o histórico como arquivo (o mesmo CSV/JSON que a interface exporta); `start=AAAA-MM-DD&end=AAAA-MM-DD` troca os N dias por um intervalo (inclusivo), e `days=0` leva tudo |
| `GET /api/alerts` | alertas gravados, do mais antigo ao mais novo (`?meta=1` devolve `{alerts, webhook, storage}`) |
| `GET /api/plug` | estado da tomada inteligente e da calibração automática |
| `GET /api/processes` | processos com maior uso de CPU |
| `GET /api/info` | perfil de hardware, notas, calibração, custo, tomada, armazenamento e versão |
| `GET /api/collect` | força uma amostra imediata |

### Armazenamento (SQLite)

O histórico vive em `data/consumption_history.db` (SQLite, `sqlite3` do próprio Python — sem servidor nem dependência nova). **Não há uma linha por amostra**: o banco guarda um balde por hora (`YYYY-MM-DDTHH`), um por dia (`YYYY-MM-DD`) e um por mês (`YYYY-MM`). Cada balde soma energia, leituras, potência (soma, pico, mínimo) e CPU/GPU/RAM; a cada 20 leituras (padrão de `persist_every`) esse estado é gravado, e um reinício não perde mais do que o último lote. Interface e serviço do Windows podem apontar para o mesmo arquivo (`POWERMONITOR_DATA_DIR`) sem um sobrescrever o outro; WAL e `busy_timeout` deixam a leitura acontecer enquanto outra instância grava.

`max_records` agora limita as **horas** guardadas (10.000 horas ≈ 13 meses no padrão), não as leituras. Os totais por dia e por mês ficam em tabelas próprias e cobrem toda a vida do app mesmo que as horas antigas já tenham sido descartadas. Períodos sem coleta (app fechado, suspensão) não entram na conta: é o mesmo limite de lacuna da energia total, e cada intervalo é contabilizado no mês/dia da leitura mais nova.

Bancos antigos são migrados automaticamente na primeira abertura: as amostras cruas (tabela `samples` ou o `consumption_history.json`) são agregadas em hora/dia/mês, os totais mensais existentes são preservados e as linhas cruas são apagadas. O JSON original fica onde está. Depois da migração, `samples` permanece vazia.

Os alertas disparados também ficam no banco (tabela `alerts`, com o resultado do webhook), então "o que aconteceu ontem" sobrevive ao reinício do serviço. **Retenção**: `"retention_days": 30` em `data/config.json` (0 é o padrão e guarda tudo) apaga as **horas** e os alertas mais antigos uma vez por dia, com `VACUUM` para devolver o espaço — os totais por dia/mês e a energia acumulada nunca são apagados.

### Custo da energia (qualquer moeda)

O preço do kWh e a moeda ficam em `data/config.json` — pela interface (**Configurações**), pela CLI (`--price-per-kwh` e `--currency`) ou editando o arquivo:

```json
"cost": { "price_per_kwh": 0.17, "currency": { "code": "USD", "symbol": "$" } }
```

O padrão é **USD** e o preço 0 (custo desligado: o dashboard mostra `—` e "Preço do kWh não configurado" em vez de inventar um valor). Qualquer código ISO 4217 funciona (`EUR`, `BRL`, `GBP`, `JPY`, `INR`, ...): o dashboard formata com `Intl.NumberFormat` a partir do código e o app escolhe o símbolo padrão quando ele não é informado. Como é só preço × kWh, uma tarifa com bandeira ou imposto entra direto no valor (use o custo médio do seu kWh).

O custo aparece no cartão "Custo hoje", na tabela mensal, no gráfico diário e em `GET /api/stats` (`total_cost`, `today.cost`).

**O passado não muda de preço.** Cada intervalo de energia entra no total do mês/dia com o preço e a moeda vigentes naquele momento, e o dashboard mostra o preço atual no subtítulo do cartão (`Hoje · EUR · € 0,28/kWh`). Subir a tarifa hoje não reescreve os custos de meses anteriores — eles só mudam se você apagar o histórico. Os períodos gravados por uma versão antiga (sem custo por intervalo) são calculados com o preço atual, como antes; a moeda exibida num período é a do último intervalo contabilizado nele.

### Tomada inteligente e calibração automática

Uma tomada na rede (Shelly, Tasmota ou qualquer endpoint que devolva a potência em JSON) serve de referência para calibrar o modelo continuamente:

```json
"plug": { "enabled": true, "type": "shelly", "url": "http://192.168.0.50/status", "interval": 30 }
```

A cada `interval` segundos o app lê a potência real, acumula o par modelo × tomada para a calibração e soma a leitura aos agregados da hora. O ajuste de escala/offset só é aplicado quando todas as travas passam: pelo menos 120 pares, cargas variadas (amplitude ≥ 40 W), R² ≥ 0,9 e pelo menos 5% de melhora no erro médio em relação à calibração atual — no máximo uma vez por hora. Sem tomada configurada nada muda, e o `--calibrate` manual continua valendo. O estado fica em `GET /api/plug` e `GET /api/info`.

### Alertas no dashboard e notificação externa

Os limites de potência, temperatura, CPU e RAM ficam no botão **⚠️ Alertas** do dashboard. O dashboard agora lista os alertas (`GET /api/alerts`) e, para o caso em que ninguém está olhando a tela (serviço do Windows, systemd, container), o alerta pode sair da máquina:

```json
"alerts": { "webhook": { "url": "https://discord.com/api/webhooks/...", "format": "discord" } }
```

Formatos: `discord` (`content`), `slack` (`text`), `telegram` (com `telegram_bot_token` e `telegram_chat_id`) e `generic` (JSON com `text`, `severity`, `type`, `timestamp` e `source`). O envio roda em segundo plano, com timeout; falha de rede fica registrada em `last_webhook_error` e nunca interrompe a coleta.

Cada alerta é gravado no SQLite com o estado da notificação (`sent`, `failed`, `skipped` ou `pending`) e o erro, quando houve. O painel de alertas do dashboard lista o histórico completo (com data quando não é de hoje) e mostra uma linha do webhook: configurado, último envio ou a falha mais recente — assim um webhook fora do ar não passa despercebido. `GET /api/alerts?meta=1` traz essa mesma informação para quem consome a API.

O servidor escuta em `0.0.0.0` por padrão, para ser consultado de outro PC. Ele expõe nomes de processos e dados do sistema **sem autenticação**: use só em rede confiável (a sua casa, o Tailscale) e `--host 127.0.0.1` quando não precisar de acesso remoto. CORS fica desligado a menos que `--allow-cors` seja passado (evita que qualquer site aberto no navegador leia a API local); mesmo com CORS ligado, o preflight só anuncia `GET`/`OPTIONS`, então um navegador de outra origem não envia o POST JSON de configuração.

### Acessar de outro PC (rede local ou Tailscale)

O dashboard sobe em todas as interfaces e o console mostra o endereço da máquina na rede, por exemplo `outro PC na mesma rede: http://192.168.0.10:9090`. Descubra o IP com `ipconfig` (Windows) ou `ip -4 addr` (Linux) e abra `http://IP:9090` no outro PC. Pelo Tailscale, use o IP `100.x` (`tailscale ip -4`) ou o nome MagicDNS, com os dois aparelhos na mesma tailnet.

Se o outro PC não conectar:

- no Windows, libere a porta no firewall (prompt como Administrador): `netsh advfirewall firewall add rule name="PowerMonitor 9090" dir=in action=allow protocol=TCP localport=9090`;
- confirme que o app está no ar no PC servidor (`http://localhost:9090` nele mesmo) e que ninguém mais usa a porta (`netstat -ano | findstr :9090`);
- no Tailscale, confira `tailscale status` e se o acesso pela rede local está liberado nas configurações da tailnet (Shields Up bloqueia).

### Rodar sempre no Linux (systemd) ou em Docker

Cada release traz um **pacote `.deb`** (`powermonitor_<versão>_all.deb`, gerado por `deploy/build_deb.sh` no workflow): ele instala o app em `/opt/powermonitor`, o comando `powermonitor` em `/usr/bin`, a unidade `powermonitor.service` (usuário `powermonitor`, dados em `/var/lib/powermonitor`) e depende de `python3-psutil`, `python3-matplotlib` e `python3-openpyxl`:

```bash
sudo apt install ./powermonitor_1.0.19_all.deb
systemctl status powermonitor     # dashboard em http://localhost:9090
```

Para gerar o pacote localmente: `bash deploy/build_deb.sh` (precisa de `dpkg-deb`). Sem pacote, o caminho é a unit de exemplo em `deploy/powermonitor.service` (usuário dedicado, `StateDirectory` para o banco e endurecimento) ou a imagem de `deploy/Dockerfile`:

```bash
docker build -f deploy/Dockerfile -t powermonitor .
docker run -d --name powermonitor -p 9090:9090 -v powermonitor-data:/data powermonitor
docker inspect --format '{{.State.Health.Status}}' powermonitor   # healthy
```

O `Dockerfile` explica como montar `/sys/class/powercap` e `/sys/class/hwmon` para leitura real (RAPL/hwmon); sem isso o app cai no modelo estimado, do mesmo jeito que no Windows sem NVML. O `HEALTHCHECK` consulta `GET /api/info` e falha com o motivo (conexão recusada, timeout, resposta sem `version`) em vez de só um código. Em todos os casos o histórico fica no volume/`StateDirectory`/`/var/lib`, e vale o aviso de sempre: a API não tem autenticação.

## Estrutura

```
PowerMonitor/
├── main.py                  # CLI: GUI, servidor, amostra única, calibração, custo
├── server.py                # API HTTP + dashboard (ThreadingHTTPServer)
├── service_windows.py       # serviço do Windows (pywin32) do dashboard
├── package_service.py       # build do .exe do serviço (PyInstaller)
├── index.html               # dashboard web
├── modules/
│   ├── power_model.py       # modelo físico, eficiência da fonte, calibração
│   ├── sensors.py           # RAPL, NVML/nvidia-smi, hwmon AMD
│   ├── temperature.py       # temperatura (psutil; LHM HTTP/WMI ou ACPI no Windows)
│   ├── power_monitor.py     # coleta, energia (kWh), agregados por hora/dia/mês, perfil detectado
│   ├── storage.py           # SQLite (buckets de hora, totais por dia/mês, migração)
│   ├── smart_plug.py        # leitura da tomada inteligente (Shelly/Tasmota/genérico)
│   ├── auto_calibration.py  # calibração automática com as travas de confiança
│   ├── alert_system.py      # limites de potência/temperatura/CPU/RAM + webhook
│   ├── data_exporter.py     # CSV, JSON, Excel, relatório em texto
│   ├── paths.py             # data/ e recursos quando roda como .exe
│   ├── version.py           # versão única (CLI, API e instalador)
│   └── config_store.py      # configuração única (data/config.json)
├── deploy/                  # unit systemd e Dockerfile para rodar sempre no ar
├── ui/main.py               # interface Tkinter com gráfico
├── tests/                   # modelo, histórico, diário/custo, tomada, alertas, versão
└── data/                    # histórico SQLite e configuração (gerados em execução)
```

## Precisão: o que ainda não é medido

- Placa-mãe, RAM e fans usam valores típicos, não sensores (a maioria das placas não expõe esses dados ao SO).
- Em Windows não há RAPL: a potência da CPU é modelada pelo TDP. GPUs NVIDIA continuam medidas via NVML.
- A temperatura no Windows vem do servidor web do LibreHardwareMonitor (quando ligado) ou do ACPI; o LHM 0.9.5+ não publica mais no WMI, e a zona ACPI pode representar a placa-mãe e não o die da CPU (algumas máquinas não a expõem).
- Perdas de VRM, RGB, USB e watercooler customizado entram como `peripherals_watts` (Configurações).
- Em notebook com bateria, a potência é calculada sem perdas de fonte e sem perdas de carga da bateria.
- Buracos de coleta (app fechado, suspensão) não geram energia — o kWh acumulado é a soma dos intervalos realmente medidos.
- A calibração automática melhora a escala/offset do modelo, mas não mede o que o modelo não vê: se a tomada mede um filtro de linha inteiro, o valor inclui o que estiver ligado nele.
- O custo é preço × kWh: tarifa por bandeira, imposto e taxa de iluminação só entram se você usar o custo médio real do seu kWh.

## Licença

MIT.
