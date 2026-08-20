"""Markdown surface: frontmatter splitting and wiki-link grammar.

Link resolution follows Vault-LD SPEC 4.4.1 — the alias is display-only and
ignored, a path disambiguates but resolution uses the final segment, and a
fragment addresses a location inside a note rather than a resource, so the edge
resolves to the note itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import yaml

# The optional '!' is Obsidian's embed marker. It changes how the target is
# displayed, not what it refers to, so the grammar swallows it and resolution
# treats [[X]] and ![[X]] identically.
WIKILINK = re.compile(r"!?\[\[([^\[\]]+?)\]\]")
FRONTMATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
# Relative markdown links: [harness](./Harness.md). Not Obsidian's syntax, but
# it is what a GitHub-first vault uses, and it means the same thing.
MDLINK = re.compile(r"\[([^\]]*)\]\((\.{0,2}/[^)\s]+?\.md)(?:#[^)\s]*)?\)")


@dataclass(frozen=True)
class WikiLink:
    raw: str
    name: str  # final path segment, the thing that resolves
    path: str | None  # full path if one was given, for disambiguation
    alias: str | None
    fragment: str | None


def parse_wikilink(inner: str) -> WikiLink:
    raw = inner
    alias = None
    if "|" in inner:
        inner, alias = inner.split("|", 1)
        alias = alias.strip()
    fragment = None
    if "#" in inner:
        inner, fragment = inner.split("#", 1)
        fragment = fragment.strip()
    target = inner.strip()
    path = target if "/" in target else None
    name = target.rsplit("/", 1)[-1]
    return WikiLink(raw=raw, name=name, path=path, alias=alias, fragment=fragment or None)


def as_wikilink(value: object) -> WikiLink | None:
    """Return the link if the value is exactly one wiki link, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = WIKILINK.fullmatch(text)
    return parse_wikilink(match.group(1)) if match else None


def find_wikilinks(text: str) -> list[WikiLink]:
    return [parse_wikilink(m.group(1)) for m in WIKILINK.finditer(text)]


def find_markdown_links(text: str) -> list[WikiLink]:
    """Relative .md links, normalised into the same shape as wiki links so the
    adapters only have to know about one kind of edge."""
    from urllib.parse import unquote

    links = []
    for match in MDLINK.finditer(text):
        target = unquote(match.group(2))
        stem = target.rsplit("/", 1)[-1].removesuffix(".md")
        links.append(
            WikiLink(raw=target, name=stem, path=target, alias=match.group(1) or None, fragment=None)
        )
    return links


def split_frontmatter(text: str) -> tuple[dict, str]:
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return {}, text[match.end() :]
    if not isinstance(data, dict):
        data = {}
    return data, text[match.end() :]


def derive_title(frontmatter: dict, body: str, filename: str) -> str:
    for key in ("label", "prefLabel", "title"):
        value = frontmatter.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return filename


def first_paragraph(body: str, limit: int = 240) -> str:
    """The blurb shown on hover. Strips the leading H1 and link syntax."""
    lines = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if not stripped:
            if lines:
                break
            continue
        lines.append(stripped)
    text = " ".join(lines)
    text = WIKILINK.sub(lambda m: parse_wikilink(m.group(1)).alias or parse_wikilink(m.group(1)).name, text)
    text = MDLINK.sub(lambda m: m.group(1), text)  # keep the link text, drop the target
    text = re.sub(r"[`*_]", "", text)
    return text[:limit].strip()
