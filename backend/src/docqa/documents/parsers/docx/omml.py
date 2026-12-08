"""将 Office MathML（m:oMath / m:oMathPara）转换为可读的 LaTeX 表达式。"""

import xml.etree.ElementTree as ET

from docqa.documents.parsers.docx.package import local_name, qn

M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
M_VAL = qn(M_NS, "val")

NARY_SYMBOLS = {
    "∑": r"\sum",
    "∏": r"\prod",
    "∫": r"\int",
    "∬": r"\iint",
    "∭": r"\iiint",
    "∮": r"\oint",
    "⋃": r"\bigcup",
    "⋂": r"\bigcap",
}


def _child(node: ET.Element, name: str) -> ET.Element | None:
    return node.find(qn(M_NS, name))


def _val(node: ET.Element | None, default: str = "") -> str:
    if node is None:
        return default
    return node.attrib.get(M_VAL, default)


def _wrap(expr: str) -> str:
    expr = expr.strip()
    if len(expr) <= 1:
        return expr
    return f"{{{expr}}}"


def extract_omml(node: ET.Element) -> str:
    """递归将 OMML 节点树转换为轻量 LaTeX 文本。"""
    tag = local_name(node.tag)

    if tag == "t":
        return node.text or ""

    if tag in ("r", "e", "num", "den", "sup", "sub", "deg", "fName", "lim", "oMath", "oMathPara"):
        parts = [extract_omml(child) for child in node if local_name(child.tag) not in ("rPr", "ctrlPr", "oMathParaPr")]
        if tag == "oMathPara":
            return " ".join(part.strip() for part in parts if part.strip())
        return "".join(parts)

    if tag == "f":
        num = extract_omml(n).strip() if (n := _child(node, "num")) is not None else ""
        den = extract_omml(d).strip() if (d := _child(node, "den")) is not None else ""
        if num or den:
            return rf"\frac{{{num}}}{{{den}}}"
        return ""

    if tag == "sSup":
        base = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        sup = extract_omml(s).strip() if (s := _child(node, "sup")) is not None else ""
        return f"{base}^{_wrap(sup)}" if sup else base

    if tag == "sSub":
        base = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        sub = extract_omml(s).strip() if (s := _child(node, "sub")) is not None else ""
        return f"{base}_{_wrap(sub)}" if sub else base

    if tag == "sSubSup":
        base = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        sub = extract_omml(s).strip() if (s := _child(node, "sub")) is not None else ""
        sup = extract_omml(p).strip() if (p := _child(node, "sup")) is not None else ""
        out = base
        if sub:
            out += f"_{_wrap(sub)}"
        if sup:
            out += f"^{_wrap(sup)}"
        return out

    if tag == "rad":
        body = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        deg = extract_omml(d).strip() if (d := _child(node, "deg")) is not None else ""
        if deg:
            return rf"\sqrt[{deg}]{{{body}}}"
        return rf"\sqrt{{{body}}}"

    if tag == "nary":
        pr = _child(node, "naryPr")
        raw_chr = _val(_child(pr, "chr") if pr is not None else None, "∫")
        symbol = NARY_SYMBOLS.get(raw_chr, raw_chr)
        sub = extract_omml(s).strip() if (s := _child(node, "sub")) is not None else ""
        sup = extract_omml(p).strip() if (p := _child(node, "sup")) is not None else ""
        body = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        head = symbol
        if sub:
            head += f"_{_wrap(sub)}"
        if sup:
            head += f"^{_wrap(sup)}"
        return f"{head} {body}".strip()

    if tag == "d":
        pr = _child(node, "dPr")
        beg = _val(_child(pr, "begChr") if pr is not None else None, "(")
        end = _val(_child(pr, "endChr") if pr is not None else None, ")")
        sep = _val(_child(pr, "sepChr") if pr is not None else None, ",")
        items = [extract_omml(child).strip() for child in node if local_name(child.tag) == "e"]
        return f"{beg}{(sep + ' ').join(items)}{end}"

    if tag == "func":
        fname = extract_omml(f).strip() if (f := _child(node, "fName")) is not None else ""
        body = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        if fname and body:
            return f"{fname}({body})"
        return fname or body

    if tag in ("limLow", "limUpp"):
        base = extract_omml(e).strip() if (e := _child(node, "e")) is not None else ""
        lim = extract_omml(l).strip() if (l := _child(node, "lim")) is not None else ""
        op = "_" if tag == "limLow" else "^"
        return f"{base}{op}{_wrap(lim)}" if lim else base

    if tag == "m":
        rows = []
        for mr in node:
            if local_name(mr.tag) == "mr":
                cells = [extract_omml(e).strip() for e in mr if local_name(e.tag) == "e"]
                rows.append(", ".join(cells))
        return f"[{'; '.join(rows)}]" if rows else ""

    if tag in ("acc", "bar", "box", "borderBox", "groupChr", "eqArr", "sPre"):
        return " ".join(
            part.strip()
            for child in node
            if not local_name(child.tag).endswith("Pr") and (part := extract_omml(child)).strip()
        )

    return "".join(extract_omml(child) for child in node)


def render_omml(node: ET.Element) -> str:
    """将行内或独立公式包装为标准数学定界符。"""
    expr = " ".join(extract_omml(node).split())
    if not expr:
        return ""
    if local_name(node.tag) == "oMathPara":
        return f"$${expr}$$"
    return f"${expr}$"
