#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
split_pdf_png.py — 把 PDF 每一页导出为 PNG（本地网页 UI）

用法:
    python split_pdf_png.py                 # 启动服务并自动打开浏览器
    python split_pdf_png.py report.pdf      # 启动后直接预载该 PDF
    python split_pdf_png.py --port 8765     # 指定端口
    python split_pdf_png.py --no-browser    # 不自动打开浏览器

设计:
    - 单文件脚本: 内置 HTTP 服务(仅 127.0.0.1) + 网页 UI + 渲染逻辑
    - PyMuPDF 光栅化, Pillow 做灰度/二值/调色板量化/编码
    - 网页里上传 PDF → 调缩放/色彩/量化/格式 → 实时预览清晰度与体积 → 一键导出
    - 导出命名: page_0001.png, page_0002.png ... (前缀/起始/补零位数可配)
"""
import argparse
import base64
import io
import json
import re
import sys
import tempfile
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 推荐入口
except ImportError:  # pragma: no cover
    import fitz  # 旧版本兼容
from PIL import Image

# --------------------------------------------------------------------------
# 全局状态
# --------------------------------------------------------------------------
RENDER_LOCK = threading.Lock()          # PyMuPDF 渲染不是线程安全的, 全局串行
UPLOAD_DIR = Path(tempfile.gettempdir()) / "split_pdf_png_uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

docs = {}    # id -> {"path": Path, "name": str, "pages": int}
jobs = {}    # job_id -> dict(状态)
state = {}   # 最近一次上传的 id, 用于页面刷新后恢复

# --------------------------------------------------------------------------
# 渲染核心
# --------------------------------------------------------------------------

def open_pdf_count(path: Path) -> int:
    with RENDER_LOCK:
        doc = fitz.open(path)
        try:
            return doc.page_count
        finally:
            doc.close()


def render_page(path: Path, page_no: int, zoom: float = 0.5,
                mode: str = "color", colors: int = 0,
                fmt: str = "jpeg", quality: int = 80,
                bw_dither: bool = True) -> bytes:
    """渲染单页为 PNG/JPEG 字节。mode: color | gray | bw; colors: 0=不量化, 16/32/64..."""
    with RENDER_LOCK:
        doc = fitz.open(path)
        try:
            page = doc[page_no]
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        finally:
            doc.close()

    if mode == "gray":
        img = img.convert("L")
    elif mode == "bw":
        img = img.convert("L").convert(
            "1", dither=Image.Dither.FLOYDSTEINBERG if bw_dither else Image.Dither.NONE
        )

    if mode in ("color", "gray") and colors > 0:
        img = img.quantize(colors=colors, dither=Image.Dither.FLOYDSTEINBERG)

    out = io.BytesIO()
    if fmt == "jpeg":
        img.convert("RGB").save(out, "JPEG", quality=quality, optimize=True)
    else:
        img.save(out, "PNG", optimize=True)
    return out.getvalue()


def suffix_for(fmt: str) -> str:
    return ".jpg" if fmt == "jpeg" else ".png"


def build_thumbs(path: Path, pages: int, width: int = 132) -> list:
    """生成所有页的小尺寸 JPEG 缩略图 (data URL 列表), 供侧边栏导航用."""
    with RENDER_LOCK:
        doc = fitz.open(path)
        try:
            thumbs = []
            for i in range(pages):
                page = doc[i]
                zoom = width / page.rect.width
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                out = io.BytesIO()
                img.save(out, "JPEG", quality=72, optimize=True)
                b64 = base64.b64encode(out.getvalue()).decode()
                thumbs.append({"page": i + 1, "data": "data:image/jpeg;base64," + b64})
            return thumbs
        finally:
            doc.close()


# --------------------------------------------------------------------------
# 导出任务(后台线程)
# --------------------------------------------------------------------------

def export_job(job_id: str, pid: str, outdir: Path, options: dict):
    info = docs.get(pid)
    j = jobs[job_id]
    try:
        if info is None:
            raise RuntimeError("PDF 已过期, 请重新上传")
        outdir.mkdir(parents=True, exist_ok=True)
        pages = info["pages"]
        prefix = options.get("prefix", "page_")
        start = int(options.get("start", 1))
        pad = int(options.get("pad", max(4, len(str(pages)))))
        fmt = options.get("fmt", "png")
        ext = suffix_for(fmt)

        total_bytes = 0
        files = []
        for i in range(pages):
            if j["cancel"]:
                j["error"] = "已取消"
                j["done_all"] = True
                return
            data = render_page(
                info["path"], i,
                zoom=float(options.get("zoom", 2.0)),
                mode=options.get("mode", "color"),
                colors=int(options.get("colors", 0)),
                fmt=fmt,
                quality=int(options.get("quality", 85)),
                bw_dither=bool(options.get("bw_dither", True)),
            )
            name = f"{prefix}{start + i:0{pad}d}{ext}"
            (outdir / name).write_bytes(data)
            total_bytes += len(data)
            files.append({"name": name, "bytes": len(data)})
            j["done"] = i + 1
            j["current"] = name
        j["total_bytes"] = total_bytes
        j["outdir"] = str(outdir)
        j["files"] = files
        j["error"] = None
    except Exception as e:  # noqa: BLE001
        j["error"] = repr(e)
    finally:
        j["done_all"] = True


# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------

HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PDF 拆页转 PNG</title>
<style>
  :root { --bg:#0f1115; --panel:#171a21; --panel2:#1e232d; --line:#2b3240;
          --txt:#e8ecf2; --sub:#9aa5b4; --acc:#4f8cff; --ok:#34c759; --err:#ff5f57; }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
         background:var(--bg); color:var(--txt); }
  header { padding:18px 24px; border-bottom:1px solid var(--line); display:flex; align-items:baseline; gap:14px; flex-wrap:wrap; }
  header h1 { font-size:18px; margin:0; }
  header .sub { color:var(--sub); font-size:12.5px; }
  main { display:grid; grid-template-columns:330px 170px 1fr; gap:16px; padding:18px 24px; }
  @media (max-width:1180px){ main{grid-template-columns:330px 1fr;} #thumbPanel{grid-row:2; grid-column:1/-1;} }
  @media (max-width:760px){ main{grid-template-columns:1fr;} }
  .panel { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:16px; }
  .panel h2 { font-size:14px; margin:0 0 12px; color:var(--sub); font-weight:600; }
  label { display:block; font-size:12.5px; color:var(--sub); margin:12px 0 4px; }
  input[type=text], input[type=number], select {
    width:100%; background:var(--panel2); color:var(--txt); border:1px solid var(--line);
    border-radius:8px; padding:8px 10px; font-size:13px; }
  input[type=range] { width:100%; accent-color:var(--acc); }
  .row { display:flex; gap:8px; align-items:center; }
  .row > * { flex:1; }
  button { background:var(--acc); color:#fff; border:none; border-radius:8px; padding:9px 14px;
           font-size:13.5px; cursor:pointer; }
  button:disabled { opacity:.45; cursor:not-allowed; }
  button.ghost { background:var(--panel2); color:var(--txt); border:1px solid var(--line); }
  #drop { border:2px dashed var(--line); border-radius:12px; padding:26px; text-align:center;
          color:var(--sub); cursor:pointer; transition:.15s; }
  #drop.hover, #drop:hover { border-color:var(--acc); color:var(--txt); }
  #pdfinfo { margin-top:10px; font-size:12.5px; color:var(--sub); }
  #thumbPanel { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 12px;
                display:flex; flex-direction:column; min-height:0; max-height:calc(100vh - 40px); }
  #thumbPanel h2 { flex:0 0 auto; }
  #thumbs { overflow-y:auto; flex:1 1 auto; min-height:0; display:flex; flex-direction:column; gap:8px; padding-right:4px; }
  #thumbs .thumb { cursor:pointer; border:2px solid var(--line); border-radius:8px; overflow:hidden;
                   background:var(--panel2); transition:border-color .12s; flex:0 0 auto; }
  #thumbs .thumb:hover { border-color:var(--sub); }
  #thumbs .thumb.active { border-color:var(--acc); }
  #thumbs .thumb img { width:100%; display:block; background:#fff; }
  #thumbs .thumb span { display:block; text-align:center; font-size:11px; color:var(--sub); padding:2px 0 3px; }
  .meter { height:6px; background:var(--panel2); border-radius:3px; overflow:hidden; margin-top:8px; }
  .meter > i { display:block; height:100%; width:0; background:var(--acc); transition:width .2s; }
  #preview { display:grid; grid-template-columns:1fr 1fr; gap:14px; min-height:200px; }
  @media (max-width:1200px){ #preview{grid-template-columns:1fr;} }
  .shot { background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:12px; }
  .shot .cap { display:flex; justify-content:space-between; font-size:12px; color:var(--sub); margin-bottom:8px; }
  .shot .cap b { color:var(--txt); font-weight:600; }
  .shot img { width:100%; background:#fff; border-radius:6px; border:1px solid var(--line); }
  .badge-ok { color:var(--ok); } .badge-err { color:var(--err); }
  #progressWrap { margin-top:12px; }
  #result { margin-top:10px; font-size:12.5px; color:var(--sub); max-height:180px; overflow:auto; }
  #result span { display:inline-block; margin:2px 6px 2px 0; }
  .nav { display:flex; gap:8px; align-items:center; margin-top:10px; }
  .nav input[type=number]{ width:90px; }
  .hint { font-size:11.5px; color:var(--sub); margin-top:6px; }
  #est { font-size:12px; color:var(--sub); margin-top:8px; }
  #errbar { display:none; background:rgba(255,95,87,.12); border:1px solid var(--err); color:var(--err);
            border-radius:8px; padding:8px 12px; margin-top:10px; font-size:12.5px; }
</style>
</head>
<body>
<header>
  <h1>PDF 拆页转 PNG</h1>
  <span class="sub" id="hd-info">未上传 PDF</span>
</header>
<main>
  <div>
    <div class="panel">
      <h2>1 · 上传 PDF</h2>
      <div id="drop">拖拽 PDF 到此处，或点击选择文件</div>
      <input type="file" id="file" accept=".pdf,application/pdf" hidden>
      <div id="pdfinfo"></div>
      <div class="nav">
        <label for="pageNo" style="margin:0; flex:0 0 auto">页码</label>
        <input type="number" id="pageNo" min="1" value="1" style="flex:1">
        <button class="ghost" id="btnJump" disabled>跳转</button>
      </div>
    </div>

    <div class="panel">
      <h2>2 · 输出选项</h2>
      <label for="zoom">缩放（清晰度）<span id="zoomVal">0.5x</span></label>
      <input type="range" id="zoom" min="0.5" max="4" step="0.25" value="0.5">
      <div class="row">
        <div style="flex:2">
          <label for="mode">色彩模式</label>
          <select id="mode">
            <option value="color">彩色</option>
            <option value="gray">灰度</option>
            <option value="bw">黑白（1-bit）</option>
          </select>
        </div>
        <div style="flex:2">
          <label for="colors">调色板量化</label>
          <select id="colors">
            <option value="0" selected>不量化</option>
            <option value="16">16 色</option>
            <option value="32">32 色</option>
            <option value="64">64 色</option>
          </select>
        </div>
      </div>
      <div class="row">
        <div style="flex:2">
          <label for="fmt">格式</label>
          <select id="fmt">
            <option value="png">PNG</option>
            <option value="jpeg" selected>JPEG</option>
          </select>
        </div>
        <div style="flex:2">
          <label for="quality">JPEG 质量 <span id="qualityVal">80</span></label>
          <input type="range" id="quality" min="50" max="95" step="1" value="80">
        </div>
      </div>
      <div class="row" style="margin-top:8px">
        <label style="margin:0; flex:1; display:flex; align-items:center; gap:6px">
          <input type="checkbox" id="bwDither" checked> 黑白抖动（抗锯齿）
        </label>
      </div>
      <div id="est"></div>
    </div>

    <div class="panel">
      <h2>3 · 导出</h2>
      <label for="outdir">输出目录（服务器上的绝对路径）</label>
      <input type="text" id="outdir" placeholder="/Users/you/xxx/png">
      <div class="row" style="margin-top:10px">
        <div>
          <label for="prefix">前缀</label>
          <input type="text" id="prefix" value="page_">
        </div>
        <div>
          <label for="start">起始号</label>
          <input type="number" id="start" value="1" min="0">
        </div>
        <div>
          <label for="pad">补零位数</label>
          <input type="number" id="pad" value="4" min="1" max="6">
        </div>
      </div>
      <button id="btnExport" style="width:100%; margin-top:14px" disabled>一键导出全部页面</button>
      <div id="progressWrap">
        <div class="meter"><i id="progressBar"></i></div>
        <div id="progressText" class="hint"></div>
      </div>
      <div id="result"></div>
    </div>
    <div id="errbar"></div>
  </div>

  <div class="panel" id="thumbPanel">
    <h2>页面缩略图</h2>
    <div id="thumbs"><div class="hint">上传 PDF 后自动生成</div></div>
  </div>

  <div class="panel">
    <h2>4 · 质量对比预览（左=参考 2x 彩色 PNG，右=当前设置）</h2>
    <div id="preview">
      <div class="shot">
        <div class="cap"><span>参考（2x 彩色 PNG）</span><b id="szRef">—</b></div>
        <img id="refImg" alt="参考预览">
      </div>
      <div class="shot">
        <div class="cap"><span>当前设置</span><b id="szCur">—</b></div>
        <img id="curImg" alt="当前预览">
      </div>
    </div>
  </div>
</main>

<script>
const $ = id => document.getElementById(id);
let pid = null, pages = 0, page = 1;
let renderTimer = null, timerRef = null;

async function postJSON(url, body) {
  const r = await fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  if (!r.ok) throw new Error((await r.text()) || r.status);
  return r.json();
}
function err(msg){ const b = $('errbar'); b.style.display='block'; b.textContent = '⚠ ' + msg; }

async function upload(file) {
  const r = await fetch('/api/upload', {
    method:'POST',
    headers:{'X-File-Name': btoa(unescape(encodeURIComponent(file.name)))},
    body: file
  });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

$('drop').onclick = () => $('file').click();
$('drop').ondragover = e => { e.preventDefault(); $('drop').classList.add('hover'); };
$('drop').ondragleave = () => $('drop').classList.remove('hover');
$('drop').ondrop = e => { e.preventDefault(); $('drop').classList.remove('hover'); handleFile(e.dataTransfer.files[0]); };
$('file').onchange = e => handleFile(e.target.files[0]);

async function handleFile(f) {
  if (!f) return;
  try {
    const info = await upload(f);
    pid = info.id; pages = info.pages; page = 1;
    $('pageNo').value = 1; $('pageNo').max = pages;
    $('btnJump').disabled = false;
    $('btnExport').disabled = false;
    $('drop').textContent = `已上传：${info.name}（${pages} 页）`;
    $('hd-info').textContent = `${info.name} · ${pages} 页`;
    $('pdfinfo').textContent = `${info.name} · ${pages} 页 · ${(info.size/1048576).toFixed(1)} MB`;
    if ($('outdir').value === '') $('outdir').value = info.default_outdir;
    loadThumbs();
    scheduleRender();
  } catch(e) { err('上传失败: ' + e); }
}

async function loadThumbs() {
  const box = $('thumbs');
  box.innerHTML = '<div class="hint">生成缩略图中…</div>';
  try {
    const d = await (await fetch('/api/thumbs?id=' + pid)).json();
    box.innerHTML = '';
    const frag = document.createDocumentFragment();
    d.thumbs.forEach(t => {
      const el = document.createElement('div');
      el.className = 'thumb' + (t.page === page ? ' active' : '');
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.src = t.data;
      img.alt = 'page ' + t.page;
      el.appendChild(img);
      const cap = document.createElement('span');
      cap.textContent = t.page;
      el.appendChild(cap);
      el.onclick = () => { page = t.page; $('pageNo').value = page; markActiveThumb(); scheduleRender(); };
      frag.appendChild(el);
    });
    box.appendChild(frag);
    markActiveThumb();
  } catch(e) { box.innerHTML = '<div class="hint">缩略图生成失败</div>'; }
}

function markActiveThumb() {
  [...$('thumbs').querySelectorAll('.thumb')].forEach(el => {
    el.classList.toggle('active', parseInt(el.querySelector('span').textContent, 10) === page);
  });
}

function scheduleRender() {
  if (pid === null) return;
  clearTimeout(renderTimer);
  renderTimer = setTimeout(renderAll, 180);
}
function scheduleRef() {
  if (pid === null) return;
  clearTimeout(timerRef);
  timerRef = setTimeout(renderAll, 180);
}

async function renderAll() {
  if (pid === null) return;
  const q = (extra={}) => {
    const p = new URLSearchParams({id: pid, page: String(page), ...extra});
    return p.toString();
  };
  const curParams = {
    zoom: $('zoom').value, mode: $('mode').value, colors: $('colors').value,
    fmt: $('fmt').value, quality: $('quality').value, bw_dither: $('bwDither').checked ? '1':'0'
  };
  try {
    const refPromise = fetch('/api/render?' + q({zoom:2, mode:'color', colors:'0', fmt:'png'})).then(r=>r.json());
    const curPromise = fetch('/api/render?' + q(curParams)).then(r=>r.json());
    const [ref, cur] = await Promise.all([refPromise, curPromise]);
    $('refImg').src = ref.data_url; $('szRef').textContent = fmtSize(ref.bytes);
    $('curImg').src = cur.data_url; $('szCur').textContent = fmtSize(cur.bytes) + ` · ${cur.w}×${cur.h}`;
    const per = cur.bytes;
    $('est').textContent = `当前设置单页 ${fmtSize(per)}，全部 ${pages} 页约 ${fmtSize(per * pages)}（按当前页线性估算）`;
  } catch(e) { err('预览失败: ' + e); }
}

function fmtSize(n) {
  if (n >= 1048576) return (n/1048576).toFixed(2) + ' MB';
  if (n >= 1024) return (n/1024).toFixed(0) + ' KB';
  return n + ' B';
}

['zoom','mode','colors','fmt','quality','bwDither','pageNo'].forEach(id => {
  $(id).addEventListener('input', () => {
    if (id === 'zoom') $('zoomVal').textContent = (+$('zoom').value).toFixed(2) + 'x';
    if (id === 'quality') $('qualityVal').textContent = $('quality').value;
    if (id === 'pageNo') { const v = parseInt($('pageNo').value); if (v>=1 && v<=pages) page = v; }
    scheduleRender();
    if (id === 'fmt' && $('fmt').value === 'jpeg') { $('colors').value='0'; scheduleRender(); }
  });
});

$('btnJump').onclick = () => {
  const v = parseInt($('pageNo').value, 10);
  if (v >= 1 && v <= pages) { page = v; markActiveThumb(); scheduleRender(); }
};

$('btnExport').onclick = async () => {
  const outdir = $('outdir').value.trim();
  if (!outdir) { err('请填写输出目录'); return; }
  $('btnExport').disabled = true;
  $('progressText').textContent = '准备中…';
  let job;
  try {
    job = await postJSON('/api/export', {
      id: pid, outdir,
      prefix: $('prefix').value || 'page_',
      start: parseInt($('start').value || '1'),
      pad: parseInt($('pad').value || '4'),
      zoom: $('zoom').value, mode: $('mode').value, colors: $('colors').value,
      fmt: $('fmt').value, quality: $('quality').value, bw_dither: $('bwDither').checked
    });
  } catch(e) { err('导出启动失败: ' + e); $('btnExport').disabled = false; return; }

  const poll = setInterval(async () => {
    try {
      const st = await (await fetch('/api/progress?job=' + job.job)).json();
      $('progressBar').style.width = (100 * st.done / st.total) + '%';
      $('progressText').textContent = `${st.done}/${st.total} · ${st.current || ''}`;
      if (st.done_all) {
        clearInterval(poll);
        if (st.error) { err('导出失败: ' + st.error); }
        else {
          $('progressText').textContent = `完成：${st.files.length} 个文件，共 ${fmtSize(st.total_bytes||0)}`;
          $('result').innerHTML = '导出到 <b>' + st.outdir + '</b>：<br>' +
            st.files.slice(0, 200).map(f => `<span>${f.name} (${fmtSize(f.bytes)})</span>`).join('');
        }
        $('btnExport').disabled = false;
      }
    } catch(e) { /* 服务重启等场景忽略 */ }
  }, 400);
};

// 页面加载后恢复上次上传的 PDF
(async () => {
  try {
    const r = await fetch('/api/state');
    if (r.ok) {
      const s = await r.json();
      if (s.id) { pid = s.id; pages = s.pages; $('pageNo').max = pages;
        $('btnJump').disabled = false; $('btnExport').disabled = false;
        $('hd-info').textContent = `${s.name} · ${s.pages} 页`;
        if ($('outdir').value === '') $('outdir').value = s.default_outdir;
        loadThumbs();
        scheduleRender();
      }
    }
  } catch(e) {}
})();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 精简日志
        if self.path.startswith("/api/render"):
            return
        sys.stderr.write("[%s] %s\n" % (self.address_string(), fmt % args))

    # ---- helpers ----
    def _send(self, code, body, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length", 0) or 0)
        return self.rfile.read(n) if n > 0 else b""

    def do_GET(self):
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        try:
            if path == "/" or path == "/index.html":
                body = HTML.encode("utf-8")
                self._send(200, body, "text/html; charset=utf-8")
            elif path == "/api/state":
                s = state.get("last")
                if s:
                    self._send(200, json.dumps(s).encode())
                else:
                    self._send(200, b"{}")
            elif path == "/api/render":
                self._render(qs)
            elif path == "/api/thumbs":
                self._thumbs(qs)
            elif path == "/api/progress":
                job = jobs.get(qs.get("job", [""])[0])
                if not job:
                    self._send(404, b'{"error":"no such job"}')
                else:
                    self._send(200, json.dumps({
                        "done": job["done"], "total": job["total"], "current": job["current"],
                        "done_all": job["done_all"], "error": job["error"],
                        "files": job.get("files") or [], "total_bytes": job.get("total_bytes") or 0,
                        "outdir": job.get("outdir") or "",
                    }).encode())
            else:
                self._send(404, b"not found")
        except Exception as e:  # noqa: BLE001
            self._send(500, json.dumps({"error": repr(e)}).encode())

    def do_POST(self):
        try:
            if self.path == "/api/upload":
                data = self._read_body()
                if not data:
                    self._send(400, b'{"error":"empty body"}')
                    return
                fid = uuid.uuid4().hex[:12]
                p = UPLOAD_DIR / f"{fid}.pdf"
                p.write_bytes(data)
                pages = open_pdf_count(p)
                name = self.headers.get("X-File-Name", "") or ""
                try:
                    name = base64.b64decode(name, validate=True).decode("utf-8")
                except Exception:  # noqa: BLE001
                    name = name.encode("latin-1", "ignore").decode("latin-1", "ignore") or "document.pdf"
                docs[fid] = {"path": p, "name": name, "pages": pages}
                default_out = str(Path.cwd() / "png_out")
                state["last"] = {"id": fid, "name": name, "pages": pages, "default_outdir": default_out}
                self._send(200, json.dumps({"id": fid, "name": name, "pages": pages,
                                            "size": len(data), "default_outdir": default_out}).encode())
            elif self.path == "/api/export":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                pid = body.get("id")
                info = docs.get(pid)
                if not info:
                    self._send(400, b'{"error":"pdf not found, please upload again"}')
                    return
                outdir = Path(body.get("outdir", "")).expanduser()
                if not str(outdir) or not outdir.is_absolute():
                    self._send(400, b'{"error":"outdir must be an absolute path"}')
                    return
                jid = uuid.uuid4().hex[:8]
                job = {"done": 0, "total": info["pages"], "current": "", "done_all": False,
                       "cancel": False, "error": None}
                jobs[jid] = job
                options = {
                    "zoom": float(body.get("zoom", 0.5)),
                    "mode": str(body.get("mode", "color")),
                    "colors": int(body.get("colors", 0)),
                    "fmt": str(body.get("fmt", "jpeg")),
                    "quality": int(body.get("quality", 80)),
                    "bw_dither": bool(body.get("bw_dither", True)),
                    "prefix": str(body.get("prefix", "page_")),
                    "start": int(body.get("start", 1)),
                    "pad": int(body.get("pad", 4)),
                }
                threading.Thread(target=export_job, args=(jid, pid, outdir, options), daemon=True).start()
                self._send(200, json.dumps({"job": jid}).encode())
            else:
                self._send(404, b"not found")
        except Exception as e:  # noqa: BLE001
            self._send(500, json.dumps({"error": repr(e)}).encode())

    def _thumbs(self, qs):
        pid = qs.get("id", [""])[0]
        info = docs.get(pid)
        if not info:
            self._send(404, b'{"error":"pdf not found"}')
            return
        if "thumbs" not in info:  # 首次生成后缓存, 避免每次请求都重建
            info["thumbs"] = build_thumbs(info["path"], info["pages"])
        self._send(200, json.dumps({"pages": info["pages"], "thumbs": info["thumbs"]}).encode())

    def _render(self, qs):
        pid = qs.get("id", [""])[0]
        info = docs.get(pid)
        if not info:
            self._send(404, b'{"error":"pdf not found"}')
            return
        page = max(0, min(info["pages"] - 1, int(qs.get("page", ["1"])[0]) - 1))
        zoom = max(0.25, float(qs.get("zoom", ["0.5"])[0]))
        mode = qs.get("mode", ["color"])[0]
        if mode not in ("color", "gray", "bw"):
            mode = "color"
        colors = max(0, int(qs.get("colors", ["0"])[0]))
        fmt = qs.get("fmt", ["jpeg"])[0]
        if fmt not in ("png", "jpeg"):
            fmt = "jpeg"
        quality = max(1, min(100, int(qs.get("quality", ["80"])[0])))
        bw_dither = qs.get("bw_dither", ["1"])[0] not in ("0", "false")
        data = render_page(info["path"], page, zoom, mode, colors, fmt, quality, bw_dither)
        mime = "image/jpeg" if fmt == "jpeg" else "image/png"
        data_url = "data:%s;base64,%s" % (mime, base64.b64encode(data).decode())
        # 尺寸信息
        with RENDER_LOCK:
            doc = fitz.open(info["path"])
            try:
                r = doc[page].rect
                w = int(r.width * zoom); h = int(r.height * zoom)
            finally:
                doc.close()
        self._send(200, json.dumps({"bytes": len(data), "data_url": data_url, "w": w, "h": h, "mime": mime}).encode())


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Split each PDF page into an image (local web UI)")
    ap.add_argument("pdf", nargs="?", help="optional: preload this PDF at startup")
    ap.add_argument("--port", type=int, default=0, help="port; 0 = auto pick a free port")
    ap.add_argument("--no-browser", action="store_true", help="do not auto-open a browser")
    args = ap.parse_args(argv)

    pdf_path = None
    if args.pdf:
        p = Path(args.pdf).expanduser()
        if not p.is_file():
            sys.exit(f"file not found: {p}")
        pdf_path = p

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}"

    # 预载 PDF：先复制到上传目录再登记，网页打开即见
    if pdf_path:
        data = pdf_path.read_bytes()
        fid = uuid.uuid4().hex[:12]
        dst = UPLOAD_DIR / f"{fid}.pdf"
        dst.write_bytes(data)
        pages = open_pdf_count(dst)
        docs[fid] = {"path": dst, "name": pdf_path.name, "pages": pages}
        default_out = str(Path.cwd() / "png_out")
        state["last"] = {"id": fid, "name": pdf_path.name, "pages": pages, "default_outdir": default_out}

    print(f"[split_pdf_png] server running at {url}")
    print("   Press Ctrl+C to quit.\n")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()