#!/bin/sh
set -e

# Write cron.d file with env vars inline (cron.d supports KEY=value at top of file)
# This is the only reliable way to pass Docker env vars to cron jobs
cat > /etc/cron.d/prumo << EOF
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
DATABASE_URL=${DATABASE_URL}
SECRET_KEY=${SECRET_KEY}
TZ=${TZ:-America/Sao_Paulo}

${RECURRING_SCHEDULE:-0 0 * * *} root python /app/generate_recurring.py >> /var/log/prumo-recurring.log 2>&1
${REMINDERS_SCHEDULE:-0 * * * *} root python /app/send_reminders.py >> /var/log/prumo-reminders.log 2>&1
${IPCA_SCHEDULE:-0 * * * *} root python /app/ipca_ingest.py >> /var/log/prumo-ipca.log 2>&1
${CLOSE_FATURAS_SCHEDULE:-0 0 * * *} root python /app/close_faturas.py >> /var/log/prumo-faturas.log 2>&1
${SELIC_SCHEDULE:-0 * * * *} root python /app/selic_ingest.py >> /var/log/prumo-selic.log 2>&1
EOF

chmod 0644 /etc/cron.d/prumo

# Create log files so tail -f works even before first run
touch /var/log/prumo-recurring.log /var/log/prumo-reminders.log /var/log/prumo-ipca.log /var/log/prumo-faturas.log /var/log/prumo-selic.log

echo "Cron started with schedules:"
echo "  recurring : ${RECURRING_SCHEDULE:-0 0 * * *}"
echo "  reminders : ${REMINDERS_SCHEDULE:-0 * * * *}"
echo "  ipca      : ${IPCA_SCHEDULE:-0 * * * *}"
echo "  faturas   : ${CLOSE_FATURAS_SCHEDULE:-0 0 * * *}"
echo "  selic     : ${SELIC_SCHEDULE:-0 * * * *}"
cat /etc/cron.d/prumo

# Backfill imediato da Selic (incremental; não bloqueia o start do cron)
python /app/selic_ingest.py >> /var/log/prumo-selic.log 2>&1 &

exec cron -f
