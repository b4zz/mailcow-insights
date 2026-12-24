#!/bin/bash
# Installs Insights for real, next to a stand-in for mailcow, and checks that the parts work together. For a pipeline or a
# machine to throw away: it needs root, systemd and Docker, and uses /opt.
#   CI=true tests/install/run.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd -P); I=/opt/mailcow-insights; M=/opt/mailcow-dockerized; WEB=http://127.0.0.1:8080
[ "${CI:-}" = true ] && [ "$(id -u)" = 0 ] || { echo "only for a pipeline, as root" >&2; exit 1; }
[ ! -e $M ] && [ ! -e $I ] || { echo "$M or $I exists; this needs a machine without them" >&2; exit 1; }
BAD=0
is() { if [ "$1" = "$2" ]; then echo "ok      $3"; else echo "FAILED  $3: got '$1', not '$2'"; BAD=1; fi; }
has() { case "$1" in *"$2"*) echo "ok      $3" ;; *) echo "FAILED  $3: no '$2' in: ${1:0:300}"; BAD=1 ;; esac; }
code() { curl -s -m 20 -o /dev/null -w '%{http_code}' "$@" || true; }
waits() { for _ in $(seq 40); do if "$@" >/dev/null 2>&1; then return; fi; sleep 1; done; echo "gave up waiting for: $*"; BAD=1; }

mkdir -p $M/data/web $M/data/conf $M/data/assets/ssl
cp "$HERE"/{doveadm,rspamd.py,schema.sql,mailcow.conf,php-fpm.conf} $M/; cp "$HERE/compose.yml" $M/docker-compose.yml
cp -R "$HERE/web/inc" $M/data/web/; cp -R "$HERE/nginx" $M/data/conf/; chmod +x $M/doveadm
openssl req -x509 -newkey rsa:2048 -nodes -days 60 -subj /CN=mail.one.example -keyout /dev/null -out $M/data/assets/ssl/cert.pem 2>/dev/null
(cd $M && docker compose up -d --quiet-pull)
waits docker exec mailcowdockerized-mysql-mailcow-1 mariadb -umailcow -pdbpass mailcow -e 'select 1 from quarantine'

umask 077      # as on servers with strict settings: the containers must be able to read their files all the same
cp -R "$HERE/../.." $I; chown -R 0:0 $I; cd $I
sed -e 's/^GRAFANA_ADMIN_PASSWORD=.*/GRAFANA_ADMIN_PASSWORD=only-for-this-test/' -e 's/^HOME_COUNTRY=.*/HOME_COUNTRY=DE/' .env.example > .env
./install.sh
waits test -S run/insights.sock; waits test -S run/grafana/grafana.sock; sleep 15
KEY=$(cat secrets/store_key)

echo "--- who gets in"
as() { code -b "MCSESSID=$1" "$WEB$2"; }
is "$(as '' /insights/)" 401 "nobody"
is "$(as admin:admin /insights/api/me)" 200 "administrator"
is "$(as domainadmin:boss /insights/api/me)" 200 "domain admin"
is "$(as user:anna@one.example /insights/api/me)" 200 "user"
is "$(as user:gone@one.example /insights/api/me)" 401 "a mailbox that does not exist"
is "$(as user:anna@one.example:as /insights/)" 403 "log in as"
is "$(as admin:admin /insights/grafana/api/user)" 200 "administrator in Grafana"
is "$(as user:anna@one.example /insights/grafana/api/user)" 403 "user in Grafana"
is "$(as user:anna@one.example "/insights/api/message/$(printf 'b%.0s' $(seq 64))")" 404 "somebody else's held message"
for v in home server/status server/services spam/held flow/traffic; do is "$(as admin:admin "/insights/api/view/$v?range=24h")" 200 "page $v"; done

echo "--- ports"
is "$(code http://127.0.0.1:9428/select/logsql/query -d 'query=*')" 401 "logs without the password"
is "$(code http://127.0.0.1:8428/api/v1/query -d 'query=up')" 401 "metrics without the password"
is "$(code http://127.0.0.1:11335/metrics)" 200 "rspamd's metrics"
is "$(code http://127.0.0.1:11335/stat)" 403 "the rest of rspamd"
is "$(code -X POST http://127.0.0.1:11335/learnspam)" 403 "training rspamd"

echo "--- data"
has "$(curl -s -u "insights:$KEY" http://127.0.0.1:9428/select/logsql/query -d 'query=_time:10m | stats by (service) count() n')" dovecot "logs arrive"
waits sh -c "curl -s -u 'insights:$KEY' http://127.0.0.1:8428/api/v1/query -d 'query=sum(up)' | grep -q '\"4\"'"
UNITS="export collector health dmarc mailbox qactions mactions senders"
for u in $UNITS; do systemctl start "mailcow-insights-$u.service" & done; wait     # side by side, as some wait for requests
for u in $UNITS; do
  is "$(systemctl show -p Result --value mailcow-insights-$u.service)" success "service $u"
done
G="curl -s --unix-socket run/grafana/grafana.sock -H X-WEBAUTH-USER:mailcow-admin http://x/insights/grafana/api/datasources/uid"
for d in victorialogs victoriametrics; do has "$($G/$d/health)" '"status":"OK"' "Grafana reads $d"; done

echo "--- limits"
for c in $(docker ps --format '{{.Names}}' | grep '^mailcow-insights-'); do
  is "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.State.Running}} {{.RestartCount}}' "$c")" "true [ALL] true 0" "container $c"
done
is "$(docker ps -q | xargs docker inspect -f '{{.Name}} {{range .Mounts}}{{.Source}} {{end}}' | grep docker.sock | cut -d' ' -f1)" /mailcow-insights-docker-relay "who has Docker's socket"
./install.sh >/dev/null; echo "ok      install.sh again"

echo "--- how long logs are kept"
args() { docker inspect -f '{{.Args}}' "mailcow-insights-$1"; }
has "$(args victorialogs)" "-retentionPeriod=400d" "logs, as long as before"
sed -i 's/^KEEP_DAYS=.*/KEEP_DAYS=nine/' .env
is "$(./install.sh >/dev/null 2>&1 && echo yes || echo no)" no "install.sh takes a word for a number"
sed -i -e 's/^KEEP_DAYS=.*/KEEP_DAYS=30/' -e 's/^KEEP_LOGS_GB=.*/KEEP_LOGS_GB=3/' .env; ./install.sh >/dev/null
has "$(args victorialogs)" "-retentionPeriod=30d" "logs for 30 days"
has "$(args victorialogs)" "-retention.maxDiskSpaceUsageBytes=3GiB" "logs up to 3 GB"
has "$(args victoriametrics)" "-retentionPeriod=30d" "measurements for 30 days"
waits test "$(docker inspect -f '{{.State.Running}}' mailcow-insights-victorialogs)" = true

if [ $BAD = 1 ]; then      # what went wrong, while the containers are still here
  for c in $(docker ps -a --format '{{.Names}}' | grep '^mailcow-insights-'); do echo "== $c"; docker logs --tail 40 "$c" 2>&1; done
fi

echo "--- uninstall"
./uninstall.sh >/dev/null
is "$(docker ps -a --format '{{.Names}}' | grep -c '^mailcow-insights-' || true)" 0 "no containers left"
is "$(find /etc/systemd/system -name 'mailcow-insights-*' | wc -l | tr -d ' ')" 0 "no units left"
is "$(code $WEB/)" 200 "mailcow still answers"
[ $BAD = 0 ] && echo "install: ok"
exit $BAD
