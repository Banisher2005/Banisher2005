#!/usr/bin/env python3
"""
Automated profile updater for Banisher2005.
Fetches live GitHub telemetry via GraphQL, regenerates dark/light CLI SVGs,
and updates the recent git-log activity table in README.md.
Uses Python standard library only.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
README_PATH = ROOT / "README.md"

USERNAME = os.environ.get("GH_USERNAME", "Banisher2005")
EXCLUDED_ACTIVITY_REPOS = {USERNAME}
EXCLUDED_LANGUAGES = {"Jupyter Notebook"}

REPO_DISPLAY_ALIASES = {
    "Hybrid-Machine-Learning-and-Explainable-AI-Framework-for-Exoplanet-Detection-and-Classification": "Exoplanet-XAI",
    "Arrhythmia-Early-Prediction": "AMSRAN-GF",
    "ParcelHub-Shipment-Platform": "ParcelHub",
}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    name
    login
    followers { totalCount }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      nodes {
        name
        url
        stargazerCount
        pushedAt
        defaultBranchRef {
          name
          target {
            ... on Commit {
              oid
              message
              committedDate
              commitUrl
            }
          }
        }
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      totalRepositoryContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
          }
        }
      }
    }
  }
}
"""

THEMES = {
    "dark": {
        "canvas": "#0d1117",
        "surface": "#161b22",
        "surface_alt": "#11161d",
        "border": "#30363d",
        "divider": "#21262d",
        "text": "#e6edf3",
        "muted": "#8b949e",
        "subtle": "#6e7681",
        "accent": "#58a6ff",
        "accent_soft": "#1f6feb",
        "green": "#3fb950",
        "bar_bg": "#21262d",
        "heat": ["#161b22", "#0e4429", "#006d32", "#26a641", "#39d353"],
        "lang_palette": ["#58a6ff", "#3fb950", "#d29922", "#a371f7", "#39c5cf", "#8b949e"],
    },
    "light": {
        "canvas": "#ffffff",
        "surface": "#f6f8fa",
        "surface_alt": "#ffffff",
        "border": "#d0d7de",
        "divider": "#e5e9ee",
        "text": "#1f2328",
        "muted": "#59636e",
        "subtle": "#6e7781",
        "accent": "#0969da",
        "accent_soft": "#0550ae",
        "green": "#1a7f37",
        "bar_bg": "#eaeef2",
        "heat": ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"],
        "lang_palette": ["#0969da", "#1a7f37", "#9a6700", "#8250df", "#1b7c83", "#6e7781"],
    },
}


def resolve_token() -> str:
    for env_key in ("PROFILE_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    try:
        out = subprocess.check_output(["gh", "auth", "token"], text=True, stderr=subprocess.DEVNULL).strip()
        if out:
            return out
    except (OSError, subprocess.SubprocessError):
        pass
    raise RuntimeError("No GitHub token found. Set GITHUB_TOKEN or authenticate with gh CLI.")


def fetch_github_data(token: str, username: str) -> dict:
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"login": username}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{username}-profile-updater",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub GraphQL HTTP {exc.code}: {detail}") from exc

    if body.get("errors"):
        raise RuntimeError(f"GitHub GraphQL errors: {body['errors']}")
    user = body.get("data", {}).get("user")
    if not user:
        raise RuntimeError(f"GitHub user '{username}' not found.")
    return user


def compute_streaks(weeks: list[dict]) -> tuple[int, int]:
    days = [d for w in weeks for d in w.get("contributionDays", [])]
    if not days:
        return 0, 0

    longest = 0
    running = 0
    for d in days:
        if d["contributionCount"] > 0:
            running += 1
            if running > longest:
                longest = running
        else:
            running = 0

    # Current streak: if today has 0 commits so far, start checking from yesterday
    idx = len(days) - 1
    if idx >= 0 and days[idx]["contributionCount"] == 0:
        idx -= 1
    current = 0
    while idx >= 0 and days[idx]["contributionCount"] > 0:
        current += 1
        idx -= 1

    return current, longest


def compute_languages(repos: list[dict], top_n: int = 6) -> list[tuple[str, float]]:
    totals: dict[str, int] = {}
    for repo in repos:
        for edge in repo.get("languages", {}).get("edges", []):
            lang_name = edge["node"]["name"]
            if lang_name in EXCLUDED_LANGUAGES:
                continue
            totals[lang_name] = totals.get(lang_name, 0) + int(edge["size"])

    grand_total = sum(totals.values())
    if grand_total <= 0:
        return []

    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    top = ranked[:top_n]
    top_sum = sum(size for _, size in top) or grand_total
    return [(name, (size / top_sum) * 100.0) for name, size in top]


def extract_recent_commits(repos: list[dict], limit: int = 6) -> list[dict]:
    items: list[dict] = []
    for repo in repos:
        name = repo["name"]
        if name in EXCLUDED_ACTIVITY_REPOS:
            continue
        ref = repo.get("defaultBranchRef")
        if not ref or not ref.get("target"):
            continue
        target = ref["target"]
        committed_date = target.get("committedDate", "")
        if not committed_date:
            continue
        first_line = (target.get("message") or "").splitlines()[0].strip() if target.get("message") else ""
        items.append(
            {
                "date": committed_date[:10],
                "timestamp": committed_date,
                "sha": target["oid"][:7],
                "commit_url": target["commitUrl"],
                "repo": name,
                "repo_url": repo["url"],
                "message": first_line,
            }
        )
    items.sort(key=lambda row: row["timestamp"], reverse=True)
    return items[:limit]


def display_repo_name(name: str, max_len: int = 24) -> str:
    aliased = REPO_DISPLAY_ALIASES.get(name, name)
    if len(aliased) <= max_len:
        return aliased
    return aliased[: max_len - 3] + "..."


def truncate(text: str, max_len: int) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    cut = clean[: max_len - 3].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-/(")
    return cut + "..."


def esc(text: str) -> str:
    return html.escape(text, quote=True)


def build_type_once_smil(
    text: str,
    x_start: float,
    char_w: float,
    start_s: float,
    dur_s: float,
) -> tuple[str, str, str]:
    """Return (clip_width_values, cursor_x_values, key_times) for discrete per-char typing."""
    n = len(text)
    if n == 0:
        return "0", f"{x_start:.1f}", "0"
    widths: list[str] = []
    cursors: list[str] = []
    times: list[str] = []
    for i in range(n + 1):
        w = i * char_w
        clip_w = (w + 8.0) if i == n else w
        widths.append(f"{clip_w:.1f}")
        cursors.append(f"{x_start + w + 3:.1f}")
        times.append(f"{i / n:.4f}")
    return ";".join(widths), ";".join(cursors), ";".join(times)


def build_typing_loop_smil(
    lines: list[str],
    x_start: float,
    char_w: float,
    slot_s: float = 4.6,
) -> tuple[float, list[tuple[str, str, str, str]], str, str]:
    """
    Build synchronized discrete SMIL keyframes for N rotating typed lines + one tracking cursor.
    Returns:
      total_dur_s,
      per_line: list of (width_values, width_keytimes, opacity_values, opacity_keytimes),
      cursor_x_values,
      cursor_keytimes
    """
    total_s = slot_s * len(lines)
    type_dur = 1.15
    hold_dur = 2.55
    erase_dur = 0.60

    per_line: list[tuple[str, str, str, str]] = []
    cursor_events: list[tuple[float, float]] = [(0.0, x_start + 3.0)]

    for idx, line in enumerate(lines):
        t0 = idx * slot_s
        n = max(1, len(line))

        w_vals: list[str] = ["0.0"]
        w_kt: list[str] = ["0.0000"]

        # Type forward character-by-character
        for i in range(n + 1):
            t = t0 + (type_dur * i / n)
            w = i * char_w
            clip_w = (w + 8.0) if i == n else w
            frac = min(0.9999, t / total_s)
            if not (idx == 0 and i == 0):
                w_vals.append(f"{clip_w:.1f}")
                w_kt.append(f"{frac:.4f}")
            cursor_events.append((frac, x_start + w + 3.0))

        # Erase backward character-by-character
        erase_start = t0 + type_dur + hold_dur
        for i in range(n - 1, -1, -1):
            t = erase_start + (erase_dur * (n - i) / n)
            w = i * char_w
            frac = min(0.9999, t / total_s)
            w_vals.append(f"{w:.1f}")
            w_kt.append(f"{frac:.4f}")
            cursor_events.append((frac, x_start + w + 3.0))

        # Ensure keyTimes end at 1.0
        w_vals.append("0.0")
        w_kt.append("1.0000")

        # Opacity window strictly during this line's slot
        slot_start_f = t0 / total_s
        slot_end_f = min(0.9999, (erase_start + erase_dur + 0.05) / total_s)
        if idx == 0:
            op_vals = "1;0;0"
            op_kt = f"0.0000;{slot_end_f:.4f};1.0000"
        else:
            op_vals = "0;1;0;0"
            op_kt = f"0.0000;{slot_start_f:.4f};{slot_end_f:.4f};1.0000"

        per_line.append((";".join(w_vals), ";".join(w_kt), op_vals, op_kt))

    # Deduplicate monotonic keyTimes for cursor
    dedup_t: list[str] = []
    dedup_x: list[str] = []
    last_t = -1.0
    for frac, cx in cursor_events:
        if frac <= last_t:
            if dedup_x:
                dedup_x[-1] = f"{cx:.1f}"
            continue
        dedup_t.append(f"{frac:.4f}")
        dedup_x.append(f"{cx:.1f}")
        last_t = frac
    if dedup_t[-1] != "1.0000":
        dedup_t.append("1.0000")
        dedup_x.append(f"{x_start + 3.0:.1f}")

    return total_s, per_line, ";".join(dedup_x), ";".join(dedup_t)


def render_hero_svg(theme_name: str, stats: dict) -> str:
    t = THEMES[theme_name]
    active_repos = ", ".join(stats["active_repos"][:3]) if stats["active_repos"] else "Banix, BanDrop"
    status_lines = [
        f"shipping in {truncate(active_repos, 38)}",
        "building Rust & C++ desktop runtimes",
        "researching ML for ECG & exoplanet data",
        "engineering local AI & streaming RAG",
    ]
    # Monospace 11.5px (~6.38px/char)
    char_w = 6.38
    status_x = 84.0
    loop_dur, line_anims, cursor_x_vals, cursor_kt = build_typing_loop_smil(
        status_lines, x_start=status_x, char_w=char_w, slot_s=4.6
    )

    # Top command one-shot typing (`whoami --verbose`)
    whoami_cmd = "whoami --verbose"
    who_w_vals, _, who_kt = build_type_once_smil(whoami_cmd, x_start=42.0, char_w=6.62, start_s=0.08, dur_s=0.65)
    who_final_w = len(whoami_cmd) * 6.62 + 4

    clip_defs: list[str] = []
    status_text_nodes: list[str] = []
    for idx, (line, (w_vals, w_kt, op_vals, op_kt)) in enumerate(zip(status_lines, line_anims)):
        final_w = len(line) * char_w + 4
        init_w = final_w if idx == 0 else 0.0
        init_op = "1" if idx == 0 else "0"
        clip_defs.append(
            f'    <clipPath id="status-clip-{theme_name}-{idx}">\n'
            f'      <rect x="{status_x:.0f}" y="194" width="{init_w:.1f}" height="20">\n'
            f'        <animate attributeName="width" values="{w_vals}" keyTimes="{w_kt}" dur="{loop_dur:.1f}s" calcMode="discrete" repeatCount="indefinite"/>\n'
            f'      </rect>\n'
            f'    </clipPath>'
        )
        status_text_nodes.append(
            f'  <text x="{status_x:.0f}" y="208" class="mono" font-size="11.5" fill="{t["text"]}" opacity="{init_op}" clip-path="url(#status-clip-{theme_name}-{idx})">'
            f'{esc(line)}'
            f'<animate attributeName="opacity" values="{op_vals}" keyTimes="{op_kt}" dur="{loop_dur:.1f}s" calcMode="discrete" repeatCount="indefinite"/>'
            f'</text>'
        )

    fallback_cursor_x = int(status_x + len(status_lines[0]) * char_w + 4)
    updated_str = stats["updated_utc"]

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 226" width="860" height="226" role="img" aria-label="Abhinav Kumar CLI Profile Header">
  <title>Abhinav Kumar (Banisher2005) — Systems and AI Engineering</title>
  <defs>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace; }}
      .sans {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif; }}

      @keyframes blink {{
        0%, 49% {{ opacity: 1; }}
        50%, 100% {{ opacity: 0; }}
      }}
      @keyframes beamDrop {{
        0% {{ transform: translateY(-28px); opacity: 0; }}
        15% {{ opacity: 0.95; }}
        82% {{ opacity: 0.95; }}
        100% {{ transform: translateY(158px); opacity: 0; }}
      }}

      .cursor {{ animation: blink 1.05s steps(1, end) infinite; }}
      .divider-beam {{ animation: beamDrop 5.2s ease-in-out 0.6s infinite; }}

      @media (prefers-reduced-motion: reduce) {{
        .cursor, .divider-beam {{ animation: none !important; }}
        .divider-beam {{ opacity: 0; }}
      }}
    </style>
    <linearGradient id="beam-grad-{theme_name}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="{t['accent']}" stop-opacity="0"/>
      <stop offset="50%" stop-color="{t['accent']}" stop-opacity="0.9"/>
      <stop offset="100%" stop-color="{t['accent']}" stop-opacity="0"/>
    </linearGradient>
    <clipPath id="divider-clip-{theme_name}">
      <rect x="482" y="50" width="4" height="158"/>
    </clipPath>
    <clipPath id="sys-rule-clip-{theme_name}">
      <rect x="506" y="72" width="326" height="4">
        <animate attributeName="width" from="0" to="326" dur="0.7s" fill="freeze" calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1"/>
      </rect>
    </clipPath>
    <clipPath id="whoami-clip-{theme_name}">
      <rect x="42" y="50" width="{who_final_w:.1f}" height="20">
        <animate attributeName="width" values="{who_w_vals}" keyTimes="{who_kt}" dur="0.65s" begin="0.05s" calcMode="discrete" fill="freeze"/>
      </rect>
    </clipPath>
{chr(10).join(clip_defs)}
  </defs>

  <!-- Outer Terminal Frame -->
  <rect x="1" y="1" width="858" height="224" rx="10" fill="{t['canvas']}" stroke="{t['border']}" stroke-width="1"/>

  <!-- Top Chrome Bar -->
  <path d="M 11 1 H 849 A 10 10 0 0 1 859 11 V 34 H 1 V 11 A 10 10 0 0 1 11 1 Z" fill="{t['surface']}"/>
  <line x1="1" y1="34" x2="859" y2="34" stroke="{t['border']}" stroke-width="1"/>

  <!-- Monochrome Window Controls -->
  <circle cx="22" cy="18" r="4.2" fill="none" stroke="{t['subtle']}" stroke-width="1.2"/>
  <circle cx="38" cy="18" r="4.2" fill="none" stroke="{t['subtle']}" stroke-width="1.2"/>
  <circle cx="54" cy="18" r="4.2" fill="none" stroke="{t['subtle']}" stroke-width="1.2"/>

  <text x="74" y="21.5" class="mono" font-size="11.5" fill="{t['muted']}">banisher@github: ~/profile</text>
  <circle cx="678" cy="18" r="3.5" fill="none" stroke="{t['green']}" stroke-width="1.2">
    <animate attributeName="r" values="3.5;9.5;9.5" keyTimes="0;0.7;1" dur="2.6s" repeatCount="indefinite"/>
    <animate attributeName="opacity" values="0.78;0;0" keyTimes="0;0.7;1" dur="2.6s" repeatCount="indefinite"/>
  </circle>
  <circle cx="678" cy="18" r="3.5" fill="{t['green']}"/>
  <text x="838" y="21.5" text-anchor="end" class="mono" font-size="11" fill="{t['subtle']}">sync {esc(updated_str)}</text>

  <!-- Left Column: Identity Block -->
  <text x="28" y="64" class="mono" font-size="12" fill="{t['green']}">$</text>
  <text x="42" y="64" class="mono" font-size="12" fill="{t['muted']}" clip-path="url(#whoami-clip-{theme_name})">{whoami_cmd}</text>

  <text x="28" y="106" class="sans" font-size="30" font-weight="700" letter-spacing="-0.6" fill="{t['text']}">Abhinav Kumar</text>
  <text x="28" y="131" class="mono" font-size="13" fill="{t['accent']}">@Banisher2005</text>
  <text x="148" y="131" class="mono" font-size="12.5" fill="{t['subtle']}">/ B.Tech CSE, SRM IST</text>

  <text x="28" y="162" class="sans" font-size="13.5" fill="{t['muted']}">Systems software, local AI tooling, and applied ML research.</text>
  <text x="28" y="183" class="sans" font-size="13" fill="{t['subtle']}">Windows/Linux runtimes, Rust &amp; C++ utilities, and PyTorch models.</text>

  <!-- Bottom rotating typed prompt with tracking terminal cursor -->
  <text x="28" y="208" class="mono" font-size="11.5" fill="{t['subtle']}">status:</text>
{chr(10).join(status_text_nodes)}
  <rect x="{fallback_cursor_x}" y="197.5" width="6.5" height="12.5" rx="1" fill="{t['accent']}" class="cursor">
    <animate attributeName="x" values="{cursor_x_vals}" keyTimes="{cursor_kt}" dur="{loop_dur:.1f}s" calcMode="discrete" repeatCount="indefinite"/>
  </rect>

  <!-- Vertical Separator with traveling accent highlight -->
  <line x1="484" y1="50" x2="484" y2="208" stroke="{t['divider']}" stroke-width="1"/>
  <g clip-path="url(#divider-clip-{theme_name})">
    <rect x="483.25" y="50" width="1.5" height="32" fill="url(#beam-grad-{theme_name})" class="divider-beam"/>
  </g>

  <!-- Right Column: Neofetch System Spec -->
  <text x="506" y="64" class="mono" font-size="11.5" font-weight="600" fill="{t['text']}">sys.info</text>
  <text x="572" y="64" class="mono" font-size="11" fill="{t['subtle']}">// live telemetry</text>
  <line x1="506" y1="74" x2="832" y2="74" stroke="{t['divider']}" stroke-width="1" clip-path="url(#sys-rule-clip-{theme_name})"/>

  <text x="506" y="96" class="mono" font-size="12" fill="{t['accent']}">focus</text>
  <text x="592" y="96" class="mono" font-size="12" fill="{t['text']}">systems, local-ai, deep-learning</text>

  <text x="506" y="119" class="mono" font-size="12" fill="{t['accent']}">core</text>
  <text x="592" y="119" class="mono" font-size="12" fill="{t['text']}">Rust / C++ / Python / TypeScript</text>

  <text x="506" y="142" class="mono" font-size="12" fill="{t['accent']}">repos</text>
  <text x="592" y="142" class="mono" font-size="12" fill="{t['text']}">{stats['public_repos']} public</text>

  <text x="506" y="165" class="mono" font-size="12" fill="{t['accent']}">activity</text>
  <text x="592" y="165" class="mono" font-size="12" fill="{t['text']}">{stats['total_contributions']} contribs (12m) / {stats['commits_12m']} commits</text>

  <text x="506" y="188" class="mono" font-size="12" fill="{t['accent']}">streak</text>
  <text x="592" y="188" class="mono" font-size="12" fill="{t['text']}">{stats['current_streak']}d current / {stats['longest_streak']}d best</text>

  <text x="506" y="208" class="mono" font-size="11" fill="{t['subtle']}">automated via github actions every 6h</text>
</svg>
"""


def render_telemetry_svg(theme_name: str, stats: dict) -> str:
    t = THEMES[theme_name]
    langs = stats["languages"]
    weeks = stats["heatmap_weeks"][-26:]  # Last 26 weeks (6 months)

    # Top 4 KPI boxes
    kpis = [
        ("CONTRIBUTIONS (12M)", str(stats["total_contributions"]), f"{stats['commits_12m']} commits"),
        ("PUBLIC REPOS", str(stats["public_repos"]), "original builds"),
        ("CURRENT STREAK", f"{stats['current_streak']}d", f"longest {stats['longest_streak']}d"),
        ("ACTIVE DAYS (26W)", f"{stats['active_days_26w']}/182", f"peak {stats['max_day_26w']}/day"),
    ]

    kpi_svg_parts: list[str] = []
    box_w = 194
    gap = 12
    start_x = 24
    for idx, (label, value, sub) in enumerate(kpis):
        x = start_x + idx * (box_w + gap)
        kpi_svg_parts.append(
            f'  <rect x="{x}" y="48" width="{box_w}" height="62" rx="6" fill="{t["surface"]}" stroke="{t["divider"]}" stroke-width="1"/>\n'
            f'  <text x="{x + 12}" y="66" class="mono" font-size="10" fill="{t["subtle"]}">{esc(label)}</text>\n'
            f'  <text x="{x + 12}" y="89" class="mono" font-size="19" font-weight="700" fill="{t["text"]}">{esc(value)}</text>\n'
            f'  <text x="{x + 12}" y="103" class="mono" font-size="10" fill="{t["muted"]}">{esc(sub)}</text>'
        )

    # Stacked language distribution bar (animated reveal via SMIL clipPath width) + 2-column legend
    bar_x = 24
    bar_y = 144
    bar_w = 376
    bar_h = 9
    bar_parts: list[str] = [
        f'  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4" fill="{t["bar_bg"]}"/>',
        f'  <g clip-path="url(#lang-bar-clip-{theme_name})">',
    ]
    cursor_x = float(bar_x)
    for i, (lang_name, pct) in enumerate(langs):
        seg_w = max(3.0, (pct / 100.0) * bar_w)
        if i == len(langs) - 1:
            seg_w = max(0.0, (bar_x + bar_w) - cursor_x)
        color = t["lang_palette"][i % len(t["lang_palette"])]
        rx_attr = ' rx="4"' if i == 0 or i == len(langs) - 1 else ""
        bar_parts.append(
            f'    <rect x="{cursor_x:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="{bar_h}"{rx_attr} fill="{color}"/>'
        )
        cursor_x += seg_w
    bar_parts.append("  </g>")

    legend_parts: list[str] = []
    for i, (lang_name, pct) in enumerate(langs):
        col = i % 2
        row = i // 2
        lx = 24 + col * 192
        ly = 174 + row * 24
        color = t["lang_palette"][i % len(t["lang_palette"])]
        legend_parts.append(
            f'  <rect x="{lx}" y="{ly - 8}" width="8" height="8" rx="2" fill="{color}"/>\n'
            f'  <text x="{lx + 15}" y="{ly}" class="mono" font-size="11.5" fill="{t["text"]}">{esc(lang_name)}</text>\n'
            f'  <text x="{lx + 174}" y="{ly}" text-anchor="end" class="mono" font-size="11.5" fill="{t["muted"]}">{pct:.1f}%</text>'
        )

    # 26-week contribution heatmap (always visible at t=0 + ambient living pulse on active cells + subtle scanline)
    grid_x = 434
    grid_y = 144
    cell = 12
    step = 15.5
    max_count = max((d["contributionCount"] for w in weeks for d in w.get("contributionDays", [])), default=1)
    max_count = max(max_count, 4)

    heat_parts: list[str] = []
    for w_idx, week in enumerate(weeks):
        days = week.get("contributionDays", [])
        for d_idx, day in enumerate(days):
            cnt = day["contributionCount"]
            if cnt == 0:
                lvl = 0
            elif cnt <= max(1, max_count * 0.25):
                lvl = 1
            elif cnt <= max(2, max_count * 0.5):
                lvl = 2
            elif cnt <= max(4, max_count * 0.75):
                lvl = 3
            else:
                lvl = 4
            cx = grid_x + w_idx * step
            cy = grid_y + d_idx * 13.5
            if lvl >= 3:
                phase = ((w_idx * 7 + d_idx) % 9) * 0.35
                heat_parts.append(
                    f'  <rect x="{cx:.1f}" y="{cy:.1f}" width="{cell}" height="10.5" rx="2" fill="{t["heat"][lvl]}" '
                    f'class="hot-cell" style="animation-delay:{phase:.2f}s"/>'
                )
            else:
                heat_parts.append(
                    f'  <rect x="{cx:.1f}" y="{cy:.1f}" width="{cell}" height="10.5" rx="2" fill="{t["heat"][lvl]}"/>'
                )

    # Legend dots for heatmap
    heat_legend_parts: list[str] = [
        f'  <text x="724" y="135" class="mono" font-size="9.5" fill="{t["subtle"]}">less</text>'
    ]
    for i, col_hex in enumerate(t["heat"]):
        heat_legend_parts.append(
            f'  <rect x="{752 + i * 12}" y="127" width="9" height="9" rx="2" fill="{col_hex}"/>'
        )
    heat_legend_parts.append(
        f'  <text x="816" y="135" class="mono" font-size="9.5" fill="{t["subtle"]}">more</text>'
    )

    cmd_text = f"gh telemetry --user {USERNAME} --window 26w"
    # Bold monospace 12px is ~6.62px/char — type out command on load with tracking green cursor
    cmd_char_w = 6.62
    cmd_w_vals, cmd_cx_vals, cmd_kt = build_type_once_smil(
        cmd_text, x_start=38.0, char_w=cmd_char_w, start_s=0.1, dur_s=1.05
    )
    cmd_final_w = len(cmd_text) * cmd_char_w + 4
    cmd_cursor_x = int(38 + len(cmd_text) * cmd_char_w + 5)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 256" width="860" height="256" role="img" aria-label="GitHub Telemetry and 26-Week Activity Heatmap">
  <title>Banisher2005 — Live GitHub Telemetry</title>
  <defs>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace; }}
      @keyframes blink {{
        0%, 49% {{ opacity: 1; }}
        50%, 100% {{ opacity: 0; }}
      }}
      @keyframes cellPulse {{
        0%, 100% {{ opacity: 1; }}
        50% {{ opacity: 0.52; }}
      }}
      @keyframes gridSweep {{
        0% {{ transform: translateX(-60px); opacity: 0; }}
        10% {{ opacity: 1; }}
        85% {{ opacity: 1; }}
        100% {{ transform: translateX(420px); opacity: 0; }}
      }}
      .cursor {{ animation: blink 1.1s steps(1, end) infinite; }}
      .hot-cell {{ animation: cellPulse 3.4s ease-in-out infinite; }}
      .grid-sweep {{ animation: gridSweep 7.5s ease-in-out 1s infinite; }}
      @media (prefers-reduced-motion: reduce) {{
        .cursor, .hot-cell, .grid-sweep {{ animation: none !important; }}
        .grid-sweep {{ opacity: 0; }}
      }}
    </style>
    <clipPath id="cmd-clip-{theme_name}">
      <rect x="38" y="14" width="{cmd_final_w:.1f}" height="20">
        <animate attributeName="width" values="{cmd_w_vals}" keyTimes="{cmd_kt}" dur="1.05s" begin="0.1s" calcMode="discrete" fill="freeze"/>
      </rect>
    </clipPath>
    <clipPath id="lang-bar-clip-{theme_name}">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4">
        <animate attributeName="width" from="0" to="{bar_w}" dur="0.9s" fill="freeze" calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1"/>
      </rect>
    </clipPath>
    <linearGradient id="sweep-grad-{theme_name}" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="{t['green']}" stop-opacity="0"/>
      <stop offset="50%" stop-color="{t['green']}" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="{t['green']}" stop-opacity="0"/>
    </linearGradient>
    <clipPath id="heatmap-clip-{theme_name}">
      <rect x="434" y="144" width="402" height="94" rx="2"/>
    </clipPath>
  </defs>

  <rect x="1" y="1" width="858" height="254" rx="10" fill="{t['canvas']}" stroke="{t['border']}" stroke-width="1"/>

  <!-- Panel Header -->
  <text x="24" y="29" class="mono" font-size="12" fill="{t['green']}">$</text>
  <text x="38" y="29" class="mono" font-size="12" fill="{t['text']}" font-weight="600" clip-path="url(#cmd-clip-{theme_name})">{esc(cmd_text)}</text>
  <rect x="{cmd_cursor_x}" y="19" width="6.5" height="12.5" rx="1" fill="{t['green']}" class="cursor">
    <animate attributeName="x" values="{cmd_cx_vals}" keyTimes="{cmd_kt}" dur="1.05s" begin="0.1s" calcMode="discrete" fill="freeze"/>
  </rect>
  <text x="836" y="29" text-anchor="end" class="mono" font-size="10.5" fill="{t['subtle']}">updated {esc(stats['updated_utc'])}</text>
  <line x1="24" y1="38" x2="836" y2="38" stroke="{t['divider']}" stroke-width="1"/>

  <!-- KPI Row -->
{chr(10).join(kpi_svg_parts)}

  <!-- Left Panel: Language Breakdown -->
  <text x="24" y="135" class="mono" font-size="11" font-weight="600" fill="{t['muted']}">CODEBASE LANGUAGES (BY BYTES)</text>
{chr(10).join(bar_parts)}
{chr(10).join(legend_parts)}

  <!-- Right Panel: 26-Week Contribution Grid -->
  <line x1="416" y1="126" x2="416" y2="238" stroke="{t['divider']}" stroke-width="1"/>
  <text x="434" y="135" class="mono" font-size="11" font-weight="600" fill="{t['muted']}">CONTRIBUTION PULSE (LAST 26 WEEKS)</text>
{chr(10).join(heat_legend_parts)}
{chr(10).join(heat_parts)}
  <g clip-path="url(#heatmap-clip-{theme_name})">
    <rect x="434" y="144" width="48" height="94" fill="url(#sweep-grad-{theme_name})" class="grid-sweep"/>
  </g>
</svg>
"""


def render_activity_markdown(commits: list[dict], updated_utc: str) -> str:
    lines = [
        "| Date | Commit | Repository | Summary |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for item in commits:
        repo_label = display_repo_name(item["repo"])
        summary = truncate(item["message"], 72).replace("|", "\\|")
        lines.append(
            f"| `{item['date']}` | [`{item['sha']}`]({item['commit_url']}) | "
            f"[{repo_label}]({item['repo_url']}) | {summary} |"
        )
    lines.append("")
    lines.append(f"<sub>Last synced automatically via GitHub Actions: <code>{updated_utc}</code></sub>")
    return "\n".join(lines)


def update_readme_activity(readme_text: str, activity_block: str) -> str:
    pattern = re.compile(
        r"(<!-- ACTIVITY:START -->)(.*?)(<!-- ACTIVITY:END -->)",
        flags=re.DOTALL,
    )
    if not pattern.search(readme_text):
        raise RuntimeError("Missing <!-- ACTIVITY:START --> / <!-- ACTIVITY:END --> markers in README.md")
    return pattern.sub(rf"\1\n{activity_block}\n\3", readme_text, count=1)


def main() -> int:
    token = resolve_token()
    user = fetch_github_data(token, USERNAME)

    repos = user["repositories"]["nodes"]
    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    weeks = cal["weeks"]

    current_streak, longest_streak = compute_streaks(weeks)
    languages = compute_languages(repos, top_n=6)
    recent_commits = extract_recent_commits(repos, limit=6)

    recent_26w_days = [d for w in weeks[-26:] for d in w.get("contributionDays", [])]
    active_days_26w = sum(1 for d in recent_26w_days if d["contributionCount"] > 0)
    max_day_26w = max((d["contributionCount"] for d in recent_26w_days), default=0)

    updated_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    active_repos = [display_repo_name(c["repo"], max_len=20) for c in recent_commits]

    stats = {
        "public_repos": user["repositories"]["totalCount"],
        "total_contributions": cal["totalContributions"],
        "commits_12m": cc["totalCommitContributions"],
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "languages": languages,
        "heatmap_weeks": weeks,
        "active_days_26w": active_days_26w,
        "max_day_26w": max_day_26w,
        "active_repos": active_repos,
        "updated_utc": updated_utc,
    }

    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    for mode in ("dark", "light"):
        (ASSETS_DIR / f"hero-{mode}.svg").write_text(render_hero_svg(mode, stats), encoding="utf-8")
        (ASSETS_DIR / f"telemetry-{mode}.svg").write_text(render_telemetry_svg(mode, stats), encoding="utf-8")

    readme_before = README_PATH.read_text(encoding="utf-8")
    activity_md = render_activity_markdown(recent_commits, updated_utc)
    readme_after = update_readme_activity(readme_before, activity_md)
    README_PATH.write_text(readme_after, encoding="utf-8")

    print(
        f"Updated SVGs and README activity for {USERNAME}: "
        f"{stats['total_contributions']} contribs (12m), "
        f"{stats['public_repos']} public repos, {len(recent_commits)} recent commits."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
