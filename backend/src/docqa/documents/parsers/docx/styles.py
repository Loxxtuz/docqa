"""解析 styles.xml 样式继承与标题级别，以及 numbering.xml 多级自动编号。"""

from dataclasses import dataclass
import re
import xml.etree.ElementTree as ET

from docqa.documents.parsers.docx.models import DocxListInfo
from docqa.documents.parsers.docx.package import W_NS, qn

HEADING_NAME_PATTERN = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)
TITLE_NAMES = {"title", "标题"}
PLACEHOLDER_PATTERN = re.compile(r"%([1-9])")

W_VAL = qn(W_NS, "val")
W_STYLE_ID = qn(W_NS, "styleId")
W_TYPE = qn(W_NS, "type")
W_ABSTRACT_NUM_ID = qn(W_NS, "abstractNumId")
W_NUM_ID = qn(W_NS, "numId")
W_ILVL = qn(W_NS, "ilvl")


def _int_attr(element: ET.Element | None, attr: str = W_VAL) -> int | None:
    if element is None:
        return None
    raw = element.attrib.get(attr)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _heading_from_label(label: str | None) -> int | None:
    if not label:
        return None
    cleaned = label.strip()
    match = HEADING_NAME_PATTERN.match(cleaned)
    if match:
        return int(match.group(1))
    if cleaned.lower() in TITLE_NAMES:
        return 1
    return None


@dataclass(frozen=True)
class StyleDef:
    style_id: str
    name: str | None
    based_on: str | None
    outline_level: int | None
    num_id: int | None
    ilvl: int | None


@dataclass(frozen=True)
class ResolvedStyle:
    style_name: str | None = None
    heading_level: int | None = None
    num_id: int | None = None
    ilvl: int | None = None


class StyleCatalog:
    """维护段落样式的继承关系，支持大纲级别与编号属性查找。"""

    def __init__(self, styles: dict[str, StyleDef]):
        self._styles = styles
        self._resolved: dict[str, ResolvedStyle] = {}

    @classmethod
    def from_xml(cls, root: ET.Element | None) -> "StyleCatalog":
        styles: dict[str, StyleDef] = {}
        if root is None:
            return cls(styles)
        for style_el in root.findall(qn(W_NS, "style")):
            style_type = style_el.attrib.get(W_TYPE, "paragraph")
            if style_type != "paragraph":
                continue
            style_id = style_el.attrib.get(W_STYLE_ID)
            if not style_id:
                continue
            name_el = style_el.find(qn(W_NS, "name"))
            based_on_el = style_el.find(qn(W_NS, "basedOn"))
            ppr = style_el.find(qn(W_NS, "pPr"))
            outline_level = _int_attr(ppr.find(qn(W_NS, "outlineLvl"))) if ppr is not None else None
            num_id, ilvl = _read_num_pr(ppr)
            styles[style_id] = StyleDef(
                style_id=style_id,
                name=name_el.attrib.get(W_VAL) if name_el is not None else None,
                based_on=based_on_el.attrib.get(W_VAL) if based_on_el is not None else None,
                outline_level=outline_level,
                num_id=num_id,
                ilvl=ilvl,
            )
        return cls(styles)

    def resolve(self, style_id: str | None) -> ResolvedStyle:
        if not style_id:
            return ResolvedStyle()
        if style_id in self._resolved:
            return self._resolved[style_id]

        chain: list[StyleDef] = []
        seen: set[str] = set()
        current_id: str | None = style_id
        while current_id and current_id not in seen:
            seen.add(current_id)
            item = self._styles.get(current_id)
            if item is None:
                break
            chain.append(item)
            current_id = item.based_on

        if not chain:
            resolved = ResolvedStyle(style_name=None, heading_level=_heading_from_label(style_id))
            self._resolved[style_id] = resolved
            return resolved

        style_name = chain[0].name or chain[0].style_id
        outline_raw = next((item.outline_level for item in chain if item.outline_level is not None), None)
        if outline_raw is not None:
            heading_level = outline_raw + 1 if 0 <= outline_raw <= 8 else None
        else:
            heading_level = next(
                (level for item in chain if (level := _heading_from_label(item.name) or _heading_from_label(item.style_id)) is not None),
                None,
            )

        num_id = next((item.num_id for item in chain if item.num_id is not None), None)
        ilvl = next((item.ilvl for item in chain if item.ilvl is not None), None)
        resolved = ResolvedStyle(style_name=style_name, heading_level=heading_level, num_id=num_id, ilvl=ilvl)
        self._resolved[style_id] = resolved
        return resolved

    def paragraph_props(self, ppr: ET.Element | None) -> tuple[str | None, str | None, int | None, int | None, int | None]:
        """提取段落的 style_id、style_name、heading_level、num_id 和 ilvl。"""
        style_id = None
        direct_outline = None
        direct_num_id, direct_ilvl = _read_num_pr(ppr)
        if ppr is not None:
            pstyle = ppr.find(qn(W_NS, "pStyle"))
            if pstyle is not None:
                style_id = pstyle.attrib.get(W_VAL)
            direct_outline = _int_attr(ppr.find(qn(W_NS, "outlineLvl")))

        resolved = self.resolve(style_id)
        if direct_outline is not None:
            heading_level = direct_outline + 1 if 0 <= direct_outline <= 8 else None
        else:
            heading_level = resolved.heading_level

        num_id = direct_num_id if direct_num_id is not None else resolved.num_id
        ilvl = direct_ilvl if direct_ilvl is not None else (resolved.ilvl if resolved.ilvl is not None else 0)
        return style_id, resolved.style_name, heading_level, num_id, ilvl


def _read_num_pr(ppr: ET.Element | None) -> tuple[int | None, int | None]:
    if ppr is None:
        return None, None
    num_pr = ppr.find(qn(W_NS, "numPr"))
    if num_pr is None:
        return None, None
    num_id = _int_attr(num_pr.find(qn(W_NS, "numId")))
    ilvl = _int_attr(num_pr.find(qn(W_NS, "ilvl")))
    return num_id, ilvl


@dataclass(frozen=True)
class NumberingLevel:
    num_fmt: str = "decimal"
    lvl_text: str = "%1."
    start: int = 1


def _parse_level(lvl_el: ET.Element) -> NumberingLevel:
    fmt_el = lvl_el.find(qn(W_NS, "numFmt"))
    text_el = lvl_el.find(qn(W_NS, "lvlText"))
    start = _int_attr(lvl_el.find(qn(W_NS, "start")))
    return NumberingLevel(
        num_fmt=fmt_el.attrib.get(W_VAL, "decimal") if fmt_el is not None else "decimal",
        lvl_text=text_el.attrib.get(W_VAL, "") if text_el is not None else "",
        start=start if start is not None else 1,
    )


def _to_roman(value: int, upper: bool) -> str:
    if value <= 0 or value >= 4000:
        return str(value)
    pairs = (
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
        (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    )
    out = []
    remaining = value
    for number, symbol in pairs:
        while remaining >= number:
            out.append(symbol)
            remaining -= number
    text = "".join(out)
    return text if upper else text.lower()


def _to_alpha(value: int, upper: bool) -> str:
    if value <= 0:
        return str(value)
    base = ord("A") if upper else ord("a")
    chars = []
    n = value
    while n > 0:
        n, rem = divmod(n - 1, 26)
        chars.append(chr(base + rem))
    return "".join(reversed(chars))


def _to_chinese(value: int) -> str:
    if value <= 0 or value >= 10000:
        return str(value)
    digits = "零一二三四五六七八九"
    units = ("", "十", "百", "千")
    if 10 <= value < 20:
        return "十" + ("" if value == 10 else digits[value % 10])
    parts = []
    zero_pending = False
    for index, ch in enumerate(reversed(str(value))):
        digit = int(ch)
        if digit == 0:
            if parts:
                zero_pending = True
        else:
            if zero_pending:
                parts.append("零")
                zero_pending = False
            parts.append(digits[digit] + units[index])
    return "".join(reversed(parts))


def format_counter(value: int, num_fmt: str) -> str:
    fmt = num_fmt or "decimal"
    if fmt == "none":
        return ""
    if fmt == "bullet":
        return "-"
    if fmt == "decimalZero":
        return f"{value:02d}"
    if fmt == "lowerLetter":
        return _to_alpha(value, upper=False)
    if fmt == "upperLetter":
        return _to_alpha(value, upper=True)
    if fmt == "lowerRoman":
        return _to_roman(value, upper=False)
    if fmt == "upperRoman":
        return _to_roman(value, upper=True)
    if fmt in ("chineseCounting", "chineseCountingThousand", "ideographTraditional", "taiwaneseCounting"):
        return _to_chinese(value)
    return str(value)


class NumberingCatalog:
    """解析 word/numbering.xml，为文档遍历创建状态追踪器。"""

    def __init__(self, resolved_nums: dict[int, dict[int, NumberingLevel]]):
        self._nums = resolved_nums

    @classmethod
    def from_xml(cls, root: ET.Element | None) -> "NumberingCatalog":
        if root is None:
            return cls({})

        abstracts: dict[int, dict[int, NumberingLevel]] = {}
        for abstract_el in root.findall(qn(W_NS, "abstractNum")):
            abstract_id = _int_attr(abstract_el, W_ABSTRACT_NUM_ID)
            if abstract_id is None:
                continue
            levels: dict[int, NumberingLevel] = {}
            for lvl_el in abstract_el.findall(qn(W_NS, "lvl")):
                ilvl = _int_attr(lvl_el, W_ILVL)
                if ilvl is not None:
                    levels[ilvl] = _parse_level(lvl_el)
            abstracts[abstract_id] = levels

        resolved_nums: dict[int, dict[int, NumberingLevel]] = {}
        for num_el in root.findall(qn(W_NS, "num")):
            num_id = _int_attr(num_el, W_NUM_ID)
            abstract_id = _int_attr(num_el.find(qn(W_NS, "abstractNumId")))
            if num_id is None or abstract_id is None or abstract_id not in abstracts:
                continue
            levels = dict(abstracts[abstract_id])
            for override_el in num_el.findall(qn(W_NS, "lvlOverride")):
                ilvl = _int_attr(override_el, W_ILVL)
                if ilvl is None:
                    continue
                lvl_el = override_el.find(qn(W_NS, "lvl"))
                if lvl_el is not None:
                    levels[ilvl] = _parse_level(lvl_el)
                start_override = _int_attr(override_el.find(qn(W_NS, "startOverride")))
                if start_override is not None and ilvl in levels:
                    base = levels[ilvl]
                    levels[ilvl] = NumberingLevel(num_fmt=base.num_fmt, lvl_text=base.lvl_text, start=start_override)
            resolved_nums[num_id] = levels

        return cls(resolved_nums)

    def create_tracker(self) -> "NumberingTracker":
        return NumberingTracker(self._nums)


class NumberingTracker:
    """按文档阅读顺序递增和重置各列表实例的多级编号。"""

    def __init__(self, nums: dict[int, dict[int, NumberingLevel]]):
        self._nums = nums
        self._counters: dict[int, dict[int, int]] = {}

    def next_info(self, num_id: int | None, ilvl: int | None) -> DocxListInfo | None:
        if not num_id or num_id <= 0:
            return None
        level_index = ilvl if ilvl is not None and ilvl >= 0 else 0
        levels = self._nums.get(num_id)
        if not levels:
            return DocxListInfo(num_id=num_id, level=level_index, ordered=False, marker="-")

        level_def = levels.get(level_index) or NumberingLevel(num_fmt="bullet", lvl_text="", start=1)
        state = self._counters.setdefault(num_id, {})
        if level_index in state:
            state[level_index] += 1
        else:
            state[level_index] = level_def.start
        for deeper in [k for k in state if k > level_index]:
            del state[deeper]

        if level_def.num_fmt == "bullet":
            return DocxListInfo(num_id=num_id, level=level_index, ordered=False, marker="-")

        def replace_placeholder(match: re.Match[str]) -> str:
            ref_level = int(match.group(1)) - 1
            ref_def = levels.get(ref_level, level_def)
            ref_value = state.get(ref_level, ref_def.start)
            return format_counter(ref_value, ref_def.num_fmt)

        marker = PLACEHOLDER_PATTERN.sub(replace_placeholder, level_def.lvl_text).strip()
        if not marker and level_def.num_fmt != "none":
            marker = format_counter(state[level_index], level_def.num_fmt)
        return DocxListInfo(num_id=num_id, level=level_index, ordered=True, marker=marker)
