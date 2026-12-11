#!/bin/bash
# Instala el servidor intermediario de Puente Remoto 2 como servicio
# (Raspberry Pi OS, Debian, Ubuntu, Linux Mint), con TLS y clave.
# Uso:  bash instalar_relay.sh [CLAVE]
# Herramienta creada por Federico Bangher
set -euo pipefail
cd "$(dirname "$0")"
CLAVE="${1:-}"
DIR=/opt/puente-relay

echo "==> Instalando dependencias (python3, cryptography, openssl)..."
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-cryptography openssl >/dev/null

id puenterelay >/dev/null 2>&1 || sudo useradd --system --no-create-home --shell /usr/sbin/nologin puenterelay
sudo mkdir -p "$DIR"
sudo install -m 644 -o root -g root relay.py "$DIR/relay.py"

if [ -f "$DIR/relay.env" ] && [ -z "$CLAVE" ]; then
  CLAVE=$(sudo grep '^PUENTE_CLAVE=' "$DIR/relay.env" | cut -d= -f2-)
fi
if [ -z "$CLAVE" ]; then
  CLAVE=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 24)
fi

if [ ! -f "$DIR/cert.pem" ]; then
  echo "==> Generando certificado TLS propio (10 años)..."
  sudo openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -keyout "$DIR/clave_tls.pem" -out "$DIR/cert.pem" -days 3650 \
    -subj "/CN=puente-relay" >/dev/null 2>&1
fi
sudo chown root:puenterelay "$DIR/clave_tls.pem" "$DIR/cert.pem"
sudo chmod 640 "$DIR/clave_tls.pem"
sudo chmod 644 "$DIR/cert.pem"

printf 'PUENTE_CLAVE=%s\nPUENTE_CERT=%s\nPUENTE_CLAVE_TLS=%s\n' "$CLAVE" "$DIR/cert.pem" "$DIR/clave_tls.pem" \
  | sudo tee "$DIR/relay.env" >/dev/null
sudo chown root:root "$DIR/relay.env"
sudo chmod 600 "$DIR/relay.env"

# si había IDs registrados por la versión anterior, se descartan (cambió el formato)
sudo install -m 644 puente-relay.service /etc/systemd/system/puente-relay.service
sudo systemctl daemon-reload
sudo systemctl enable puente-relay >/dev/null
sudo systemctl restart puente-relay
sleep 2
HUELLA=$(sudo openssl x509 -in "$DIR/cert.pem" -outform DER | sha256sum | cut -d' ' -f1)
if systemctl is-active --quiet puente-relay; then
  IP=$(hostname -I | awk '{print $1}')
  echo ""
  echo "=============================================================="
  echo " Servidor intermediario de Puente Remoto funcionando"
  echo "   IP en tu red : $IP      Puerto: 7075 (TCP)"
  echo "   Clave        : $CLAVE"
  echo "   Huella TLS   : $HUELLA"
  echo "=============================================================="
  echo " 1) En tu router redirigí el puerto TCP 7075 hacia $IP"
  echo " 2) En cada PC: Puente Remoto > Configuración > Red e internet"
  echo "    Dirección = tu IP pública o dominio, Puerto = 7075,"
  echo "    Clave = la de arriba, tildá 'Usar TLS' y pegá la Huella TLS."
  echo " Registro:  journalctl -u puente-relay -f"
  echo " Guardá estos datos en un lugar seguro."
else
  echo "El servicio no arrancó. Mirá: journalctl -u puente-relay -n 50"
  exit 1
fi
