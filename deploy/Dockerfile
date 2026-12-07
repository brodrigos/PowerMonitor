# PowerMonitor Pro - imagem do dashboard web
#
# Build (o contexto precisa ser a raiz do repositório, para copiar
# requirements.txt e o código; o .dockerignore da raiz exclui .venv, data,
# dist, .git e afins):
#
#   docker build -f deploy/Dockerfile -t powermonitor .
#
# Execução:
#
#   docker run -d --name powermonitor -p 9090:9090 \
#     -v powermonitor-data:/data \
#     powermonitor
#
# Leitura real de potência (RAPL) e temperatura (hwmon): sem os bind mounts
# abaixo o app funciona, mas cai no modelo estimado (precisão "baixa" em vez
# de "alta"). Com eles, o processo ainda precisa poder LER os arquivos:
#
#   docker run -d --name powermonitor -p 9090:9090 \
#     -v powermonitor-data:/data \
#     --mount type=bind,source=/sys/class/powercap,target=/sys/class/powercap,readonly \
#     --mount type=bind,source=/sys/class/hwmon,target=/sys/class/hwmon,readonly \
#     powermonitor
#
# Em muitas distros /sys/class/powercap/*/energy_uj é root:root 0400; nesse
# caso libere no host com uma regra udev (chmod 0444) ou rode o container com
# `--user 0` (o que anula o usuário não-root abaixo). hwmon normalmente já é
# legível por todos.
#
# O dashboard não tem autenticação: publique a porta apenas em rede confiável.

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    POWERMONITOR_DATA_DIR=/data

WORKDIR /app

# Camada separada só com as dependências: o Docker reaproveita o cache
# enquanto o requirements.txt não mudar, sem reinstalar a cada mudança de
# código.
COPY requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# Usuário sem privilégios, dono do diretório de dados (histórico SQLite e
# config.json). UID fixo para o volume continuar do mesmo dono entre versões.
RUN useradd --system --create-home --uid 10001 powermonitor \
    && install -d -o powermonitor -g powermonitor /data

USER powermonitor

VOLUME ["/data"]
EXPOSE 9090

# O próprio Python faz a checagem: a imagem slim não traz curl.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:9090/api/stats', timeout=4).status == 200 else 1)"

CMD ["python", "main.py", "--web", "--host", "0.0.0.0", "--port", "9090"]
