#!/bin/sh
# Installs or refreshes mailcow-insights. Safe to run again; changes nothing it has already done.
#
# Touches mailcow only through its documented extension points:
#   data/conf/nginx/site.insights.custom   nginx include (gitignored by mailcow)
#   data/web/inc/vars.local.inc.php        adds the Insights entry to the Apps menu (gitignored)
#   docker-compose.override.yml            two bind mounts (gitignored)
# plus systemd timers on the host that read mailcow's database for the collectors, and a path unit that
# carries out quarantine requests (show message, learn as spam and delete) through rspamd and mailcow's qhandler.
set -eu

BASE=/opt/mailcow-insights
MAILCOW=/opt/mailcow-dockerized
NGINX_CUSTOM=$MAILCOW/data/conf/nginx/site.insights.custom
VARS_LOCAL=$MAILCOW/data/web/inc/vars.local.inc.php
OVERRIDE=$MAILCOW/docker-compose.override.yml
UID_APP=101     # Insights app and notifier; also the nginx worker uid inside mailcow's nginx container
UID_BANS=102    # fail2ban sidecar
# Grafana's plugin for VictoriaLogs. 0.35.0 and newer need VictoriaLogs 1.54.0, so change it together with compose.yml.
LOGS_PLUGIN=0.36.1

if [ "$(id -u)" != 0 ]; then
  echo "Run install.sh as root." >&2; exit 1
fi
umask 022      # mailcow's containers read some of the files made here; secrets get their own mode
if [ "$(cd "$(dirname "$0")" && pwd -P)" != "$BASE" ]; then
  echo "mailcow-insights must live in $BASE (the systemd units and nginx include use that path)." >&2; exit 1
fi
if [ ! -f "$MAILCOW/mailcow.conf" ]; then
  echo "No mailcow found in $MAILCOW." >&2; exit 1
fi
# Container, volume and network names below assume mailcow's default project name.
PROJECT=$(grep "^COMPOSE_PROJECT_NAME=" "$MAILCOW/mailcow.conf" | cut -d= -f2-)
if [ "$PROJECT" != mailcowdockerized ]; then
  echo "COMPOSE_PROJECT_NAME in mailcow.conf is '$PROJECT'; mailcow-insights needs mailcow's default, mailcowdockerized." >&2; exit 1
fi
for cmd in docker python3 curl; do
  command -v $cmd >/dev/null || { echo "$cmd is required." >&2; exit 1; }
done

cd "$BASE"

# ------------------------------------------------------------ settings
if [ ! -f .env ]; then
  PASS=$(head -c 32 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 24)
  sed "s/^GRAFANA_ADMIN_PASSWORD=.*/GRAFANA_ADMIN_PASSWORD=$PASS/" .env.example > .env
  chmod 600 .env
  echo "Created $BASE/.env. Set HOME_COUNTRY (and optionally DMARC_MAILBOX) there, then run install.sh again." >&2
  exit 1
fi
set -a; . ./.env; set +a
case "${HOME_COUNTRY:-}" in
  [A-Za-z][A-Za-z]) ;;
  *) echo "Set HOME_COUNTRY in .env to a two-letter country code." >&2; exit 1 ;;
esac
# A whole number in .env between two limits; the default when it is not set.
number() {
  case "$2" in ''|*[!0-9]*|0*|?????*) ;; *) [ "$2" -lt "$3" ] || [ "$2" -gt "$4" ] || return 0 ;; esac
  echo "Set $1 in .env to a whole number from $3 to $4." >&2; exit 1
}
number KEEP_DAYS "${KEEP_DAYS:-400}" 7 3650
number KEEP_LOGS_GB "${KEEP_LOGS_GB:-10}" 1 9999
if grep -q "^GRAFANA_ADMIN_PASSWORD=change-me" .env; then
  echo "Change GRAFANA_ADMIN_PASSWORD in .env first." >&2; exit 1
fi
# Grafana's web address, for compose.yml. Older versions let Grafana listen on a port; those settings are gone.
HOST=$(sed -n 's/^MAILCOW_HOSTNAME=//p' "$MAILCOW/mailcow.conf" | tr -dc 'A-Za-z0-9.-')
if ! grep -qx "MAILCOW_HOSTNAME=$HOST" .env || grep -qE '^GRAFANA_(ADDR|PORT|ROOT_URL)=' .env; then
  sed -i -E '/^(MAILCOW_HOSTNAME|GRAFANA_ADDR|GRAFANA_PORT|GRAFANA_ROOT_URL)=/d; /^# Copied from mailcow.conf by install.sh/d' .env
  printf '# Copied from mailcow.conf by install.sh\nMAILCOW_HOSTNAME=%s\n' "$HOST" >> .env
fi
export MAILCOW_HOSTNAME="$HOST"
# Dashboards are generated from .env and mailcow.conf (MAILCOW_HOSTNAME, HOME_COUNTRY).
MAILCOW_CONF=$MAILCOW/mailcow.conf python3 grafana/build_dashboards.py grafana/dashboards

# ------------------------------------------------------------ secrets and directories
mkdir -p secrets && chmod 755 secrets
# Shared secret between the nginx include and the app.
if [ ! -s secrets/insights_key ]; then
  (umask 077; head -c 48 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 48 > secrets/insights_key)
fi
chown $UID_APP:$UID_APP secrets/insights_key && chmod 400 secrets/insights_key
# Password of VictoriaLogs and VictoriaMetrics. Readable by the app (101) and by the containers in group 0.
if [ ! -s secrets/store_key ]; then
  (umask 077; head -c 48 /dev/urandom | base64 | tr -dc A-Za-z0-9 | head -c 48 > secrets/store_key)
fi
chown $UID_APP:0 secrets/store_key && chmod 440 secrets/store_key
# Redis password for the fail2ban sidecar only, refreshed from mailcow.conf.
(umask 077; grep "^REDISPASS=" "$MAILCOW/mailcow.conf" | cut -d= -f2- > secrets/redis_pass)
chown $UID_BANS:$UID_BANS secrets/redis_pass && chmod 400 secrets/redis_pass

# The containers run as users of their own and must be able to read these, also where root's umask is strict.
chmod -R u+rwX,go+rX,go-w app bans collector grafana mailcow relay vector victoriametrics

# Folders that a container may write to are made by safe_files.py, which does not follow a link that somebody put there.
folder() { python3 -I -B collector/safe_files.py folder "$BASE/$1" "$2" "$3" "$4"; }
mkdir -p data data/collector data/victorialogs data/victoriametrics data/vector data/grafana
folder state 0 0 755
folder state/bans $UID_BANS $UID_APP 750
rm -f state/bans.json       # where it was before
folder state/mailcow 0 $UID_APP 750
folder run $UID_APP $UID_APP 700
# Grafana's socket: Grafana (472) makes it, nginx (gid 101) may open it.
folder run/grafana 472 $UID_APP 750
# The app's own data; requests to the host in qactions and mactions, answers in qresults and mresults, the overviews of the
# mailboxes, and a copy of the cleanup log.
for d in "" /qactions /qresults /mailbox /mactions /mresults /mjobs; do folder "data/insights$d" $UID_APP $UID_APP 700; done
# The metadata cache (subjects and senders) stays with root, like the queue of clean-ups in data/mailbox-jobs.
folder data/mailbox-cache 0 0 700
chown 472:0 data/grafana   # Grafana's uid
chmod 644 mailcow/auth.php

# ------------------------------------------------------------ Grafana's log plugin
# Grafana checks its signature. Everything else works without it, so a failure here does not stop the installation.
RC=0
docker compose run --rm --no-deps -T -e GF_LOG_LEVEL=error --entrypoint /bin/sh grafana -c '
  dir=/var/lib/grafana/plugins; id=victoriametrics-logs-datasource
  have=$(sed -n "s/.*\"version\": *\"\([0-9.]*\)\".*/\1/p" "$dir/$id/plugin.json" 2>/dev/null | head -n 1)
  [ "$have" != "$1" ] || exit 0
  grafana cli --pluginsDir "$dir" plugins install "$id" "$1" >&2 && exit 3
  exit 1' sh "$LOGS_PLUGIN" </dev/null || RC=$?
case $RC in
  0) ;;
  3) echo "Grafana's log plugin $LOGS_PLUGIN is installed."
     [ -z "$(docker compose ps -q --status running grafana)" ] || docker compose restart grafana ;;
  *) echo "Grafana's log plugin could not be downloaded, so its log dashboards stay empty. Run install.sh again to retry." >&2 ;;
esac

# ------------------------------------------------------------ containers
# Storage first: the collectors write to it.
docker compose up -d --remove-orphans

# ------------------------------------------------------------ host timers (collectors)
UNITS_CHANGED=0
for f in collector/mailcow-insights-*.service collector/mailcow-insights-*.timer collector/mailcow-insights-*.path; do
  dest=/etc/systemd/system/$(basename "$f")
  if ! cmp -s "$f" "$dest" 2>/dev/null; then
    install -m 644 "$f" "$dest"
    UNITS_CHANGED=1
  fi
done
[ "$UNITS_CHANGED" = 1 ] && systemctl daemon-reload
for t in collector health dmarc export mailbox senders; do
  systemctl enable --now -q mailcow-insights-$t.timer
done
systemctl enable --now -q mailcow-insights-qactions.path
systemctl enable --now -q mailcow-insights-mactions.path
# The first time after the queue of clean-ups moved: takes over what was still waiting.
[ -d data/mailbox-jobs ] || systemctl start --no-block mailcow-insights-mactions.service
# The mailcow export must exist before the notifier starts checking.
[ -s state/mailcow/directory.json ] || systemctl start mailcow-insights-export.service

# ------------------------------------------------------------ mailcow integration
# nginx include, with the secret filled in. Root-only, as nginx reads it as root.
KEY=$(cat secrets/insights_key)
TMP=$(mktemp)
MAIL_HOST=$(sed -n 's/^MAILCOW_HOSTNAME=//p' "$MAILCOW/mailcow.conf" | tr -dc 'A-Za-z0-9.-')
sed -e "s/__INSIGHTS_KEY__/$KEY/g" -e "s/__MAIL_HOSTNAME__/${MAIL_HOST:-the mail server}/g" mailcow/site.insights.custom > "$TMP"
chmod 600 "$TMP"
if ! cmp -s "$TMP" "$NGINX_CUSTOM" 2>/dev/null; then
  mv "$TMP" "$NGINX_CUSTOM"
  NGINX_CHANGED=1
else
  rm -f "$TMP"
  NGINX_CHANGED=0
fi

# Apps menu entry.
[ -f "$VARS_LOCAL" ] || printf '<?php\n' > "$VARS_LOCAL"
PHP_CHANGED=0
if ! grep -q "BEGIN insights (/opt/mailcow-insights" "$VARS_LOCAL"; then
  PHP_CHANGED=1
  sed -i '/BEGIN insights/,/END insights/d' "$VARS_LOCAL"
  cat >> "$VARS_LOCAL" <<'EOF'
// BEGIN insights (/opt/mailcow-insights/install.sh)
$MAILCOW_APPS[] = array(
  'name' => 'Insights',
  'link' => '/insights/',
  'user_link' => '/insights/',
  'description' => 'Mail, spam and sign-in statistics, and optional email notifications',
);
// END insights
EOF
fi

# Bind mounts: the auth check into php-fpm, the socket directory into nginx. Other add-ons (Recover, Themer) keep their
# lines in the same file, so only our own are touched, and only when they are not there yet.
cp -p "$OVERRIDE" "$BASE/data/override.previous" 2>/dev/null || rm -f "$BASE/data/override.previous"
RC=0; "$BASE/mailcow/override.py" add "$OVERRIDE" "$BASE" || RC=$?
case $RC in
  0) RECREATE=0 ;;
  3) RECREATE=1 ;;
  *) echo "Could not add the Insights mounts to $OVERRIDE; it is as it was." >&2; exit 1 ;;
esac

cd "$MAILCOW"
if ! docker compose config -q; then
  if [ "$RECREATE" = 1 ]; then
    if [ -f "$BASE/data/override.previous" ]; then cp -p "$BASE/data/override.previous" "$OVERRIDE"; else rm -f "$OVERRIDE"; fi
  fi
  echo "mailcow's docker-compose files have a mistake; $OVERRIDE is as it was." >&2; exit 1
fi
if [ "$RECREATE" = 1 ]; then
  docker compose up -d --no-deps php-fpm-mailcow nginx-mailcow
else
  if [ "$NGINX_CHANGED" = 1 ]; then
    docker compose exec -T nginx-mailcow nginx -t
    docker compose exec -T nginx-mailcow nginx -s reload
  fi
  # mailcow's opcache never rechecks files, so PHP changes need a php-fpm restart.
  if [ "$PHP_CHANGED" = 1 ]; then
    docker compose restart php-fpm-mailcow
  fi
fi
echo "mailcow-insights installed: https://$(grep ^MAILCOW_HOSTNAME= mailcow.conf | cut -d= -f2)/insights/"
