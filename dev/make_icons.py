"""Generate every binary icon from assets/logo.svg, the source of truth.

    pip install cairosvg pillow   # dev-only, not a runtime dependency
    python dev/make_icons.py

Writes:
    assets/logo-512.png                      (also the .mcpb bundle icon)
    assets/social-preview.png                (1280x640 sharing card)
    src/icloud_mcp/static/icon-512.png, icon-192.png, icon-180.png,
    src/icloud_mcp/static/icon-32.png, favicon.ico (16/32/48)
    menubar/Resources/AppIcon.icns

The logo is the landing page's mark: a white cloud outline on the
blue -> violet -> pink gradient. Keep assets/logo.svg as the only
hand-edited icon; regenerate the rest with this script.
"""
from __future__ import annotations

import io
from pathlib import Path

import cairosvg
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
LOGO = ROOT / "assets" / "logo.svg"
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Helvetica Neue', Helvetica, Arial, sans-serif"


def _render_bytes(data: bytes, w: int, h: int | None = None) -> Image.Image:
    png = cairosvg.svg2png(bytestring=data, output_width=w, output_height=h)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def render(svg: Path, w: int, h: int | None = None) -> Image.Image:
    """Render an SVG file from inside this repo — nothing else.

    Only Path objects under ROOT are accepted, so no caller can pass an
    untrusted SVG string (with external entities or file references)
    to the renderer.
    """
    if not isinstance(svg, Path) or not svg.resolve().is_relative_to(ROOT):
        raise ValueError(f"svg must be a Path inside {ROOT}")
    return _render_bytes(svg.read_bytes(), w, h)


_BLOCKED_TAGS = {"script", "image", "foreignobject", "iframe", "use", "a"}


def _logo_inner() -> str:
    """The logo's root children, parsed as XML — never string-sliced.

    Parsing (instead of copying raw text out of logo.svg) means a
    hand-edited logo cannot smuggle extra markup into the social card:
    anything that is not a plain drawing element is rejected outright.
    """
    import xml.etree.ElementTree as ET

    ET.register_namespace("", "http://www.w3.org/2000/svg")
    root = ET.fromstring(LOGO.read_text())
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1].lower()
        if tag in _BLOCKED_TAGS:
            raise ValueError(f"logo.svg contains a blocked element: <{tag}>")
        for attr, value in el.attrib.items():
            if attr.rsplit("}", 1)[-1].lower() in ("href",) and not value.startswith("#"):
                raise ValueError(f"logo.svg contains an external reference: {value}")
    inner = "".join(ET.tostring(child, encoding="unicode") for child in root)
    return (inner.replace('id="bg"', 'id="logo-bg"').replace('url(#bg)', 'url(#logo-bg)')
                 .replace('id="shine"', 'id="logo-shine"').replace('url(#shine)', 'url(#logo-shine)'))


def social_card() -> str:
    inner = _logo_inner()
    pills = "".join(
        f'<g><rect x="{x}" y="{y}" width="{w}" height="52" rx="26" fill="#ffffff" fill-opacity="0.08" stroke="#ffffff" stroke-opacity="0.22"/>'
        f'<text x="{x + w / 2}" y="{y + 35}" text-anchor="middle" font-size="25" fill="#e5e7eb">{label}</text></g>'
        for x, y, w, label in [(500, 360, 108, "Mail"), (624, 360, 168, "Calendar"), (808, 360, 168, "Contacts"),
                               (500, 432, 190, "Reminders"), (706, 432, 112, "Notes"), (834, 432, 196, "iCloud Drive")]
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 640" width="1280" height="640">
<defs><linearGradient id="cardbg" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#101736"/><stop offset="1" stop-color="#1e1b4b"/></linearGradient></defs>
<rect width="1280" height="640" fill="url(#cardbg)"/>
<svg x="70" y="130" width="380" height="380" viewBox="0 0 512 512">{inner}</svg>
<text x="500" y="248" font-family="{FONT}" font-size="96" font-weight="700" fill="#ffffff" letter-spacing="-2">iCloud MCP</text>
<text x="503" y="318" font-family="{FONT}" font-size="30" fill="#c7d2fe">Your iCloud, in your AI. Self-hosted, approval-first.</text>
{pills}
<text x="503" y="580" font-family="{FONT}" font-size="20" fill="#9ca3af">github.com/epinethrone/icloud-mcp · Model Context Protocol server · MIT</text>
</svg>
'''


def main() -> None:
    master = render(LOGO, 1024)
    targets = [
        (ROOT / "assets" / "logo-512.png", 512),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-512.png", 512),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-192.png", 192),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-180.png", 180),
        (ROOT / "src" / "icloud_mcp" / "static" / "icon-32.png", 32),
    ]
    for path, size in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        master.resize((size, size), Image.LANCZOS).save(path)
        print(path.relative_to(ROOT), size)

    favicon = ROOT / "src" / "icloud_mcp" / "static" / "favicon.ico"
    master.save(favicon, format="ICO", sizes=[(16, 16), (32, 32), (48, 48)])
    print(favicon.relative_to(ROOT), "16/32/48")

    icns = ROOT / "menubar" / "Resources" / "AppIcon.icns"
    icns.parent.mkdir(parents=True, exist_ok=True)
    master.save(icns, format="ICNS")
    print(icns.relative_to(ROOT))

    # The card string is built only from _logo_inner()'s validated,
    # parsed logo children plus the static template in social_card()
    # above — never from outside input — so it may use _render_bytes.
    _render_bytes(social_card().encode(), 1280, 640).convert("RGB").save(ROOT / "assets" / "social-preview.png")
    print("assets/social-preview.png 1280x640")


if __name__ == "__main__":
    main()
