#!/usr/bin/env python3
"""
递归遍历目录，提取所有 PDF 中的函数条目，合并为一个 functions.json
路径：E:\database\structure_functions\OceanBase Database-V4.3.5
"""
import os
import json
import re
import fitz  # PyMuPDF
from typing import List, Dict

# ---------- 正则 ----------
FUNC_RE = re.compile(
    r'^\s*(?P<num>\d+(?:\.\d+)*)\s+(?P<name>\w+)\s*\n'   # 10.2 insert
    r'(?P<sig>[^\n]+)', re.MULTILINE
)
DESC_RE = re.compile(
    r'(?P<desc>(?:.|\n)*?)(?=^\s*(Example|示例|Here is an example))', re.MULTILINE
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

            desc_match = DESC_RE.search(chunk[m.end():])
            description = desc_match.group("desc").strip() if desc_match else ""

            ex_match = EXAMPLE_RE.search(chunk[m.end() + (desc_match.end() if desc_match else 0):])
            example = ex_match.group("example").strip() if ex_match else ""

            tree = f"({m.group('num')} {name})"
            results.append({
                "type": "function",
                "keyword": name,
                "tree": tree,
                "description": description,
                "detail": f"[DESCRIPTION]: {description}<sep>[DEMO]: {example}",
                "example": [example] if example else [],
                "link": [],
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