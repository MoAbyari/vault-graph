"""Body rendering. Wiki links become in-app navigation, so clicking a link in
the detail panel flies the camera to that node rather than leaving the graph.

Raw HTML in notes stays escaped (`html: False`), and link substitution happens
*after* rendering so the anchors this module injects are the only markup that
gets through. Code spans and fenced blocks are skipped, because `[[Recipe]]`
inside backticks is documentation about the syntax, not a link.
"""

from __future__ import annotations

import html
import re

from markdown_it import MarkdownIt

from .mdutil import WIKILINK, parse_wikilink

_md = MarkdownIt("commonmark", {"linkify": True, "html": False}).enable("table")
_CODE = re.compile(r"(<code[^>]*>.*?</code>|<pre[^>]*>.*?</pre>)", re.DOTALL)


def render_markdown(body: str, notes: dict, assets: set[str] | frozenset[str] = frozenset()) -> str:
    by_name: dict[str, str] = {}
    for iri, record in notes.items():
        if record.path:
            stem = record.path.rsplit("/", 1)[-1].removesuffix(".md")
            by_name.setdefault(stem, iri)
        if record.title:
            by_name.setdefault(record.title, iri)

    def replace(match: re.Match) -> str:
        link = parse_wikilink(match.group(1))
        display = html.escape(link.alias or link.name)
        target = by_name.get(link.name)
        if target is None:
            # An attachment that exists is inert here (the panel shows notes,
            # not files), but it is not an error and must not look like one.
            if link.name in assets:
                return f'<span class="wl wl--asset">{display}</span>'
            return (
                f'<span class="wl wl--dangling" '
                f'title="no note named {html.escape(link.name, quote=True)}">{display}</span>'
            )
        return f'<a class="wl" href="#" data-iri="{html.escape(target, quote=True)}">{display}</a>'

    rendered = _md.render(body)
    parts = _CODE.split(rendered)
    for i, part in enumerate(parts):
        if not part.startswith(("<code", "<pre")):
            parts[i] = WIKILINK.sub(replace, part)
    return "".join(parts)
