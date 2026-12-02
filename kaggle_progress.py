#!/usr/bin/env python3
"""Update a Kaggle competition repository: fetch submissions + rank, redraw the two
hand-drawn charts, and refresh the status blocks in README.md / README.en.md.

Run from the repository root (the directory that holds competition.json).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path.cwd()
CFG_PATH = ROOT / "competition.json"
SUBS_CSV = ROOT / "results" / "submissions.csv"
LEADERBOARD_CSV = ROOT / "results" / "leaderboard.csv"
OUT_SCORE = ROOT / "docs" / "submit_history.svg"
OUT_RANK = ROOT / "docs" / "rank_history.svg"

INK = "#222222"
ORANGE = "#f4623a"
GREY = "#8a8a8a"
GOLD_BAND = "#f6e4ab"
SILVER_BAND = "#ececec"
BRONZE_BAND = "#f3ddcb"
OUTSIDE_BAND = "#fbfbfb"
FONT = ("'Comic Sans MS','Humor Sans','Chalkboard SE','Segoe Print',"
        "'Microsoft YaHei','PingFang SC','Noto Sans CJK SC',cursive")
W, H = 1000, 500
LEFT, RIGHT, TOP, BOTTOM = 112, 58, 86, 74

FIELDS = ["submitted_at", "score", "status", "note"]
LB_FIELDS = ["read_at", "rank", "n", "my_score"]


# --------------------------------------------------------------------------- helpers
def load_cfg():
    cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
    cfg.setdefault("better", "higher")
    cfg.setdefault("decimals", 4)
    cfg.setdefault("repo", "")
    cfg.setdefault("subtitle", cfg.get("title", ""))
    return cfg


def parse_ts(text: str) -> datetime:
    text = text.strip().replace("Z", "+00:00")
    if "." in text:
        head, tail = text.split(".", 1)
        tz = ""
        for i, ch in enumerate(tail):
            if ch in "+-" and i > 0:
                tz = tail[i:]
                tail = tail[:i]
                break
        text = head + "." + (tail + "000000")[:6] + tz
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        dt = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fmt_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_rows():
    if not SUBS_CSV.exists():
        return []
    with SUBS_CSV.open(newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if r.get("submitted_at")]


def save_rows(rows):
    rows.sort(key=lambda r: parse_ts(r["submitted_at"]))
    SUBS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SUBS_CSV.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in FIELDS})


def load_rank():
    if not LEADERBOARD_CSV.exists():
        return []
    rows = []
    with LEADERBOARD_CSV.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not row.get("read_at"):
                continue
            if not (row.get("rank") or "").isdigit() or not (row.get("n") or "").isdigit():
                continue
            rows.append({"t": parse_ts(row["read_at"]), "rank": int(row["rank"]), "n": int(row["n"])})
    rows.sort(key=lambda r: r["t"])
    return rows


# --------------------------------------------------------------------------- fetch
def fetch_submissions(cfg) -> int:
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    subs = api.competition_submissions(cfg["slug"])
    rows = load_rows()
    known = [(parse_ts(r["submitted_at"]), str(r["score"])) for r in rows]
    added = 0
    for s in subs:
        raw = s.public_score if s.public_score not in (None, "") else getattr(s, "private_score", None)
        if raw in (None, ""):
            continue
        try:
            score = float(raw)
        except (TypeError, ValueError):
            continue
        dt = s.date
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        status = getattr(s.status, "name", str(s.status)).split(".")[-1]
        if any(abs((dt - t).total_seconds()) <= 1 and sc == str(score) for t, sc in known):
            continue
        rows.append({"submitted_at": fmt_ts(dt), "score": str(score), "status": status,
                     "note": (s.description or "").strip()})
        known.append((dt, str(score)))
        added += 1
    save_rows(rows)
    return added


def fetch_rank(cfg) -> int:
    import requests

    user = os.environ.get("KAGGLE_USERNAME")
    key = os.environ.get("KAGGLE_KEY")
    if not user or not key:
        raise RuntimeError("KAGGLE_USERNAME / KAGGLE_KEY are not set")
    s = requests.Session()
    s.auth = (user, key)
    s.headers.update({"User-Agent": "Mozilla/5.0 (compatible; kaggle-progress/1.0)"})
    s.get(f"https://www.kaggle.com/competitions/{cfg['slug']}/leaderboard", timeout=40)
    data = None
    for page in (1, 2, 3):
        r = s.get("https://www.kaggle.com/api/v1/competitions/list",
                  params={"group": "entered", "page": page, "pageSize": 50}, timeout=60)
        if r.status_code != 200:
            continue
        batch = r.json() or []
        if not batch:
            break
        for c in batch:
            if c.get("ref", "").split("/")[-1] == cfg["slug"]:
                data = c
                break
        if data:
            break
    if not data:
        raise RuntimeError("competition not found in the entered list")
    rank = int(data.get("userRank") or 0)
    n = int(data.get("teamCount") or 0)
    if rank <= 0 or n <= 0:
        return 0
    existing = load_rank()
    now = datetime.now(timezone.utc)
    if existing and existing[-1]["rank"] == rank and existing[-1]["n"] == n:
        if (now - existing[-1]["t"]).total_seconds() < 50 * 60:
            return 0
    new_file = not LEADERBOARD_CSV.exists() or LEADERBOARD_CSV.stat().st_size == 0
    LEADERBOARD_CSV.parent.mkdir(parents=True, exist_ok=True)
    with LEADERBOARD_CSV.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LB_FIELDS, lineterminator="\n")
        if new_file:
            writer.writeheader()
        writer.writerow({"read_at": fmt_ts(now), "rank": rank, "n": n, "my_score": ""})
    return 1


# --------------------------------------------------------------------------- drawing
def esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def wobble(points, amp=1.0, step=6.0, seed=0.0):
    out = [points[0]]
    dist = 0.0
    for (xa, ya), (xb, yb) in zip(points, points[1:]):
        seg = math.hypot(xb - xa, yb - ya)
        n = max(1, int(seg / step))
        for i in range(1, n + 1):
            t = i / n
            fade = math.sin(math.pi * t) if i != n else 0.0
            d = dist + seg * t
            nx = amp * 0.55 * fade * math.sin(d * 0.043 + seed * 2.3)
            ny = amp * fade * (0.75 * math.sin(d * 0.055 + seed * 1.7)
                                + 0.25 * math.sin(d * 0.017 + seed * 4.1))
            out.append((xa + (xb - xa) * t + nx, ya + (yb - ya) * t + ny))
        dist += seg
    return out


def path_of(points):
    return "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def text(x, y, s, size, anchor="middle", fill=INK, weight="normal", rotate=None):
    transform = f' transform="rotate({rotate} {x:.1f} {y:.1f})"' if rotate else ""
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{transform}>{esc(s)}</text>')


def sketch_line(points, amp, width, seed, color=INK, opacity=1.0):
    return (f'<path d="{path_of(wobble(points, amp=amp, seed=seed))}" fill="none" '
            f'stroke="{color}" stroke-width="{width}" stroke-linecap="round" '
            f'stroke-linejoin="round" opacity="{opacity}"/>')


def axis_ticks(lo, hi):
    """Cover [lo, hi] with 3-6 round ticks; returns (lo, hi, ticks)."""
    if hi <= lo:
        hi = lo + 1
    span = hi - lo
    for step in (0.01, 0.02, 0.025, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25,
                 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000, 20000, 25000,
                 50000, 100000):
        start = math.floor(lo / step) * step
        end = math.ceil(hi / step) * step
        n = int(round((end - start) / step)) + 1
        if 3 <= n <= 6:
            return start, end, [round(start + i * step, 10) for i in range(n)]
        if step > span * 2:
            break
    start = math.floor(lo)
    end = math.ceil(hi)
    return start, end, [start, (start + end) / 2, end]


def month_day(dt):
    return dt.strftime("%b ") + str(dt.day)


def render_placeholder(title, subtitle, note_zh, note_en, out_path):
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">']
    out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>')
    out.append(text(W / 2, 46, title, 28))
    out.append(text(W / 2, 69, subtitle, 13, fill=GREY))
    out.append(f'<path d="{path_of(wobble([(LEFT, 150), (W - RIGHT, 150), (W - RIGHT, H - BOTTOM), (LEFT, H - BOTTOM), (LEFT, 150)], amp=1.4, seed=9.0))}" fill="none" stroke="{INK}" stroke-width="1.3" stroke-dasharray="6 6" opacity="0.5"/>')
    out.append(text(W / 2, H / 2 - 6, note_zh, 18, fill=GREY))
    out.append(text(W / 2, H / 2 + 22, note_en, 13, fill=GREY))
    out.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def render_chart(points, cfg, title, y_label, footer, beads=False, note=None):
    if len(points) < 2:
        return False
    t_min, t_max = points[0][0], points[-1][0]
    s_min = min(v for _, v in points)
    s_max = max(v for _, v in points)
    x_lo = datetime(t_min.year, t_min.month, t_min.day, tzinfo=timezone.utc)
    x_hi = t_max + timedelta(hours=12)
    if x_hi <= x_lo:
        x_hi = x_lo + timedelta(days=1)
    ticks = axis_ticks(s_min, s_max)
    y_lo, y_hi = ticks[0], ticks[1]
    ticks = ticks[2]
    if y_hi - y_lo < 1e-9:
        y_hi = y_lo + 1
    dec = int(cfg.get("decimals", 4))

    def fmt(v):
        if dec <= 0:
            return f"{v:,.0f}"
        return f"{v:,.{dec}f}"

    x0, x1 = LEFT, W - RIGHT
    y0, y1 = TOP, H - BOTTOM

    def sx(dt):
        return x0 + (dt - x_lo).total_seconds() / (x_hi - x_lo).total_seconds() * (x1 - x0)

    def sy(v):
        return y1 - (v - y_lo) / (y_hi - y_lo) * (y1 - y0)

    data = [(sx(t), sy(s)) for t, s in points]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(cfg["title"])}">']
    out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>')
    out.append(text((x0 + x1) / 2, 46, title, 28))
    out.append(text((x0 + x1) / 2, 69, cfg["subtitle"], 13, fill=GREY))
    out.append(sketch_line([(x0, y0 - 6), (x0, y1)], amp=1.3, width=1.8, seed=3.0))
    out.append(sketch_line([(x0 - 6, y1), (x1 + 8, y1)], amp=1.3, width=1.8, seed=7.0))
    for value in ticks:
        y = sy(value)
        out.append(sketch_line([(x0 - 7, y), (x0, y)], amp=0.6, width=1.4, seed=value))
        out.append(text(x0 - 12, y + 5, fmt(value), 14, anchor="end"))
    days = (x_hi.date() - x_lo.date()).days
    step_days = max(1, math.ceil(days / 5))
    tick_day = x_lo
    while tick_day < x_hi:
        x = sx(tick_day)
        out.append(sketch_line([(x, y1), (x, y1 + 7)], amp=0.6, width=1.4, seed=40 + tick_day.day))
        out.append(text(x, y1 + 28, month_day(tick_day), 14))
        tick_day += timedelta(days=step_days)
    out.append(text(32, (y0 + y1) / 2, y_label, 16, rotate=-90))
    out.append(text((x0 + x1) / 2, H - 22, "Date", 16))
    out.append(sketch_line(data, amp=2.0, width=2.7, seed=11.0, color=ORANGE))
    if beads:
        for x, y in data:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="1.9" fill="{ORANGE}"/>')
    if note:
        out.append(text(x0 + 26, y1 - 30, note, 12, anchor="start", fill=GREY))
    lx, lw, lh = x1 - 235, 220, 38
    frac_last = (data[-1][1] - y0) / max(y1 - y0, 1e-9)
    ly = (y1 - lh - 16) if frac_last < 0.45 else (y0 + 16)
    box = [(lx, ly), (lx + lw, ly), (lx + lw, ly + lh), (lx, ly + lh), (lx, ly)]
    out.append(f'<path d="{path_of(wobble(box, amp=1.0, seed=19.0))}" fill="#ffffff" stroke="{INK}" stroke-width="1.2" stroke-linejoin="round" opacity="0.95"/>')
    out.append(f'<rect x="{lx + 17}" y="{ly + 14}" width="10" height="10" fill="{ORANGE}"/>')
    out.append(text(lx + 38, ly + 25, cfg["repo"], 15, anchor="start"))
    out.append(text(x1, H - 8, footer, 10, anchor="end", fill=GREY))
    out.append("</svg>")
    OUT_SCORE.parent.mkdir(parents=True, exist_ok=True)
    OUT_SCORE.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


def gold_rank(n):
    return 10 + int(0.002 * n)


def silver_rank(n):
    return max(1, int(0.05 * n))


def bronze_rank(n):
    return max(1, int(0.10 * n))


def render_rank_chart(rows, cfg):
    if len(rows) < 2:
        return False
    t_min, t_max = rows[0]["t"], rows[-1]["t"]
    x_lo = datetime(t_min.year, t_min.month, t_min.day, tzinfo=timezone.utc)
    x_hi = t_max + timedelta(hours=12)
    if x_hi <= x_lo:
        x_hi = x_lo + timedelta(days=1)
    max_rank = max(r["rank"] for r in rows)
    y_lo, y_hi, ticks = axis_ticks(0, max(10, max_rank * 1.06))
    x0, x1 = LEFT, W - RIGHT
    y0, y1 = TOP, H - BOTTOM

    def sx(dt):
        return x0 + (dt - x_lo).total_seconds() / (x_hi - x_lo).total_seconds() * (x1 - x0)

    def sy(v):
        return y0 + (v - y_lo) / (y_hi - y_lo) * (y1 - y0)

    xs = [x0] + [sx(r["t"]) for r in rows] + [x1]
    ns = [rows[0]["n"]] + [r["n"] for r in rows] + [rows[-1]["n"]]
    gold_ys = [sy(gold_rank(n)) for n in ns]
    silver_ys = [sy(silver_rank(n)) for n in ns]
    bronze_ys = [sy(bronze_rank(n)) for n in ns]

    def poly(points):
        return "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in points) + " Z"

    def band(top_ys, bot_ys):
        return poly(list(zip(xs, top_ys)) + list(reversed(list(zip(xs, bot_ys)))))

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(cfg["title"])} rank">']
    out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="#ffffff"/>')
    out.append(f'<path d="{band([y0] * len(xs), gold_ys)}" fill="{GOLD_BAND}"/>')
    out.append(f'<path d="{band(gold_ys, silver_ys)}" fill="{SILVER_BAND}"/>')
    out.append(f'<path d="{band(silver_ys, bronze_ys)}" fill="{BRONZE_BAND}"/>')
    out.append(f'<path d="{band(bronze_ys, [y1] * len(xs))}" fill="{OUTSIDE_BAND}"/>')
    for ys, colour in ((gold_ys, "#cbb877"), (silver_ys, "#bdbdbd"), (bronze_ys, "#d8b89f")):
        out.append(sketch_line(list(zip(xs, ys)), amp=0.9, width=1.1, seed=5.0, color=colour))
    out.append(text((x0 + x1) / 2, 46, "Leaderboard Rank & Medal Zones", 28))
    out.append(text((x0 + x1) / 2, 69, cfg["subtitle"], 13, fill=GREY))
    out.append(sketch_line([(x0, y0 - 6), (x0, y1)], amp=1.3, width=1.8, seed=3.0))
    out.append(sketch_line([(x0 - 6, y1), (x1 + 8, y1)], amp=1.3, width=1.8, seed=7.0))
    for value in [v for v in ticks if v > 0]:
        y = sy(value)
        out.append(sketch_line([(x0 - 7, y), (x0, y)], amp=0.6, width=1.4, seed=value))
        out.append(text(x0 - 12, y + 5, f"{int(value):,}", 14, anchor="end"))
    days = (x_hi.date() - x_lo.date()).days
    step_days = max(1, math.ceil(days / 5))
    tick_day = x_lo
    while tick_day < x_hi:
        x = sx(tick_day)
        out.append(sketch_line([(x, y1), (x, y1 + 7)], amp=0.6, width=1.4, seed=40 + tick_day.day))
        out.append(text(x, y1 + 28, month_day(tick_day), 14))
        tick_day += timedelta(days=step_days)
    out.append(text(32, (y0 + y1) / 2, "Rank (lower is better)", 16, rotate=-90))
    out.append(text((x0 + x1) / 2, H - 22, "Date", 16))
    line, prev = [], None
    for r in rows:
        if r["rank"] == prev:
            continue
        line.append(r)
        prev = r["rank"]
    out.append(sketch_line([(sx(r["t"]), sy(r["rank"])) for r in line], amp=2.0, width=2.7, seed=11.0, color=ORANGE))
    last = rows[-1]
    share = 100.0 * last["rank"] / last["n"]
    if last["rank"] <= gold_rank(last["n"]):
        zone = "gold"
    elif last["rank"] <= silver_rank(last["n"]):
        zone = "silver"
    elif last["rank"] <= bronze_rank(last["n"]):
        zone = "bronze"
    else:
        zone = "outside the medals"
    out.append(text(x1 - 10, y0 + 26, f"latest: #{last['rank']:,} / {last['n']:,} · top {share:.1f}% · {zone}", 12, anchor="end"))
    lx, ly, lw, lh = x1 - 252, y1 - 124, 242, 108
    box = [(lx, ly), (lx + lw, ly), (lx + lw, ly + lh), (lx, ly + lh), (lx, ly)]
    out.append(f'<path d="{path_of(wobble(box, amp=1.0, seed=23.0))}" fill="#ffffff" stroke="{INK}" stroke-width="1.2" stroke-linejoin="round" opacity="0.97"/>')
    out.append(text(lx + 14, ly + 22, "medal zones (live)", 11, anchor="start", fill=GREY))
    for i, (colour, label) in enumerate([
        (GOLD_BAND, f"gold — top {gold_rank(last['n']):,}"),
        (SILVER_BAND, f"silver — top {silver_rank(last['n']):,}"),
        (BRONZE_BAND, f"bronze — top {bronze_rank(last['n']):,}"),
    ]):
        y = ly + 42 + i * 24
        out.append(f'<rect x="{lx + 14}" y="{y - 10}" width="12" height="12" fill="{colour}" stroke="#9a9a9a" stroke-width="0.6"/>')
        out.append(text(lx + 34, y, label, 13, anchor="start"))
    out.append(text(x1, H - 8, f"generated from results/leaderboard.csv · {len(rows)} rank reads", 10, anchor="end", fill=GREY))
    out.append("</svg>")
    OUT_RANK.parent.mkdir(parents=True, exist_ok=True)
    OUT_RANK.write_text("\n".join(out) + "\n", encoding="utf-8")
    return True


# --------------------------------------------------------------------------- status
def score_rows(rows, cfg):
    good = [r for r in rows if r.get("score") not in (None, "") and
            str(r.get("status", "COMPLETE")).upper().startswith("COMPLETE")]
    good.sort(key=lambda r: parse_ts(r["submitted_at"]))
    return [(parse_ts(r["submitted_at"]), float(r["score"]), r.get("note", "")) for r in good]


def fmt_score(v, cfg):
    dec = int(cfg.get("decimals", 4))
    unit = cfg.get("unit", "")
    return (f"{v:,.{dec}f}" if dec > 0 else f"{v:,.0f}") + unit


def status_block(cfg, scores, ranks, lang):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if not scores:
        best = "—"
    else:
        vals = [s for _, s, _ in scores]
        bestv = min(vals) if cfg["better"] == "lower" else max(vals)
        best = f"**{fmt_score(bestv, cfg)}**"
    last_sub = scores[-1][0].strftime("%Y-%m-%d %H:%M UTC") if scores else "—"
    count = len(scores)
    if ranks:
        last = ranks[-1]
        share = 100.0 * last["rank"] / last["n"]
        rank_txt = f"**{last['rank']:,} / {last['n']:,}**"
        if lang == "en":
            rank_txt += f" (top {share:.1f}%)"
        else:
            rank_txt += f"（前 {share:.1f}%）"
    else:
        rank_txt = "—"
    if lang == "en":
        rows = [
            ("Best public score", best),
            ("Current rank", rank_txt),
            ("Submissions", str(count)),
            ("Last submission", last_sub),
            ("Updated", now),
        ]
        head = "| Item | Current |\n| --- | --- |"
    else:
        rows = [
            ("最佳公开分", best),
            ("当前名次", rank_txt),
            ("提交次数", str(count)),
            ("最近提交", last_sub),
            ("数据更新", now),
        ]
        head = "| 项目 | 当前 |\n| --- | --- |"
    body = "\n".join(f"| {k} | {v} |" for k, v in rows)
    return f"<!-- progress:start -->\n{head}\n{body}\n<!-- progress:end -->"


def update_readme(path, block):
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8")
    if "<!-- progress:start -->" not in text:
        return False
    new = re.sub(r"<!-- progress:start -->.*?<!-- progress:end -->", block,
                 text, count=1, flags=re.S)
    if new != text:
        path.write_text(new, encoding="utf-8", newline="")
        return True
    return False


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    args = ap.parse_args()
    cfg = load_cfg()

    if args.fetch:
        try:
            print("submissions: +%d" % fetch_submissions(cfg))
        except Exception as exc:
            print("submissions skipped:", exc)
        try:
            print("rank rows: +%d" % fetch_rank(cfg))
        except Exception as exc:
            print("rank skipped:", exc)

    rows = load_rows()
    scores = score_rows(rows, cfg)
    ranks = load_rank()

    if scores and len(scores) >= 2:
        pts = [(t, s) for t, s, _ in scores]
        note = cfg.get("note")
        render_chart(pts, cfg, "Submission History",
                     "Score (lower is better)" if cfg["better"] == "lower" else "Score (higher is better)",
                     f"generated from results/submissions.csv · {len(scores)} submissions", beads=True, note=note)
    else:
        render_placeholder("Submission History", cfg["subtitle"],
                           "还没有可画的提交记录" if not scores else "已有 1 次提交，等待更多数据",
                           "No submissions yet" if not scores else "One submission, waiting for more data",
                           OUT_SCORE)

    if len(ranks) >= 2:
        render_rank_chart(ranks, cfg)
    else:
        render_placeholder("Leaderboard Rank & Medal Zones", cfg["subtitle"],
                           "名次历史正在积累", "Rank history is accumulating", OUT_RANK)

    zh = status_block(cfg, scores, ranks, "zh")
    en = status_block(cfg, scores, ranks, "en")
    changed = []
    if update_readme(ROOT / "README.md", zh):
        changed.append("README.md")
    if update_readme(ROOT / "README.en.md", en):
        changed.append("README.en.md")
    print("charts:", OUT_SCORE.exists(), OUT_RANK.exists(), "| readme:", changed or "unchanged")


if __name__ == "__main__":
    main()
