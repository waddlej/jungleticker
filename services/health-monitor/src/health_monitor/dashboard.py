import json
from pathlib import Path
from typing import Any

import plotly.graph_objects as go
from dash import Dash, Input, Output, dcc, html

from health_monitor.store import HealthStore


def _build_latency_figure(
    target_names: list[str],
    logs: list[dict[str, Any]],
) -> go.Figure:
    fig = go.Figure()
    by_service: dict[str, list[dict[str, Any]]] = {name: [] for name in target_names}
    for entry in reversed(logs):
        svc = entry.get("service")
        if svc in by_service:
            by_service[svc].append(entry)

    failed_x: list[str] = []
    failed_text: list[str] = []

    for svc in target_names:
        entries = by_service[svc]
        if not entries:
            continue
        fig.add_trace(
            go.Scatter(
                x=[e["timestamp"] for e in entries],
                y=[e["latency_ms"] if e.get("ok") else None for e in entries],
                mode="lines",
                name=svc,
                connectgaps=False,
                hovertemplate=f"{svc}: %{{y:.1f}} ms<br>%{{x}}<extra></extra>",
            )
        )

        gap_start: str | None = None
        for entry in entries:
            if not entry.get("ok"):
                failed_x.append(entry["timestamp"])
                failed_text.append(f"{svc}: {entry.get('error') or 'DOWN'}")
                if gap_start is None:
                    gap_start = entry["timestamp"]
            elif gap_start is not None:
                if entry["timestamp"] != gap_start:
                    fig.add_vrect(
                        x0=gap_start,
                        x1=entry["timestamp"],
                        fillcolor="rgba(239, 68, 68, 0.15)",
                        line_width=0,
                        annotation_text=f"{svc} down",
                        annotation_position="top left",
                        annotation_font={"size": 10, "color": "#fca5a5"},
                    )
                gap_start = None
        if gap_start is not None and entries[-1]["timestamp"] != gap_start:
            fig.add_vrect(
                x0=gap_start,
                x1=entries[-1]["timestamp"],
                fillcolor="rgba(239, 68, 68, 0.15)",
                line_width=0,
                annotation_text=f"{svc} down",
                annotation_position="top left",
                annotation_font={"size": 10, "color": "#fca5a5"},
            )

    if failed_x:
        fig.add_trace(
            go.Scatter(
                x=failed_x,
                y=[0.0] * len(failed_x),
                mode="markers",
                name="Down / Error",
                marker={"symbol": "x", "size": 9, "color": "#ef4444"},
                text=failed_text,
                hovertemplate="%{text}<br>%{x}<extra></extra>",
            )
        )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0f172a",
        plot_bgcolor="#0f172a",
        margin={"l": 48, "r": 20, "t": 20, "b": 40},
        height=280,
        yaxis={"title": "Latency (ms)", "rangemode": "tozero"},
        xaxis={"title": "Time (UTC)"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        uirevision="latency-graph",
    )
    return fig


def _build_service_cards(
    target_names: list[str], latest: dict[str, dict[str, Any] | None]
) -> list[html.Div]:
    cards: list[html.Div] = []
    for name in target_names:
        entry = latest.get(name)
        if entry is None:
            badge_text = "PENDING"
            badge_cls = "status-pill"
            meta = "Waiting for first poll..."
            summary = ""
        elif entry.get("ok"):
            badge_text = f"OK {entry.get('status_code', 200)}"
            badge_cls = "status-pill live"
            meta = f"{entry.get('latency_ms', 0):.1f} ms • {entry.get('timestamp', '')}"
            payload = entry.get("payload")
            summary = (
                json.dumps(payload, separators=(", ", ": "))
                if isinstance(payload, dict)
                else str(payload or "")
            )
        else:
            code = entry.get("status_code")
            badge_text = f"ERR {code}" if code else "DOWN"
            badge_cls = "status-pill error"
            meta = f"{entry.get('latency_ms', 0):.1f} ms • {entry.get('timestamp', '')}"
            summary = str(entry.get("error") or "Health check failed")

        cards.append(
            html.Div(
                className="service-card",
                children=[
                    html.Div(
                        className="service-card-head",
                        children=[
                            html.Span(name, className="service-name"),
                            html.Span(badge_text, className=badge_cls),
                        ],
                    ),
                    html.Div(meta, className="card-sub mono"),
                    html.Pre(summary, className="payload-preview mono")
                    if summary
                    else html.Div(),
                ],
            )
        )
    return cards


def _build_log_rows(logs: list[dict[str, Any]]) -> list[html.Tr]:
    if not logs:
        return [
            html.Tr(
                html.Td(
                    "No /healthz checks recorded yet.",
                    colSpan=5,
                    className="empty-cell",
                )
            )
        ]

    rows: list[html.Tr] = []
    for entry in logs[:100]:
        ok = bool(entry.get("ok"))
        code = entry.get("status_code")
        status_label = f"OK ({code})" if ok else (f"ERR ({code})" if code else "DOWN")
        status_cls = "status-pill live" if ok else "status-pill error"
        output_text = (
            json.dumps(entry["payload"], separators=(", ", ": "))
            if entry.get("payload") is not None
            else str(entry.get("error") or "")
        )
        rows.append(
            html.Tr(
                [
                    html.Td(entry.get("timestamp", ""), className="mono nowrap"),
                    html.Td(entry.get("service", ""), className="badge-cell nowrap"),
                    html.Td(
                        html.Span(status_label, className=status_cls),
                        className="nowrap",
                    ),
                    html.Td(
                        f"{entry.get('latency_ms', 0):.1f} ms",
                        className="mono nowrap",
                    ),
                    html.Td(html.Code(output_text, className="log-json")),
                ]
            )
        )
    return rows


def create_dash_app(
    store: HealthStore, target_names: list[str], base_path: str = ""
) -> Dash:
    assets_path = Path(__file__).parent / "assets"
    req_prefix = f"{base_path}/" if base_path else "/"
    dash_app = Dash(
        __name__,
        assets_folder=str(assets_path),
        requests_pathname_prefix=req_prefix,
        routes_pathname_prefix="/",
        title="JungleTicker — Health Monitor",
    )

    filter_options = [{"label": "All", "value": "all"}] + [
        {"label": name, "value": name} for name in target_names
    ]

    dash_app.layout = html.Div(
        className="container",
        children=[
            html.Header(
                className="header",
                children=[
                    html.Div(
                        [
                            html.H1("JungleTicker Health Monitor"),
                            html.P(
                                "Live /healthz Status & Output Logs Across All Services",
                                className="subtitle",
                            ),
                        ]
                    ),
                    html.Span(
                        "Checking services...",
                        id="overall-health-pill",
                        className="status-pill",
                    ),
                ],
            ),
            html.Section(
                id="service-cards-grid",
                className="service-grid",
            ),
            html.Section(
                className="card",
                children=[
                    html.H2("Healthz Response Latency"),
                    dcc.Graph(
                        id="latency-graph",
                        config={"displayModeBar": True},
                    ),
                ],
            ),
            html.Section(
                className="card",
                children=[
                    html.Div(
                        className="log-header",
                        children=[
                            html.H2("Healthz Output Log"),
                            dcc.RadioItems(
                                id="service-filter",
                                options=filter_options,
                                value="all",
                                inline=True,
                                className="filter-pills",
                            ),
                        ],
                    ),
                    html.Div(
                        className="table-scroll",
                        children=html.Table(
                            className="log-table",
                            children=[
                                html.Thead(
                                    html.Tr(
                                        [
                                            html.Th("Time (UTC)"),
                                            html.Th("Service"),
                                            html.Th("Status"),
                                            html.Th("Latency"),
                                            html.Th("/healthz Output"),
                                        ]
                                    )
                                ),
                                html.Tbody(id="health-log-body"),
                            ],
                        ),
                    ),
                ],
            ),
            dcc.Interval(id="refresh-interval", interval=5000, n_intervals=0),
        ],
    )

    @dash_app.callback(
        Output("overall-health-pill", "children"),
        Output("overall-health-pill", "className"),
        Output("service-cards-grid", "children"),
        Output("latency-graph", "figure"),
        Output("health-log-body", "children"),
        Input("refresh-interval", "n_intervals"),
        Input("service-filter", "value"),
    )
    def _refresh(_n: int, selected_service: str):
        all_snap = store.snapshot()
        filtered_snap = store.snapshot(service=selected_service, limit=100)
        healthy = all_snap["healthy_count"]
        total = all_snap["total_count"]
        pill_text = f"{healthy}/{total} Healthy"
        pill_cls = (
            "status-pill live"
            if total > 0 and healthy == total
            else "status-pill error"
            if any(v is not None for v in all_snap["latest"].values())
            else "status-pill"
        )
        return (
            pill_text,
            pill_cls,
            _build_service_cards(all_snap["target_names"], all_snap["latest"]),
            _build_latency_figure(all_snap["target_names"], all_snap["logs"]),
            _build_log_rows(filtered_snap["logs"]),
        )

    return dash_app
