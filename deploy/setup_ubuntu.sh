#!/usr/bin/env bash
# Ders Notu Panosu - Ubuntu 22.04/24.04 sanal sunucu kurulumu (sağlayıcıdan bağımsız).
#
# Kullanım (depo /opt/ders-notu altına klonlandıktan sonra):
#   sudo bash /opt/ders-notu/deploy/setup_ubuntu.sh <DAVET_KODU> [EK_DISK_AYGITI] [ORTAM_ETIKETI]
# Örnek (AWS EC2 + EBS):
#   sudo bash /opt/ders-notu/deploy/setup_ubuntu.sh sinif2026 /dev/nvme1n1 "IaaS - AWS EC2"
# Ek disk aygıtını bulmak için: lsblk   (boş bırakılırsa /data kök diskte oluşturulur)
set -euo pipefail

INVITE_CODE="${1:?Davet kodu gerekli}"
DATA_DEVICE="${2:-}"
ENV_LABEL="${3:-IaaS - Ubuntu VM}"
APP_DIR=/opt/ders-notu
APP_USER=dersnotu
ENV_FILE=/etc/ders-notu.env

echo "==> 1/6 Paketler kuruluyor (Python, PostgreSQL, Nginx)"
apt-get update -y
DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv python3-pip postgresql nginx

echo "==> 2/6 Depolama birimi /data altına bağlanıyor"
mkdir -p /data
if [[ -n "$DATA_DEVICE" ]]; then
  if ! blkid "$DATA_DEVICE" >/dev/null 2>&1; then
    echo "    $DATA_DEVICE biçimlendiriliyor (ext4)"
    mkfs.ext4 -q "$DATA_DEVICE"
  fi
  UUID=$(blkid -s UUID -o value "$DATA_DEVICE")
  grep -q "$UUID" /etc/fstab || echo "UUID=$UUID /data ext4 defaults,nofail 0 2" >> /etc/fstab
  mountpoint -q /data || mount /data
fi

echo "==> 3/6 Uygulama kullanıcısı ve sanal ortam"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin "$APP_USER"
mkdir -p /data/uploads
chown -R "$APP_USER:$APP_USER" /data/uploads
chmod 750 /data/uploads
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

echo "==> 4/6 PostgreSQL veri tabanı ve ortam dosyası"
if [[ ! -f "$ENV_FILE" ]]; then
  DB_PASS=$(python3 -c "import secrets; print(secrets.token_hex(16))")
  sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'dersnotu') THEN
    CREATE ROLE dersnotu LOGIN PASSWORD '$DB_PASS';
  ELSE
    ALTER ROLE dersnotu PASSWORD '$DB_PASS';
  END IF;
END \$\$;
SQL
  sudo -u postgres psql -tc "SELECT 1 FROM pg_database WHERE datname='dersnotu'" | grep -q 1 \
    || sudo -u postgres createdb -O dersnotu dersnotu
  cat > "$ENV_FILE" <<ENV
SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
DATABASE_URL=postgresql://dersnotu:$DB_PASS@127.0.0.1:5432/dersnotu
INVITE_CODE=$INVITE_CODE
STORAGE_BACKEND=local
UPLOAD_DIR=/data/uploads
APP_ENV_LABEL=$ENV_LABEL
SESSION_COOKIE_SECURE=0
ADMIN_USERNAMES=
MAX_UPLOAD_MB=5
ENV
  chmod 600 "$ENV_FILE"
  echo "    $ENV_FILE oluşturuldu (değerleri değiştirmek için düzenleyip servisi yeniden başlatın)"
else
  echo "    $ENV_FILE zaten var, dokunulmadı"
fi

echo "==> 5/6 Gunicorn systemd servisi"
cp "$APP_DIR/deploy/ders-notu.service" /etc/systemd/system/ders-notu.service
systemctl daemon-reload
systemctl enable --now ders-notu
systemctl restart ders-notu

echo "==> 6/6 Nginx ters vekil"
cp "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/ders-notu
ln -sf /etc/nginx/sites-available/ders-notu /etc/nginx/sites-enabled/ders-notu
rm -f /etc/nginx/sites-enabled/default
chmod o+x /opt "$APP_DIR"
nginx -t
systemctl reload nginx

sleep 2
echo
echo "Kurulum tamam. Test:"
curl -s http://127.0.0.1/health; echo
echo "Tarayıcıdan: http://<sunucu-genel-IP>/   (güvenlik grubunda 80 numaralı port açık olmalı)"
