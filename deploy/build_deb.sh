#!/usr/bin/env bash
#
# PowerMonitor Pro - pacote .deb para Linux
#
# Monta um pacote Debian a partir do código-fonte (sem PyInstaller): os
# arquivos vão para /opt/powermonitor, o launcher para /usr/bin/powermonitor,
# e o dashboard roda como serviço systemd (`powermonitor.service`) com dados em
# /var/lib/powermonitor.
#
# Uso:
#   bash deploy/build_deb.sh            # versão lida de modules/version.py
#   bash deploy/build_deb.sh 1.0.19     # versão explícita
#   OUTPUT_DIR=/tmp/pacotes bash deploy/build_deb.sh
#
# Saída: dist/powermonitor_<versão>_all.deb
#
# Dependências do sistema: dpkg-deb (pacote dpkg-dev/dpkg), python3 (para ler a
# versão quando ela não é passada por argumento).
#
# O script é idempotente: cada execução limpa a área de montagem e regrava o
# .deb no mesmo caminho.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${OUTPUT_DIR:-$ROOT/dist}"
PACKAGE_NAME="powermonitor"
INSTALL_DIR="/opt/powermonitor"
DATA_DIR="/var/lib/powermonitor"
SERVICE_USER="powermonitor"

fail() {
    echo "[ERRO] $*" >&2
    exit 1
}

# ------------------------------------------------------------------ validação
command -v dpkg-deb >/dev/null 2>&1 || fail \
    "dpkg-deb não encontrado. Instale o dpkg (Debian/Ubuntu: sudo apt install dpkg-dev)."

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
    [ -f "$ROOT/modules/version.py" ] || fail "modules/version.py não encontrado em $ROOT."
    VERSION="$(sed -n "s/^__version__ *= *'\([0-9][^']*\)'.*/\1/p" \
               "$ROOT/modules/version.py" | head -1)"
fi
[ -n "$VERSION" ] || fail "não consegui ler a versão de modules/version.py; passe como argumento."
echo "$VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' \
    || fail "versão inválida: '$VERSION' (esperado X.Y.Z)."

[ -f "$ROOT/main.py" ] || fail "main.py não encontrado em $ROOT (rode o script da raiz do repositório)."

STAGE="$OUT_DIR/deb-build"
DEB="$OUT_DIR/${PACKAGE_NAME}_${VERSION}_all.deb"

echo "PowerMonitor Pro - pacote .deb"
echo "  versão:  $VERSION"
echo "  destino: $DEB"

# ------------------------------------------------------- área de montagem limpa
rm -rf "$STAGE"
mkdir -p "$OUT_DIR"
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE$INSTALL_DIR" \
         "$STAGE/usr/bin" \
         "$STAGE/lib/systemd/system" \
         "$STAGE/usr/share/doc/$PACKAGE_NAME"

# --------------------------------------------------------------------- arquivos
install -m 0644 "$ROOT/main.py"        "$STAGE$INSTALL_DIR/main.py"
install -m 0644 "$ROOT/server.py"      "$STAGE$INSTALL_DIR/server.py"
install -m 0644 "$ROOT/index.html"     "$STAGE$INSTALL_DIR/index.html"
for extra in README.md requirements.txt; do
    [ -f "$ROOT/$extra" ] && install -m 0644 "$ROOT/$extra" "$STAGE$INSTALL_DIR/$extra"
done
cp -R "$ROOT/modules" "$STAGE$INSTALL_DIR/modules"
find "$STAGE$INSTALL_DIR/modules" -name '__pycache__' -type d -prune -exec rm -rf {} +
chmod -R u=rwX,go=rX "$STAGE$INSTALL_DIR/modules"
# Bibliotecas de terceiros embutidas (ex.: Chart.js, para o dashboard funcionar
# offline). Ainda pode não existir em outra frente de trabalho: é opcional.
if [ -d "$ROOT/vendor" ]; then
    cp -R "$ROOT/vendor" "$STAGE$INSTALL_DIR/vendor"
    chmod -R u=rwX,go=rX "$STAGE$INSTALL_DIR/vendor"
fi

# Launcher: o serviço e o usuário rodam a mesma coisa; argumentos extras são
# repassados (ex.: `powermonitor --host 127.0.0.1`).
cat > "$STAGE/usr/bin/$PACKAGE_NAME" <<EOF
#!/bin/sh
# PowerMonitor Pro - inicia o dashboard web. Argumentos extras são repassados
# ao main.py (ex.: --host 127.0.0.1 --port 9091).
export POWERMONITOR_DATA_DIR="\${POWERMONITOR_DATA_DIR:-$DATA_DIR}"
exec /usr/bin/python3 $INSTALL_DIR/main.py --web --host 0.0.0.0 --port 9090 "\$@"
EOF
chmod 0755 "$STAGE/usr/bin/$PACKAGE_NAME"

# Unidade systemd: espelha deploy/powermonitor.service, com os caminhos do
# pacote (/opt/powermonitor) e o launcher instalado.
cat > "$STAGE/lib/systemd/system/$PACKAGE_NAME.service" <<EOF
[Unit]
Description=PowerMonitor Pro - dashboard de consumo elétrico
Documentation=https://github.com/brodrigos/PowerMonitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR
Environment=PYTHONUNBUFFERED=1
Environment=POWERMONITOR_DATA_DIR=$DATA_DIR
ExecStart=/usr/bin/$PACKAGE_NAME
Restart=always
RestartSec=5

# Diretório de dados (histórico SQLite e config.json), criado e de
# propriedade do serviço. Equivale a $DATA_DIR.
StateDirectory=$SERVICE_USER
StateDirectoryMode=0750

NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
ProtectHome=read-only
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
EOF

install -m 0644 "$ROOT/README.md" "$STAGE/usr/share/doc/$PACKAGE_NAME/README.md" 2>/dev/null || true

# ---------------------------------------------------------------------- control
INSTALLED_SIZE="$(du -sk --exclude=DEBIAN "$STAGE" 2>/dev/null | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PACKAGE_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Depends: python3, python3-psutil, python3-matplotlib, python3-openpyxl
Installed-Size: ${INSTALLED_SIZE:-0}
Maintainer: PowerMonitor <https://github.com/brodrigos/PowerMonitor>
Homepage: https://github.com/brodrigos/PowerMonitor
Description: dashboard de consumo elétrico em tempo real
 Mede a potência do computador (sensores reais quando disponíveis, modelo
 estimado caso contrário), integra a energia em kWh e calcula o custo com o
 preço do kWh em qualquer moeda. Inclui dashboard web em
 http://localhost:9090, histórico em SQLite, relatórios mensais e diários,
 alertas com webhook e exportação em CSV/JSON.
 .
 O serviço roda como o usuário de sistema "$SERVICE_USER", sem privilégios, e
 grava os dados em $DATA_DIR. O dashboard não tem autenticação: exponha a
 porta 9090 apenas em rede confiável.
EOF

# ------------------------------------------------------------------ manutenção
cat > "$STAGE/DEBIAN/postinst" <<EOF
#!/bin/sh
set -e
if ! getent passwd $SERVICE_USER >/dev/null 2>&1; then
    if command -v adduser >/dev/null 2>&1; then
        adduser --system --group --no-create-home --home $INSTALL_DIR $SERVICE_USER >/dev/null
    else
        # Sistemas mínimos podem não ter adduser; useradd existe no passwd.
        useradd --system --user-group --no-create-home --home-dir $INSTALL_DIR \\
                --shell /usr/sbin/nologin $SERVICE_USER >/dev/null 2>&1 || true
    fi
fi
if command -v deb-systemd-helper >/dev/null 2>&1; then
    deb-systemd-helper enable $PACKAGE_NAME.service >/dev/null || true
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
echo "PowerMonitor instalado. Para iniciar agora: sudo systemctl start $PACKAGE_NAME"
echo "Dashboard: http://localhost:9090 (sem autenticação; use --host 127.0.0.1 para restringir)."
exit 0
EOF

cat > "$STAGE/DEBIAN/prerm" <<EOF
#!/bin/sh
set -e
if [ "\$1" = remove ] && command -v systemctl >/dev/null 2>&1; then
    systemctl stop $PACKAGE_NAME.service >/dev/null 2>&1 || true
fi
exit 0
EOF

cat > "$STAGE/DEBIAN/postrm" <<EOF
#!/bin/sh
set -e
if command -v deb-systemd-helper >/dev/null 2>&1; then
    deb-systemd-helper purge $PACKAGE_NAME.service >/dev/null || true
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload >/dev/null 2>&1 || true
fi
if [ "\$1" = purge ]; then
    if getent passwd $SERVICE_USER >/dev/null 2>&1; then
        deluser --system $SERVICE_USER >/dev/null 2>&1 || true
    fi
fi
exit 0
EOF

chmod 0644 "$STAGE/DEBIAN/control"
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm" "$STAGE/DEBIAN/postrm"

# ------------------------------------------------------------------ empacotar
rm -f "$DEB"
dpkg-deb --build --root-owner-group "$STAGE" "$DEB" >/dev/null
rm -rf "$STAGE"

echo "Pacote gerado: $DEB"
dpkg-deb -f "$DEB" Package Version Architecture Depends
