#!/usr/bin/env fish
# Switch market-indices and news-ingester between live and replay modes on GKE
# without leaving background port-forwards open or colliding with local ports 8001/8002.
#
# Usage:
#   ./scripts/gke-set-mode.fish live
#   ./scripts/gke-set-mode.fish replay 2026-11-23 [interval_seconds]
#   ./scripts/gke-set-mode.fish status

if test (count $argv) -lt 1
    echo "Usage: ./scripts/gke-set-mode.fish <live | replay <YYYY-MM-DD> [interval_sec] | status>" >&2
    exit 1
end

set -l cmd $argv[1]
set -l payload ""
set -l is_status false

switch $cmd
    case status
        set is_status true
    case live
        set payload '{"mode":"live"}'
    case replay
        if test (count $argv) -lt 2
            echo "Error: replay mode requires YYYY-MM-DD" >&2
            exit 1
        end
        set -l interval 5
        if test (count $argv) -ge 3
            set interval $argv[3]
        end
        set payload "{\"mode\":\"replay\",\"historical_date\":\"$argv[2]\",\"replay_interval_seconds\":$interval}"
    case '*'
        echo "Unknown mode: $cmd (expected live, replay, or status)" >&2
        exit 1
end

# Use dedicated high ports so we don't collide with existing 8001/8002 forwards
set -l idx_port 18002
set -l news_port 18001

kubectl port-forward svc/market-indices "$idx_port:80" >/tmp/jungleticker-gke-pf-indices.log 2>&1 &
set -l pf_idx_pid $last_pid

kubectl port-forward svc/news-ingester "$news_port:80" >/tmp/jungleticker-gke-pf-news.log 2>&1 &
set -l pf_news_pid $last_pid

function _cleanup_pf --no-scope-shadowing
    kill $pf_idx_pid $pf_news_pid 2>/dev/null
end

trap _cleanup_pf EXIT

# Wait briefly for both port-forwards to accept connections
for i in (seq 1 20)
    if lsof -ti tcp:$idx_port -sTCP:LISTEN >/dev/null 2>&1; and lsof -ti tcp:$news_port -sTCP:LISTEN >/dev/null 2>&1
        break
    end
    sleep 0.25
end

if test "$is_status" = true
    echo "market-indices: "(curl -s "http://localhost:$idx_port/mode")
    echo "news-ingester:  "(curl -s "http://localhost:$news_port/mode")
else
    echo "market-indices: "(curl -s -X POST "http://localhost:$idx_port/mode" -H "Content-Type: application/json" -d $payload)
    echo "news-ingester:  "(curl -s -X POST "http://localhost:$news_port/mode" -H "Content-Type: application/json" -d $payload)
end

_cleanup_pf
