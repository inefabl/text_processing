#!/usr/bin/env python3
"""
只提取真正函数：数字章节 + 函数名(...) + 语义描述
目录：E:\database\structure_functions\OceanBase Database-V4.3.5
"""
import os
import re
import fitz
import json

ROOT_DIR = r"E:\database\structure_functions\OceanBase Database-V4.3.5"
OUT_FILE = os.path.join(ROOT_DIR, "functions.json")

# 精准锚点：数字章节号 + 函数名 + 左圆括号
FUNC_RE = re.compile(
    r'^\s*(?P<num>\d+(?:\.\d+)+)\s+'
    r'(?P<name>[A-Za-z][A-Za-z0-9_]{2,29})\s*\([^)]*\)',
    re.MULTILINE
)
FUNC_SEMANTIC = re.compile(r'\b(call|interface|API|method|function|操作)\b', re.I)

def extract_from_pdf(pdf_path: str):
    results = []
    try:
        doc = fitz.open(pdf_path)
    except Exception as e:
        print(f"[WARN] 无法打开 {pdf_path}: {e}")
        return results

    text = ""
    for page in doc:
        text += page.get_text("text") + "\n"
    doc.close()

    # 按函数锚点切分
    chunks = FUNC_RE.split(text)
    for i in range(1, len(chunks), 3):
        num   = chunks[i]
        name  = chunks[i+1]
        body  = chunks[i+2]

        # 描述：到下一个数字标题或文件尾
        desc_match = re.search(r'(?P<desc>.*?)(?=^\d+(?:\.\d+)+|\Z)', body, re.S)
        description = desc_match.group("desc").strip() if desc_match else ""

        if not FUNC_SEMANTIC.search(description):
            continue

        example_match = re.search(r'(?P<example>`{3}.*?`{3}|client\.\w+\(.*?\);|INSERT\s+.*?\;)', body, re.S)
        example = example_match.group("example").strip() if example_match else ""

        tree = f"({num} {name})"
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
    return results

def scan_directory(root_dir: str):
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
    print(f"✅ 完成！共提取 {len(functions)} 条真实函数记录 -> {OUT_FILE}")