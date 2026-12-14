#!/bin/sh
# Peak memory of the API image under Render free-tier limits (512 MB, 0.1 CPU), from a
# fresh database: schema + policy embedding at startup, then the embedded worker processing
# the 50 samples (from the response cache when data/llm_cache.jsonl exists).
#   docker compose up -d db && sh deploy/measure_memory.sh
set -eu
IMAGE=${IMAGE:-gstpilot-api}
NAME=gstpilot-memcheck
DB=gstpilot_memcheck
docker compose exec -T db psql -qU gstpilot -c "DROP DATABASE IF EXISTS $DB WITH (FORCE)" -c "CREATE DATABASE $DB"
docker rm -f $NAME >/dev/null 2>&1 || true
docker run -d --name $NAME --memory 512m --cpus 0.1 --network gstpilot_default \
  -e DATABASE_URL=postgresql://gstpilot:gstpilot@db:5432/$DB \
  -e EMBEDDED_WORKER_CONCURRENCY=2 -e PORT=8000 -p 18001:8000 "$IMAGE" >/dev/null
peak=0; healthy=""; start=$(date +%s)
while [ $(( $(date +%s) - start )) -lt "${SECONDS_TO_WATCH:-240}" ]; do
  mem=$(docker stats --no-stream --format '{{.MemUsage}}' $NAME | awk '{print $1}')
  mib=$(echo "$mem" | awk '/GiB/ {printf "%d", $1*1024} /MiB/ {printf "%d", $1} /KiB/ {print 0}')
  [ "$mib" -gt "$peak" ] && peak=$mib
  if [ -z "$healthy" ] && curl -sf localhost:18001/healthz >/dev/null 2>&1; then
    healthy=$(( $(date +%s) - start )); echo "healthy after ${healthy}s"
  fi
done
oom=$(docker inspect -f '{{.State.OOMKilled}}' $NAME)
echo "statuses: $(curl -s localhost:18001/api/invoices | python3 -c 'import json,sys,collections; print(dict(collections.Counter(i["status"] for i in json.load(sys.stdin)["items"])))' 2>/dev/null)"
echo "peak memory: ${peak} MiB of 512 MiB (OOM killed: $oom)"
docker rm -f $NAME >/dev/null
