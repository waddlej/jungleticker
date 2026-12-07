#!/usr/bin/env fish
# Control JungleTicker's shared time-service (live, replay, pause, resume, status)
# at runtime without restarting containers.
# Usage:
#   ./scripts/set-mode.fish live
#   ./scripts/set-mode.fish replay 2026-11-23 [interval_seconds]
#   ./scripts/set-mode.fish pause
#   ./scripts/set-mode.fish resume
#   ./scripts/set-mode.fish status

if test (count $argv) -lt 1
    echo "Usage: ./scripts/set-mode.fish <live | replay <YYYY-MM-DD> [interval_sec] | pause | resume | status>" >&2
    exit 1
end

set -l cmd $argv[1]

switch $cmd
    case status
        echo "time-service: "(curl -s http://localhost:8005/time)
        exit 0
    case pause
        echo "time-service: "(curl -s -X POST http://localhost:8005/pause)
        exit 0
    case resume
        echo "time-service: "(curl -s -X POST http://localhost:8005/resume)
        exit 0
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

echo "time-service: "(curl -s -X POST http://localhost:8005/mode -H "Content-Type: application/json" -d $payload)
