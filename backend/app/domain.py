"""Small, explicit printing rules shared by the API and its tests."""

import math
import re


def parse_pages(value: str, page_count: int) -> list[int]:
    """Return zero-based pages, preserving order and removing duplicates."""
    value = value.strip().lower().replace("，", ",").replace("－", "-")
    if value in ("", "all", "全部"):
        return list(range(page_count))
    if len(value) > 2000:
        raise ValueError("页码范围过长")
    result: list[int] = []
    seen: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        match = re.fullmatch(r"([1-9]\d*)(?:\s*-\s*([1-9]\d*))?", part)
        if not match:
            raise ValueError("页码格式应为 all、1-3 或 1,3,5-8")
        start = int(match[1])
        end = int(match[2] or start)
        if start > end or start < 1 or end > page_count:
            raise ValueError(f"页码必须在 1 到 {page_count} 之间，范围应从小到大")
        for page in range(start - 1, end):
            if page not in seen:
                result.append(page)
                seen.add(page)
    if not result:
        raise ValueError("至少选择一页")
    return result


def calculate_price(page_count: int, copies: int, duplex: bool, unit_cents: int) -> dict:
    if not 1 <= copies <= 100:
        raise ValueError("份数必须在 1 到 100 之间")
    faces = page_count * copies
    # Each copy starts on a new sheet. Three pages x two duplex copies = four sheets.
    sheets = (math.ceil(page_count / 2) if duplex else page_count) * copies
    return {"faces": faces, "sheets": sheets, "amount_cents": faces * unit_cents}
