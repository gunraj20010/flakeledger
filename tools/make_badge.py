#!/usr/bin/env python3
"""Generate docs/badge.svg from docs/metrics.json. Honest numbers only:
the badge shows exactly what metrics.json says, zeros included."""
import html, json, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

def badge_svg(m):
    label = "flakeledger"
    value = (f"{m['stars']} stars · {m['paid_teams']} paid teams · "
             f"${m['revenue_usd']} revenue")
    lw, vw = 86, 7 * len(value) + 16
    w = lw + vw
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="20" role="img" aria-label="{html.escape(label)}: {html.escape(value)}">
<title>{html.escape(label)}: {html.escape(value)} (updated {html.escape(str(m["updated"]))})</title>
<rect width="{lw}" height="20" fill="#24292f"/>
<rect x="{lw}" width="{vw}" height="20" fill="#1f6feb"/>
<text x="{lw/2}" y="14" fill="#fff" font-family="Verdana,sans-serif" font-size="11" text-anchor="middle">{label}</text>
<text x="{lw + vw/2}" y="14" fill="#fff" font-family="Verdana,sans-serif" font-size="11" text-anchor="middle">{html.escape(value)}</text>
</svg>
'''

def main():
    m = json.loads((ROOT / "docs/metrics.json").read_text())
    out = ROOT / "docs/badge.svg"
    out.write_text(badge_svg(m))
    print(f"wrote {out}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
