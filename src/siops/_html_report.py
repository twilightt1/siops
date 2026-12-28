"""Shared building blocks for portable SIOps reports."""

from collections.abc import Sequence
from html import escape
from pathlib import Path

_STYLE = """
:root{color-scheme:light;--ink:#15313b;--muted:#4d626b;--line:#d8e3e7;--accent:#085d54}
*{box-sizing:border-box}body{margin:0;background:#edf4f4;color:var(--ink);
font:16px/1.55 system-ui,sans-serif}main{max-width:1152px;margin:auto;padding:48px 24px}
header{border-bottom:1px solid var(--line);padding-bottom:22px;margin-bottom:28px}
h1,h2,h3,p,ol{margin:0}h1{font-size:clamp(2rem,7vw,3.2rem);line-height:1.1}
h2{font-size:1.45rem}.subtitle,.hint,small,time{color:var(--muted)}.subtitle{margin-top:10px}
nav{display:flex;flex-wrap:wrap;gap:8px 18px;margin-bottom:18px}a{color:var(--accent)}
section{background:white;border:1px solid var(--line);border-radius:16px;padding:24px;margin:0 0 24px}
.meta{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:8px;margin:18px 0 22px}
dt{font-size:.8rem;color:var(--muted)}dd{margin:0}details{border-top:1px solid var(--line);padding:14px 0}
summary{cursor:pointer;font-weight:650}table{width:100%;border-collapse:collapse;font-size:.92rem}
th,td{text-align:left;padding:8px 9px;border-bottom:1px solid var(--line);vertical-align:top}
.scroll{overflow:auto}code{overflow-wrap:anywhere}.rankings{margin:14px 0 4px}
.message{padding:12px 15px;background:#e9f4f1;border-left:3px solid var(--accent)}
.hint{margin:6px 0}.empty{padding:18px;background:white;border:1px solid var(--line);border-radius:12px}
@media(max-width:600px){main{padding:24px 12px}section{padding:17px}.meta{grid-template-columns:1fr}}
"""


def table(
    headers: tuple[str, ...],
    rows: Sequence[tuple[str, ...]],
    *,
    label: str | None = None,
) -> str:
    """Render escaped headers and preformatted HTML cells."""
    region = (
        f' role="region" aria-label="{escape(label)}" tabindex="0"' if label else ""
    )
    titles = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows
    )
    return f'<div class="scroll"{region}><table><thead><tr>{titles}</tr></thead><tbody>{body}</tbody></table></div>'


def write_report(
    destination: Path, title: str, content: str, *, extra_style: str = ""
) -> Path:
    """Write a new standalone HTML report with no remote resource access."""
    with destination.open("x", encoding="utf-8") as output:
        output.write(
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" '
            "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
            f"<title>{escape(title)}</title><style>{_STYLE}{extra_style}</style>"
            f"</head><body><main>{content}</main></body></html>\n"
        )
    return destination
