#!/usr/bin/env python3
"""生成一份用于测试的示例 PDF（5 页文字 + 1 页图形），保存到 output/sample.pdf。

用法:
    python scripts/make_sample_pdf.py
"""
import sys
from pathlib import Path

try:
    import pymupdf as fitz
except ImportError:
    import fitz

OUT = Path(__file__).resolve().parent.parent / "output" / "sample.pdf"


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for i in range(5):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), f"Test Page {i+1} - 中文测试页 {i+1}", fontsize=20, fontname="china-s")
        for j in range(30):
            page.insert_text(
                (72, 140 + j * 20),
                f"第 {i+1} 页 第 {j+1} 行 无衬线中文示例文字 ABCDEFG abcdefg 0123456789",
                fontsize=11,
                fontname="china-s",
            )
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 100), "Page 6 - with gray box", fontsize=16)
    page.draw_rect(fitz.Rect(100, 150, 350, 350), color=(0, 0, 0), fill=(0.85, 0.85, 0.85))
    page.insert_text((72, 500), "A photo-like area", fontsize=14)
    doc.save(OUT)
    print(f"wrote {OUT} ({doc.page_count} pages)")
    doc.close()


if __name__ == "__main__":
    main()