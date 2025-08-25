#!/usr/bin/env python3
"""
递归扫描目录下所有 PDF，提取函数并生成结构化 JSON（含完整 description & link）
根目录：E:\database\structure_functions\OceanBase Database-V4.3.5
"""
import os
import json
import re
import fitz
from typing import List, Dict

# ---------- 官方函数→URL 映射（可自行扩展） ----------
OFFICIAL_LINKS = {
    "insert": "https://www.oceanbase.com/docs/4.x/OBKV-Table/insert",
    "get": "https://www.oceanbase.com/docs/4.x/OBKV-Table/get",
    "delete": "https://www.oceanbase.com/docs/4.x/OBKV-Table/delete",
    "update": "https://www.oceanbase.com/docs/4.x/OBKV-Table/update",
    "replace": "https://www.oceanbase.com/docs/4.x/OBKV-Table/replace",
    "increment": "https://www.oceanbase.com/docs/4.x/OBKV-Table/increment",
    "append": "https://www.oceanbase.com/docs/4.x/OBKV-Table/append",
    "scan": "https://www.oceanbase.com/docs/4.x/OBKV-Table/scan",
    "batch": "https://www.oceanbase.com/docs/4.x/OBKV-Table/batch",
    # OBKV-HBase 部分
    "put": "https://www.oceanbase.com/docs/4.x/OBKV-HBase/put",
    "get": "https://www.oceanbase.com/docs/4.x/OBKV-HBase/get",
    "scan": "https://www.oceanbase.com/docs/4.x/OBKV-HBase/scan",
}

def build_link(keyword: str) -> List[str]:
    """返回 1~N 条官方或社区链接"""
    if keyword.lower() in OFFICIAL_LINKS:
        return [OFFICIAL_LINKS[keyword.lower()]]
    # 社区搜索兜底
    return [f"https://open.oceanbase.com/search?keyword={keyword}"]

# ---------- 正则 ----------
FUNC_RE = re.compile(
    r'^\s*(?P<num>\d+(?:\.\d+)*)\s+(?P<name>\w+)\s*\n'
    r'(?P<sig>[^\n]+)', re.MULTILINE
)
# 描述：从函数签名结束到 Example/示例 之前的所有文本
DESC_RE = re.compile(
    r'(?P<desc>(?:.|\n)*?)(?=^\s*(Example|示例|Here is an example|\d+\.\d+|\Z))', re.MULTILINE
)
EXAMPLE_RE = re.compile(
    r'(?P<example>(?:.|\n)*?)(?=^\s*(?:\d+\.\d+|\Z))', re.MULTILINE
)

# ---------- 核心 ----------
def extract_from_pdf(pdf_path: str) -> List[Dict[str, str]]:
    results = []
    try:
        doc = fitz.open(pdf_path)
    except Exception as e:
        print(f"[WARN] 无法打开 {pdf_path}: {e}")
        return results

    for page in doc:
        text = page.get_text("text")
        chunks = re.split(r'(?=^\s*\d+(?:\.\d+)*\s+\w+\s*\n)', text, flags=re.MULTILINE)
        for chunk in chunks[1:]:
            m = FUNC_RE.search(chunk)
            if not m:
                continue
            name = m.group("name")
            signature = m.group("sig").strip()

            # 描述：取函数签名后到 Example 之前的全部文本
            desc_start = m.end()
            desc_match = DESC_RE.search(chunk[desc_start:])
            description = desc_match.group("desc").strip() if desc_match else ""

            # 示例：Example 段（简单截取，可再细化）
            ex_start = desc_start + (desc_match.end() if desc_match else 0)
            ex_match = EXAMPLE_RE.search(chunk[ex_start:])
            example = ex_match.group("example").strip() if ex_match else ""

            tree = f"({m.group('num')} {name})"

            results.append({
                "type": "function",
                "keyword": name,
                "tree": tree,
                "description": description,
                "detail": f"[DESCRIPTION]: {description}<sep>[DEMO]: {example}",
                "example": [example] if example else [],
                "link": build_link(name),
                "source": os.path.basename(pdf_path)
            })
    doc.close()
    return results

def scan_directory(root_dir: str) -> List[Dict[str, str]]:
    all_funcs = []
    for dirpath, _, files in os.walk(root_dir):
        for file in files:
            if file.lower().endswith(".pdf"):
                pdf_path = os.path.join(dirpath, file)
                print(f"[INFO] 正在处理 {pdf_path}")
                all_funcs.extend(extract_from_pdf(pdf_path))
    return all_funcs

def save_json(data: List[Dict[str, str]], out_path: str):
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# ---------- 入口 ----------
if __name__ == "__main__":
    ROOT_DIR = r"E:\database\structure_functions\OceanBase Database-V4.3.5"
    OUT_FILE = os.path.join(ROOT_DIR, "functions.json")

    functions = scan_directory(ROOT_DIR)
    save_json(functions, OUT_FILE)
    print(f"✅ 完成！共提取 {len(functions)} 条函数记录 -> {OUT_FILE}")