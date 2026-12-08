from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import plotly.graph_objects as go
from dash import Dash, Input, Output, dcc, html

from sound_player.config import settings
from sound_player.hub import EventHub
from sound_player.mixer import PROFILE_BANDS


def _format_utc_time(raw: str | None) -> str | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw).astimezone(UTC)
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    except ValueError:
        return raw


def _build_sentiment_figure(
    signal_history: list[dict[str, Any]],
    trigger_history: list[dict[str, Any]],
    is_replay: bool = False,
) -> go.Figure:
    fig = go.Figure()

    for band in PROFILE_BANDS:
        fig.add_hrect(
            y0=band["min"],
            y1=band["max"],
            fillcolor=band["color"],
            line_width=0,
            annotation_text=str(band["label"]),
            annotation_position="top left",
            annotation_font={"size": 10, "color": "#94a3b8"},
        )

    if signal_history:
        xs = [
            (pt.get("simulated_time") or pt["timestamp"])
            if is_replay
            else pt["timestamp"]
            for pt in signal_history
        ]
        smoothed = [pt["smoothed_signal"] for pt in signal_history]
        raw = [pt["raw_signal"] for pt in signal_history]

        fig.add_trace(
            go.Scatter(
                x=xs,
                y=raw,
                mode="lines",
                name="Raw Signal",
                line={"color": "#94a3b8", "width": 1.5, "dash": "dot"},
                hovertemplate="Raw: %{y:+.4f}<br>%{x}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=smoothed,
                mode="lines",
                name="Smoothed Signal",
                line={"color": "#34d399", "width": 2.5},
                hovertemplate="Smoothed: %{y:+.4f}<br>%{x}<extra></extra>",
            )
        )

    if trigger_history:
        sig_points: list[tuple[datetime, float]] = []
        for pt in signal_history:
            raw_x = (
                (pt.get("simulated_time") or pt["timestamp"])
                if is_replay
                else pt["timestamp"]
            )
            val = pt.get("smoothed_signal")
            if raw_x and val is not None:
                try:
                    sig_points.append(
                        (datetime.fromisoformat(raw_x).astimezone(UTC), float(val))
                    )
                except ValueError:
                    continue

        def _snap_xy(ev: dict[str, Any]) -> tuple[str, float]:
            ev_ts = ev["timestamp"]
            if sig_points:
                try:
                    ev_dt = datetime.fromisoformat(ev_ts).astimezone(UTC)
                    if ev_dt < sig_points[0][0]:
                        return sig_points[0][0].isoformat(), sig_points[0][1]
                    nearest = min(
                        sig_points,
                        key=lambda pair: abs((pair[0] - ev_dt).total_seconds()),
                    )
                    return ev_ts, nearest[1]
                except (KeyError, ValueError):
                    pass
            fallback_y = (
                float(ev["signal_at_trigger"])
                if ev.get("signal_at_trigger") is not None
                else 0.0
            )
            return ev_ts, fallback_y

        snapped = [_snap_xy(ev) for ev in trigger_history]
        trig_x = [pt[0] for pt in snapped]
        trig_y = [pt[1] for pt in snapped]
        trig_text = [
            f"{ev['sound_id']}"
            + (f" ({ev['symbol']})" if ev.get("symbol") else "")
            + f": {ev['reason']}"
            for ev in trigger_history
        ]
        fig.add_trace(
            go.Scatter(
                x=trig_x,
                y=trig_y,
                mode="markers",
                name="Trigger Events",
                marker={
                    "color": "#f59e0b",
                    "size": 11,
                    "symbol": "diamond",
                    "line": {"color": "#fef3c7", "width": 1.5},
                },
                text=trig_text,
                hovertemplate="%{text}<br>%{x}<extra></extra>",
            )
        )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0f172a",
        plot_bgcolor="#0f172a",
        margin={"l": 48, "r": 20, "t": 20, "b": 40},
        height=380,
        yaxis={"range": [-1.05, 1.05], "title": "Market Signal", "zeroline": True},
        xaxis={"title": "Simulated Time (UTC)" if is_replay else "Time (UTC)"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        uirevision="sentiment-graph",
    )
    return fig


def _build_trigger_rows(trigger_history: list[dict[str, Any]]) -> list[html.Tr]:
    if not trigger_history:
        return [
            html.Tr(
                html.Td(
                    "No trigger events received yet.",
                    colSpan=4,
                    className="empty-cell",
                )
            )
        ]

    rows: list[html.Tr] = []
    for ev in trigger_history:
        rows.append(
            html.Tr(
                [
                    html.Td(ev.get("timestamp", ""), className="mono"),
                    html.Td(ev.get("sound_id", ""), className="badge-cell"),
                    html.Td(ev.get("symbol") or "—", className="mono"),
                    html.Td(ev.get("reason", "")),
                ]
            )
        )
    return rows


def _build_blend_bars(blend_weights: dict[str, float]) -> list[html.Div]:
    bars: list[html.Div] = []
    for band in PROFILE_BANDS:
        pid = str(band["id"])
        pct = round(blend_weights.get(pid, 0.0) * 100)
        bars.append(
            html.Div(
                className="blend-row",
                children=[
                    html.Span(str(band["label"]), className="blend-label"),
                    html.Div(
                        className="blend-track",
                        children=html.Div(
                            className="blend-fill",
                            style={"width": f"{pct}%"},
                        ),
                    ),
                    html.Span(f"{pct}%", className="blend-pct mono"),
                ],
            )
        )
    return bars


def create_dash_app(hub: EventHub) -> Dash:
    assets_path = Path(__file__).parent / "assets"
    dash_app = Dash(
        __name__,
        assets_folder=str(assets_path),
        requests_pathname_prefix="/",
        routes_pathname_prefix="/",
        title="JungleTicker — Soundscape & Sentiment",
    )

    dash_app.layout = html.Div(
        className="container",
        children=[
            html.Header(
                className="header",
                children=[
                    html.Div(
                        [
                            html.H1("JungleTicker"),
                            html.P(
                                "Live Market Sentiment Soundscape & Trigger Monitor",
                                className="subtitle",
                            ),
                        ]
                    ),
                    html.Div(
                        className="audio-controls",
                        children=[
                            html.Button(
                                "Start Audio",
                                id="audio-toggle-btn",
                                n_clicks=0,
                                className="btn-primary",
                            ),
                            html.Div(
                                className="volume-control",
                                children=[
                                    html.Span("Volume"),
                                    html.Div(
                                        className="volume-slider-wrap",
                                        children=dcc.Slider(
                                            id="master-volume",
                                            min=0,
                                            max=1,
                                            step=0.05,
                                            value=0.7,
                                            marks=None,
                                            tooltip={
                                                "placement": "bottom",
                                                "always_visible": False,
                                                "style": {
                                                    "backgroundColor": "#0f172a",
                                                    "color": "#e2e8f0",
                                                    "border": "1px solid #334155",
                                                },
                                            },
                                        ),
                                    ),
                                ],
                            ),
                            html.Span(
                                "Audio Off",
                                id="audio-status",
                                className="status-pill",
                            ),
                            *(
                                [
                                    html.A(
                                        "Sign Out",
                                        href="/auth/logout",
                                        className="logout-link",
                                    )
                                ]
                                if settings.oauth_enabled
                                else []
                            ),
                        ],
                    ),
                ],
            ),
            html.Section(
                className="summary-grid",
                children=[
                    html.Div(
                        className="card",
                        children=[
                            html.Div("Active Soundscape", className="card-label"),
                            html.Div(
                                "Waiting for signal...",
                                id="active-profile",
                                className="card-value",
                            ),
                            html.Div(
                                id="signal-readout",
                                className="card-sub mono",
                            ),
                            html.Div(
                                id="data-mode-badge",
                                className="mode-pill mono",
                                children="Waiting for data...",
                            ),
                        ],
                    ),
                    html.Div(
                        className="card",
                        children=[
                            html.Div("Background Audio Blend", className="card-label"),
                            html.Div(id="blend-bars", className="blend-bars"),
                        ],
                    ),
                ],
            ),
            html.Section(
                className="card",
                children=[
                    html.H2("Market Sentiment History"),
                    dcc.Graph(
                        id="sentiment-graph",
                        config={"displayModeBar": True},
                    ),
                ],
            ),
            html.Section(
                className="card",
                children=[
                    html.H2("Trigger Event Log"),
                    html.Table(
                        className="trigger-table",
                        children=[
                            html.Thead(
                                html.Tr(
                                    [
                                        html.Th("Time (UTC)"),
                                        html.Th("Sound"),
                                        html.Th("Symbol"),
                                        html.Th("Reason"),
                                    ]
                                )
                            ),
                            html.Tbody(id="trigger-log-body"),
                        ],
                    ),
                ],
            ),
            dcc.Interval(id="refresh-interval", interval=3000, n_intervals=0),
        ],
    )

    @dash_app.callback(
        Output("sentiment-graph", "figure"),
        Output("trigger-log-body", "children"),
        Output("active-profile", "children"),
        Output("signal-readout", "children"),
        Output("data-mode-badge", "children"),
        Output("data-mode-badge", "className"),
        Output("blend-bars", "children"),
        Input("refresh-interval", "n_intervals"),
    )
    def _refresh_dashboard(_n: int):
        snap = hub.snapshot()
        current = snap["current_signal"] or {}
        profile = current.get("sound_profile") or {}
        profile_label = profile.get("label") or "Ambient Jungle"

        smoothed = current.get("smoothed_signal")
        raw = current.get("raw_signal")
        if smoothed is not None:
            raw_txt = f"{raw:+.4f}" if raw is not None else "n/a"
            readout = f"smoothed={smoothed:+.4f} | raw={raw_txt}"
        else:
            readout = "Waiting for market-signal..."

        data_mode = current.get("data_mode")
        data_date = current.get("data_date")
        simulated_time = current.get("simulated_time")
        time_scale = current.get("time_scale")
        is_replay = data_mode == "replay"
        if is_replay:
            sim_fmt = _format_utc_time(simulated_time) or (data_date or "today")
            scale_suffix = (
                f" ({time_scale:g}x)"
                if isinstance(time_scale, (int, float)) and time_scale > 0
                else " (PAUSED)"
                if time_scale == 0
                else ""
            )
            mode_label = f"REPLAY • {sim_fmt}{scale_suffix}"
            mode_class = "mode-pill mono replay"
        elif data_mode:
            mode_label = f"{str(data_mode).upper()} • {data_date or 'today'}"
            mode_class = "mode-pill mono live"
        else:
            mode_label = "Waiting for data..."
            mode_class = "mode-pill mono"

        return (
            _build_sentiment_figure(
                snap["signal_history"], snap["trigger_history"], is_replay=is_replay
            ),
            _build_trigger_rows(snap["trigger_history"]),
            profile_label,
            readout,
            mode_label,
            mode_class,
            _build_blend_bars(snap["blend_weights"]),
        )

    dash_app.clientside_callback(
        """
        function(val) {
            if (window.jungleAudio && val !== undefined && val !== null) {
                window.jungleAudio.setVolume(val);
            }
            return window.dash_clientside.no_update;
        }
        """,
        Output("audio-status", "title"),
        Input("master-volume", "value"),
    )

    return dash_app
