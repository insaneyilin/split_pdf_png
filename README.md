# split_pdf_png

把 PDF 每一页导出为图像（PNG / JPEG），带本地网页 UI：上传、调压缩参数、实时预览清晰度与体积、一键导出 `page_0001.jpg` / `page_0001.png`。

单文件工具，无框架依赖，仅监听 `127.0.0.1`。

## 功能

- 网页上传 PDF（拖拽或点选），或启动时 `--pdf 路径` 预载
- 三栏布局：左侧操作面板 · 中间可滚动缩略图栏 · 右侧大图质量对比预览
- 压缩参数实时调整：缩放、色彩模式（彩色/灰度/黑白）、调色板量化、格式（PNG/JPEG）、JPEG 质量
- 实时显示单页体积、估算全部页总大小
- 一键导出全部页面，后台线程渲染 + 进度轮询，命名 `page_0001.png` 可配前缀/起始号/补零位数

## 快速开始

需要 Python 3.9+，首次运行创建虚拟环境并安装依赖：

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
```

启动（自动打开浏览器）：

```bash
./venv/bin/python split_pdf_png.py
# 可选：
./venv/bin/python split_pdf_png.py 文档.pdf     # 启动并预载 PDF
./venv/bin/python split_pdf_png.py --no-browser  # 不自动开浏览器
./venv/bin/python split_pdf_png.py --port 8765   # 指定端口
```

没有测试 PDF？先生成一份示例：

```bash
./venv/bin/python scripts/make_sample_pdf.py   # 生成 output/sample.pdf
```

## 使用

网页里按「1 上传 → 2 调选项 → 3 导出」操作：

1. 上传或拖拽 PDF，中间栏自动生成全部页面缩略图，可滚动，点击任意页观看大图
2. 左侧调压缩选项，右侧实时对比参考图（2x 彩色 PNG）与当前设置的清晰度、体积、估算总大小
3. 「导出」区填输出目录（服务器上的绝对路径；默认启动目录下的 `png_out/`），点「一键导出全部页面」
4. 导出过程有进度条，完成后列出文件名与单文件大小

## 默认配置

缩放 `0.5x` · 彩色 · 不量化 · JPEG 质量 `80` · 黑白抖动勾选

## 压缩选项

| 选项 | 说明 |
|---|---|
| 缩放 | 0.5x–4x（约 36–288 DPI），清晰度主旋钮，体积按面积平方增长 |
| 色彩模式 | 彩色 / 灰度 / 黑白（1-bit 可抖动） |
| 调色板量化 | 16/32/64 色索引 PNG，文字页体积可再降 30–70% |
| 格式 | PNG（无损）或 JPEG（有损，质量 50–95） |
| 命名 | 前缀 + 起始号 + 补零位数可配，默认 `page_0001.png` |

## 体积参考（实测，A4 文字页）

| 设置 | 单页大小 |
|---|---|
| 2x 彩色 PNG | ~1.3 MB |
| 2x 灰度 PNG | ~0.7 MB |
| 2x 灰度 32 色 | ~0.5 MB |
| 1.5x 彩色 JPEG q80 | ~0.15 MB |
| 0.5x 彩色 JPEG q80（默认） | ~10 KB |
| 1.5x 黑白 1-bit PNG | ~31 KB |

## 项目结构

```
split_pdf/
├── split_pdf_png.py           # 主程序：HTTP 服务 + 内嵌网页 + 渲染逻辑（单文件）
├── split_pdf.py               # 早期脚本：PDF 平均分片（保留参考，与主程序无关）
├── requirements.txt           # 依赖：pymupdf, pillow
├── scripts/
│   └── make_sample_pdf.py     # 生成测试用示例 PDF
├── output/                    # 测试 PDF（gitignore，不入库）
├── png_out/                   # 默认导出目录（gitignore，不入库）
└── venv/                      # 虚拟环境（gitignore，不入库）
```

## 技术说明

- 渲染：PyMuPDF（pymupdf）光栅化，Pillow 做灰度/二值/量化/编码
- 服务：Python 标准库 `http.server.ThreadingHTTPServer`，仅监听 127.0.0.1 随机端口，Ctrl+C 退出
- 并发：批量导出放后台线程，逐页渲染逐页写盘，`/api/progress` 轮询进度
- API：`/api/upload`（上传）、`/api/render`（预览）、`/api/thumbs`（缩略图，生成后缓存）、`/api/export` + `/api/progress`（导出）

