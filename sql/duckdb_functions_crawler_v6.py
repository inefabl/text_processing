# duckdb_v5_crawler.py (v5+ fixed)
# Unified DuckDB Functions Crawler — robust to mixed templates + broken slugs
# ---------------------------------------------------------------------------
# This version keeps your 600+ lines structure and adds fixes for:
#  1) Auto-discovery fallback with a vetted page list; 404 slugs auto-retry using
#     known alternates (regexp → regular_expressions, window → window_functions, ...)
#  2) Much cleaner examples/results extraction (no longer pulled from index-tables),
#     supports <table>, <p><b>Example:</b>..., <dl><dt>Example</dt><dd>...</dd>, etc.
#  3) Bold paragraph signatures now recognize <code>func(...)> as well as <b>/<strong>.
#  4) Operator-table misclassification avoided; only tables with <th> headers are used.
#  5) Additional logging + debug dumps unchanged from your v5 base.
#
# Usage examples:
#   pip install requests beautifulsoup4 lxml pandas tqdm urllib3
#   python duckdb_functions_crawler_v5plus.py --online
#   python duckdb_functions_crawler_v5plus.py --just https://duckdb.org/docs/stable/sql/functions/blob.html
#   python duckdb_functions_crawler_v5plus.py --local-viewsource path/to/view-source_xxx.html
#   (optional) add --debug-save-html
#
# Outputs: out/duckdb_functions.json, out/duckdb_functions.csv, debug/ (optional)

from __future__ import annotations
import os
import re
import time
import json
import html as ihtml
import argparse
from typing import List, Dict, Tuple, Optional
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup, Tag
from tqdm import tqdm
import pandas as pd

# -----------------------------
# Global config
# -----------------------------
BASE_URL = "https://duckdb.org"
OVERVIEW_URL = f"{BASE_URL}/docs/stable/sql/functions/overview.html"
OUT_DIR = "out"
DEBUG_DIR = "debug"
os.makedirs(OUT_DIR, exist_ok=True)
os.makedirs(DEBUG_DIR, exist_ok=True)

# Map discovered URL -> anchor text (for smarter 404 fallback)
DISCOVERED_LABELS: Dict[str, str] = {}

# Build a robust requests Session
_session = requests.Session()
_session.headers.update({
    "User-Agent": "Mozilla/5.0 (compatible; DuckDBDocCrawler/1.0)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
})
_retry = Retry(
    total=4,
    backoff_factor=0.8,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset(["GET"]),
    raise_on_status=False,
)
_adapter = HTTPAdapter(max_retries=_retry, pool_connections=16, pool_maxsize=32)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)

# -----------------------------
# Utilities
# -----------------------------

def get(url: str, timeout: tuple[int, int] = (10, 25), debug_save_html: bool = False) -> Optional[str]:
    """GET a URL with robust session+retry; return text or None.
    Soft-validate content and optionally dump HTML to debug directory.
    """
    try:
        r = _session.get(url, timeout=timeout)
        if r.status_code != 200:
            print(f"[GET] {r.status_code} {url}")
            return None
        text = r.text
        # Soft validation: look for a few expected tokens
        if "/docs/stable/" in url and ("DuckDB" not in text or len(text) < 2000):
            print(f"[WARN] Suspicious content (len={len(text)}): {url}")
            if debug_save_html:
                dump_path = os.path.join(DEBUG_DIR, f"suspect_{safe_filename(url)}.html")
                with open(dump_path, "w", encoding="utf-8") as f:
                    f.write(text)
                print(f"       Saved suspect HTML to: {dump_path}")
        return text
    except requests.RequestException as e:
        print(f"[ERR] GET failed: {e} -> {url}")
        return None


def safe_filename(url: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", url)


def clean_text(s: str) -> str:
    """Normalize whitespace for prose text (NOT for code)."""
    return re.sub(r"\s+", " ", s or "").strip()


def text_of(node: Tag) -> str:
    return clean_text(node.get_text(" ", strip=True))


def code_text(node: Tag) -> str:
    """Extract code text, preserving newlines when possible."""
    if node is None:
        return ""
    if node.name == "pre":
        return node.get_text("\n", strip=True)
    pre = node.find("pre")
    if pre:
        return pre.get_text("\n", strip=True)
    code = node.find("code")
    if code:
        return code.get_text("\n", strip=True)
    return ""


def absolutize(base: str, href: Optional[str]) -> Optional[str]:
    if not href:
        return None
    href = href.strip()
    if not href or href.startswith("#") or href.lower().startswith("javascript:"):
        return None
    abs_url = urljoin(base, href)
    p = urlparse(abs_url)
    if p.netloc and "duckdb.org" not in p.netloc:
        return None
    return abs_url


def category_from_url(url: str) -> str:
    p = urlparse(url)
    name = os.path.basename(p.path)
    if name.endswith(".html"):
        name = name[:-5]
    alias = {
        "window_functions": "window",
        "timestamp_tz": "timestamp_tz",
        "timestamp_with_time_zone": "timestamp_tz",
    }
    return alias.get(name, name or "unknown")


LABEL_ALIASES = {
    "description": ("description", "what it does", "purpose"),
    "example": ("example", "examples"),
    "result": ("result", "results", "return", "returns", "output"),
    "alias": ("alias", "aliases"),
}


def head_label(text: str) -> str:
    t = clean_text(text).strip(":").lower()
    for key, aliases in LABEL_ALIASES.items():
        for a in aliases:
            if t.startswith(a):
                return key
    return ""


OPERATOR_TOKENS = ["||", "&&", "@>", "<@", "<=>", "<->", "&", "|", "xor", "~", "<<", ">>"]


def looks_like_signature(txt: str) -> bool:
    t = txt.strip()
    if re.search(r"\w+\s*\(.*\)\s*$", t):
        return True
    if any(tok in t for tok in OPERATOR_TOKENS):
        return True
    if re.fullmatch(r"[A-Z_][A-Z0-9_]*", t):
        return True
    if "[" in t and "]" in t:  # bracket notations like list[begin:end]
        return True
    return False

# -----------------------------
# View-source restoration
# -----------------------------

def restore_from_viewsource(html_text: str) -> str:
    """If content is a 'view-source' HTML (table with td.line-content),
    reconstruct original HTML by joining cells and unescaping HTML entities.
    """
    soup = BeautifulSoup(html_text, "lxml")
    tds = soup.select("td.line-content")
    if not tds:
        return html_text
    joined = "".join(td.get_text() for td in tds)
    restored = ihtml.unescape(joined)
    return restored

# -----------------------------
# Discovery with fallback
# -----------------------------

# Curated fallback page list (vetted slugs)
FALLBACK_PAGES = [
    "https://duckdb.org/docs/stable/sql/functions/aggregates.html",
    "https://duckdb.org/docs/stable/sql/functions/array.html",
    "https://duckdb.org/docs/stable/sql/functions/bitstring.html",
    "https://duckdb.org/docs/stable/sql/functions/blob.html",
    "https://duckdb.org/docs/stable/sql/functions/dateformat.html",
    "https://duckdb.org/docs/stable/sql/functions/date.html",
    "https://duckdb.org/docs/stable/sql/functions/datepart.html",
    "https://duckdb.org/docs/stable/sql/functions/enum.html",
    "https://duckdb.org/docs/stable/sql/functions/interval.html",
    "https://duckdb.org/docs/stable/sql/functions/lambda.html",
    "https://duckdb.org/docs/stable/sql/functions/list.html",
    "https://duckdb.org/docs/stable/sql/functions/map.html",
    "https://duckdb.org/docs/stable/sql/functions/nested.html",
    "https://duckdb.org/docs/stable/sql/functions/numeric.html",
    "https://duckdb.org/docs/stable/sql/functions/pattern_matching.html",
    "https://duckdb.org/docs/stable/sql/functions/regular_expressions.html",
    "https://duckdb.org/docs/stable/sql/functions/struct.html",
    "https://duckdb.org/docs/stable/sql/functions/text.html",
    "https://duckdb.org/docs/stable/sql/functions/time.html",
    "https://duckdb.org/docs/stable/sql/functions/timestamp.html",
    "https://duckdb.org/docs/stable/sql/functions/timestamptz.html",
    "https://duckdb.org/docs/stable/sql/functions/union.html",
    "https://duckdb.org/docs/stable/sql/functions/utility.html",
    "https://duckdb.org/docs/stable/sql/functions/window_functions.html",
]

# Known alternates to auto-try when a page returns 404/None
ALTERNATE_SLUGS = {
    "regexp": ["regular_expressions"],
    "regular_expression": ["regular_expressions"],
    "window": ["window_functions"],
    "window_function": ["window_functions"],
    "timestamp_tz": ["timestamptz"],
    "timestamp_with_timezone": ["timestamp_with_time_zone"],
    "datepart": ["date_part"],
    "date_parts": ["date_part"],
    "aggregate":    ["aggregates"],     # 已命中，留作显式映射
    "date_format":  ["dateformat"],     # 旧: date_format.html -> 新: dateformat.html
    "date_part":    ["datepart"],       # 旧: date_part.html   -> 新: datepart.html
    "timestamp_tz": ["timestamptz"],    # 旧: timestamp_tz.html -> 新: timestamptz.html
}


def discover_all_function_pages(overview_url: str, debug_save_html: bool = False) -> List[str]:
    html_text = get(overview_url, debug_save_html=debug_save_html)
    pages: set[str] = set()
    if html_text:
        soup = BeautifulSoup(html_text, "lxml")
        for a in soup.select("a[href]"):
            abs_url = absolutize(overview_url, a.get("href"))
            if not abs_url:
                continue
            if "/docs/stable/sql/functions/" in abs_url and abs_url.endswith(".html"):
                pages.add(abs_url)
                # 记录锚文本，供 404 智能改写
                DISCOVERED_LABELS[abs_url] = a.get_text(" ", strip=True)
    if not pages:
        print("[WARN] Auto-discovery failed, using fallback page list.")
        pages = set(FALLBACK_PAGES)
        # 用文件名作为 label 兜底
        for u in pages:
            DISCOVERED_LABELS.setdefault(u, os.path.basename(urlparse(u).path))
    pages = sorted(pages)
    print(f"[DISCOVER] Found {len(pages)} function pages. Sample: {pages[:6]}")
    return pages

# -----------------------------
# Parsing strategies
# -----------------------------

def parse_index_tables(soup: BeautifulSoup, url: str) -> List[Dict]:
    """Parse index/operator tables. We only parse tables with explicit <th> headers
    and we DO NOT extract examples/results from index tables to avoid noise.
    """
    rows: List[Dict] = []
    for table in soup.find_all("table"):
        header_cells = table.find_all("th")
        if not header_cells:
            # Very likely a detail table without headers; skip to avoid misclass.
            continue
        heads = [text_of(th).lower() for th in header_cells]
        head_set = set(h.strip() for h in heads if h.strip())
        is_function_table = (("function" in head_set or "name" in head_set) and "description" in head_set)
        is_operator_table = ("operator" in head_set and "description" in head_set)
        if not (is_function_table or is_operator_table):
            continue

        trs = table.find_all("tr")
        for tr in trs[1:]:  # skip header
            cells = tr.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            sig_cell = cells[0]
            desc_cell = cells[1]
            sig = clean_text((sig_cell.find("code") or sig_cell).get_text(" ", strip=True))
            if not sig:
                continue
            description = text_of(desc_cell)
            aliases: List[str] = []
            if is_function_table and len(cells) >= 3:
                alias_text = text_of(cells[2])
                if alias_text:
                    aliases += [a.strip() for a in re.split(r",|;|\s{2,}|\|", alias_text) if a.strip()]

            rows.append({
                "url": url,
                "category": category_from_url(url),
                "source": "index_table" if is_function_table else "operator_table",
                "function": sig,
                "description": description,
                "examples": [],  # IMPORTANT: no examples from index tables
                "results":  [],
                "aliases": aliases,
            })
    return rows


HDR_TAGS = ("h2", "h3", "h4")


def take_until_next_header(hdr: Tag) -> List[Tag]:
    out: List[Tag] = []
    for sib in hdr.next_siblings:
        if isinstance(sib, Tag) and sib.name in HDR_TAGS:
            break
        if isinstance(sib, Tag):
            out.append(sib)
    return out


def _collect_from_dl(dls: List[Tag], desc: str, examples: List[str], results: List[str], aliases: List[str]):
    """Handle <dl><dt>Label</dt><dd>Value</dd> structures."""
    for dl in dls:
        dts = dl.find_all("dt")
        for dt in dts:
            label = head_label(dt.get_text())
            dd = dt.find_next_sibling("dd")
            if not dd:
                continue
            if label == "description":
                text = text_of(dd)
                if text:
                    desc = text
            elif label == "example":
                examples.append(code_text(dd) or text_of(dd))
            elif label == "result":
                r = code_text(dd) or text_of(dd)
                if r:
                    results.append(r)
            elif label == "alias":
                alias_text = text_of(dd)
                if alias_text:
                    aliases += [a.strip() for a in re.split(r",|;|\s{2,}|\|", alias_text) if a.strip()]
    return desc, examples, results, aliases


def collect_from_block(block: List[Tag]) -> Tuple[str, List[str], List[str], List[str]]:
    """Collect description, examples[], results[], aliases[] from a content block.
    Supports table labels, paragraph labels, and dl/dt/dd labels.
    """
    desc = ""
    examples: List[str] = []
    results: List[str] = []
    aliases: List[str] = []

    # 0) Definition lists first (if present)
    dls = []
    for t in block:
        dls.extend(t.find_all("dl"))
    if dls:
        desc, examples, results, aliases = _collect_from_dl(dls, desc, examples, results, aliases)

    # 1) Table-structured labels
    for t in block:
        for tr in t.find_all("tr"):
            cells = tr.find_all(["th", "td"])
            if not cells:
                continue
            label = head_label(text_of(cells[0]))
            val = cells[1] if len(cells) > 1 else tr
            if label == "description":
                text = text_of(val)
                if text:
                    desc = text
            elif label == "example":
                examples.append(code_text(val) or text_of(val))
            elif label == "result":
                r = code_text(val) or text_of(val)
                if r:
                    results.append(r)
            elif label == "alias":
                alias_text = text_of(val)
                if alias_text:
                    aliases += [a.strip() for a in re.split(r",|;|\s{2,}|\|", alias_text) if a.strip()]

    # 2) Paragraph-structured labels
    for t in block:
        if t.name in ("p", "div", "section", "li"):
            head = t.find(["strong", "b", "code"])  # <code> title supported now
            if not head:
                continue
            label = head_label(head.get_text())
            if not label:
                continue
            head.extract()  # remove label text
            body_txt = clean_text(t.get_text(" ", strip=True))
            if label == "description":
                if body_txt:
                    desc = body_txt
            elif label == "example":
                # Prefer nearest code/pre sibling
                nxt = t.find_next_sibling()
                payload = body_txt
                for _ in range(8):
                    if not nxt:
                        break
                    if nxt.name in ("pre", "code"):
                        payload = code_text(nxt)
                        break
                    inner = nxt.find(["pre", "code"]) if hasattr(nxt, 'find') else None
                    if inner:
                        payload = code_text(inner)
                        break
                    nxt = nxt.find_next_sibling()
                if payload:
                    examples.append(payload)
            elif label == "result":
                nxt = t.find_next_sibling()
                payload = body_txt
                for _ in range(8):
                    if not nxt:
                        break
                    if nxt.name in ("pre", "code", "p", "div"):
                        payload = (code_text(nxt) or clean_text(nxt.get_text("\n", strip=True)))
                        break
                    inner = nxt.find(["pre", "code", "p"]) if hasattr(nxt, 'find') else None
                    if inner:
                        payload = (code_text(inner) or clean_text(inner.get_text("\n", strip=True)))
                        break
                    nxt = nxt.find_next_sibling()
                if payload:
                    results.append(payload)
            elif label == "alias":
                if body_txt:
                    aliases += [a.strip() for a in re.split(r",|;|\s{2,}|\|", body_txt) if a.strip()]

    # 3) Fallback: if no examples found, pick first code block
    if not examples:
        for t in block:
            c = code_text(t)
            if c:
                examples.append(c)
                break

    # dedupe while preserving order
    def uniq(lst: List[str]) -> List[str]:
        seen = set(); out: List[str] = []
        for x in lst:
            if not x:
                continue
            if x in seen:
                continue
            seen.add(x); out.append(x)
        return out

    return desc, uniq(examples), uniq(results), uniq(aliases)


def parse_detail_blocks(soup: BeautifulSoup, url: str) -> List[Dict]:
    rows: List[Dict] = []
    main = soup.find("main") or soup
    for hdr in main.find_all(HDR_TAGS):
        title_node = hdr.find("code") or hdr
        sig = clean_text(title_node.get_text(" ", strip=True))
        if not looks_like_signature(sig):
            continue
        block = take_until_next_header(hdr)
        desc, examples, results, aliases = collect_from_block(block)
        rows.append({
            "url": url,
            "category": category_from_url(url),
            "source": "detail_block",
            "function": sig,
            "description": desc,
            "examples": examples,
            "results": results,
            "aliases": aliases,
        })
    return rows


def parse_bold_paragraph_functions(soup: BeautifulSoup, url: str) -> List[Dict]:
    """Pages that start blocks with <p><b>|<strong>|<code>signature ...</code></p>."""
    rows: List[Dict] = []
    main = soup.find("main") or soup
    candidates = list(main.find_all(["p", "div", "section"]))

    i = 0
    while i < len(candidates):
        node = candidates[i]; i += 1
        if not isinstance(node, Tag):
            continue
        head = node.find(["strong", "b", "code"])  # include <code>
        if not head:
            continue
        sig = clean_text(head.get_text())
        # Skip label rows
        if head_label(sig):
            continue
        if not looks_like_signature(sig):
            continue
        # Collect until next signature-like paragraph
        block: List[Tag] = []
        j = i
        while j < len(candidates):
            nxt = candidates[j]
            st = nxt.find(["strong", "b", "code"]) if isinstance(nxt, Tag) else None
            is_new_sig = False
            if st is not None:
                st_txt = clean_text(st.get_text())
                if not head_label(st_txt) and looks_like_signature(st_txt):
                    is_new_sig = True
            if is_new_sig:
                break
            block.append(nxt)
            j += 1
        i = j

        desc, examples, results, aliases = collect_from_block(block)
        rows.append({
            "url": url,
            "category": category_from_url(url),
            "source": "bold_paragraph",
            "function": sig,
            "description": desc,
            "examples": examples,
            "results": results,
            "aliases": aliases,
        })

    return rows

# -----------------------------
# Page parse orchestrator
# -----------------------------

def parse_page_html(html_text: str, url: str, debug_save_html: bool = False) -> List[Dict]:
    # auto-restore if this is a view-source HTML dump
    restored = restore_from_viewsource(html_text)
    if restored != html_text and debug_save_html:
        dump_path = os.path.join(DEBUG_DIR, f"restored_{safe_filename(url)}.html")
        with open(dump_path, "w", encoding="utf-8") as f:
            f.write(restored)
        print(f"[RESTORE] View-source restored -> {dump_path}")

    soup = BeautifulSoup(restored, "lxml")

    a = parse_index_tables(soup, url)      # Strategy A: index & operator tables
    b = parse_detail_blocks(soup, url)     # Strategy B: detail header blocks
    c = parse_bold_paragraph_functions(soup, url)  # Strategy C: bold/strong/code blocks

    merged = merge_rows(a + b + c)

    print(f"[PARSE] {url} -> index:{len(a)}, hdr:{len(b)}, bold:{len(c)}, merged:{len(merged)}")
    if not merged and debug_save_html:
        dump_path = os.path.join(DEBUG_DIR, f"empty_{safe_filename(url)}.html")
        with open(dump_path, "w", encoding="utf-8") as f:
            f.write(restored)
        print(f"[DEBUG] Saved empty page HTML to: {dump_path}")

    return merged

# -----------------------------
# Merge & export
# -----------------------------

def merge_rows(rows: List[Dict]) -> List[Dict]:
    by_key: Dict[Tuple[str, str], Dict] = {}
    for r in rows:
        key = (r.get("url", ""), r.get("function", ""))
        if key not in by_key:
            by_key[key] = r
            continue
        m = by_key[key]
        # prefer longer description
        if len(clean_text(r.get("description", ""))) > len(clean_text(m.get("description", ""))):
            m["description"] = r.get("description", "")
        # union lists preserving order
        def union(old: List[str], new: List[str]) -> List[str]:
            seen = set(old)
            out = list(old)
            for x in new:
                if not x or x in seen:
                    continue
                seen.add(x); out.append(x)
            return out
        m["examples"] = union(m.get("examples", []), r.get("examples", []))
        m["results"]  = union(m.get("results",  []), r.get("results",  []))
        m["aliases"]  = union(m.get("aliases",  []), r.get("aliases",  []))
    return list(by_key.values())


def save_outputs(rows: List[Dict]) -> None:
    json_path = os.path.join(OUT_DIR, "duckdb_functions.json")
    csv_path  = os.path.join(OUT_DIR, "duckdb_functions.csv")

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)

    def join_list(v: List[str]) -> str:
        return "\n---\n".join(v or [])

    df = pd.DataFrame([{
        "url": r.get("url", ""),
        "category": r.get("category", ""),
        "source": r.get("source", ""),
        "function": r.get("function", ""),
        "description": r.get("description", ""),
        "examples": join_list(r.get("examples", [])),
        "results": join_list(r.get("results", [])),
        "aliases": ", ".join(r.get("aliases", [])),
    } for r in rows])
    df.to_csv(csv_path, index=False, lineterminator='\n')

    print(f"[OK] JSON -> {json_path}")
    print(f"[OK] CSV  -> {csv_path}")
    print(f"[OK] Total functions: {len(rows)}")

# -----------------------------
# Drivers
# -----------------------------

def _gen_alt_slugs_from_label(slug: str, label: str) -> List[str]:
    """根据 Overview 里锚文本生成一组合理的 slug 备选，比如
    'Date Format Functions' -> ['date_format_functions','date_format','date-format-functions','date-format']
    """
    cands: List[str] = []
    if label:
        base = re.sub(r"[^A-Za-z0-9]+", "_", label.strip().lower()).strip("_")
        if base:
            cands += [base]
            if base.endswith("_functions"):
                cands += [base[:-11]]  # 去掉 _functions
            else:
                cands += [base + "_functions"]
            # 连字符版本
            dash = base.replace("_", "-")
            cands += [dash]
            if dash.endswith("-functions"):
                cands += [dash[:-10]]
            else:
                cands += [dash + "-functions"]
    # 常见泛化
    if not slug.endswith("_functions"):
        cands.append(slug + "_functions")
    if not slug.endswith("s"):
        cands.append(slug + "s")
    return list(dict.fromkeys([c for c in cands if c and c != slug]))


def try_alternate_slugs(url: str, debug_save_html: bool = False) -> Optional[str]:
    """If a page fails, try known alternate slugs and label-derived variations."""
    parsed = urlparse(url)
    slug = os.path.basename(parsed.path).replace('.html', '')
    # 1) 静态映射
    alt_slugs = list(ALTERNATE_SLUGS.get(slug, []))
    # 2) 依据 overview 锚文本生成的候选
    label = DISCOVERED_LABELS.get(url, "")
    alt_slugs += _gen_alt_slugs_from_label(slug, label)

    for alt in alt_slugs:
        alt_url = url.replace(slug + ".html", alt + ".html")
        html = get(alt_url, debug_save_html=debug_save_html)
        if html:
            print(f"[ALT] {slug}.html -> {alt}.html")
            return html
    return None


def crawl_pages(urls: List[str], debug_save_html: bool = False) -> List[Dict]:
    out: List[Dict] = []
    for url in tqdm(urls, desc="Crawling pages"):
        html_text = get(url, debug_save_html=debug_save_html)
        if not html_text:
            # try alternates if known
            html_text = try_alternate_slugs(url, debug_save_html=debug_save_html)
        if not html_text:
            print(f"[WARN] Skip fetch failure: {url}")
            continue
        out.extend(parse_page_html(html_text, url, debug_save_html=debug_save_html))
        time.sleep(0.25)
    return out


def crawl_all(debug_save_html: bool = False) -> List[Dict]:
    pages = discover_all_function_pages(OVERVIEW_URL, debug_save_html=debug_save_html)
    return crawl_pages(pages, debug_save_html=debug_save_html)


def parse_local_viewsource(paths: List[str], source_url_hint: str = "", debug_save_html: bool = False) -> List[Dict]:
    out: List[Dict] = []
    for fp in paths:
        with open(fp, "r", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
        restored = restore_from_viewsource(raw)
        url = source_url_hint or ("file://" + os.path.abspath(fp))
        out.extend(parse_page_html(restored, url, debug_save_html=debug_save_html))
    return out

# -----------------------------
# CLI
# -----------------------------
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="DuckDB Functions Crawler (v5+ fixed)")
    ap.add_argument("--online", action="store_true", help="Discover all function pages from overview and crawl")
    ap.add_argument("--just", help="Only crawl the specified URL")
    ap.add_argument("--local-viewsource", nargs="*", help="Parse locally saved view-source HTML file(s)")
    ap.add_argument("--debug-save-html", action="store_true", help="Dump suspicious/empty/restored HTML into debug/")
    args = ap.parse_args()

    all_rows: List[Dict] = []

    if args.online:
        all_rows.extend(crawl_all(debug_save_html=args.debug_save_html))

    if args.just:
        all_rows.extend(crawl_pages([args.just], debug_save_html=args.debug_save_html))

    if args.local_viewsource:
        all_rows.extend(parse_local_viewsource(args.local_viewsource, debug_save_html=args.debug_save_html))

    if not (args.online or args.just or args.local_viewsource):
        # default: same as --online
        all_rows.extend(crawl_all(debug_save_html=args.debug_save_html))

    # Merge again in case multiple modes were used
    all_rows = merge_rows(all_rows)
    save_outputs(all_rows)
