#!/bin/sh
# Removes every trace of mailcow-insights from mailcow and stops its containers and timers.
# Leaves /opt/mailcow-insights (code, collected data, settings) in place; delete it yourself if wanted.
set -eu
MAILCOW=/opt/mailcow-dockerized

rm -f "$MAILCOW/data/conf/nginx/site.insights.custom"

VARS_LOCAL=$MAILCOW/data/web/inc/vars.local.inc.php
PHP_CHANGED=0
if [ -f "$VARS_LOCAL" ] && grep -q "BEGIN insights" "$VARS_LOCAL"; then
  sed -i '/BEGIN insights/,/END insights/d' "$VARS_LOCAL"
  PHP_CHANGED=1
fi

OVERRIDE=$MAILCOW/docker-compose.override.yml
RECREATE=0
RC=0; /opt/mailcow-insights/mailcow/override.py remove "$OVERRIDE" || RC=$?     # our own lines only
[ "$RC" != 3 ] || RECREATE=1

cd "$MAILCOW"
if [ "$RECREATE" = 1 ]; then
  docker compose up -d php-fpm-mailcow nginx-mailcow
else
  docker compose exec -T nginx-mailcow nginx -s reload
  [ "$PHP_CHANGED" = 1 ] && docker compose restart php-fpm-mailcow
fi

for t in collector health dmarc export mailbox senders; do
  systemctl disable --now -q mailcow-insights-$t.timer 2>/dev/null || true
  rm -f /etc/systemd/system/mailcow-insights-$t.timer /etc/systemd/system/mailcow-insights-$t.service
done
for p in qactions mactions; do
  systemctl disable --now -q mailcow-insights-$p.path 2>/dev/null || true
  rm -f /etc/systemd/system/mailcow-insights-$p.path /etc/systemd/system/mailcow-insights-$p.service
done
systemctl daemon-reload

cd /opt/mailcow-insights && docker compose down
docker volume rm mailcow-insights_docker-relay >/dev/null 2>&1 || true      # held only a socket
echo "mailcow-insights removed from mailcow."
