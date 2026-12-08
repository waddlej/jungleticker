#!/usr/bin/env fish
# Start (or restart) kubectl port-forwards for JungleTicker Minikube services.
# Usage:
#   ./scripts/port-forward.fish                  # Forward all HTTP services (8000-8007)
#   ./scripts/port-forward.fish --all            # Forward HTTP services + postgres (5432)
#   ./scripts/port-forward.fish sound-player     # Forward specific service(s)
#   ./scripts/port-forward.fish --stop           # Stop all port-forwards

set -l HTTP_SERVICES \
    "market-sentiment:8000:80" \
    "news-ingester:8001:80" \
    "market-indices:8002:80" \
    "market-signal:8003:80" \
    "sound-player:8004:80" \
    "time-service:8005:80" \
    "health-monitor:8006:80" \
    "stock-anomalies:8007:80"

set -l ALL_SERVICES $HTTP_SERVICES "postgres:5432:5432"

function stop_forward --argument-names svc local_port
    pkill -f "kubectl port-forward svc/$svc $local_port:" 2>/dev/null

    set -l pids (lsof -ti tcp:$local_port -sTCP:LISTEN 2>/dev/null)
    if test (count $pids) -gt 0
        echo "Stopping existing process on port $local_port (PID: $pids)..."
        kill $pids 2>/dev/null
        sleep 0.3
        set -l remaining (lsof -ti tcp:$local_port -sTCP:LISTEN 2>/dev/null)
        if test (count $remaining) -gt 0
            kill -9 $remaining 2>/dev/null
            sleep 0.2
        end
    end
end

function start_forward --argument-names svc local_port remote_port
    stop_forward $svc $local_port
    set -l log_file "/tmp/jungleticker-pf-$svc.log"
    kubectl port-forward "svc/$svc" "$local_port:$remote_port" >$log_file 2>&1 &
    disown
    echo "Forwarding svc/$svc -> http://localhost:$local_port (log: $log_file)"
end

set -l stop_only false
set -l include_all false
set -l requested

for arg in $argv
    switch $arg
        case --stop -s
            set stop_only true
        case --all -a
            set include_all true
        case --help -h
            echo "Usage: ./scripts/port-forward.fish [--all | --stop | <service>...]"
            echo "Services: market-sentiment, news-ingester, market-indices, market-signal, sound-player, time-service, health-monitor, stock-anomalies, postgres"
            exit 0
        case '*'
            set -a requested $arg
    end
end

set -l targets
if test (count $requested) -gt 0
    for name in $requested
        set -l matched false
        for entry in $ALL_SERVICES
            set -l parts (string split ":" $entry)
            if test "$parts[1]" = "$name"
                set -a targets $entry
                set matched true
                break
            end
        end
        if test "$matched" = false
            echo "Unknown service: $name" >&2
            exit 1
        end
    end
else if test "$include_all" = true; or test "$stop_only" = true
    set targets $ALL_SERVICES
else
    set targets $HTTP_SERVICES
end

for entry in $targets
    set -l parts (string split ":" $entry)
    set -l svc $parts[1]
    set -l local_port $parts[2]
    set -l remote_port $parts[3]

    if test "$stop_only" = true
        stop_forward $svc $local_port
    else
        start_forward $svc $local_port $remote_port
    end
end

if test "$stop_only" = true
    echo "All requested port-forwards stopped."
end
