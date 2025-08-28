# -*- coding: utf-8 -*-
"""
DuckDB 函数文档批量爬虫 → JSON
- 常规：h2 为分组，h3 为函数；过滤 “Overview” 等非函数标题。
- 特例：顶层函数可能在 <header><h1> 中。
- tree：Syntax 标签后的代码块，否则置空。
- description：从函数标题后开始，连续收集 <p>/<ul>/<ol> 的文字，直到遇到 Syntax/Arguments/Return/Examples 等标签。
- detail：组合 DESCRIPTION + SYNTAX + ARGUMENTS + RETURN + ALIASES + DEMO。
- example：优先 Examples 区域中的 Query/Response，缺失则从代码块中过滤 SQL 与结果。
- link：页面 URL
依赖：requests beautifulsoup4 lxml
"""

import os
import re
import json
import time
import random
import requests
from bs4 import BeautifulSoup

URL_LIST_PATH = r"duckdb_function_urls.json"
OUT_JSON = r"duckdb_functions_all.json"

HEADERS = {"User-Agent": "Mozilla/5.0 (DuckDBCrawler/1.0)"}
TIMEOUT = 30
RETRY = 3
SLEEP_RANGE = (0.3, 0.8)

SQL_LEADS = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "EXPLAIN")
EXCLUDE_TITLES = {"overview"}

LABELS = {
    "syntax": {"syntax"},
    "arguments": {"arguments", "parameters"},
    "return": {"return", "returned value"},
    "examples": {"example", "examples"},
    "query": {"query", "queries"},
    "response": {"response", "result", "output"},
    "aliases": {"alias", "aliases"},
    "notes": {"note", "notes"},
    "see": {"see also"},
}

SECTION_STOPS = set().union(
    LABELS["syntax"], LABELS["arguments"], LABELS["return"],
    LABELS["examples"], LABELS["aliases"], LABELS["notes"],
    LABELS["see"]
)

def _clean(s: str) -> str:
    if not s:
        return ""
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\u2060", "")
    return re.sub(r"\s+", " ", s).strip()

def _normalize_keyword(s: str) -> str:
    s = _clean(s)
    low = s.lower()
    if low.endswith(" function"):
        s = s[:-(len(" function"))]
    return s.strip()

def _label_name(node) -> str:
    if node is None:
        return ""
    text = _clean(node.get_text(" ", strip=True)).rstrip(":").lower()
    for key, variants in LABELS.items():
        if text in variants:
            return key
    return ""

def _collect_until(start_node, stop_tags):
    buf = []
    for sib in start_node.next_siblings:
        name = getattr(sib, "name", None)
        if name in stop_tags:
            break
        buf.append(sib)
    return buf

def _first_code_after(nodes, start_index: int):
    for j in range(start_index + 1, len(nodes)):
        n = nodes[j]
        code = None
        if getattr(n, "name", None) == "pre":
            code = n.find("code")
        if code is None and hasattr(n, "select"):
            found = n.select("pre > code")
            if found:
                code = found[0]
        if code:
            return code.get_text("\n", strip=True)
    return ""

def _first_code_or_text_after(nodes, start_index: int):
    for j in range(start_index + 1, len(nodes)):
        n = nodes[j]
        code = None
        if getattr(n, "name", None) == "pre":
            code = n.find("code")
        if code is None and hasattr(n, "select"):
            found = n.select("pre > code")
            if found:
                code = found[0]
        if code:
            return code.get_text("\n", strip=True)
        if getattr(n, "name", None) in ("p", "div"):
            txt = _clean(n.get_text(" ", strip=True))
            if txt:
                return txt
    return ""

def _gather_all_codes(nodes):
    codes = []
    for n in nodes:
        if hasattr(n, "select"):
            for code in n.select("pre > code"):
                txt = code.get_text("\n", strip=True)
                if txt:
                    codes.append(txt)
    seen, out = set(), []
    for c in codes:
        if c not in seen:
            out.append(c); seen.add(c)
    return out

def _looks_like_response_block(text: str) -> bool:
    if any(ch in text for ch in "┌┐└┘│─"):
        return True
    if re.search(r"^\s*[-+|]{2,}\s*$", text, flags=re.M):
        return True
    if text.strip() and "\n" not in text and len(text.strip()) <= 32 and not _looks_like_sql_block(text):
        return True
    return False

def _looks_like_sql_block(text: str) -> bool:
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    return any(first.upper().startswith(kw) for kw in SQL_LEADS)

def _filter_examples_general(examples, tree_text):
    filtered = []
    tree_norm = (tree_text or "").strip()
    for ex in examples:
        ex_stripped = ex.strip()
        if tree_norm and ex_stripped == tree_norm:
            continue
        if _looks_like_sql_block(ex_stripped) or _looks_like_response_block(ex_stripped):
            filtered.append(ex)
    return filtered

def _extract_description(fn_nodes):
    chunks = []
    for n in fn_nodes:
        tag = getattr(n, "name", None)
        if tag in ("h2", "h3", "h4"):
            break
        label = _label_name(n)
        if label and label in SECTION_STOPS:
            break
        if tag == "p":
            t = _clean(n.get_text(" ", strip=True))
            if t:
                chunks.append(t)
        elif tag in ("ul", "ol"):
            items = []
            for li in n.find_all("li", recursive=False):
                t = _clean(li.get_text(" ", strip=True))
                if t:
                    items.append(f"- {t}")
            if items:
                chunks.append("\n".join(items))
    return "\n".join(chunks).strip()

def _extract_block_text_after(fn_nodes, start_i):
    parts = []
    for j in range(start_i + 1, len(fn_nodes)):
        n = fn_nodes[j]
        tag = getattr(n, "name", None)
        if tag in ("h2", "h3", "h4"):
            break
        label = _label_name(n)
        if label and (label in SECTION_STOPS or label in ("query", "response")):
            break
        if tag == "p":
            t = _clean(n.get_text(" ", strip=True))
            if t:
                parts.append(t)
        elif tag in ("ul", "ol"):
            items = []
            for li in n.find_all("li", recursive=False):
                t = _clean(li.get_text(" ", strip=True))
                if t:
                    items.append(f"- {t}")
            if items:
                parts.append("\n".join(items))
        elif tag == "pre":
            code = n.find("code")
            if code:
                parts.append(code.get_text("\n", strip=True))
        elif hasattr(n, "select"):
            found = n.select("pre > code")
            if found:
                parts.extend([c.get_text("\n", strip=True) for c in found])
    return "\n".join([p for p in parts if p]).strip()

def _extract_examples_from_examples_section(fn_nodes):
    examples = []
    in_examples = False
    i = 0
    while i < len(fn_nodes):
        n = fn_nodes[i]
        label = _label_name(n)
        if not in_examples:
            if label == "examples":
                in_examples = True
                i += 1
                continue
        else:
            if getattr(n, "name", None) in ("h2", "h3", "h4"):
                break
            if label and (label in SECTION_STOPS):
                break
            if label == "query":
                q = _first_code_or_text_after(fn_nodes, i)
                if q:
                    examples.append(q)
            elif label == "response":
                r = _first_code_or_text_after(fn_nodes, i)
                if r:
                    examples.append(r)
        i += 1
    return examples

def _detect_function_category(header_text: str, description: str) -> str:
    """根据目录标题或描述关键词识别 category"""
    if header_text:
        h = header_text.lower()
        if "math" in h or "numeric" in h:
            return "Mathematical"
        if any(k in h for k in ("date", "time", "timestamp")):
            return "Date/Time"
        if "string" in h or "text" in h:
            return "String"
        if "aggregate" in h or "group" in h:
            return "Aggregate"
        if "window" in h:
            return "Window"
    # fallback: description
    d = description.lower()
    if "math" in d or "numeric" in d:
        return "Mathematical"
    if any(k in d for k in ("date", "time", "timestamp")):
        return "Date/Time"
    if "string" in d or "text" in d:
        return "String"
    if "aggregate" in d or "group" in d:
        return "Aggregate"
    if "window" in d:
        return "Window"
    return "General"

def parse_duckdb_doc(url: str):
    html = None
    for attempt in range(1, RETRY + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            resp.raise_for_status()
            html = resp.text
            break
        except Exception as e:
            if attempt >= RETRY:
                print(f"[ERROR] Fetch failed after {RETRY} tries: {url} | {e}")
                return []
            time.sleep(0.5 * attempt)

    soup = BeautifulSoup(html, "lxml")
    container = soup.select_one(".theme-doc-markdown, article, main") or soup

    results = []
    h2s = container.find_all("h2")
    groups = h2s if h2s else [container]

    for g in groups:
        group_text = _clean(g.get_text(" ", strip=True))  # 目录分组标题
        section_nodes = _collect_until(g, {"h2"}) if getattr(g, "name", None) == "h2" else list(container.children)
        h3s = [n for n in section_nodes if getattr(n, "name", None) == "h3"]

        headers = h3s if h3s else ([g] if getattr(g, "name", None) == "h2" else [])

        for h in headers:
            keyword = _normalize_keyword(h.get_text(" ", strip=True))
            if not keyword or _clean(keyword).lower() in EXCLUDE_TITLES:
                continue

            fn_nodes = _collect_until(h, {"h3", "h2"})

            description = _extract_description(fn_nodes)

            tree = ""
            for i, n in enumerate(fn_nodes):
                if _label_name(n) == "syntax":
                    syntax_text = _first_code_after(fn_nodes, i)
                    if syntax_text:
                        tree = syntax_text.strip()
                    break

            arguments = return_val = aliases = ""
            for i, n in enumerate(fn_nodes):
                label = _label_name(n)
                if label == "arguments":
                    arguments = _extract_block_text_after(fn_nodes, i)
                elif label == "return":
                    return_val = _extract_block_text_after(fn_nodes, i)
                elif label == "aliases":
                    aliases = _extract_block_text_after(fn_nodes, i)

            ex_from_examples = _extract_examples_from_examples_section(fn_nodes)
            if ex_from_examples:
                examples = ex_from_examples
            else:
                all_codes = _gather_all_codes(fn_nodes)
                examples = _filter_examples_general(all_codes, tree)

            parts = []
            if description:
                parts.append(f"[DESCRIPTION]: {description}")
            if tree:
                parts.append(f"[SYNTAX]: {tree}")
            if arguments:
                parts.append(f"[ARGUMENTS]: {arguments}")
            if return_val:
                parts.append(f"[RETURN]: {return_val}")
            if aliases:
                parts.append(f"[ALIASES]: {aliases}")
            if examples:
                parts.append("[DEMO]: " + " ; ".join([e.splitlines()[0] for e in examples[:3]]))
            detail = "<sep>".join(parts)

            # ===== 新增 category 字段 =====
            category = _detect_function_category(group_text, description)

            results.append({
                "type": "function",
                "keyword": keyword,
                "tree": tree,
                "description": description,
                "detail": detail,
                "example": examples,
                "category": category,    # 新增
                "link": [url]
            })
    return results


def main():
    if not os.path.exists(URL_LIST_PATH):
        raise SystemExit(f"URL list not found: {URL_LIST_PATH}")

    with open(URL_LIST_PATH, "r", encoding="utf-8") as f:
        urls = json.load(f)
    if not isinstance(urls, list):
        raise SystemExit("URL list file must contain a JSON array of URLs.")

    all_items = []
    seen = set()
    for idx, url in enumerate(urls, 1):
        if not isinstance(url, str) or not url.strip():
            continue
        print(f"[{idx}/{len(urls)}] Crawling: {url}")
        items = parse_duckdb_doc(url.strip())
        print(f"    -> {len(items)} functions parsed from {url}")
        for it in items:
            key = (it.get("keyword", ""), (it.get("link") or [""])[0])
            if key not in seen:
                all_items.append(it)
                seen.add(key)
        time.sleep(random.uniform(*SLEEP_RANGE))

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(all_items, f, ensure_ascii=False, indent=2)

    print(f"\nDone. Parsed {len(all_items)} function entries from {len(urls)} URLs → {OUT_JSON}")

if __name__ == "__main__":
    main()
