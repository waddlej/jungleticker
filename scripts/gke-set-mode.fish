#!/usr/bin/env fish
# Control JungleTicker's shared time-service on GKE
# without leaving background port-forwards open or colliding with local port 8005.
#
# Usage:
#   ./scripts/gke-set-mode.fish live
#   ./scripts/gke-set-mode.fish replay 2026-11-23 [interval_seconds]
#   ./scripts/gke-set-mode.fish pause
#   ./scripts/gke-set-mode.fish resume
#   ./scripts/gke-set-mode.fish status

if test (count $argv) -lt 1
    echo "Usage: ./scripts/gke-set-mode.fish <live | replay <YYYY-MM-DD> [interval_sec] | pause | resume | status>" >&2
    exit 1
end

set -l cmd $argv[1]
set -l payload ""
set -l method POST
set -l endpoint /mode

switch $cmd
    case status
        set method GET
        set endpoint /time
    case pause
        set endpoint /pause
    case resume
        set endpoint /resume
    case live
        set payload '{"mode":"live"}'
    case replay
        if test (count $argv) -lt 2
            echo "Error: replay mode requires YYYY-MM-DD" >&2
            exit 1
        end
        set -l interval 15
        if test (count $argv) -ge 3
            set interval $argv[3]
        end
        set payload "{\"mode\":\"replay\",\"historical_date\":\"$argv[2]\",\"replay_interval_seconds\":$interval}"
    case '*'
        echo "Unknown command: $cmd (expected live, replay, pause, resume, or status)" >&2
        exit 1
end

set -l time_port 18005
kubectl port-forward svc/time-service "$time_port:80" >/tmp/jungleticker-gke-pf-time.log 2>&1 &
set -l pf_pid $last_pid

function _cleanup_pf --no-scope-shadowing
    kill $pf_pid 2>/dev/null
end

trap _cleanup_pf EXIT

for i in (seq 1 20)
    if lsof -ti tcp:$time_port -sTCP:LISTEN >/dev/null 2>&1
        break
    end
    sleep 0.25
end

if test "$method" = GET
    echo "time-service: "(curl -s "http://localhost:$time_port$endpoint")
else if test -n "$payload"
    echo "time-service: "(curl -s -X POST "http://localhost:$time_port$endpoint" -H "Content-Type: application/json" -d $payload)
else
    echo "time-service: "(curl -s -X POST "http://localhost:$time_port$endpoint")
end

_cleanup_pf
