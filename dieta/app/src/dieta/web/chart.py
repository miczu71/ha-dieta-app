"""Wykresy (waga, skład ciała, aktywność) jako SVG renderowane po stronie serwera (bez JS)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median

from ..store import ActivityDay, BodyRow

W, H = 600, 180
PAD_L, PAD_R, PAD_T, PAD_B = 40, 12, 12, 24
TIP_H = 26  # miejsce nad wykresem słupkowym na dymek z wartością
ACTIVITY_DAYS = 90  # okno wykresów aktywności z Garmina, z dzisiejszym dniem
MEDIAN_DAYS = 28  # okno mediany spalonych kcal (dni przed ocenianym)
MEDIAN_MIN_DAYS = 14  # mniej pełnych dni w oknie → dzień bez mediany
Bar = tuple[date, int, str, str]  # dzień, wartość, klasa słupka, tekst dymka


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


def steps_level(steps: int, goal: int | None) -> int | None:
    """Poziom kroków wobec celu: 1 gdy <50%, 2 gdy 50–99%, 3 gdy >=100%; bez celu None (neutralny)."""
    if not goal:
        return None
    if steps * 2 < goal:
        return 1
    if steps >= goal:
        return 3
    return 2


def rolling_median(rows: list[ActivityDay]) -> dict[date, int]:
    """Mediana burned_kcal z pełnych dni w oknie [d-MEDIAN_DAYS, d-1] dla każdego dnia d z ``rows``.

    Dzień d nie wchodzi do własnej mediany. Mniej niż ``MEDIAN_MIN_DAYS`` pełnych dni
    z kcal → dnia brak w wyniku.
    Mediana zaokrąglona do całych kcal.
    """
    known = {r.day: r.burned_kcal for r in rows if r.complete and r.burned_kcal is not None}
    out: dict[date, int] = {}
    for d in {r.day for r in rows}:
        vals = [
            known[d - timedelta(days=i)] for i in range(1, MEDIAN_DAYS + 1) if d - timedelta(days=i) in known
        ]
        if len(vals) >= MEDIAN_MIN_DAYS:
            out[d] = round(median(vals))
    return out


def kcal_level(v: int, median_kcal: int | None) -> int | None:
    """Poziom kcal wobec mediany: 1 gdy <90%, 2 gdy 90–110% włącznie, 3 gdy >110%; bez mediany None."""
    if median_kcal is None:
        return None
    if v * 100 < median_kcal * 90:
        return 1
    if v * 100 > median_kcal * 110:
        return 3
    return 2


def _kcal_diff_pct(v: int, median_kcal: int) -> int:
    """Odchylenie od mediany w %, zaokrąglone tak, by nie przeczyło progom z ``kcal_level``."""
    pct = round((v - median_kcal) * 100 / median_kcal)
    level = kcal_level(v, median_kcal)
    if level == 1:
        return min(pct, -11)
    if level == 3:
        return max(pct, 11)
    return max(-10, min(pct, 10))


def _bar_chart(
    bars: list[Bar],
    d0: date,
    d1: date,
    label: str,
    ref: list[tuple[date, int]],
) -> str:
    """SVG słupkowy; oś X po dacie ``d0``..``d1``, oś Y od zera.

    ``ref``: linia odniesienia (schodkowa, po dniach z osi); przerwa w dniach = nowy podścieżka M.
    Najechanie albo stuknięcie w kolumnę dnia pokazuje dymek, samym CSS.
    """
    ref = [(d, v) for d, v in ref if d0 <= d <= d1]
    hi = max([v for _, v, _, _ in bars] + [v for _, v in ref])
    pw, ph = W - PAD_L - PAD_R, H - PAD_T - PAD_B
    slot = pw / ((d1 - d0).days + 1)
    width = min(slot * 0.8, 24.0)

    def y(v: int) -> float:
        return H - PAD_B - ph * v / (hi or 1)

    def column(d: date, v: int, cls: str, tip: str) -> str:
        left = PAD_L + slot * (d - d0).days
        x = left + (slot - width) / 2
        return (
            '<g class="wc-b" tabindex="-1">'
            f'<rect class="wc-hit" x="{left:.1f}" y="{PAD_T}" width="{slot:.1f}" height="{ph}"/>'
            f'<rect x="{x:.1f}" y="{y(v):.1f}" width="{width:.1f}" '
            f'height="{H - PAD_B - y(v):.1f}" class="{cls}"/>'
            f'<text x="{W - PAD_R}" y="-4" class="wc-tip" text-anchor="end">{tip}</text></g>'
        )

    refpath = ""
    if ref:
        segs: list[str] = []
        prev: date | None = None
        for d, v in ref:
            x0 = PAD_L + slot * (d - d0).days
            move = "L" if prev is not None and (d - prev).days == 1 else "M"
            segs.append(f"{move}{x0:.1f},{y(v):.1f} L{x0 + slot:.1f},{y(v):.1f}")
            prev = d
        refpath = f'<path d="{" ".join(segs)}" class="wc-ref"/>'

    labels = (
        f'<text x="{PAD_L - 6}" y="{PAD_T + 4}" class="wc-t" text-anchor="end">{hi}</text>'
        f'<text x="{PAD_L - 6}" y="{H - PAD_B}" class="wc-t" text-anchor="end">0</text>'
        f'<text x="{PAD_L}" y="{H - 6}" class="wc-t">{d0.strftime("%d.%m")}</text>'
        f'<text x="{W - PAD_R}" y="{H - 6}" class="wc-t" text-anchor="end">{d1.strftime("%d.%m")}</text>'
    )
    return (
        f'<svg viewBox="0 {-TIP_H} {W} {H + TIP_H}" class="wc" role="img" aria-label="{label}">'
        f'<line x1="{PAD_L}" y1="{H - PAD_B}" x2="{W - PAD_R}" y2="{H - PAD_B}" class="wc-ax"/>'
        f"{''.join(column(*b) for b in bars)}{refpath}{labels}</svg>"
    )


def _bar(d: date, v: int, text: str, complete: bool, level: int | None) -> Bar:
    """Słupek dnia: niepełny bez oceny; pełny z poziomem (wc-l1..3) albo neutralny."""
    if not complete:
        cls = "wc-bar wc-bar-partial"
    elif level is None:
        cls = "wc-bar"
    else:
        cls = f"wc-bar wc-l{level}"
    tip = f"{d.strftime('%d.%m')} · {text}" + ("" if complete else " (niepełny)")
    return d, v, cls, tip


def activity_chart(history: list[ActivityDay], since: date | None = None) -> str:
    """Dwa wykresy słupkowe z podpisami: spalone kcal i kroki; pusty ciąg, gdy brak danych.

    Wykres pokazuje dni od ``since`` (domyślnie wszystkie); wcześniejsze służą tylko medianie kcal.
    """
    rows = [r for r in history if since is None or r.day >= since]
    medians = rolling_median(history)

    kcal_bars: list[Bar] = []
    kcal_ref: list[tuple[date, int]] = []
    steps_bars: list[Bar] = []
    for r in rows:
        if (v := r.burned_kcal) is not None:
            med = medians.get(r.day)
            text = f"{v} kcal"
            if med is not None:
                kcal_ref.append((r.day, med))
                if r.complete:  # niepełny dzień bez oceny: sama wartość
                    text += f" ({_kcal_diff_pct(v, med):+d}% vs mediana)"
            kcal_bars.append(_bar(r.day, v, text, r.complete, kcal_level(v, med)))
        if (steps := r.worn_steps) is not None:
            goal = r.steps_goal
            text = f"kroki {steps}"
            if goal and r.complete:
                text += f" / cel {goal} ({steps * 100 // goal}%)"  # w dół: 100% = cel osiągnięty
            steps_bars.append(_bar(r.day, steps, text, r.complete, steps_level(steps, goal)))
    days = [b[0] for b in kcal_bars + steps_bars]
    if not days:
        return ""
    d0, d1 = min(days), max(days)  # wspólna oś: oba wykresy pokazują te same daty jeden pod drugim
    steps_ref = [(r.day, r.steps_goal) for r in rows if r.steps_goal]

    parts = []
    for bars, ref, label, caption in (
        (
            kcal_bars,
            kcal_ref,
            "Wykres spalonych kcal na dzień",
            f"Spalone kcal na dzień (ostatnie {ACTIVITY_DAYS} dni). "
            f"Kolory: &lt;90% / 90–110% / &gt;110% mediany z {MEDIAN_DAYS} poprzednich pełnych dni, "
            "linia = mediana; szary: brak mediany; wyróżniony słupek: dzień niepełny.",
        ),
        (
            steps_bars,
            steps_ref,
            "Wykres kroków na dzień",
            f"Kroki na dzień (ostatnie {ACTIVITY_DAYS} dni). "
            "Kolory: &lt;50% / 50–99% / ≥100% celu, linia = cel dnia; "
            "szary: brak celu; wyróżniony słupek: dzień niepełny.",
        ),
    ):
        if bars:
            parts.append(
                f'<div class="dz-chart">{_bar_chart(bars, d0, d1, label, ref)}</div>'
                f'<p class="dz-sub">{caption}</p>'
            )
    return "".join(parts)
