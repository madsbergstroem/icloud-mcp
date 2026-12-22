"""Draw the README artwork (assets/readme/*.svg) in a light and a dark version.

    python dev/readme_art.py

Text uses the reader's system font (San Francisco on Apple devices), so the images stay small and sharp. The app glyphs are
simple generic drawings, not Apple's icons.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "readme"
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif"

THEMES = {
    "light": dict(bg="#fbfbfd", card="#ffffff", line="#e5e5ea", ink="#1d1d1f", soft="#6e6e73", faint="#86868b",
                  glow="#c7d2fe"),
    "dark": dict(bg="#000000", card="#1c1c1e", line="#2c2c2e", ink="#f5f5f7", soft="#a1a1a6", faint="#86868b",
                 glow="#312e81"),
}


def logo(x: float, y: float, size: float) -> str:
    """The project logo, inlined (an <img> SVG cannot load another file)."""
    body = (ROOT / "assets" / "logo.svg").read_text()
    inner = re.search(r"<svg[^>]*>(.*)</svg>", body, re.S).group(1)
    inner = re.sub(r"<title[^>]*>.*?</title>", "", inner, flags=re.S)
    inner = re.sub(r'id="(\w+)"', r'id="logo-\1"', inner).replace("url(#", "url(#logo-")
    return f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="0 0 512 512">{inner}</svg>'


def svg(w: int, h: int, title: str, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-labelledby="t"><title id="t">{title}</title>\n<style>text{{font-family:{FONT}}}</style>\n{body}\n</svg>\n')


# ------------------------------------------------------------------ hero
def hero(t: dict) -> str:
    w, h = 1280, 600
    return svg(w, h, "iCloud MCP. Your iCloud, in your AI. For Claude, Codex, ChatGPT and any MCP client.", f"""
<defs>
  <radialGradient id="glow" cx="0.5" cy="0.34" r="0.5">
    <stop offset="0" stop-color="{t['glow']}" stop-opacity="0.9"/>
    <stop offset="1" stop-color="{t['glow']}" stop-opacity="0"/>
  </radialGradient>
  <linearGradient id="word" x1="0" y1="0" x2="1" y2="0">
    <stop offset="0" stop-color="#0090ff"/><stop offset="0.52" stop-color="#7d3cff"/><stop offset="1" stop-color="#ff6482"/>
  </linearGradient>
</defs>
<rect width="{w}" height="{h}" rx="36" fill="{t['bg']}"/>
<ellipse cx="640" cy="200" rx="420" ry="240" fill="url(#glow)"/>
{logo(572, 64, 136)}
<text x="640" y="296" text-anchor="middle" font-size="30" font-weight="600" fill="{t['soft']}" letter-spacing="0.5">iCloud MCP</text>
<text x="640" y="392" text-anchor="middle" font-size="84" font-weight="700" fill="{t['ink']}" letter-spacing="-2.5">Your iCloud. <tspan fill="url(#word)">In your AI.</tspan></text>
<text x="640" y="456" text-anchor="middle" font-size="27" fill="{t['soft']}">Mail, Calendar, Contacts, Reminders, Notes, Drive, Maps, Messages, Health and Photos.</text>
<text x="640" y="494" text-anchor="middle" font-size="27" fill="{t['soft']}">For Claude, Codex, ChatGPT or any MCP client. It asks before anything leaves.</text>
<text x="640" y="556" text-anchor="middle" font-size="19" fill="{t['faint']}" letter-spacing="1.5">134 TOOLS  ·  ONE CONNECTOR  ·  RUNS ON YOUR OWN MACHINE</text>
""")


# ------------------------------------------------------------------ app grid
def glyph(kind: str, cx: float, cy: float, stroke: str) -> str:
    """A landing-page service icon centred on (cx, cy), about 44 px across.

    Same drawings, colours and 24-unit grid as the site's service grid
    (https://epinethrone.github.io/icloud-mcp/), so the README and the
    landing page show the same images.
    """
    s = (f'transform="translate({cx - 22},{cy - 22}) scale(1.8333)" fill="none" stroke="{stroke}" '
         f'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"')
    return {
        "mail": f'<g {s}><rect x="3" y="5" width="18" height="14" rx="2.5"/><path d="m4 7 8 6 8-6"/></g>',
        "calendar": f'<g {s}><rect x="3" y="5" width="18" height="16" rx="2.5"/><path d="M3 10h18M8 3v4M16 3v4"/></g>',
        "contacts": f'<g {s}><circle cx="10" cy="8" r="3.5"/><path d="M3.5 20c.8-3.2 3.4-5 6.5-5s5.7 1.8 6.5 5M16 4.6a3.5 3.5 0 0 1 0 6.8M18.5 15.4c1 .7 1.7 1.9 2 3.6"/></g>',
        "reminders": f'<g {s}><path d="M9 6.5 10.5 8 15 3.5M9 12.5 10.5 14 15 9.5M9 18.5 10.5 20 15 15.5M4 5h.01M4 11h.01M4 17h.01" stroke-width="2.2"/></g>',
        "notes": f'<g {s}><path d="M6 3h9l4 4v14H6z"/><path d="M15 3v4h4M9 12h6M9 16h6"/></g>',
        "drive": f'<g {s}><path d="M3 8.5A2.5 2.5 0 0 1 5.5 6h4l2 2.5h7A2.5 2.5 0 0 1 21 11v7a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 18z"/></g>',
        "maps": f'<g {s}><path d="M12 21s-6.5-5.4-6.5-10.4A6.5 6.5 0 0 1 12 4a6.5 6.5 0 0 1 6.5 6.6C18.5 15.6 12 21 12 21Z"/><circle cx="12" cy="10.5" r="2.3"/></g>',
        "messages": f'<g {s}><path d="M21 12a8 8 0 0 1-8 8H4l2.3-2.9A8 8 0 1 1 21 12Z"/></g>',
        "health": f'<g {s}><path d="M12 20.5S3.5 15.4 3.5 9.6A4.6 4.6 0 0 1 12 6.7a4.6 4.6 0 0 1 8.5 2.9c0 5.8-8.5 10.9-8.5 10.9Z"/></g>',
        "photos": f'<g {s}><rect x="3" y="4" width="18" height="16" rx="2.5"/><circle cx="9" cy="10" r="1.6"/><path d="m5 19 5.2-5.2a1.8 1.8 0 0 1 2.6 0L19 20"/></g>',
        "shortcuts": f'<g {s}><rect x="3" y="3" width="13" height="13" rx="3.5"/><path d="M8 21h10a3 3 0 0 0 3-3V8"/></g>',
    }[kind]



APPS = [
    ("mail", "Mail", 25, "#e8f1fe", "#0066cc", ["Search every folder, read whole", "threads, reply and file away."]),
    ("calendar", "Calendar", 12, "#fdecec", "#d70015", ["Find free time, plan, move", "and answer invitations."]),
    ("contacts", "Contacts", 11, "#e9f9ee", "#1a7f37", ["Find anyone, even misspelled.", "Addresses, phones, emails."]),
    ("reminders", "Reminders", 29, "#fff4e0", "#b25000", ["Repeating, with alerts, sections,", "subtasks, smart lists and templates."]),
    ("notes", "Notes", 20, "#fdf6d8", "#8a6d00", ["Read, edit and organise", "into folders, attachments included."]),
    ("drive", "iCloud Drive", 10, "#e6f4ff", "#0057b8", ["Search inside documents,", "send, write and tidy files."]),
    ("maps", "Maps", 2, "#ece9ff", "#5e2b97", ["Travel times by bike, car,", "foot or transit. Find places."]),
    ("messages", "Messages", 3, "#e7fbef", "#0a7d3b", ["Read and search your chats.", "Sending is a fourth, opt-in tool."]),
    ("health", "Health", 4, "#ffeef3", "#c21847", ["Sleep, steps and heart rate", "per day, from your iPhone."]),
    ("photos", "Photos", 4, "#f0eafd", "#6c3483", ["Search by date, place or file name,", "read-only, off until you turn it on."]),
    ("shortcuts", "Shortcuts", 2, "#f0eafd", "#7d3cff", ["Run only the shortcuts", "you allow, listed twice."]),
]


def apps(t: dict) -> str:
    rows = (len(APPS) + 2) // 3
    cw, ch, gap, x0, y0 = 392, 272, 24, 28, 132
    w, h = 1280, y0 + rows * ch + (rows - 1) * gap + 36
    tiles = []
    for i, (kind, name, count, c1, c2, lines) in enumerate(APPS):
        in_row = min(3, len(APPS) - (i // 3) * 3)                           # a short last row is centred
        left = x0 + (3 - in_row) * (cw + gap) / 2
        x, y = left + (i % 3) * (cw + gap), y0 + (i // 3) * (ch + gap)
        mac = i >= 3
        tiles.append(f"""
<g>
  <rect x="{x}" y="{y}" width="{cw}" height="{ch}" rx="28" fill="{t['card']}" stroke="{t['line']}"/>
  <rect x="{x + 32}" y="{y + 32}" width="72" height="72" rx="18" fill="{c1}"/>
  {glyph(kind, x + 68, y + 68, c2)}
  <text x="{x + cw - 32}" y="{y + 64}" text-anchor="end" font-size="44" font-weight="700" fill="{t['ink']}" letter-spacing="-1">{count}</text>
  <text x="{x + cw - 32}" y="{y + 92}" text-anchor="end" font-size="16" fill="{t['faint']}">tools</text>
  <text x="{x + 32}" y="{y + 158}" font-size="30" font-weight="700" fill="{t['ink']}" letter-spacing="-0.5">{name}</text>
  <text x="{x + 32}" y="{y + 196}" font-size="20" fill="{t['soft']}">{lines[0]}</text>
  <text x="{x + 32}" y="{y + 224}" font-size="20" fill="{t['soft']}">{lines[1]}</text>
  {f'<text x="{x + 32}" y="{y + 254}" font-size="14" font-weight="600" fill="{t["faint"]}" letter-spacing="1.2">WITH THE MAC HELPER</text>' if mac else ''}
</g>""")
    word = {10: "Ten", 11: "Eleven", 12: "Twelve"}[len(APPS)]
    summary = ", ".join([f"{APPS[0][1]} {APPS[0][2]} tools"] + [f"{a[1]} {a[2]}" for a in APPS[1:]])
    return svg(w, h, f"{word} apps, one connector: {summary}.", f"""
<rect width="{w}" height="{h}" rx="36" fill="{t['bg']}"/>
<text x="640" y="72" text-anchor="middle" font-size="46" font-weight="700" fill="{t['ink']}" letter-spacing="-1.2">{word} apps. One connector.</text>
<text x="640" y="108" text-anchor="middle" font-size="21" fill="{t['soft']}">Plus a health check that tests every service in one call.</text>
{''.join(tiles)}
""")


# ------------------------------------------------------------------ how it works
def node(t: dict, x: float, y: float, w: float, h: float, title: str, sub: str, accent: str | None = None, sub2: str = "") -> str:
    stroke = accent or t["line"]
    width = 2.5 if accent else 1
    top = h / 2 - (14 if sub2 else 4)
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="22" fill="{t["card"]}" stroke="{stroke}" stroke-width="{width}"/>'
            f'<text x="{x + w / 2}" y="{y + top}" text-anchor="middle" font-size="24" font-weight="700" fill="{t["ink"]}">{title}</text>'
            f'<text x="{x + w / 2}" y="{y + top + 28}" text-anchor="middle" font-size="18" fill="{t["soft"]}">{sub}</text>'
            + (f'<text x="{x + w / 2}" y="{y + top + 52}" text-anchor="middle" font-size="18" fill="{t["soft"]}">{sub2}</text>' if sub2 else ""))


def arrow(t: dict, x1, y1, x2, y2, label: str, lx: float, ly: float, anchor: str = "middle") -> str:
    return (f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{t["faint"]}" stroke-width="2" marker-end="url(#head)"/>'
            f'<text x="{lx}" y="{ly}" text-anchor="{anchor}" font-size="18" fill="{t["faint"]}">{label}</text>')


def how(t: dict) -> str:
    w, h = 1280, 520
    return svg(w, h, "How it works: your AI (Claude, Codex, ChatGPT or any MCP client) connects to your server over OAuth and MCP, or starts it locally; the server talks to iCloud Mail, Calendar and "
                     "Contacts; an optional Mac helper connects out to the server for Reminders, Notes, iCloud Drive, Maps, "
                     "Messages, Health and Photos; an optional menu bar app controls the server through a private admin port.", f"""
<defs><marker id="head" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" orient="auto-start-reverse">
  <path d="M0 0 L10 5 L0 10 z" fill="{t['faint']}"/></marker></defs>
<rect width="{w}" height="{h}" rx="36" fill="{t['bg']}"/>
<text x="640" y="68" text-anchor="middle" font-size="40" font-weight="700" fill="{t['ink']}" letter-spacing="-1">How it works.</text>
{node(t, 60, 150, 280, 110, "Your AI", "Claude, Codex, ChatGPT…")}
{node(t, 500, 150, 280, 110, "icloud-mcp", "on your server or your Mac", "#7d3cff")}
{node(t, 940, 150, 280, 110, "iCloud", "Mail · Calendar · Contacts")}
{node(t, 500, 360, 280, 110, "Mac helper", "optional, connects out")}
{node(t, 940, 360, 280, 110, "On your Mac", "Reminders · Notes · Drive", sub2="Maps · Messages · Health")}
{node(t, 60, 360, 280, 110, "Menu bar app", "optional, on the same Mac")}
{arrow(t, 342, 205, 496, 205, "OAuth + MCP", 420, 190)}
{arrow(t, 782, 205, 936, 205, "IMAP · SMTP · DAV", 860, 190)}
{arrow(t, 640, 358, 640, 264, "pinned TLS, outbound only", 656, 316, "start")}
{arrow(t, 782, 415, 936, 415, "EventKit · MapKit", 860, 400)}
{arrow(t, 342, 390, 540, 266, "admin, this Mac only", 462, 300, "end")}
""")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for name, draw in (("hero", hero), ("apps", apps), ("how", how)):
        for theme, colours in THEMES.items():
            (OUT / f"{name}-{theme}.svg").write_text(draw(colours))
    print(sorted(p.name for p in OUT.iterdir()))
