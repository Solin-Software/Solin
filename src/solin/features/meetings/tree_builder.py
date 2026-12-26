"""Build canonical trees from parsed publications without storage or UI dependencies."""

import re
from collections import Counter
from dataclasses import asdict
from operator import itemgetter

from .publication_models import MeetingMedia, MeetingPublicationRef, MemorialData, WeekData
from .section_meta import SECTION_META
from .tree_types import Node, iter_nodes, publication_subsection_key, source_hash, stable_node_id

_TAGS = re.compile(r"<[^>]+>")
_MIDWEEK = ("tgw", "ayfm", "lac")
_TIMING = ("start_trim_ticks", "end_trim_ticks", "base_duration_ticks")


def _strip(value: str) -> str:
    return _TAGS.sub("", value or "").strip()


def _media_identity(item: MeetingMedia) -> str:
    if item.multimedia_id:
        return f"mm{item.multimedia_id}"
    if item.key_symbol or item.track or item.issue_tag:
        return f"{item.key_symbol}:{item.track}:{item.issue_tag}"
    if item.meps_doc_id:
        return f"doc{item.meps_doc_id}"
    if source := item.publication_source:
        return "publication:" + ":".join(source.get(k, "") for k in ("pub", "language", "issue", "member"))
    if item.file_path:
        return f"path:{source_hash(item.file_path)[:16]}"
    return source_hash(asdict(item))[:20]


def canonical_media_source_hash(node: Node) -> str:
    """Exclude materialization paths and container checksums from publication content."""
    ref = dict(node.get("media_ref") or {})
    source = ref.get("publication_source")
    if source and source.get("member"):
        ref.pop("file_path", None)
        ref["publication_source"] = {k: v for k, v in source.items() if k != "checksum"}
    return source_hash(
        {
            "type": "media",
            "title": node.get("title", ""),
            "media_type": node.get("media_type", ""),
            "media_ref": ref,
        }
    )


def _media(scope: str, item: MeetingMedia) -> Node:
    ref = asdict(item)
    timing = {field: ref.pop(field) for field in _TIMING}
    if item.key_symbol or item.meps_doc_id:
        ref["jw_identity_authoritative"] = True
    label = _strip(item.label or item.caption)
    node: Node = {
        "type": "media",
        "title": label or "Media",
        "auto_title": not label,
        "media_type": item.media_type,
        "media_ref": ref,
        "children": [],
        "meeting_source_key": f"media:{scope}:{_media_identity(item)}",
        **{k: v for k, v in timing.items() if v},
    }
    node["meeting_source_hash"] = canonical_media_source_hash(node)
    return node


def _group(key: str, title: str, hue: int, children: list[Node], collapsed: bool) -> Node:
    kind, _, code = key.split(":", 2)
    payload: Node = {"type": kind, "title": title, "color_hue": hue}
    identity = dict(payload, section_code=code) if kind == "section" else payload
    return {
        **payload,
        "collapsed": collapsed,
        "children": children,
        "meeting_source_key": key,
        "meeting_source_hash": source_hash(identity),
    }


def _section(meeting: str, code: str, children: list[Node]) -> Node:
    title, hue = SECTION_META[code]
    return _group(f"section:{meeting}:{code}", title, hue, children, not children and code != "public_talk")


def _identify(nodes: list[Node]) -> list[Node]:
    # Repeated references share a media identity but each occurrence needs a distinct placement.
    seen: Counter[str] = Counter()
    for node in iter_nodes(nodes):
        key = node["meeting_source_key"]
        seen[key] += 1
        if seen[key] > 1:
            key = f"{key}:occurrence:{seen[key]}"
            node["meeting_source_key"] = key
        node["meeting_generated"] = True
        node["id"] = stable_node_id(key)
    return nodes


def _study_references(wd: WeekData) -> list[MeetingPublicationRef]:
    """Normalize separate congregation Bible study extracts into publication references."""
    ref = wd.cbs_ref
    if not ref or not wd.cbs_items:
        return []
    ids = {_strip(str(title)): int(key) for key, title in (ref.get("doc_titles") or {}).items() if title}
    stories: dict[str, list[MeetingMedia]] = {}
    for item in wd.cbs_items:
        title = _strip(item.cbs_article_title or ref.get("title", ""))
        stories.setdefault(title, []).append(item)
    return [
        MeetingPublicationRef(
            section="lac",
            begin_ordinal=int(ref.get("cbs_start", 999999)),
            pub=str(ref.get("pub") or "").strip() or "cbs",
            publication_title=ref.get("publication_title") or "",
            caption=title,
            meps_doc_id=ids.get(title, 0),
            is_cbs=True,
            items=items,
        )
        for title, items in stories.items()
    ]


def _publications(wd: WeekData) -> dict[str, list[tuple[int, Node]]]:
    refs = [ref for ref in wd.mwb_publication_refs if ref.items]
    separate_study = not any(ref.is_cbs for ref in refs)
    if separate_study:
        refs.extend(_study_references(wd))

    groups: dict[tuple[bool, str, str, str], list[MeetingPublicationRef]] = {}
    for ref in sorted(refs, key=lambda r: r.begin_ordinal):
        section = ref.section or "lac"
        if section not in _MIDWEEK:
            continue
        pub = ref.pub.strip() or "ref"
        title = " ".join(ref.publication_title.split()) or pub
        groups.setdefault((ref.is_cbs, section, pub, title), []).append(ref)

    result: dict[str, list[tuple[int, Node]]] = {}
    for (study, section, pub, title), articles in groups.items():
        scope = "cbs" if study else f"ref:{section}:{pub}"
        media_scope = f"cbs:{pub}" if study else scope
        children: list[Node] = []
        for index, article in enumerate(articles):
            caption = _strip(article.caption or ("" if study and separate_study else title))
            if caption:
                marker = article.meps_doc_id or f"{source_hash(caption)[:16]}:{index}"
                payload = {"type": "marker", "text": caption}
                children.append(
                    {
                        **payload,
                        "children": [],
                        "meeting_source_key": f"marker:{scope}:{marker}",
                        "meeting_source_hash": source_hash(payload),
                    }
                )
            children.extend(_media(f"{media_scope}:{article.meps_doc_id or index}", m) for m in article.items)
        key = publication_subsection_key(f"subsection:{media_scope}", title)
        hue = 275 if study else SECTION_META[section][1]
        group = _group(key, title, hue, children, not study and section != "lac")
        result.setdefault(section, []).append((articles[0].begin_ordinal, group))
    return result


class MeetingTreeBuilder:
    """Produce a fresh editable tree in publication order for each meeting."""

    def build_midweek(self, wd: WeekData) -> list[Node]:
        sections: dict[str, list[tuple[int, Node]]] = {code: [] for code in _MIDWEEK}
        for item in wd.mwb_all_media:
            code = item.section or "tgw"
            if code in sections:
                sections[code].append((item.begin_ordinal, _media(f"mwb:{code}", item)))
        for code, groups in _publications(wd).items():
            sections[code].extend(groups)
        return _identify(
            [
                _section("mwb", code, [node for _, node in sorted(entries, key=itemgetter(0))])
                for code, entries in sections.items()
            ]
        )

    def build_weekend(self, wd: WeekData) -> list[Node]:
        study = [_media("wt", item) for item in wd.wt_all_media]
        return _identify(
            [
                _section("wt", "public_talk", []),
                _section("wt", "wt", study),
            ]
        )

    def build_memorial(self, md: MemorialData) -> list[Node]:
        return _identify([_section("memorial", "memorial", [_media("memorial", item) for item in md.videos])])
