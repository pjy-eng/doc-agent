"""图表：只读取 caseview 中已校验的数据；没有数据时由界面展示空状态，不补造数据。"""
from __future__ import annotations

import plotly.graph_objects as go

PALETTE = ["#2a78d6", "#e8743b", "#19a979", "#945ecf", "#ed4a7b", "#13a4b4", "#525df4", "#bf399e"]


def timeline_figure(view: dict, date_range: tuple[str, str] | None = None, check_date: str | None = None) -> go.Figure | None:
    """date_range 只决定初始显示窗口（可在图上缩放/拖动看到全部点），不删除数据。"""
    ev = view.get("timeline") or []
    if not ev:
        return None
    docs = list(dict.fromkeys(e["doc_id"] for e in ev))
    lanes = list(dict.fromkeys(e["type_label"] for e in sorted(ev, key=lambda x: x["date"])))
    fig = go.Figure()
    for i, did in enumerate(docs):
        es = [e for e in ev if e["doc_id"] == did]
        fig.add_trace(go.Scatter(
            x=[e["date"] for e in es], y=[e["type_label"] for e in es], mode="markers",
            name=f"{did} {es[0]['doc_name'][:22]}",
            marker=dict(size=13, color=PALETTE[i % len(PALETTE)], line=dict(width=1, color="white")),
            customdata=[[e["fact_id"], e["doc_name"], (e["sources"][0]["location_label"] if e["sources"] else ""),
                         (e["sources"][0]["quote"][:60] if e["sources"] else "")] for e in es],
            hovertemplate="<b>%{x}</b> %{y}<br>%{customdata[1]} · %{customdata[2]}<br>“%{customdata[3]}”<extra></extra>",
        ))
    fig.update_layout(height=max(320, 70 + 42 * len(lanes)), margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", y=-0.18), hovermode="closest",
                      yaxis=dict(categoryorder="array", categoryarray=lanes[::-1], title=None),
                      xaxis=dict(title=None, type="date", gridcolor="#eef2f6"), plot_bgcolor="white")
    if date_range:
        fig.update_xaxes(range=list(date_range))
    if check_date:
        fig.add_vline(x=check_date, line=dict(color="#c0392b", width=1.5, dash="dash"))
        fig.add_annotation(x=check_date, y=1.02, yref="paper", text=f"核对日期 {check_date}", showarrow=False,
                           font=dict(color="#c0392b", size=11), xanchor="left")
    return fig


def events_overview(events: list[dict], check_date) -> go.Figure | None:
    """Compact chronological overview; risk events are red and the review date is marked."""
    rows = [e for e in events if e.get("date")]
    if not rows:
        return None
    normal = [e for e in rows if not e.get("risk") and not e.get("expired")]
    risk = [e for e in rows if e.get("risk") or e.get("expired")]
    fig = go.Figure()
    for label, subset, color in (("一般事件", normal, "#4f81bd"), ("风险事件", risk, "#c0392b")):
        if subset:
            fig.add_trace(go.Scatter(x=[e["date"] for e in subset], y=[0] * len(subset), mode="markers", name=label,
                                     marker=dict(size=13, color=color),
                                     customdata=[[e.get("title", ""), e.get("doc_name", "")] for e in subset],
                                     hovertemplate="<b>%{x}</b><br>%{customdata[0]}<br>%{customdata[1]}<extra></extra>"))
    fig.update_layout(height=190, margin=dict(l=12, r=12, t=20, b=10), plot_bgcolor="white", hovermode="closest",
                      yaxis=dict(visible=False, range=[-.7, .7]), xaxis=dict(title=None, type="date", gridcolor="#eef2f6"),
                      legend=dict(orientation="h", y=1.15))
    if check_date:
        fig.add_vline(x=str(check_date), line=dict(color="#222", width=1.5, dash="dash"))
        fig.add_annotation(x=str(check_date), y=1, yref="paper", text="核对日期", showarrow=False, yshift=8, font=dict(size=10))
    return fig
