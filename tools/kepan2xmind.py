#!/usr/bin/env python3
"""科判（学院表格式科判）→ XMind 思维导图。

支持的输入：
  * 手机拍的照片、扫描图（jpg / png / bmp / tif / webp …），一页一张，可以一次给多张或给一个文件夹；
  * PDF：带文字层的电子版直接取字（最准）；扫描版 PDF 逐页转成图片再识别。
识别用离线 OCR（RapidOCR / PaddleOCR 模型），不联网。

用法:
    python3 tools/kepan2xmind.py 照片1.jpg 照片2.jpg ... -o 输出.xmind
    python3 tools/kepan2xmind.py 某论科判.pdf -o 输出.xmind [--verses note|topic|none] [--title 书名]
不带参数运行（或双击 exe）会打开图形界面。

输出：.xmind，以及同名的「…-核对.txt」，列出「分N」与实际子科判数不符、序号不连续等可能识别错的地方；
这些科判在导图里也会插一面红旗、加「待核对」标签。
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pdf2kepan as pk  # noqa: E402
from xmind_writer import write_xmind  # noqa: E402

_cn2int = pk.cn2int


def _safe_cn2int(s):
    """OCR 可能把序号认成「三二」这类不成数的，别让整个转换出错：取不到就当 0，自检会标出来。"""
    try:
        return _cn2int(s)
    except (KeyError, ValueError, IndexError):
        return 0


pk.cn2int = _safe_cn2int

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".heic"}

# 两个都是层级字、OCR 容易互认的：按上下级关系判断
AMBIG = {"己": "巳", "巳": "己", "戊": "戌", "戌": "戊", "甲": "申", "申": "甲"}


def natural_key(p):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", os.path.basename(p))]


def expand_inputs(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            fs = [os.path.join(p, f) for f in os.listdir(p)
                  if os.path.splitext(f)[1].lower() in IMG_EXT | {".pdf"}]
            out += sorted(fs, key=natural_key)
        else:
            out.append(p)
    return out


def pdf_has_text(path):
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        n = min(3, len(pdf.pages))
        return sum(len(pdf.pages[i].chars) for i in range(n)) > 50 * n


def pdf_pages_as_images(path, dpi=250):
    import numpy as np
    import pypdfium2 as pdfium
    import cv2
    pdf = pdfium.PdfDocument(path)
    for i in range(len(pdf)):
        im = pdf[i].render(scale=dpi / 72).to_pil().convert("RGB")
        yield cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------- 识别结果的层级字纠正

def fix_ambiguous_levels(t, warnings):
    """格子之间的上下级由几何关系决定；子格的层级字应比父格深一层。己/巳、戊/戌、甲/申认反了就换回来。"""
    TOL = pk.TOL
    cells = [c for c in t["cells"] if c.get("ct")]

    def labels(c):
        return [pk.parse_label(p) for p in pk.split_labels(c["text"])]

    def parent(c):
        best = None
        for a in cells:
            if a is c:
                continue
            if abs(a["x1"] - c["x0"]) < TOL and a["top"] <= c["top"] + TOL and a["bottom"] >= c["bottom"] - TOL:
                if best is None or a["x0"] > best["x0"]:
                    best = a
        return best

    for c in sorted(cells, key=lambda c: (c["x0"], c["top"])):
        labs = labels(c)
        if not labs or not labs[0]:
            continue
        p = parent(c)
        want = None
        if p is not None:
            pl = [x for x in labels(p) if x]
            if pl:
                want = pl[-1]["depth"] + 1
        else:
            kids = [k for k in cells if k is not c and abs(c["x1"] - k["x0"]) < TOL
                    and c["top"] - TOL <= k["top"] and k["bottom"] <= c["bottom"] + TOL]
            kd = [labels(k)[0]["depth"] for k in kids if labels(k) and labels(k)[0]]
            if kd:
                want = min(kd) - len(labs)
        if want is None:
            continue
        lv = labs[0]["level"]
        alt = AMBIG.get(lv)
        if labs[0]["depth"] != want and alt and pk.LEVELS.index(alt) + 1 == want:
            i = c["text"].find(lv)
            c["text"] = c["text"][:i] + alt + c["text"][i + 1:]
            c["ct"] = pk.clean(c["text"])
            warnings.append(f"{t['id']}（第{t['page']}页）：按上下级把「{lv}」改成「{alt}」：{c['ct'][:16]}")


# ---------------------------------------------------------------- 组装

def assemble(tables, meta_lines, source, warnings, book_id="book"):
    tables.sort(key=lambda t: (pk.table_sort_key(t["id"]), t["page"]))
    root = {"level": None, "name": "ROOT", "children": [], "verses": [], "refs": [],
            "src": {"table": "", "page": 0}}
    for t in tables:
        pk.TOL = t.get("tol", 2.0)
        tops = pk.table_to_tree(t, warnings)
        pk.TOL = 2.0
        for top in tops:
            tgt = pk.find_target(root, top, t["id"], warnings)
            if tgt is None:
                if root["children"] and top["level"]:
                    warnings.append(f"{t['id']}：根科判「{top['raw']}」在已有科判中找不到，放在最外层")
                root["children"].append(top)
            else:
                pk.merge_into(tgt, top, warnings)
    pk.strip_private(root)
    pk.assign_ids(root)
    checks = pk.validate(root)
    return {"id": book_id, "meta": pk.parse_meta(meta_lines), "source": source,
            "tables": [{"id": t["id"], "title": t["title"], "page": t["page"]} for t in tables],
            "stats": pk.stats(root), "warnings": warnings, "checks": checks, "tree": root["children"]}


def flag_nodes(tree_json):
    """把自检有问题的科判找出来：{id(node): [原因…]}，导图里插红旗。"""
    flagged = {}

    def walk(n):
        kids = n.get("children", [])
        why = []
        if n.get("divisions") and n["divisions"] != len(kids):
            why.append(f"写「分{n['divisions']}」，识别出 {len(kids)} 个子科判")
        nums = [c["num"] for c in kids if c.get("level")]
        if nums and nums != list(range(1, len(nums) + 1)):
            why.append(f"子科判序号 {nums} 不连续")
        if len({c['level'] for c in kids if c.get('level')}) > 1:
            why.append("子科判层级字不一致")
        if why:
            flagged[id(n)] = why
        for c in kids:
            walk(c)
    for n in tree_json["tree"]:
        walk(n)
    return flagged


def convert(inputs, out_path, verses="note", title=None, log=print):
    inputs = expand_inputs(inputs)
    if not inputs:
        raise SystemExit("没有找到图片或 PDF")
    warnings, tables, meta_lines = [], [], []
    pdfs = [p for p in inputs if p.lower().endswith(".pdf")]
    if len(inputs) == 1 and pdfs and pdf_has_text(pdfs[0]):
        log("PDF 带文字层，直接取字（不用 OCR）……")
        data = pk.convert(pdfs[0], progress=lambda k, n: log(f"  第 {k}/{n} 页"))
    else:
        import kepan_ocr
        pno = 0
        ocr_tol = 12  # 图片坐标是像素，格子边对齐的容差放宽
        for p in inputs:
            if p.lower().endswith(".pdf"):
                if pdf_has_text(p):
                    log(f"{os.path.basename(p)}：带文字层，直接取字")
                    for i, page in enumerate(pk.pdfplumber.open(p).pages):
                        pno += 1
                        ti, hdr = pk.parse_page(page, pno, warnings)
                        tables += ti
                        if pno == 1:
                            meta_lines = hdr
                    continue
                imgs = pdf_pages_as_images(p)
            else:
                imgs = [kepan_ocr.load_image(p)]
            for img in imgs:
                pno += 1
                log(f"识别第 {pno} 页（{os.path.basename(p)}）……")
                ti, hdr = kepan_ocr.parse_image(img, pno, warnings, log=log)
                for t in ti:
                    t["tol"] = ocr_tol
                    pk.TOL = ocr_tol
                    fix_ambiguous_levels(t, warnings)
                    pk.TOL = 2.0
                tables += ti
                if pno == 1 or not meta_lines:
                    meta_lines = hdr
        data = assemble(tables, meta_lines, {"files": [os.path.basename(p) for p in inputs]}, warnings)

    if not title:
        title = data["meta"].get("title") or os.path.splitext(os.path.basename(inputs[0]))[0]
        title = re.sub(r"\s*(颂词|偈颂|讲记|科判|\s)+$", "", title) or title
    flagged = flag_nodes(data)
    write_xmind(data, out_path, title=title, verses=verses, flagged=flagged)

    report = os.path.splitext(out_path)[0] + "-核对.txt"
    with open(report, "w", encoding="utf-8") as f:
        st = data["stats"]
        f.write(f"{title}\n共 {st['nodes']} 个科判，{st['verseCells']} 格颂词。\n\n")
        f.write(f"需要核对（导图里插了红旗）：{len(data['checks'])} 处\n")
        for c in data["checks"]:
            f.write(f"  ✗ {c}\n")
        f.write(f"\n转换提示：{len(data['warnings'])} 条\n")
        for w in data["warnings"]:
            f.write(f"  · {w}\n")
    log(f"完成：{st['nodes']} 个科判，{len(data['checks'])} 处需要核对")
    log(f"  导图：{out_path}")
    log(f"  核对清单：{report}")
    return data, report


# ---------------------------------------------------------------- 图形界面

def gui():
    import threading
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    root = tk.Tk()
    root.title("科判转 XMind")
    root.geometry("640x480")
    files = []
    out_dir = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "Desktop", "科判XMind"))
    vmode = tk.StringVar(value="note")

    top = tk.Frame(root)
    top.pack(fill="x", padx=10, pady=8)
    lbl = tk.Label(top, text="还没选文件", anchor="w", justify="left")

    def pick_files():
        fs = filedialog.askopenfilenames(title="选科判照片或 PDF（可多选，按文件名顺序当页序）",
                                         filetypes=[("图片或PDF", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp *.pdf"),
                                                    ("所有文件", "*.*")])
        if fs:
            files[:] = sorted(fs, key=natural_key)
            lbl.config(text=f"已选 {len(files)} 个文件：" + "、".join(os.path.basename(f) for f in files[:4])
                       + ("……" if len(files) > 4 else ""))

    def pick_dir():
        d = filedialog.askdirectory(title="选一个放着一页页照片的文件夹")
        if d:
            files[:] = [d]
            lbl.config(text=f"文件夹：{d}")

    tk.Button(top, text="选照片 / PDF…", command=pick_files).pack(side="left")
    tk.Button(top, text="选文件夹…", command=pick_dir).pack(side="left", padx=6)
    lbl.pack(fill="x", padx=10)

    opt = tk.Frame(root)
    opt.pack(fill="x", padx=10, pady=4)
    tk.Label(opt, text="颂词：").pack(side="left")
    for v, t in (("note", "放备注里"), ("topic", "挂在科判下面"), ("none", "不要")):
        tk.Radiobutton(opt, text=t, variable=vmode, value=v).pack(side="left")
    od = tk.Frame(root)
    od.pack(fill="x", padx=10)
    tk.Label(od, text="结果存到：").pack(side="left")
    tk.Entry(od, textvariable=out_dir).pack(side="left", fill="x", expand=True)
    tk.Button(od, text="更改…", command=lambda: out_dir.set(filedialog.askdirectory() or out_dir.get())).pack(side="left")

    logbox = scrolledtext.ScrolledText(root, height=14)
    btns = tk.Frame(root)
    btns.pack(fill="x", padx=10, pady=6)
    logbox.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def log(s):
        root.after(0, lambda: (logbox.insert("end", s + "\n"), logbox.see("end")))

    def run():
        if not files:
            messagebox.showinfo("科判转 XMind", "先选照片或 PDF")
            return
        os.makedirs(out_dir.get(), exist_ok=True)
        base = os.path.splitext(os.path.basename(files[0].rstrip("/\\")))[0]
        out = os.path.join(out_dir.get(), base + ".xmind")
        go.config(state="disabled")

        def work():
            try:
                convert(list(files), out, verses=vmode.get(), log=log)
            except Exception as e:  # noqa: BLE001
                log(f"出错了：{e}")
            finally:
                root.after(0, lambda: go.config(state="normal"))
        threading.Thread(target=work, daemon=True).start()

    def open_dir():
        d = out_dir.get()
        os.makedirs(d, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(d)  # noqa: S606
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", d])

    go = tk.Button(btns, text="开始转换", command=run, width=14)
    go.pack(side="left")
    tk.Button(btns, text="打开结果文件夹", command=open_dir).pack(side="left", padx=6)
    log("照片尽量拍正、拍全表格四边，光线均匀；一页一张，文件名按页码排（如 01.jpg、02.jpg）。")
    root.mainloop()


def main():
    if len(sys.argv) == 1:
        return gui()
    ap = argparse.ArgumentParser(description="科判照片 / 扫描件 / PDF → XMind")
    ap.add_argument("inputs", nargs="+", help="图片、PDF 或文件夹")
    ap.add_argument("-o", "--out", required=True, help="输出 .xmind 路径")
    ap.add_argument("--verses", default="note", choices=["note", "topic", "none"])
    ap.add_argument("--title")
    a = ap.parse_args()
    convert(a.inputs, a.out, a.verses, a.title)


if __name__ == "__main__":
    main()
