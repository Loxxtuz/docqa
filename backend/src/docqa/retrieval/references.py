"""为条款和实验编号生成等价写法，供检索按完整编号核对。"""

import re


_NUMERALS = "零〇一二三四五六七八九十百千万萬两兩0-9"
NUMERAL = re.compile(rf"[{_NUMERALS}]+")
REFERENCE = re.compile(rf"第\s*{NUMERAL.pattern}\s*[章节節条條步]|"
                       rf"(?:实验|實驗|步骤|步驟)\s*{NUMERAL.pattern}(?![{_NUMERALS}a-zA-Z]|[._-][a-zA-Z0-9])")
_SIMPLIFIED = str.maketrans("實驗驟條節兩两萬", "实验骤条节二二万")
_DIGITS = "零一二三四五六七八九"
_UNITS = {1000: "千", 100: "百", 10: "十", 1: ""}
_SCALES = {name: scale for scale, name in _UNITS.items() if name}


def normalized_reference(value: str) -> str:
    return "".join(value.split()).translate(_SIMPLIFIED)


def _spelling(value: int) -> str:
    parts = []
    for scale, suffix in _UNITS.items():
        digit, value = divmod(value, scale)
        if digit:
            parts.append(_DIGITS[digit] + suffix)
        elif parts and value and parts[-1] != "零":
            parts.append("零")
    if parts and parts[0] == "一十":
        parts[0] = "十"
    return "".join(parts) or "零"


def reference_spellings(reference: str) -> tuple[str, ...]:
    match = NUMERAL.search(reference)
    token = match[0]
    if token.isascii():
        if len(token) > 4 or str(int(token)) != token:
            return (reference,)
        value = int(token)
    else:
        value = digit = 0
        for char in token.replace("〇", "零"):
            if char in _DIGITS:
                digit = _DIGITS.index(char)
            elif char in _SCALES:
                value += (digit or 1) * _SCALES[char]
                digit = 0
            else:
                return (reference,)
        value += digit
        # 只扩展标准写法，其他编号仍按原值匹配。
        if value > 9999 or _spelling(value) != token.replace("〇", "零"):
            return (reference,)
    chinese = _spelling(value)
    forms = (token, str(value), chinese, chinese.replace("零", "〇"))
    return tuple(dict.fromkeys(reference[:match.start()] + form + reference[match.end():] for form in forms))
