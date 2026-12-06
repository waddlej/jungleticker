#!/usr/bin/env fish
# Switch market-indices and news-ingester between live and replay modes
# at runtime without restarting containers.
# Usage:
#   ./scripts/set-mode.fish live
#   ./scripts/set-mode.fish replay 2026-11-23 [interval_seconds]
#   ./scripts/set-mode.fish status

if test (count $argv) -lt 1
    echo "Usage: ./scripts/set-mode.fish <live | replay <YYYY-MM-DD> [interval_sec] | status>" >&2
    exit 1
end

set -l cmd $argv[1]

if test "$cmd" = "status"
    echo "market-indices: "(curl -s http://localhost:8002/mode)
    echo "news-ingester:  "(curl -s http://localhost:8001/mode)
    exit 0
end

set -l payload ""
switch $cmd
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

echo "market-indices: "(curl -s -X POST http://localhost:8002/mode -H "Content-Type: application/json" -d $payload)
echo "news-ingester:  "(curl -s -X POST http://localhost:8001/mode -H "Content-Type: application/json" -d $payload)
