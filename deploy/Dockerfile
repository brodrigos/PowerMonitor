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
#
# Saúde do container (o HEALTHCHECK consulta /api/info, que traz a versão e o
# estado do armazenamento, e sai com código 1 em qualquer erro):
#
#   docker inspect --format '{{.State.Health.Status}}' powermonitor
#   docker inspect --format '{{json .State.Health.Log}}' powermonitor | python3 -m json.tool
#
# `starting` nos primeiros segundos é normal (start-period); `unhealthy`
# significa que a API parou de responder dentro do container.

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

# O próprio Python faz a checagem: a imagem slim não traz curl. O script é
# gravado na imagem (e não copiado de deploy/, que está no .dockerignore) para
# o HEALTHCHECK ficar legível e com mensagem de erro no log do Docker.
RUN cat > /usr/local/bin/powermonitor-healthcheck <<'PY'
"""Sai com 0 quando a API responde /api/info; 1 com o motivo em qualquer falha."""
import json
import sys
import urllib.request

URL = 'http://127.0.0.1:9090/api/info'
try:
    with urllib.request.urlopen(URL, timeout=4) as response:
        status = response.status
        body = json.load(response)
except Exception as exc:            # conexão recusada, timeout, JSON quebrado
    print('healthcheck: falha ao consultar %s: %s: %s'
          % (URL, type(exc).__name__, exc), file=sys.stderr)
    sys.exit(1)

if status != 200:
    print('healthcheck: %s respondeu HTTP %s' % (URL, status), file=sys.stderr)
    sys.exit(1)
if not body.get('version'):
    print('healthcheck: resposta sem "version": %r' % (body,), file=sys.stderr)
    sys.exit(1)

print('healthcheck: ok (versão %s)' % body['version'])
sys.exit(0)
PY
RUN chmod 0755 /usr/local/bin/powermonitor-healthcheck

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["powermonitor-healthcheck"]

CMD ["python", "main.py", "--web", "--host", "0.0.0.0", "--port", "9090"]
