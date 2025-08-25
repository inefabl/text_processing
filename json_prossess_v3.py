#!/usr/bin/env python3
"""
递归扫描目录下所有 PDF，按“序号标题”提取函数，轻量级过滤。
目录：E:\database\structure_functions\OceanBase Database-V4.3.5
"""
import os
import re
import fitz
import json
from typing import List, Dict

ROOT_DIR = r"E:\database\structure_functions\OceanBase Database-V4.3.5"
OUT_FILE = os.path.join(ROOT_DIR, "functions.json")

# 仅排除明显章节词
NON_FUNC_MARKERS = {"chapter", "section", "overview", "usage", "figure", "diagram"}

def is_valid_function(name: str, description: str) -> bool:
    if not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]+', name):
        return False
    if any(marker in description.lower() for marker in NON_FUNC_MARKERS):
        return False
    return True

def extract_from_pdf(pdf_path: str) -> List[Dict[str, str]]:
    results = []
    try:
        doc = fitz.open(pdf_path)
    except Exception as e:
        print(f"[WARN] 无法打开 {pdf_path}: {e}")
        return results

    for page in doc:
        text = page.get_text("text")
        # 以 10.2 insert 这类“数字+空格+单词”为锚点
        chunks = re.split(r'(?=^\s*\d+(?:\.\d+)*\s+\w+)', text, flags=re.MULTILINE)
        for chunk in chunks[1:]:
            m = re.match(r'^\s*(?P<num>\d+(?:\.\d+)*)\s+(?P<name>\w+)\s*\n(?P<rest>.*)', chunk, re.S)
            if not m:
                continue
            name = m.group("name")
            rest = m.group("rest")

            # 描述：到下一同类标题或空行截止
            desc_match = re.search(r'(?P<desc>.*?)(?=^\s*\d+(?:\.\d+)*\s+\w+|^\s*$)', rest, re.S)
            description = desc_match.group("desc").strip() if desc_match else ""

            if not is_valid_function(name, description):
                continue

            # 示例：简单截取第一个代码块（可按需再细化）
            example_match = re.search(r'(?P<example>`{3}.*?`{3}|client\.\w+\(.*?\);|INSERT\s+.*?\;)', rest, re.S)
            example = example_match.group("example").strip() if example_match else ""

            tree = f"({m.group('num')} {name})"
            results.append({
                "type": "function",
                "keyword": name,
                "tree": tree,
                "description": description,
                "detail": f"[DESCRIPTION]: {description}<sep>[DEMO]: {example}",
                "example": [example] if example else [],
                "link": [f"https://open.oceanbase.com/search?keyword={name}"],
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
                print(f"[INFO] 处理 {pdf_path}")
                all_funcs.extend(extract_from_pdf(pdf_path))
    return all_funcs

if __name__ == "__main__":
    functions = scan_directory(ROOT_DIR)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(functions, f, ensure_ascii=False, indent=2)
    print(f"✅ 完成！共提取 {len(functions)} 条函数记录 -> {OUT_FILE}")