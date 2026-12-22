"""XHTML5 sanitizing, serialization, wrapping, and block splitting."""

from __future__ import annotations

import html
import re
import warnings
import xml.etree.ElementTree as ET
from typing import Any

from .constants import (
    EPUB_NS,
    MATHML_NS,
    SVG_CASE_FIXES,
    SVG_NS,
    UNSAFE_URI_RE,
    VALID_XHTML5_TAGS,
    XHTML_NS,
)
from .text import (
    _build_document_id_map,
    normalize_text,
    sanitize_id,
    xml_escape_attr,
    xml_escape_text,
)


def _detect_foreign_properties(xhtml_text: str) -> list[str]:
    """Detect EPUB OPF manifest properties ('svg', 'mathml') by XML namespace or local name."""
    has_svg = False
    has_mathml = False
    try:
        root = ET.fromstring(xhtml_text)
        for el in root.iter():
            tag = el.tag
            loc = tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()
            if tag.startswith(f"{{{SVG_NS}}}") or loc == "svg":
                has_svg = True
            elif tag.startswith(f"{{{MATHML_NS}}}") or loc == "math":
                has_mathml = True
    except ET.ParseError:
        has_svg = bool(re.search(r"<(?:[A-Za-z0-9_-]+:)?svg\b", xhtml_text, re.IGNORECASE))
        has_mathml = bool(re.search(r"<(?:[A-Za-z0-9_-]+:)?math\b", xhtml_text, re.IGNORECASE))
    props: list[str] = []
    if has_svg:
        props.append("svg")
    if has_mathml:
        props.append("mathml")
    return props


def wrap_xhtml_document(
    title: str,
    body_inner_html: str,
    lang: str = "ro",
    epub_type: str = "chapter",
    css_href: str = "../styles/universal.css",
) -> str:
    """Wrap sanitized HTML body content in a strict EPUB 3.3 XHTML5 document."""
    safe_title = xml_escape_text(title)
    safe_lang = xml_escape_attr(lang)
    safe_type = xml_escape_attr(epub_type)
    safe_css = xml_escape_attr(css_href)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" '
        f'xml:lang="{safe_lang}" lang="{safe_lang}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        f"  <title>{safe_title}</title>\n"
        f'  <link rel="stylesheet" type="text/css" href="{safe_css}" />\n'
        "</head>\n"
        "<body>\n"
        f'<section epub:type="{safe_type}">\n'
        f"{body_inner_html.strip()}\n"
        "</section>\n"
        "</body>\n"
        "</html>\n"
    )


def _parse_css_class_styles(css_text: str) -> dict[str, dict[str, str]]:
    """Extract simple `.class { prop: val; }` declarations from source EPUB CSS."""
    rules: dict[str, dict[str, str]] = {}
    cleaned = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    for m in re.finditer(r"([^{}]+)\{([^{}]+)\}", cleaned):
        selectors = [s.strip() for s in m.group(1).split(",")]
        props: dict[str, str] = {}
        for decl in m.group(2).split(";"):
            if ":" not in decl:
                continue
            k, v = decl.split(":", 1)
            props[k.strip().lower()] = v.strip().lower()
        for sel in selectors:
            cm = re.search(r"\.([A-Za-z0-9_-]+)$", sel)
            if cm:
                rules.setdefault(cm.group(1), {}).update(props)
    return rules


def _require_bs4() -> Any:
    try:
        from bs4 import (  # type: ignore[import-not-found]
            BeautifulSoup,
            XMLParsedAsHTMLWarning,
        )

        warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    except ImportError as exc:
        raise RuntimeError(
            "beautifulsoup4 is required for rich HTML/EPUB extraction; "
            "run with the pipeline virtualenv."
        ) from exc
    return BeautifulSoup


def _count_raw_words(raw_html: str) -> int:
    """Count words in raw HTML/XHTML before sanitization."""
    body_m = re.search(r"<body[^>]*>(.*)</body>", raw_html, re.DOTALL | re.IGNORECASE)
    chunk = body_m.group(1) if body_m else raw_html
    chunk = re.sub(
        r"<(?:script|style)[^>]*>.*?</(?:script|style)>",
        " ",
        chunk,
        flags=re.DOTALL | re.IGNORECASE,
    )
    # Remove inline spans without adding spaces so `S<span>ă</span>` stays one word.
    chunk = re.sub(
        r"</?(?:span|b|i|em|strong|u|sup|sub|a|font)\b[^>]*>", "", chunk, flags=re.IGNORECASE
    )
    plain = html.unescape(re.sub(r"<[^>]+>", " ", chunk))
    return len(plain.split())


def _count_internal_links(raw_html: str) -> int:
    """Count internal (non-http/mailto) <a href=...> links in HTML."""
    count = 0
    for href in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', raw_html, re.IGNORECASE):
        h = html.unescape(href).strip()
        if h and not h.startswith(("http://", "https://", "mailto:", "file:")):
            count += 1
    return count


def sanitize_html_fragment(
    raw_html: str,
    lang: str = "ro",
    css_rules: dict[str, dict[str, str]] | None = None,
    strip_page_numbers: bool = False,
    id_map: dict[str, str] | None = None,
) -> str:
    """Clean XHTML/HTML body markup into minimal dark-mode-safe EPUB3 XHTML5."""
    css_rules = css_rules or {}
    try:
        BeautifulSoup = _require_bs4()
        from bs4 import Comment, NavigableString, Tag  # type: ignore[import-not-found]
    except RuntimeError:
        return _sanitize_xml_stdlib(
            raw_html, lang=lang, strip_page_numbers=strip_page_numbers, id_map=id_map
        )

    soup = BeautifulSoup(raw_html, "lxml")
    body = soup.body or soup

    for comment in body.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for bad in body.find_all(["script", "style", "meta", "link", "iframe", "object", "embed"]):
        bad.decompose()

    if id_map is None:
        raw_ids: list[str] = []
        if body.get("id"):
            raw_ids.append(str(body["id"]))
        for node in body.find_all(True):
            if not isinstance(node, Tag) or node.attrs is None:
                continue
            if node.get("id"):
                raw_ids.append(str(node["id"]))
            elif node.name and node.name.lower() == "a" and node.get("name"):
                raw_ids.append(str(node["name"]))
        id_map = _build_document_id_map(raw_ids)

    # Track elements inside <svg> and <math> while stripping active content / event attrs.
    foreign_descendants: set[int] = set()
    for foreign_el in body.find_all(["svg", "math"]):
        for bad_f in foreign_el.find_all(
            ["script", "iframe", "object", "embed", "foreignobject"]
        ):
            bad_f.decompose()
        for node in [foreign_el, *foreign_el.descendants]:
            if isinstance(node, Tag) and node.attrs is not None:
                if node is not foreign_el:
                    foreign_descendants.add(id(node))
                for ak in list(node.attrs.keys()):
                    av = node.attrs.get(ak)
                    av_str = " ".join(str(x) for x in av) if isinstance(av, list) else str(av)
                    if ak.lower().startswith("on") or UNSAFE_URI_RE.match(av_str):
                        del node.attrs[ak]

    for el in list(body.find_all(True)):
        if not isinstance(el, Tag) or el.attrs is None:
            continue
        if id(el) in foreign_descendants or el.name.lower() in ("svg", "math"):
            continue
        tag_name = el.name.lower()
        if tag_name == "b":
            el.name = "strong"
        elif tag_name == "i":
            el.name = "em"
        elif tag_name == "u":
            el.name = "span"
            el["class"] = ["underline"]
        elif tag_name == "center":
            el.name = "p"
            el["class"] = ["center"]
        elif tag_name == "font" or tag_name not in VALID_XHTML5_TAGS:
            el.unwrap()
            continue

        classes = el.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        inline_style = (el.get("style") or "").lower().replace(" ", "")

        is_italic = "font-style:italic" in inline_style
        is_bold = "font-weight:bold" in inline_style or any(
            f"font-weight:{w}" in inline_style for w in ("600", "700", "800", "900")
        )
        is_super = "vertical-align:super" in inline_style
        is_sub = "vertical-align:sub" in inline_style
        is_center = "text-align:center" in inline_style
        is_right = "text-align:right" in inline_style
        is_indented_verse = False

        for cls in classes:
            r = css_rules.get(cls, {})
            if r.get("font-style") == "italic":
                is_italic = True
            if r.get("font-weight") in ("bold", "600", "700", "800", "900"):
                is_bold = True
            if r.get("vertical-align") == "super":
                is_super = True
            if r.get("vertical-align") == "sub":
                is_sub = True
            if r.get("text-align") == "center":
                is_center = True
            if r.get("text-align") == "right":
                is_right = True
            ml = r.get("margin-left", "")
            ti = r.get("text-indent", "")
            if ml and not ml.startswith("0") and ti in ("0", "0px", "0in", "0em", ""):
                is_indented_verse = True

        if el.name == "span":
            if is_super:
                el.name = "sup"
            elif is_sub:
                el.name = "sub"
            elif is_bold and not is_italic:
                el.name = "strong"
            elif is_italic and not is_bold:
                el.name = "em"
            elif is_bold and is_italic:
                el.name = "strong"
                em = soup.new_tag("em")
                for child in list(el.contents):
                    em.append(child.extract())
                el.append(em)
            elif "underline" in classes or el.get("id"):
                if "underline" in classes:
                    el["class"] = ["underline"]
            else:
                el.unwrap()
                continue

        if el.name == "a" and el.get("name") and not el.get("id"):
            el["id"] = el["name"]
        if el.name == "a" and not el.get("href") and not el.get("id"):
            el.unwrap()
            continue

        keep_classes: list[str] = []
        if el.name == "p":
            if is_center or "center" in classes:
                keep_classes.append("center")
            elif is_right or "right" in classes:
                keep_classes.append("right")
            if is_indented_verse or "verse-line" in classes:
                keep_classes.append("verse-line")
            if "noindent" in classes or "first" in classes:
                keep_classes.append("noindent")
            if "scene-break" in classes:
                keep_classes.append("scene-break")
        elif el.name == "blockquote" and "verse" in classes:
            keep_classes.append("verse")
        elif el.name == "span" and "underline" in classes:
            keep_classes.append("underline")
        elif el.name == "a" and "noteref" in classes:
            keep_classes.append("noteref")
        elif el.name == "aside" and "footnote" in classes:
            keep_classes.append("footnote")
        elif el.name == "section" and "footnotes" in classes:
            keep_classes.append("footnotes")

        allowed_attrs: dict[str, Any] = {}
        if el.get("id"):
            raw_el_id = str(el["id"])
            allowed_attrs["id"] = id_map.get(raw_el_id, sanitize_id(raw_el_id))
        if el.get("epub:type"):
            raw_et = el["epub:type"]
            tokens = raw_et if isinstance(raw_et, list) else str(raw_et).split()
            clean_et = [str(tok) for tok in tokens if ":" not in str(tok)]
            if clean_et:
                allowed_attrs["epub:type"] = " ".join(clean_et)
        if el.name == "a" and el.get("href"):
            href_val = str(el["href"])
            if not UNSAFE_URI_RE.match(href_val):
                if href_val.startswith("#") and href_val[1:] in id_map:
                    href_val = f"#{id_map[href_val[1:]]}"
                allowed_attrs["href"] = href_val
        if el.name == "img":
            if el.get("src"):
                allowed_attrs["src"] = el["src"]
            allowed_attrs["alt"] = el.get("alt") or ""
        if el.name in ("td", "th"):
            for span_attr in ("colspan", "rowspan"):
                val = el.get(span_attr)
                if val and str(val).isdigit() and int(val) > 1:
                    allowed_attrs[span_attr] = str(val)
        if keep_classes:
            allowed_attrs["class"] = keep_classes
        el.attrs = allowed_attrs

    for tbl in body.find_all("table"):
        for bad_wrap in list(tbl.find_all(["blockquote", "div"], recursive=False)):
            if bad_wrap.find("tr"):
                bad_wrap.unwrap()
        direct_cols = tbl.find_all("col", recursive=False)
        if direct_cols:
            cg = soup.new_tag("colgroup")
            direct_cols[0].insert_before(cg)
            for col_el in direct_cols:
                cg.append(col_el.extract())

    # XHTML5 forbids flow-only blocks inside phrasing-only parents; preserve IDs as <span>.
    phrasing_parents = frozenset(
        {
            "p",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "em",
            "strong",
            "span",
            "small",
            "sub",
            "sup",
            "abbr",
            "cite",
            "code",
            "q",
            "mark",
            "time",
            "label",
            "dt",
        }
    )
    flow_only = frozenset(
        {
            "div",
            "section",
            "article",
            "aside",
            "blockquote",
            "header",
            "footer",
            "nav",
            "figure",
            "figcaption",
            "address",
            "main",
            "p",
            "hr",
        }
    )
    for blk in reversed(list(body.find_all(list(flow_only)))):
        if id(blk) in foreign_descendants or blk.parent is None:
            continue
        if blk.find_parent(phrasing_parents) is None:
            continue
        if blk.name == "hr":
            blk.name = "br"
            blk.attrs = {}
        elif blk.get("id"):
            blk.name = "span"
            blk.attrs = {"id": blk["id"]}
        else:
            blk.unwrap()

    body.smooth()

    children = list(body.children)
    i = 0
    while i < len(children):
        node = children[i]
        if (
            isinstance(node, Tag)
            and node.name == "p"
            and "verse-line" in (node.get("class") or [])
        ):
            run: list[Tag] = []
            while (
                i < len(children)
                and isinstance(children[i], Tag)
                and children[i].name == "p"
                and "verse-line" in (children[i].get("class") or [])
            ):
                run.append(children[i])
                i += 1
            if len(run) >= 2:
                bq = soup.new_tag("blockquote")
                bq["class"] = ["verse"]
                run[0].insert_before(bq)
                for p_tag in run:
                    p_tag.attrs.pop("class", None)
                    bq.append(p_tag.extract())
            else:
                run[0].attrs.pop("class", None)
        else:
            i += 1

    for text_node in list(body.descendants):
        if isinstance(text_node, NavigableString):
            parent = text_node.parent
            if parent and (
                id(parent) in foreign_descendants
                or getattr(parent, "name", "").lower() in ("svg", "math")
            ):
                continue
            new_val = normalize_text(str(text_node), lang=lang, dehyphenate=True)
            if new_val != str(text_node):
                text_node.replace_with(new_val)

    # Convert plain-text {N} footnote markers into semantic <sup>N</sup> (outside code/math/svg).
    brace_fn_re = re.compile(r"\{(\d{1,3})\}")
    for text_node in list(body.descendants):
        if not isinstance(text_node, NavigableString):
            continue
        raw_t = str(text_node)
        if "{" not in raw_t or not brace_fn_re.search(raw_t):
            continue
        parent = text_node.parent
        if parent and (
            id(parent) in foreign_descendants
            or parent.find_parent(["svg", "math", "code", "pre"]) is not None
            or getattr(parent, "name", "").lower() in ("svg", "math", "code", "pre")
        ):
            continue
        if parent and getattr(parent, "name", "").lower() == "sup":
            text_node.replace_with(brace_fn_re.sub(r"\1", raw_t))
            continue
        parts = brace_fn_re.split(raw_t)
        nodes: list[Any] = []
        for idx, part in enumerate(parts):
            if not part:
                continue
            if idx % 2 == 1:
                sup_t = soup.new_tag("sup")
                sup_t.string = part
                nodes.append(sup_t)
            else:
                nodes.append(NavigableString(part))
        if nodes:
            text_node.replace_with(*nodes)

    # Merge adjacent identical bare inline tags (e.g. <em>Aceast</em><em>ă</em> -> <em>Această</em>).
    merge_inline = frozenset({"em", "strong", "i", "b"})
    for tag_el in list(body.find_all(list(merge_inline))):
        if tag_el.parent is None or tag_el.attrs:
            continue
        while True:
            nxt = tag_el.next_sibling
            if isinstance(nxt, Tag) and nxt.name == tag_el.name and not nxt.attrs:
                for child in list(nxt.contents):
                    tag_el.append(child.extract())
                nxt.decompose()
            else:
                break

    for p_tag in list(body.find_all("p")):
        if (
            p_tag.find(["img", "svg", "math"])
            or p_tag.get("id")
            or p_tag.find(attrs={"id": True})
        ):
            continue
        txt = p_tag.get_text("", strip=True)
        if not txt:
            p_tag.decompose()
            continue
        if (
            strip_page_numbers
            and not p_tag.find("a")
            and re.fullmatch(r"(?:[-–—]\s*)?\d{1,4}(?:\s*[-–—])?", txt)
        ):
            p_tag.decompose()
            continue
        if re.fullmatch(r"[\*\-\u2014\u2013\u2022\s]{3,}", txt) and "*" in txt:
            p_tag.string = "* * *"
            p_tag["class"] = ["scene-break"]

    seen_ids: set[str] = set()
    for el in body.find_all(attrs={"id": True}):
        cid = el["id"]
        if cid in seen_ids:
            idx = 2
            while f"{cid}_{idx}" in seen_ids:
                idx += 1
            el["id"] = f"{cid}_{idx}"
        seen_ids.add(el["id"])

    inner_parts: list[str] = []
    raw_body_id = body.get("id")
    if raw_body_id:
        mapped_body_id = id_map.get(str(raw_body_id), sanitize_id(str(raw_body_id)))
        if mapped_body_id not in seen_ids:
            inner_parts.append(f'<span id="{xml_escape_attr(mapped_body_id)}"></span>')
            seen_ids.add(mapped_body_id)
    for child in body.contents:
        if isinstance(child, NavigableString):
            s = str(child).strip()
            if s:
                inner_parts.append(f"<p>{xml_escape_text(s)}</p>")
        elif isinstance(child, Tag):
            inner_parts.append(_serialize_xhtml_tag(child))
    return "\n".join(inner_parts)


def _serialize_xhtml_tag(tag: Any) -> str:
    """Serialize a BeautifulSoup Tag as strict XML-compliant XHTML5."""
    from bs4 import NavigableString, Tag  # type: ignore[import-not-found]

    void_tags = {"br", "hr", "img", "col", "area", "base", "input", "meta", "link", "source"}
    is_foreign = tag.name.lower() in ("svg", "math") or bool(tag.find_parent(["svg", "math"]))
    name = SVG_CASE_FIXES.get(tag.name.lower(), tag.name) if is_foreign else tag.name.lower()
    attr_parts: list[str] = []
    for k, v in sorted(tag.attrs.items()):
        v_str = " ".join(str(x) for x in v) if isinstance(v, list) else str(v)
        key = SVG_CASE_FIXES.get(k, k) if is_foreign else k
        attr_parts.append(f'{key}="{xml_escape_attr(v_str)}"')
    attrs = (" " + " ".join(attr_parts)) if attr_parts else ""
    if name in void_tags:
        return f"<{name}{attrs} />"
    inner: list[str] = []
    for child in tag.contents:
        if isinstance(child, NavigableString):
            inner.append(xml_escape_text(str(child)))
        elif isinstance(child, Tag):
            inner.append(_serialize_xhtml_tag(child))
    return f"<{name}{attrs}>{''.join(inner)}</{name}>"


def _remove_keep_tail(parent: ET.Element, child: ET.Element) -> None:
    """Remove child but keep its tail text, which ElementTree would drop with it."""
    tail = child.tail or ""
    i = list(parent).index(child)
    if i:
        parent[i - 1].tail = (parent[i - 1].tail or "") + tail
    else:
        parent.text = (parent.text or "") + tail
    parent.remove(child)


def _sanitize_xml_stdlib(
    raw_html: str,
    lang: str = "ro",
    strip_page_numbers: bool = False,
    id_map: dict[str, str] | None = None,
) -> str:
    """Stdlib-only XML-strict sanitizer enforcing the same unsafe-tag/attr policy."""
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", "", raw_html, flags=re.IGNORECASE)
    cleaned = re.sub(r"<\?xml[^?]*\?>", "", cleaned, flags=re.IGNORECASE)
    root = ET.fromstring(f'<root xmlns:epub="{EPUB_NS}">{cleaned}</root>')
    if id_map is None:
        id_map = _build_document_id_map(
            [el.attrib["id"] for el in root.iter() if el is not root and el.attrib.get("id")]
        )
    drop_tags = {"script", "style", "meta", "link", "iframe", "object", "embed", "foreignobject"}
    allowed_html_attrs = {
        "id",
        "class",
        "href",
        "src",
        "alt",
        "colspan",
        "rowspan",
        f"{{{EPUB_NS}}}type",
        "epub:type",
    }

    def _local(tag: str) -> str:
        return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()

    def _walk(elem: ET.Element, in_foreign: bool = False) -> None:
        loc = _local(elem.tag)
        now_foreign = (
            in_foreign
            or loc in ("svg", "math")
            or elem.tag.startswith((f"{{{SVG_NS}}}", f"{{{MATHML_NS}}}"))
        )
        if elem is not root:
            for ak in list(elem.attrib.keys()):
                av = elem.attrib.get(ak, "")
                ak_low = ak.lower()
                if (
                    ak_low.startswith("on")
                    or UNSAFE_URI_RE.match(av)
                    or not now_foreign
                    and ak not in allowed_html_attrs
                ):
                    del elem.attrib[ak]
            if elem.attrib.get("id"):
                raw_eid = elem.attrib["id"]
                elem.attrib["id"] = id_map.get(raw_eid, sanitize_id(raw_eid))
            for et_key in (f"{{{EPUB_NS}}}type", "epub:type"):
                if et_key in elem.attrib:
                    clean_et = [tok for tok in elem.attrib[et_key].split() if ":" not in tok]
                    if clean_et:
                        elem.attrib[et_key] = " ".join(clean_et)
                    else:
                        del elem.attrib[et_key]
            if elem.attrib.get("href", "").startswith("#"):
                raw_f = elem.attrib["href"][1:]
                if raw_f in id_map:
                    elem.attrib["href"] = f"#{id_map[raw_f]}"
        if elem.text and not now_foreign:
            elem.text = normalize_text(elem.text, lang=lang)
        for child in list(elem):
            c_loc = _local(child.tag)
            if c_loc in drop_tags:
                elem.remove(child)
                continue
            _walk(child, in_foreign=now_foreign)
            if child.tail and not now_foreign:
                child.tail = normalize_text(child.tail, lang=lang)
            if (
                strip_page_numbers
                and c_loc == "p"
                and len(child) == 0
                and re.fullmatch(r"\d{1,4}", (child.text or "").strip())
            ):
                _remove_keep_tail(elem, child)

    _walk(root)
    return "".join(ET.tostring(c, encoding="unicode", method="xml") for c in root)


def _top_level_nodes_html(body_html: str) -> list[str]:
    """Split an XHTML fragment into complete top-level element strings (never cuts mid-table)."""
    try:
        BeautifulSoup = _require_bs4()
        from bs4 import NavigableString, Tag  # type: ignore[import-not-found]

        soup = BeautifulSoup(f"<div>{body_html}</div>", "lxml")
        nodes: list[str] = []
        for child in soup.div.contents:
            if isinstance(child, Tag):
                nodes.append(_serialize_xhtml_tag(child))
            elif isinstance(child, NavigableString) and str(child).strip():
                nodes.append(f"<p>{xml_escape_text(str(child).strip())}</p>")
        return nodes
    except RuntimeError:
        # Stdlib XML fallback for environments without bs4.
        try:
            root = ET.fromstring(f'<root xmlns:epub="{EPUB_NS}">{body_html}</root>')
            return [ET.tostring(c, encoding="unicode", method="xml") for c in root]
        except ET.ParseError:
            return [ln for ln in body_html.splitlines() if ln.strip()]


def split_large_xhtml_blocks(
    elements_html: list[tuple[str, str]],
    max_bytes: int = 240_000,
) -> list[tuple[str, str]]:
    """Split oversized XHTML chapter bodies (>max_bytes) strictly at complete DOM node boundaries."""
    result: list[tuple[str, str]] = []
    for title, body_html in elements_html:
        if len(body_html.encode("utf-8")) <= max_bytes:
            result.append((title, body_html))
            continue
        nodes = _top_level_nodes_html(body_html)
        chunk: list[str] = []
        chunk_bytes = 0
        part = 1
        for node_html in nodes:
            nb = len(node_html.encode("utf-8")) + 1
            if chunk and chunk_bytes + nb > max_bytes:
                suffix = f" ({part})" if part > 1 else ""
                result.append((f"{title}{suffix}", "\n".join(chunk)))
                chunk = []
                chunk_bytes = 0
                part += 1
            chunk.append(node_html)
            chunk_bytes += nb
        if chunk:
            suffix = f" ({part})" if part > 1 else ""
            result.append((f"{title}{suffix}", "\n".join(chunk)))
    return result
