"""服务端 SVG 图表（无任何外部 JS/CDN 依赖，内网/私有化部署可用）。
颜色全部走 CSS 变量（--c-*），随页面明暗主题切换。"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence
from urllib.parse import quote
from xml.sax.saxutils import escape, quoteattr

SERIES = ["var(--c-fault)", "var(--c-ink)", "var(--c-sky)", "var(--c-ok)", "var(--c-low)", "var(--c-orient)",
          "#c2528a", "#1d8f9c", "#6a9a1f", "#8a4fd6", "#d8722a", "var(--c-muted)"]


def _nice_ticks(lo: float, hi: float, n: int = 5) -> List[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** int(f"{raw:e}".split("e")[1])
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=mag)
    out, t = [], int(lo // step) * step
    while t <= hi + 1e-9:
        if t >= lo - 1e-9:
            out.append(round(t, 6))
        t += step
    return out




def _text_px(text: str, size: float = 13.0) -> float:
    """粗略估算文字像素宽度：全角/CJK 按 1em，ASCII 按 0.55em。"""
    total = 0.0
    for ch in str(text):
        total += size if ord(ch) > 0x2E80 else size * 0.55
    return total


def _fit_text(text: str, max_px: float, size: float = 13.0) -> str:
    """按像素宽度截断并加省略号——比按字符数截断更不容易在边缘被裁掉。"""
    text = str(text)
    if _text_px(text, size) <= max_px:
        return text
    ell = "…"
    out = ""
    for ch in text:
        if _text_px(out + ch + ell, size) > max_px:
            break
        out += ch
    return (out + ell) if out else ell



def _label_indices(n: int, max_labels: int = 8) -> list:
    """X 轴刻度均匀取样：既包含首尾，也避免"最后两天挤在一起"。"""
    if n <= 0:
        return []
    if n <= max_labels:
        return list(range(n))
    return sorted({round(i * (n - 1) / (max_labels - 1)) for i in range(max_labels)})


def line_chart(labels: Sequence[str], series: List[Dict], title: str = "", y_label: str = "",
               width: int = 640, height: int = 260, label_every: int = 4) -> str:
    """series: [{label, data: [float|None,...]}]；两条线时第 1 条为该串（粗、故障色）、第 2 条为群组中位（虚线）"""
    ml, mr, mt, mb = 56, 12, 26, 36
    W, H = width - ml - mr, height - mt - mb
    vals = [v for s in series for v in s["data"] if v is not None]
    lo, hi = (0.0, 1.0) if not vals else (min(0.0, min(vals)), (max(vals) or 1.0) * 1.08)
    ticks = _nice_ticks(lo, hi)
    hi = max(hi, ticks[-1]) if ticks else hi
    n = max(len(labels), 2)
    sx = lambda i: ml + i * W / (n - 1)
    sy = lambda v: mt + H - (v - lo) / (hi - lo) * H
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img" aria-label={quoteattr(str(title))}>']
    if title:
        p.append(f'<text x="{ml}" y="15" class="t">{escape(title)}</text>')
    for t in ticks:
        y = sy(t)
        p.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + W}" y2="{y:.1f}" class="grid"/>')
        p.append(f'<text x="{ml - 6}" y="{y + 4:.1f}" text-anchor="end" class="ax">{t:g}</text>')
    for i in _label_indices(len(labels)):
        lab = labels[i]
        anchor = "start" if i == 0 else ("end" if i == n - 1 else "middle")
        p.append(f'<text x="{sx(i):.1f}" y="{mt + H + 14}" text-anchor="{anchor}" class="ax">{escape(str(lab))}</text>')
    if y_label:
        if title:
            p.append(f'<text x="{width - mr}" y="15" text-anchor="end" class="ax">{escape(y_label)}</text>')
        else:
            p.append(f'<text x="{ml}" y="15" class="ax">{escape(y_label)}</text>')
    p.append(f'<line x1="{ml}" y1="{mt + H}" x2="{ml + W}" y2="{mt + H}" class="axis"/>')
    many = len(series) > 2
    for k, s in enumerate(series):
        color = SERIES[k % len(SERIES)] if many else ("var(--c-fault)" if k == 0 else "var(--c-ink)")
        sw = 2.4 if (k == 0 and not many) else 1.4
        dash = ' stroke-dasharray="6 4"' if (k == 1 and not many) else ""
        segs, d = [], ""
        for i, v in enumerate(s["data"]):
            if v is None:
                if d:
                    segs.append(d)
                d = ""
                continue
            d += f'{"M" if not d else "L"}{sx(i):.1f} {sy(v):.1f} '
        if d:
            segs.append(d)
        for path in segs:
            p.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{sw}" stroke-linejoin="round"{dash}/>')
    # 单序列且图例文字就是单位时（如"元"），不再重复画图例
    draw_legend = not (len(series) == 1 and (not y_label or str(series[0].get("label")) == y_label))
    x = ml
    for k, s in enumerate(series[:8] if draw_legend else []):
        color = SERIES[k % len(SERIES)] if many else ("var(--c-fault)" if k == 0 else "var(--c-ink)")
        p.append(f'<rect x="{x}" y="{height - 11}" width="14" height="3" fill="{color}"/>')
        p.append(f'<text x="{x + 18}" y="{height - 7}" class="lg">{escape(str(s["label"]))}</text>')
        x += 18 + 7 * len(str(s["label"])) + 14
    p.append("</svg>")
    return "".join(p)


def bar_chart(labels: Sequence[str], values: Sequence[Optional[float]], weather: Sequence[str], title: str = "",
              hlines: Sequence[float] = (-3.0, -5.0), width: int = 640, height: int = 260, y_min: float = -15,
              y_max: float = 5, y_suffix: str = "%", show_weather: bool = True) -> str:
    """条形趋势：默认是"按天偏差"（百分比 + 天气着色 + 阈值虚线）；
    计数类（如每月新增案例）传 y_suffix=""、show_weather=False，避免出现"0%/50%"和天气图例。
    """
    ml, mr, mt, mb = 56, 12, 26, 40
    W, H = width - ml - mr, height - mt - mb
    vals = [v for v in values if v is not None]
    lo = max(min(y_min, min(vals) if vals else y_min), -100.0)
    hi = max(y_max, max(vals) if vals else y_max)
    sy = lambda v: mt + H - (max(v, lo) - lo) / (hi - lo) * H
    n = max(len(labels), 1)
    bw = max(2.0, W / n * 0.68)
    sx = lambda i: ml + (i + 0.5) * W / n
    wcolor = {"clear": "var(--c-clear)", "cloudy": "var(--c-cloudy)"}
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img" aria-label={quoteattr(str(title))}>']
    if title:
        p.append(f'<text x="{ml}" y="15" class="t">{escape(title)}</text>')
    for t in _nice_ticks(lo, hi, 6):
        y = sy(t)
        p.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + W}" y2="{y:.1f}" class="grid"/>')
        p.append(f'<text x="{ml - 6}" y="{y + 4:.1f}" text-anchor="end" class="ax">{t:g}{y_suffix}</text>')
    for hl in hlines:
        if lo <= hl <= hi:
            y = sy(hl)
            p.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + W}" y2="{y:.1f}" stroke="var(--c-fault)" stroke-dasharray="4 3"/>')
            p.append(f'<text x="{ml + W}" y="{y - 3:.1f}" text-anchor="end" class="ax" fill="var(--c-fault)">{hl:g}{y_suffix}</text>')
    y0 = sy(0)
    p.append(f'<line x1="{ml}" y1="{y0:.1f}" x2="{ml + W}" y2="{y0:.1f}" class="axis"/>')
    for i, (v, w) in enumerate(zip(values, weather)):
        if v is None:
            continue
        y = sy(v)
        top, h = min(y, y0), abs(y - y0)
        color = wcolor.get(w, "var(--c-dim)") if show_weather else "var(--c-sky)"
        tip = f"{escape(str(labels[i]))} {w}: {v:+.1f}%" if show_weather else f"{escape(str(labels[i]))}: {v:,.0f}"
        p.append(f'<rect x="{sx(i) - bw / 2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(h, 1):.1f}" fill="{color}" rx="1">'
                 f'<title>{tip}</title></rect>')
        if not show_weather and h > 6:
            p.append(f'<text x="{sx(i):.1f}" y="{top - 5:.1f}" text-anchor="middle" class="ax">{int(v)}</text>')
    for i in _label_indices(n):
        if i >= len(labels):
            continue
        anchor = "start" if i == 0 else ("end" if i == n - 1 else "middle")
        p.append(f'<text x="{sx(i):.1f}" y="{mt + H + 14}" text-anchor="{anchor}" class="ax">{escape(str(labels[i])[5:])}</text>')
    if show_weather:
        x = ml
        for c, t in (("var(--c-clear)", "晴好天"), ("var(--c-cloudy)", "多云"), ("var(--c-dim)", "阴雨/缺数据")):
            p.append(f'<rect x="{x}" y="{height - 12}" width="12" height="8" fill="{c}" rx="1"/>'
                     f'<text x="{x + 16}" y="{height - 4}" class="lg">{t}</text>')
            x += 16 + 7 * len(t) + 16
    p.append("</svg>")
    return "".join(p)


def hbar_chart(rows: List[Dict], value_key: str = "value", label_key: str = "label", unit: str = "",
               width: int = 420, href_key: str = "") -> str:
    """横向条形图（损失台账按站/按案例）。href_key 让每一行可下钻（SVG <a> 包住整行）。"""
    if not rows:
        return '<p class="empty">暂无数据</p>'
    mx = max((r[value_key] or 0) for r in rows) or 1
    rh, gap, ml = 20, 7, 132
    height = len(rows) * (rh + gap) + 8
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img">']
    for i, r in enumerate(rows):
        y = 4 + i * (rh + gap)
        w = max(2, (r[value_key] or 0) / mx * (width - ml - 90))
        href = r.get(href_key) if href_key else ""
        if href:
            p.append(f'<a href="{escape(str(href))}">')
        label = _fit_text(r[label_key], ml - 22)
        p.append(f'<text x="{ml - 10}" y="{y + rh - 6}" text-anchor="end" class="lb">{escape(label)}</text>')
        p.append(f'<rect x="{ml}" y="{y}" width="{w:.1f}" height="{rh}" rx="3" '
                 f'fill="{r.get("color", "var(--c-low)")}"/>')
        p.append(f'<text x="{ml + w + 8:.1f}" y="{y + rh - 6}" class="lb">{r[value_key]:,.0f}{unit}</text>')
        if href:
            p.append("</a>")
    p.append("</svg>")
    return "".join(p)


def dev_color(dev: Optional[float], zero: bool = False, nodata: bool = False) -> str:
    """热力图配色：偏差 → 语义色"""
    if nodata:
        return "var(--c-cell-na)"
    if zero or (dev is not None and dev <= -0.5):
        return "var(--c-cell-dead)"
    if dev is None:
        return "var(--c-cell-sampled)"
    if dev <= -0.15:
        return "var(--c-cell-bad)"
    if dev <= -0.05:
        return "var(--c-cell-low)"
    if dev <= -0.03:
        return "var(--c-cell-watch)"
    return "var(--c-cell-ok)"


def heatmap(inverters: List[Dict], max_pv: int, cell: int = 22, gap: int = 4, label_w: int = 128,
            sparse: bool = False) -> str:
    """电站组串热力图：行 = 逆变器，列 = pv 编号；格子颜色 = 今日互比偏差，描边 = 在办案例分级。
    inverters: [{inverter_id, name, cells: {pv_index: {dev, zero, grade, string_id, cause, nodata}}}]"""
    cols = max(max_pv, 1)
    width = label_w + cols * (cell + gap) + 8
    height = 22 + len(inverters) * (cell + gap) + 6
    p = [f'<svg class="heat" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="组串热力图">']
    for c in range(cols):
        if c % 2 == 0 or cols <= 16:
            p.append(f'<text x="{label_w + c * (cell + gap) + cell / 2:.1f}" y="12" text-anchor="middle" class="ax">pv{c + 1}</text>')
    for r, inv in enumerate(inverters):
        y = 20 + r * (cell + gap)
        name = _fit_text(inv.get("name") or inv["inverter_id"], label_w - 18)
        p.append(f'<text x="{label_w - 8}" y="{y + cell - 6}" text-anchor="end" class="lb">{escape(name)}</text>')
        for c in range(cols):
            x = label_w + c * (cell + gap)
            info = inv["cells"].get(c + 1)
            if info is None:
                if not sparse:          # 只看异常时连空洞格子也不画，异常串才不会淹没在灰格里
                    p.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" class="cell-void"/>')
                continue
            fill = dev_color(info.get("dev"), info.get("zero", False), info.get("nodata", False))
            stroke = ""
            g = info.get("grade")
            if g in ("A", "B"):
                stroke = f' stroke="var(--c-{"fault" if g == "A" else "low"})" stroke-width="2.5"'
            elif g in ("C", "D", "E"):
                stroke = ' stroke="var(--c-ink)" stroke-width="1.5" stroke-dasharray="3 2"'
            dev = info.get("dev")
            tip = f'{info["string_id"]}  偏差 {dev:+.1%}' if dev is not None else f'{info["string_id"]}  {"无数据" if info.get("nodata") else "已采样，待建立基线"}'
            if g:
                tip += f'  [{g}] {info.get("cause") or ""}'
            # 属性值必须用 quoteattr（escape 不转义引号）：string_id 来自导入的 CSV，可含引号
            href = quoteattr("/string/" + quote(str(info["string_id"]), safe=""))
            p.append(f'<a href={href}><rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{fill}"{stroke}><title>{escape(tip)}</title></rect></a>')
    p.append("</svg>")
    return "".join(p)


def calendar_heatmap(values: Dict[str, float], year: int, month: int, *, title: str = "", unit: str = "",
                     cell: int = 38, gap: int = 6, label_w: int = 44, href_template: str = "") -> str:
    """月度日历热力图：每个格子是一天，颜色深浅 = 当天的值（例如损失元/案例数）。

    管理者看"这个月哪几天在漏钱"最直观；数值按分位数分 5 档，避免个别极端值把整月压平。
    """
    import calendar as _cal
    from datetime import date as _date

    first = _date(year, month, 1)
    days = _cal.monthrange(year, month)[1]
    vals = [float(values.get(_date(year, month, d).isoformat(), 0) or 0) for d in range(1, days + 1)]
    positive = sorted(v for v in vals if v > 0)
    if positive:
        cuts = [positive[min(int(len(positive) * q), len(positive) - 1)] for q in (0.25, 0.5, 0.75, 0.95)]
    else:
        cuts = [0, 0, 0, 0]
    colors = ["var(--c-cell-na)", "var(--c-cell-ok)", "var(--c-cell-watch)", "var(--c-cell-low)",
              "var(--c-cell-bad)", "var(--c-cell-dead)"]

    def bucket(v: float) -> int:
        if v <= 0:
            return 1
        for i, c in enumerate(cuts):
            if v <= c:
                return min(i + 2, 5)
        return 5

    # 周一为第一列
    lead = (first.weekday()) % 7
    weeks = (lead + days + 6) // 7
    width = label_w + 7 * (cell + gap)
    height = 26 + weeks * (cell + gap)
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img" aria-label={quoteattr(title or f"{year}-{month:02d}")}>']
    if title:
        p.append(f'<text x="0" y="12" class="t">{escape(title)}</text>')
    for c, name in enumerate(("一", "二", "三", "四", "五", "六", "日")):
        x = label_w + c * (cell + gap) + cell / 2
        p.append(f'<text x="{x:.1f}" y="24" text-anchor="middle" class="ax">{name}</text>')
    for i in range(days):
        d = i + 1
        slot = lead + i
        row, col = divmod(slot, 7)
        x = label_w + col * (cell + gap)
        y = 28 + row * (cell + gap)
        v = vals[i]
        tip = f"{year}-{month:02d}-{d:02d}：{v:,.0f}{unit}"
        href = href_template.format(date=f"{year}-{month:02d}-{d:02d}") if href_template else ""
        if href:
            p.append(f'<a href="{escape(href)}">')
        p.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="4" fill="{colors[bucket(v)]}" '
                 f'stroke="var(--line)" stroke-width="0.5"><title>{escape(tip)}</title></rect>')
        p.append(f'<text x="{x + cell / 2:.1f}" y="{y + cell - 8}" text-anchor="middle" class="ax">{d}</text>')
        if href:
            p.append("</a>")
    p.append("</svg>")
    return "".join(p)


def funnel_steps(steps: List[Dict], *, width: int = 760, href_key: str = "") -> str:
    """闭环漏斗：每层一个横条，宽度 ∝ 数量，右侧标数量与转化率，下方标中位停留天数。"""
    if not steps:
        return '<p class="empty">暂无数据</p>'
    top = max((s["n"] for s in steps), default=1) or 1
    rh, gap, ml, mr = 30, 8, 92, 270
    height = len(steps) * (rh + gap) + 6
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img" aria-label={quoteattr("闭环漏斗")}>']
    for i, s in enumerate(steps):
        y = 3 + i * (rh + gap)
        w = max(3.0, (s["n"] / top) * (width - ml - mr))
        href = s.get(href_key) if href_key else ""
        if href:
            p.append(f'<a href="{escape(str(href))}">')
        p.append(f'<text x="{ml - 8}" y="{y + rh - 9}" text-anchor="end" class="lb">{escape(s["label"])}</text>')
        p.append(f'<rect x="{ml}" y="{y}" width="{w:.1f}" height="{rh}" rx="4" fill="{s.get("color", "var(--c-sky)")}"/>')
        conv = ""
        if i and steps[i - 1]["n"]:
            conv = f"（{s['n'] / steps[i - 1]['n']:.0%}）"
        dwell = f" · {s['dwell']:.1f} 天" if s.get("dwell") is not None else ""
        # 固定右侧列（不随条长移动），长文本才不会被画布右边裁掉
        p.append(f'<text x="{width - mr + 6}" y="{y + rh - 9}" class="lb">{s["n"]} 例{conv}{dwell}</text>')
        if href:
            p.append("</a>")
    p.append("</svg>")
    return "".join(p)


def event_timeline(rows: List[Dict], day: str, *, width: int = 780, lane: int = 22) -> str:
    """一天的事件时间轴：每个事件一条横条（opened_at → last_at），颜色 = 状态/严重度。

    现场排障时最想知道的是"上午 10 点那台机同时跳了哪些通道、持续了多久"，
    表格看不出来，时间轴一眼就清楚。
    """
    from datetime import datetime, timedelta

    if not rows:
        return '<p class="empty">这一天没有周期事件</p>'
    base = datetime.fromisoformat(day + "T00:00:00")
    span = 24 * 3600.0
    ml, mr, mt = 150, 14, 24
    W = width - ml - mr
    height = mt + len(rows) * (lane + 4) + 18
    x = lambda t: ml + max(0.0, min(1.0, (t - base).total_seconds() / span)) * W
    p = [f'<svg class="chart" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
         f'width="{width}" height="{height}" role="img" aria-label={quoteattr("事件时间轴 " + day)}>']
    for h in range(0, 25, 2):
        gx = ml + h / 24 * W
        p.append(f'<line x1="{gx:.1f}" y1="{mt - 6}" x2="{gx:.1f}" y2="{height - 14}" stroke="var(--line)" stroke-width="1"/>')
        anchor = "start" if h == 0 else ("end" if h == 24 else "middle")
        p.append(f'<text x="{gx:.1f}" y="{mt - 10}" text-anchor="{anchor}" class="ax">{h:02d}</text>')
    for i, r in enumerate(rows):
        y = mt + i * (lane + 4)
        try:
            start = datetime.fromisoformat(str(r["opened_at"]))
            end = datetime.fromisoformat(str(r.get("last_at") or r["opened_at"]))
        except ValueError:
            continue
        if end < start:
            end = start
        x1, x2 = x(start), x(max(end, start + timedelta(minutes=15)))
        label = _fit_text(r.get("target_id") or "", ml - 20)
        p.append(f'<text x="{ml - 8}" y="{y + lane - 7}" text-anchor="end" class="lb">{escape(label)}</text>')
        tip = f'{r.get("kind", "")} {start:%H:%M}–{end:%H:%M}' + (f'（{r["state"]}）' if r.get("state") else "")
        p.append(f'<rect x="{x1:.1f}" y="{y}" width="{max(3.0, x2 - x1):.1f}" height="{lane}" rx="3" '
                 f'fill="{r.get("color", "var(--c-low)")}" opacity="0.9"><title>{escape(tip)}</title></rect>')
    p.append("</svg>")
    return "".join(p)


def sparkline(values: Sequence[Optional[float]], *, width: int = 132, height: int = 30,
              color: str = "var(--c-sky)", fill: bool = True) -> str:
    """迷你趋势线（KPI 卡片里的 7/14 天走势）：无坐标轴，只表达方向。"""
    vals = [float(v) for v in values if v is not None]
    if len(vals) < 2:
        return '<svg class="spark" width="%d" height="%d" role="img" aria-label="数据不足"></svg>' % (width, height)
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    n = len(vals)
    step = width / (n - 1)
    pts = [(i * step, height - 2 - (v - lo) / span * (height - 4)) for i, v in enumerate(vals)]
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    out = [f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
           f'role="img" aria-label="趋势">']
    if fill:
        area = f"0,{height} " + line + f" {width},{height}"
        out.append(f'<polygon points="{area}" fill="{color}" opacity="0.12"/>')
    out.append(f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="1.6" stroke-linejoin="round"/>')
    out.append(f'<circle cx="{pts[-1][0]:.1f}" cy="{pts[-1][1]:.1f}" r="2" fill="{color}"/>')
    out.append("</svg>")
    return "".join(out)
