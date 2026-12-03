"""Wykresy (waga, skład ciała, aktywność) jako SVG renderowane po stronie serwera (bez JS)."""

from __future__ import annotations

from datetime import date, datetime

from ..store import ActivityDay, BodyRow

W, H = 600, 180
PAD_L, PAD_R, PAD_T, PAD_B = 40, 12, 12, 24
TIP_H = 26  # miejsce nad wykresem słupkowym na dymek z wartością


def _path(pts: list[tuple[float, float]]) -> str:
    return " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))


def weight_chart(points: list[tuple[date, float]], trend: list[tuple[date, float]]) -> str:
    """SVG: punkty wagi + linia średniej 7-dniowej; pusty ciąg, gdy brak danych."""
    if not points:
        return ""
    days = [p[0] for p in points]
    d0, d1 = min(days), max(days)
    span = max((d1 - d0).days, 1)
    values = [p[1] for p in points] + [t[1] for t in trend]
    lo, hi = min(values), max(values)
    if hi - lo < 1.0:
        mid = (hi + lo) / 2
        lo, hi = mid - 0.5, mid + 0.5
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def xy(d: date, v: float) -> tuple[float, float]:
        return PAD_L + pw * (d - d0).days / span, PAD_T + ph * (1 - (v - lo) / (hi - lo))

    dots = "".join(
        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" class="wc-dot"/>' for x, y in (xy(d, v) for d, v in points)
    )
    line = f'<path d="{_path([xy(d, v) for d, v in trend])}" class="wc-line" fill="none"/>' if trend else ""
    labels = (
        f'<text x="{PAD_L - 6}" y="{PAD_T + 4}" class="wc-t" text-anchor="end">{hi:.1f}</text>'
        f'<text x="{PAD_L - 6}" y="{H - PAD_B}" class="wc-t" text-anchor="end">{lo:.1f}</text>'
        f'<text x="{PAD_L}" y="{H - 6}" class="wc-t">{d0.strftime("%d.%m")}</text>'
        f'<text x="{W - PAD_R}" y="{H - 6}" class="wc-t" text-anchor="end">{d1.strftime("%d.%m")}</text>'
    )
    return (
        f'<svg viewBox="0 0 {W} {H}" class="wc" role="img" aria-label="Wykres wagi z średnią 7 dni">'
        f'<line x1="{PAD_L}" y1="{H - PAD_B}" x2="{W - PAD_R}" y2="{H - PAD_B}" class="wc-ax"/>'
        f"{line}{dots}{labels}</svg>"
    )


BODY_DAYS = 90


def body_chart(rows: list[BodyRow]) -> str:
    """SVG: % tłuszczu (linia ciągła) i % mięśni (przerywana) z ostatnich 90 dni; pusty ciąg bez danych."""
    dated = [
        (datetime.fromtimestamp(r.ts).date(), r)
        for r in rows
        if r.fat_pct is not None or r.muscle_share_pct is not None
    ]
    if not dated:
        return ""
    last = max(d for d, _ in dated)
    dated = [(d, r) for d, r in dated if (last - d).days < BODY_DAYS]
    fat = [(d, float(r.fat_pct)) for d, r in dated if r.fat_pct is not None]
    muscle = [(d, r.muscle_share_pct) for d, r in dated if r.muscle_share_pct is not None]
    d0 = min(d for d, _ in dated)
    span = max((last - d0).days, 1)
    values = [v for _, v in fat + muscle]
    lo, hi = min(values), max(values)
    if hi - lo < 1.0:
        mid = (hi + lo) / 2
        lo, hi = mid - 0.5, mid + 0.5
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B

    def xy(d: date, v: float) -> tuple[float, float]:
        return PAD_L + pw * (d - d0).days / span, PAD_T + ph * (1 - (v - lo) / (hi - lo))

    def line(series: list[tuple[date, float]], cls: str) -> str:
        if not series:
            return ""
        pts = [xy(d, v) for d, v in series]
        dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" class="wc-dot"/>' for x, y in pts)
        return f'<path d="{_path(pts)}" class="{cls}" fill="none"/>{dots}'

    labels = (
        f'<text x="{PAD_L - 6}" y="{PAD_T + 4}" class="wc-t" text-anchor="end">{hi:.1f}</text>'
        f'<text x="{PAD_L - 6}" y="{H - PAD_B}" class="wc-t" text-anchor="end">{lo:.1f}</text>'
        f'<text x="{PAD_L}" y="{H - 6}" class="wc-t">{d0.strftime("%d.%m")}</text>'
        f'<text x="{W - PAD_R}" y="{H - 6}" class="wc-t" text-anchor="end">{last.strftime("%d.%m")}</text>'
    )
    return (
        f'<svg viewBox="0 0 {W} {H}" class="wc" role="img" aria-label="Skład ciała: tłuszcz i mięśnie w %">'
        f'<line x1="{PAD_L}" y1="{H - PAD_B}" x2="{W - PAD_R}" y2="{H - PAD_B}" class="wc-ax"/>'
        f"{line(fat, 'wc-line')}{line(muscle, 'wc-line wc-line-alt')}{labels}</svg>"
    )


def _bar_chart(bars: list[tuple[date, int, bool]], d0: date, d1: date, label: str, value: str) -> str:
    """SVG słupkowy: (dzień, wartość, pełny); oś X po dacie ``d0``..``d1``, oś Y od zera.

    Najechanie albo stuknięcie w kolumnę dnia pokazuje dymek ``value`` (wzór z ``{}``), samym CSS.
    """
    hi = max(v for _, v, _ in bars)
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B
    slot = pw / ((d1 - d0).days + 1)
    width = min(slot * 0.8, 24.0)

    def column(d: date, v: int, complete: bool) -> str:
        left = PAD_L + slot * (d - d0).days
        x = left + (slot - width) / 2
        h = ph * v / (hi or 1)
        cls = "wc-bar" if complete else "wc-bar wc-bar-partial"
        tip = f"{d.strftime('%d.%m')} · {value.format(v)}" + ("" if complete else " (niepełny)")
        return (
            '<g class="wc-b" tabindex="-1">'
            f'<rect class="wc-hit" x="{left:.1f}" y="{PAD_T}" width="{slot:.1f}" height="{ph}"/>'
            f'<rect x="{x:.1f}" y="{H - PAD_B - h:.1f}" width="{width:.1f}" height="{h:.1f}" class="{cls}"/>'
            f'<text x="{W - PAD_R}" y="-4" class="wc-tip" text-anchor="end">{tip}</text></g>'
        )

    labels = (
        f'<text x="{PAD_L - 6}" y="{PAD_T + 4}" class="wc-t" text-anchor="end">{hi}</text>'
        f'<text x="{PAD_L - 6}" y="{H - PAD_B}" class="wc-t" text-anchor="end">0</text>'
        f'<text x="{PAD_L}" y="{H - 6}" class="wc-t">{d0.strftime("%d.%m")}</text>'
        f'<text x="{W - PAD_R}" y="{H - 6}" class="wc-t" text-anchor="end">{d1.strftime("%d.%m")}</text>'
    )
    return (
        f'<svg viewBox="0 {-TIP_H} {W} {H + TIP_H}" class="wc" role="img" aria-label="{label}">'
        f'<line x1="{PAD_L}" y1="{H - PAD_B}" x2="{W - PAD_R}" y2="{H - PAD_B}" class="wc-ax"/>'
        f"{''.join(column(*b) for b in bars)}{labels}</svg>"
    )


def activity_chart(rows: list[ActivityDay]) -> str:
    """Dwa wykresy słupkowe z podpisami: spalone kcal i kroki; pusty ciąg, gdy brak danych."""
    kcal = [(r.day, r.burned_kcal, r.complete) for r in rows if r.burned_kcal is not None]
    steps = [(r.day, r.worn_steps, r.complete) for r in rows if r.worn_steps is not None]
    days = [b[0] for b in kcal + steps]
    if not days:
        return ""
    d0, d1 = min(days), max(days)  # wspólna oś: oba wykresy pokazują te same daty jeden pod drugim
    parts = []
    for bars, label, caption, value in (
        (kcal, "Wykres spalonych kcal na dzień", "Spalone kcal na dzień", "{} kcal"),
        (steps, "Wykres kroków na dzień", "Kroki na dzień", "kroki {}"),
    ):
        if bars:
            parts.append(
                f'<div class="dz-chart">{_bar_chart(bars, d0, d1, label, value)}</div>'
                f'<p class="dz-sub">{caption} (ostatnie 90 dni); wyróżniony słupek: dzień niepełny.</p>'
            )
    return "".join(parts)
