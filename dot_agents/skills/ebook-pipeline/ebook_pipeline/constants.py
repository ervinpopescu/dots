"""Shared constants: namespaces, media types, Romanian word lists, paths."""

from __future__ import annotations

import re
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


TEMPLATE_CSS = PACKAGE_DIR.parent / "templates" / "universal.css"


CEDILLA_TABLE = str.maketrans("şţŞŢ", "șțȘȚ")


# Genuine Romanian hyphenated prefixes that must never be joined across line breaks.
RO_HYPHEN_PREFIXES = frozenset(
    {
        "anti",
        "auto",
        "bi",
        "c",
        "co",
        "d",
        "de",
        "dintr",
        "ex",
        "intr",
        "într",
        "l",
        "m",
        "macro",
        "micro",
        "mini",
        "multi",
        "n",
        "ne",
        "non",
        "pe",
        "post",
        "pre",
        "printr",
        "pseudo",
        "re",
        "s",
        "semi",
        "sub",
        "super",
        "tri",
        "ultra",
        "uni",
        "v",
        "vice",
    }
)


# Extra clitics/compounds preserved during inline PDF de-hyphenation.
RO_INLINE_PREFIX_KEEP = RO_HYPHEN_PREFIXES | frozenset(
    {
        "a",
        "alt",
        "anglo",
        "așa",
        "bine",
        "bună",
        "ca",
        "că",
        "ce",
        "cât",
        "cît",
        "da",
        "dă",
        "dîntr",
        "du",
        "după",
        "e",
        "est",
        "fă",
        "franco",
        "germano",
        "i",
        "ia",
        "le",
        "mă",
        "mi",
        "neo",
        "nord",
        "nou",
        "ntr",
        "nu",
        "o",
        "politico",
        "prim",
        "psiho",
        "româno",
        "ruso",
        "să",
        "se",
        "și",
        "social",
        "socio",
        "soțial",
        "sovieto",
        "sud",
        "ț",
        "te",
        "ți",
        "u",
        "vă",
        "vest",
    }
)

RO_INLINE_SUFFIX_KEEP = frozenset(
    {
        "aici",
        "acolo",
        "acum",
        "ai",
        "am",
        "amiaza",
        "amiază",
        "apoi",
        "ar",
        "aș",
        "au",
        "cu",
        "da",
        "de",
        "doi",
        "ea",
        "ei",
        "el",
        "i",
        "în",
        "l",
        "la",
        "le",
        "li",
        "lor",
        "lui",
        "m",
        "mă",
        "mea",
        "mei",
        "mele",
        "meu",
        "mi",
        "n",
        "ne",
        "nu",
        "o",
        "pe",
        "s",
        "sa",
        "săi",
        "sale",
        "său",
        "se",
        "seara",
        "și",
        "spus",
        "spuse",
        "t",
        "ta",
        "tăi",
        "tale",
        "tău",
        "te",
        "ți",
        "trei",
        "un",
        "una",
        "vă",
        "zis",
        "zise",
    }
)


# Default proper-noun allowlist (includes Tolkien legendarium terms so QA does
# not flag Quenya/Sindarin/Middle-earth diacritics or names as OCR corruption).
DEFAULT_PROPER_NOUN_ALLOWLIST = frozenset(
    {
        "alqualondë",
        "amandil",
        "anárion",
        "andúril",
        "angband",
        "angmar",
        "aragorn",
        "arathorn",
        "arnor",
        "artaxerxes",
        "arwen",
        "aulë",
        "baggins",
        "balrog",
        "barad-dûr",
        "beleriand",
        "beleg",
        "beren",
        "bilbo",
        "boromir",
        "brandybuck",
        "celeborn",
        "celebrimbor",
        "cirith",
        "comitat",
        "denethor",
        "doriath",
        "dúnedain",
        "durin",
        "eä",
        "eärendil",
        "edoras",
        "elbereth",
        "elendil",
        "elrond",
        "elwing",
        "ent",
        "éomer",
        "éowyn",
        "eriador",
        "eru",
        "fangorn",
        "faramir",
        "fëanor",
        "finarfin",
        "fingolfin",
        "fingon",
        "finrod",
        "finwë",
        "frodo",
        "galadriel",
        "gamgee",
        "gandalf",
        "gimli",
        "glaurung",
        "glorfindel",
        "gollum",
        "gondolin",
        "gondor",
        "gríma",
        "haldir",
        "húrin",
        "ilúvatar",
        "isengard",
        "isildur",
        "khazad-dûm",
        "legolas",
        "lórien",
        "lothlórien",
        "lúthien",
        "maedhros",
        "maiar",
        "manwë",
        "melkor",
        "meriadoc",
        "minas",
        "mirkwood",
        "mithrandir",
        "mordor",
        "morgoth",
        "moria",
        "nargothrond",
        "nazgûl",
        "níenor",
        "noldor",
        "númenor",
        "númenóre",
        "númenoreeni",
        "númenoreenilor",
        "osgiliath",
        "palantír",
        "palantíri",
        "pelennor",
        "peregrin",
        "psamathos",
        "quenya",
        "radagast",
        "rivendell",
        "rohan",
        "rohirrim",
        "roverandom",
        "samwise",
        "saruman",
        "sauron",
        "shelob",
        "silmaril",
        "silmarili",
        "silmarilion",
        "silmarillion",
        "sindar",
        "sindarin",
        "smaug",
        "sméagol",
        "teleri",
        "théoden",
        "thingol",
        "thorin",
        "tirith",
        "tolkien",
        "took",
        "tuor",
        "turambar",
        "turgon",
        "túrin",
        "ulmo",
        "ungol",
        "ungoliant",
        "uruk-hai",
        "valar",
        "valinor",
        "varda",
        "vâlcea",
        "yavanna",
    }
)


XHTML_NS = "http://www.w3.org/1999/xhtml"


EPUB_NS = "http://www.idpf.org/2007/ops"


OPF_NS = "http://www.idpf.org/2007/opf"


DC_NS = "http://purl.org/dc/elements/1.1/"


NCX_NS = "http://www.daisy.org/z3986/2005/ncx/"


# lxml's HTML parser lowercases SVG/MathML names; restore the case the spec requires.
_SVG_CASE_NAMES = (
    "altGlyph altGlyphDef altGlyphItem animateColor animateMotion animateTransform "
    "clipPath feBlend feColorMatrix feComponentTransfer feComposite feConvolveMatrix "
    "feDiffuseLighting feDisplacementMap feDistantLight feDropShadow feFlood feFuncA "
    "feFuncB feFuncG feFuncR feGaussianBlur feImage feMerge feMergeNode feMorphology "
    "feOffset fePointLight feSpecularLighting feSpotLight feTile feTurbulence "
    "foreignObject glyphRef linearGradient radialGradient textPath "
    "attributeName attributeType baseFrequency baseProfile calcMode clipPathUnits "
    "diffuseConstant edgeMode filterUnits gradientTransform gradientUnits kernelMatrix "
    "kernelUnitLength keyPoints keySplines keyTimes lengthAdjust limitingConeAngle "
    "markerHeight markerUnits markerWidth maskContentUnits maskUnits numOctaves "
    "pathLength patternContentUnits patternTransform patternUnits pointsAtX pointsAtY "
    "pointsAtZ preserveAlpha preserveAspectRatio primitiveUnits refX refY repeatCount "
    "repeatDur requiredExtensions requiredFeatures specularConstant specularExponent "
    "spreadMethod startOffset stdDeviation stitchTiles surfaceScale systemLanguage "
    "tableValues targetX targetY textLength viewBox viewTarget xChannelSelector "
    "yChannelSelector zoomAndPan definitionURL"
)
SVG_CASE_FIXES = {k.lower(): k for k in _SVG_CASE_NAMES.split()}


SVG_NS = "http://www.w3.org/2000/svg"


MATHML_NS = "http://www.w3.org/1998/Math/MathML"


UNSAFE_URI_RE = re.compile(
    r"^\s*(?:(?:javascript|vbscript)\s*:|data\s*:\s*text/html\b)", re.IGNORECASE
)


MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".css": "text/css",
    ".xhtml": "application/xhtml+xml",
    ".ncx": "application/x-dtbncx+xml",
}


VALID_XHTML5_TAGS = frozenset(
    {
        "a",
        "abbr",
        "address",
        "article",
        "aside",
        "b",
        "bdi",
        "bdo",
        "blockquote",
        "br",
        "caption",
        "cite",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "dfn",
        "div",
        "dl",
        "dt",
        "em",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "i",
        "img",
        "ins",
        "kbd",
        "li",
        "main",
        "mark",
        "math",
        "nav",
        "ol",
        "p",
        "pre",
        "q",
        "rp",
        "rt",
        "ruby",
        "s",
        "samp",
        "section",
        "small",
        "span",
        "strong",
        "sub",
        "sup",
        "svg",
        "table",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "time",
        "tr",
        "u",
        "ul",
        "var",
        "wbr",
    }
)
