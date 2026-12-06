"""Fetch and parse SEC Nigeria's weekly valuation reports of collective investment schemes.

This is the parser AfriRadar (www.afriradar.com) has run on every weekly report since January 2025,
shipped here unchanged in its checks so every validator reads the regulator's file the same way.

SEC publishes one Excel workbook a week. Its "Weekly Valuation" sheet holds the previous week's
figures, then the current week's, then change columns. The layout changed during 2026 (dollar
columns were added), so columns are found by their header text, never by position.

Every check here raises ParseError instead of guessing. A report that fails is skipped and the
site keeps its last good week.
"""
from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import math
import re
import urllib.parse
import urllib.request
from html import unescape
from pathlib import Path

import openpyxl


BASE = "https://sec.gov.ng"
INDEX_URL = (
    BASE + "/for-operators/keep-track-of-capital-market-data/net-asset-value-data/weekly-net-asset-value-for-cis/"
)
USER_AGENT = "AfriRadarNowcast/0.1 (+https://www.afriradar.com/methodology/)"

MONTHS = (
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
)
DATE_RE = re.compile(r"(" + "|".join(MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", re.I)

# Mutual fund sections in the order SEC lists them. Each one ends with a "Sub-Total" row.
MUTUAL_CATEGORIES = ("equity", "money-market", "bond", "dollar", "reit", "balanced", "ethical", "shariah")
CATEGORY_NAMES = {
    "equity": "Equity funds",
    "money-market": "Money market funds",
    "bond": "Bond and fixed income funds",
    "dollar": "Dollar funds",
    "reit": "Real estate investment trusts",
    "balanced": "Balanced funds",
    "ethical": "Ethical funds",
    "shariah": "Shariah-compliant funds",
    "specialised": "Specialised funds",
}
# The words that name each category in the "NAV Comparison" sheet.
COMPARISON_WORDS = (
    ("money-market", "MONEY MARKET"),
    ("dollar", "DOLLAR"),
    ("bond", "BOND"),
    ("reit", "REAL ESTATE"),
    ("balanced", "BALANCED"),
    ("ethical", "ETHICAL"),
    ("shariah", "SHARI"),
    ("specialised", "SPECIALISED"),
    ("equity", "EQUITY"),
    ("etf", "EXCHANGE TRADED"),
)
COLUMN_LABELS = {
    "nav (n)": "nav_ngn",
    "nav ($)": "nav_usd",
    "% to total": "share",
    "bid price (n)": "bid_ngn",
    "bid price ($)": "bid_usd",
    "offer price (n)": "offer_ngn",
    "offer price ($)": "offer_usd",
    "unitholders": "unitholders",
    "yield (wtd)": "yield_wtd",
    "yield (ytd)": "yield_ytd",
}
REQUIRED_COLUMNS = ("nav_ngn", "unitholders", "yield_wtd", "yield_ytd")
# Funds in these sections cannot honestly report more than 150% a year, so a value like 17.5
# means 17.5% typed as a whole number.
INCOME_CATEGORIES = ("money-market", "bond", "dollar")


class ParseError(Exception):
    """The workbook is not the report we know, so nothing from it may be published."""


def text(value) -> str:
    """A cell as clean text: whitespace collapsed, None as an empty string."""
    return re.sub(r"\s+", " ", str(value)).strip() if value is not None else ""


def parse_date(raw: str) -> str | None:
    """'SEPTEMBER 25, 2026' anywhere in the text as '2026-09-25', or None."""
    match = DATE_RE.search(raw or "")
    if not match:
        return None
    month = MONTHS.index(match.group(1).lower()) + 1
    try:
        return dt.date(int(match.group(3)), month, int(match.group(2))).isoformat()
    except ValueError:
        return None


def number(value) -> float | None:
    """A cell as a float, or None for blanks, 'N/A' and anything that is not a number."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        raw = text(value).replace(",", "").replace("₦", "").replace("$", "")
        percent = raw.endswith("%")
        try:
            result = float(raw.rstrip("%").strip())
        except ValueError:
            return None
        if percent:
            result /= 100
    return result if math.isfinite(result) else None


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().replace("&", " and ")).strip("-")
    return slug or "fund"


# No fund of any kind has a week-to-date figure beyond +/-50% (for income funds 99% of real ones are under
# 25%), so that is never shown. Other funds (equity, balanced, REIT, Shariah, ethical, specialised): a year's
# loss of more than 100% or a year's gain of more than 500% cannot be real either, so it is not shown.
# A year's gain of more than 100% is possible but rare, so it is shown with a mark to check it with the
# manager. Nothing is ever rescaled for these funds: 1.98 could be 1.98% or 198%, so guessing is worse.
WEEK_BAND = 0.5
YEAR_FLOOR, YEAR_CEILING, YEAR_UNUSUAL = -1.0, 5.0, 1.0


def _yield(value, category: str, column: str = "ytd") -> tuple[float | None, float | None, str | None]:
    """(yield to show, figure as SEC printed it, 'scaled' | 'dropped' | 'unusual' | None).

    column is "wtd" (week to date) or "ytd" (year to date). Income funds cannot honestly yield more
    than 150% a year, so a bigger figure is a percentage typed as a whole number (17.5 for 0.175) and
    is divided by 100; if it is still above 150%, or a money market yield is negative, it is not
    shown. Other funds follow the bands above. The printed figure is always kept for the CSV.
    """
    printed = number(value)
    if printed is None:
        return None, None, None
    shown, flag = printed, None
    if category in INCOME_CATEGORIES:
        if abs(shown) > 1.5:
            shown, flag = shown / 100, "scaled"
        limit = WEEK_BAND if column == "wtd" else 1.5  # the band applies after a whole-number figure is read
        if abs(shown) > limit or (category == "money-market" and shown < 0):
            return None, printed, "dropped"
        return shown, printed, flag
    if column == "wtd":
        return (None, printed, "dropped") if abs(shown) > WEEK_BAND else (shown, printed, None)
    if shown < YEAR_FLOOR or shown > YEAR_CEILING:
        return None, printed, "dropped"
    return shown, printed, ("unusual" if shown > YEAR_UNUSUAL else None)


def assign_keys(records: list[dict]) -> None:
    """Give every fund a URL slug and a history key that stay the same from week to week.

    The key is category/slug, so a money market fund and a dollar fund with the same name never
    share a history. Two funds with the same name in the same category (SEC sometimes lists a fund
    twice) are told apart by sheet order: the second becomes '-2'.
    """
    used: set[str] = set()
    for record in records:
        stem = f"{record['category']}/{slugify(record['name'])}"
        key, count = stem, 1
        while key in used:  # also steps past a fund whose own name ends in "2"
            count += 1
            key = f"{stem}-{count}"
        used.add(key)
        record["key"] = key
        record["slug"] = key.split("/", 1)[1]


def doc_id(url: str) -> int:
    """SEC's document number in a report URL. A later upload has a higher number."""
    match = re.search(r"/documents/(\d+)/", url)
    return int(match.group(1)) if match else 0


def _current_block(row, which: int = 1) -> tuple[int, int, str | None]:
    """Column range and date of one week's block, from the second header row.

    which=1 is the current week (what every report is published for); which=0 is the previous week,
    read only to recover a week SEC never published on its own (update.RECOVERED_WEEKS).
    """
    starts = [i for i, v in enumerate(row) if "nav, unit price and yield" in text(v).lower()]
    if len(starts) != 2:
        raise ParseError(f"expected 2 week blocks in the header, found {len(starts)}")
    start = starts[which]
    later = [i for i, v in enumerate(row) if i > start and text(v)]
    end = later[0] if later else len(row)
    return start, end, parse_date(text(row[start]))


def _columns(row, start: int, end: int, *, previous: bool = False) -> dict[str, int]:
    columns: dict[str, int] = {}
    for i in range(start, min(end, len(row))):
        key = COLUMN_LABELS.get(text(row[i]).lower())
        if key and key not in columns:
            columns[key] = i
    # In the previous-week block SEC leaves the naira bid price heading blank (the 7 November 2025
    # report). Only there, and only for a blank cell sitting exactly between "% to Total" and
    # "Offer Price (N)", is that column the bid price.
    share, offer = columns.get("share"), columns.get("offer_ngn")
    if previous and "bid_ngn" not in columns and share is not None and offer == share + 2 and not text(row[share + 1]):
        columns["bid_ngn"] = share + 1
    missing = [k for k in REQUIRED_COLUMNS if k not in columns]
    if missing:
        raise ParseError(f"current week block is missing columns {missing}")
    return columns


def _cell(cells, columns: dict[str, int], key: str):
    index = columns.get(key)
    return cells[index] if index is not None and index < len(cells) else None


def _blocks(rows, columns: dict[str, int]) -> list[dict]:
    """Split the sheet into sections. Each section ends at a 'Total' row in the fund manager column."""
    blocks: list[dict] = []
    funds: list[tuple] = []
    subgroup = None
    for row in rows:
        cells = list(row) + [None] * 4
        serial, name, label = cells[0], text(cells[1]), text(cells[2]).lower()
        is_serial = isinstance(serial, (int, float)) and not isinstance(serial, bool)
        if not is_serial and "total" in label:
            kind = (
                "sub-total" if "sub" in label
                else "mutual" if "mutual" in label
                else "infrastructure" if "infrastructure" in label
                else "etf" if "etf" in label
                else "grand" if "grand" in label
                else "total"
            )
            blocks.append({"kind": kind, "funds": funds, "total_nav": number(_cell(cells, columns, "nav_ngn"))})
            funds, subgroup = [], None
        elif is_serial and name:
            funds.append((name, text(cells[2]), subgroup, cells))
        elif serial is None and name and name.isupper() and not label:
            # Section titles ("DOLLAR FUNDS") are not subgroups; "EUROBONDS" inside dollar funds is.
            if "FUNDS" not in name and "TRUST" not in name:
                subgroup = name.capitalize()
    return blocks


def _comparison(workbook, which: int = 1) -> dict[str, float]:
    """Category totals in naira billions from the 'NAV Comparison' sheet: the current week (which=1)
    or the previous one (which=0), the sheet's two figure columns in the same order as the main sheet."""
    if "NAV Comparison" not in workbook.sheetnames:
        return {}
    totals: dict[str, float] = {}
    for row in workbook["NAV Comparison"].iter_rows(values_only=True):
        name = text(row[0] if row else "").upper()
        values = [number(v) for v in row[1:]]
        values = [v for v in values if v is not None]
        if not name or len(values) < 2:
            continue
        for key, word in COMPARISON_WORDS:
            if word in name:
                totals.setdefault(key, values[which])
                break
    return totals


def _close(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= tolerance * max(abs(a), abs(b), 1.0)


def _check_layout_without_mutual_total(blocks: list[dict], comparison: dict[str, float]) -> None:
    """Prove the layout SEC has used since the report for 16 October 2026, or raise ParseError.

    It has no "Mutual Funds Total" row and ends the ETF section with a plain "Sub-Total", so sections
    are known only by position. SEC's headings are too inconsistent to check, so the figures must
    prove it: the NAV Comparison sheet has to list every mutual fund and specialised section
    (parse_workbook compares each total with it), the ETF total has to match its row when there is
    one (the 16 October reports have none), and everything has to add up to the Grand Total.
    """
    kinds = [b["kind"] for b in blocks]
    if kinds != ["sub-total"] * (len(MUTUAL_CATEGORIES) + 2) + ["grand"]:
        raise ParseError(f"no 'Mutual Funds Total' row and an unknown layout: {kinds}")
    missing = [key for key in (*MUTUAL_CATEGORIES, "specialised") if key not in comparison]
    if missing:
        raise ParseError(f"no 'Mutual Funds Total' row and the NAV Comparison sheet does not list {missing}")
    if any(b["total_nav"] is None for b in blocks):
        raise ParseError("no 'Mutual Funds Total' row and a section has no total")
    etf, grand = blocks[-2]["total_nav"], blocks[-1]["total_nav"]
    if "etf" in comparison and not _close(etf / 1e9, comparison["etf"], 0.01):
        raise ParseError(f"ETF total {etf / 1e9:,.2f}bn does not match the NAV Comparison sheet ({comparison['etf']:,.2f}bn)")
    added = sum(b["total_nav"] for b in blocks[:-1])
    if not _close(added, grand, 0.001):
        raise ParseError(f"sections add up to {added / 1e9:,.2f}bn but the Grand Total says {grand / 1e9:,.2f}bn")


def parse_workbook(path: Path | str, *, previous: bool = False) -> dict:
    """Read one weekly report into a dict of funds and category totals. Raises ParseError.

    previous=True reads the previous-week block instead, with every check the current week gets
    (section sub-totals, the NAV Comparison sheet, the grand total). The week returned is the date
    printed on that block. Only update.recover_weeks uses it.
    """
    which = 0 if previous else 1
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if "Weekly Valuation" not in workbook.sheetnames:
            raise ParseError("no 'Weekly Valuation' sheet")
        rows = [tuple(r) for r in workbook["Weekly Valuation"].iter_rows(values_only=True)]
        comparison = _comparison(workbook, which)
    finally:
        workbook.close()
    if len(rows) < 10:
        raise ParseError("sheet is too short to be a weekly report")

    as_of = parse_date(" ".join(text(v) for v in rows[0] if v is not None))
    if not as_of:
        raise ParseError("no report date in the title row")
    start, end, block_date = _current_block(rows[1], which)
    if previous:
        if not block_date or block_date >= as_of:
            raise ParseError(f"the previous-week block says {block_date}, which is not before the report's {as_of}")
        as_of = block_date
    elif block_date != as_of:
        raise ParseError(f"title says {as_of} but the current block says {block_date}")
    columns = _columns(rows[2], start, end, previous=previous)

    blocks = _blocks(rows[3:], columns)
    kinds = [b["kind"] for b in blocks]
    if "mutual" in kinds:
        mutual_end = kinds.index("mutual")
        after = blocks[mutual_end + 1:]
    else:
        _check_layout_without_mutual_total(blocks, comparison)
        mutual_end = len(MUTUAL_CATEGORIES)
        after = blocks[mutual_end:]
    if kinds[:mutual_end] != ["sub-total"] * len(MUTUAL_CATEGORIES):
        raise ParseError(f"expected {len(MUTUAL_CATEGORIES)} mutual fund sections, found {kinds[:mutual_end]}")
    sections = list(zip(MUTUAL_CATEGORIES, blocks[:mutual_end]))
    if after and after[0]["kind"] == "sub-total":
        sections.append(("specialised", after[0]))

    warnings: list[str] = []
    funds: list[dict] = []
    categories: dict[str, dict] = {}
    for key, block in sections:
        records = []
        for name, manager, subgroup, cells in block["funds"]:
            wtd, wtd_printed, wtd_flag = _yield(_cell(cells, columns, "yield_wtd"), key, "wtd")
            ytd, ytd_printed, ytd_flag = _yield(_cell(cells, columns, "yield_ytd"), key, "ytd")
            flags = [f"wtd_{wtd_flag}"] if wtd_flag else []
            if ytd_flag:
                flags.append(f"ytd_{ytd_flag}")
            holders = number(_cell(cells, columns, "unitholders"))
            records.append({
                "name": name,
                "manager": manager,
                "category": key,
                "subgroup": subgroup,
                "nav_ngn": number(_cell(cells, columns, "nav_ngn")),
                "nav_usd": number(_cell(cells, columns, "nav_usd")),
                "share": number(_cell(cells, columns, "share")),
                "bid_ngn": number(_cell(cells, columns, "bid_ngn")),
                "offer_ngn": number(_cell(cells, columns, "offer_ngn")),
                "bid_usd": number(_cell(cells, columns, "bid_usd")),
                "offer_usd": number(_cell(cells, columns, "offer_usd")),
                "unitholders": int(round(holders)) if holders is not None else None,
                "yield_wtd": wtd,
                "yield_ytd": ytd,
                "yield_wtd_printed": wtd_printed,
                "yield_ytd_printed": ytd_printed,
                "flags": flags,
            })
        if not records:
            raise ParseError(f"section {key} has no funds")

        nav_sum = sum(r["nav_ngn"] or 0.0 for r in records)
        total = block["total_nav"]
        if total is not None and not _close(nav_sum, total, 0.005):
            message = f"{key}: funds add up to {nav_sum:,.0f} but SEC's sub-total says {total:,.0f}"
            if not _close(nav_sum, total, 0.02):
                raise ParseError(message)
            warnings.append(message)
        official = total if total is not None else nav_sum
        if key in comparison and not _close(official / 1e9, comparison[key], 0.01):
            raise ParseError(
                f"{key}: section total {official / 1e9:,.2f}bn does not match the NAV Comparison sheet ({comparison[key]:,.2f}bn)"
            )
        if key == "money-market":
            named = sum("money market" in r["name"].lower() for r in records)
            if named < 0.8 * len(records):
                raise ParseError(f"only {named} of {len(records)} funds in the money market section are named as such")

        usd_values = [r["nav_usd"] for r in records]
        categories[key] = {
            "name": CATEGORY_NAMES[key],
            "funds": len(records),
            "nav_ngn": official,
            "nav_usd": sum(usd_values) if usd_values and all(v is not None for v in usd_values) else None,
            "unitholders": sum(r["unitholders"] or 0 for r in records),
        }
        funds.extend(records)

    assign_keys(funds)
    return {"as_of": as_of, "categories": categories, "funds": funds, "warnings": warnings}


def _request(url: str, timeout: int = 90) -> tuple[bytes, str]:
    """GET a URL. Returns the body and the server's own timestamp (never the local clock)."""
    safe = urllib.parse.quote(url, safe=":/?=&%#")
    request = urllib.request.Request(safe, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
        stamp = response.headers.get("Date")
    when = email.utils.parsedate_to_datetime(stamp) if stamp else dt.datetime.now(dt.timezone.utc)
    return body, when.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def year_pages() -> dict[int, str]:
    """{year: page URL} for every year listed on SEC's weekly NAV index page."""
    body, _ = _request(INDEX_URL)
    pages = {}
    for href, year in re.findall(r'href="([^"]*?/(\d{4})-weekly-nav-for-cis/?)"', body.decode("utf-8", "replace")):
        pages[int(year)] = urllib.parse.urljoin(BASE, unescape(href))
    return pages


def report_urls(year_url: str) -> list[str]:
    """Every Excel report linked from one year's page, oldest upload first."""
    body, _ = _request(year_url)
    found = re.findall(r'href="([^"]+?\.xlsx)"', body.decode("utf-8", "replace"), flags=re.I)
    return sorted({urllib.parse.urljoin(BASE, unescape(href)) for href in found}, key=lambda u: (doc_id(u), u))


def download(url: str) -> tuple[bytes, str, str]:
    """The file's bytes, its SHA-256 and the server time of the download."""
    body, when = _request(url)
    return body, hashlib.sha256(body).hexdigest(), when
