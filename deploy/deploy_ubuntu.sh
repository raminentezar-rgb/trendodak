#!/usr/bin/env bash
# ==============================================================================
# TRENDHABER TURKIYE - Automated Ubuntu 22.04 / 24.04 Production Deploy Script
# Usage: sudo bash deploy/deploy_ubuntu.sh trendhaber.com.tr
# ==============================================================================
set -e

DOMAIN=${1:-trendhaber.com.tr}
APP_DIR="/var/www/trendhaber"
DB_NAME="trendhaber"
DB_USER="trendhaber_user"
DB_PASS="TrendHaber2026StrongPass!"

echo ">>> [1/6] Installing System Packages (Python 3, PostgreSQL, Nginx, Turkish Fonts)..."
apt-get update
apt-get install -y python3-pip python3-venv python3-dev libpq-dev postgresql postgresql-contrib nginx fonts-dejavu-core fonts-liberation certbot python3-certbot-nginx

echo ">>> [2/6] Configuring PostgreSQL Database..."
sudo -u postgres psql -tc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'" | grep -q 1 || \
    sudo -u postgres psql -c "CREATE USER ${DB_USER} WITH PASSWORD '${DB_PASS}';"
sudo -u postgres psql -tc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1 || \
    sudo -u postgres psql -c "CREATE DATABASE ${DB_NAME} OWNER ${DB_USER};"

echo ">>> [3/6] Setting up Application Directory & Virtual Environment..."
mkdir -p ${APP_DIR}
cp -r . ${APP_DIR}/
cd ${APP_DIR}
python3 -m venv venv
./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

cat > ${APP_DIR}/.env <<EOF
DJANGO_SECRET_KEY=$(openssl rand -hex 32)
DJANGO_DEBUG=False
DJANGO_ALLOWED_HOSTS=${DOMAIN},www.${DOMAIN},localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=https://${DOMAIN},https://www.${DOMAIN}
POSTGRES_DB=${DB_NAME}
POSTGRES_USER=${DB_USER}
POSTGRES_PASSWORD=${DB_PASS}
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
EOF

echo ">>> [4/6] Running Django Migrations, Collectstatic & Initial Google Trends Sync..."
./venv/bin/python manage.py migrate --noinput
./venv/bin/python manage.py collectstatic --noinput
./venv/bin/python manage.py fetch_trends --max-articles 10
chown -R www-data:www-data ${APP_DIR}

echo ">>> [5/6] Installing Systemd Services (Gunicorn + Auto-Pilot Worker)..."
cp deploy/gunicorn.service /etc/systemd/system/trendhaber.service
cp deploy/trendhaber-worker.service /etc/systemd/system/trendhaber-worker.service
systemctl daemon-reload
systemctl enable --now trendhaber.service
systemctl enable --now trendhaber-worker.service

echo ">>> [6/6] Configuring Nginx Reverse Proxy..."
cat > /etc/nginx/sites-available/trendhaber <<EOF
server {
    listen 80;
    server_name ${DOMAIN} www.${DOMAIN};

    client_max_body_size 25M;

    location /static/ {
        alias ${APP_DIR}/staticfiles/;
        expires 30d;
    }

    location /media/ {
        alias ${APP_DIR}/media/;
        expires 7d;
    }

    location / {
        include proxy_params;
        proxy_pass http://unix:/run/trendhaber.sock;
    }
}
EOF

ln -sf /etc/nginx/sites-available/trendhaber /etc/nginx/sites-enabled/trendhaber
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

echo "=================================================================="
echo " DEPLOYMENT COMPLETE! Site is live at: http://${DOMAIN}"
echo " To enable Free Let's Encrypt SSL: sudo certbot --nginx -d ${DOMAIN} -d www.${DOMAIN}"
echo "=================================================================="
