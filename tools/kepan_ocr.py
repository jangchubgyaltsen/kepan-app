#!/usr/bin/env python3
"""把一页纸质科判的照片 / 扫描图识别成和 pdf2kepan.parse_page 相同的表格结构。

步骤：
  1. 找表格线（横线、竖线），照片先按表格外框做透视校正；
  2. 表格线围出的每块空白就是一个单元格（合并单元格自然是一整块）；
  3. 用离线 OCR（RapidOCR，PaddleOCR 模型）逐字识别，按字的中心落在哪个单元格分配；
  4. 单元格里的字按行从上到下、行内从左到右拼起来（竖排窄格就是一行一个字）。
之后交给 pdf2kepan.table_to_tree 等，按几何关系定上下级、合并分表。
"""
import re

import cv2
import numpy as np

from pdf2kepan import LEVELS, NUMS, TITLE_RE, clean

_ENGINE = None


def engine():
    global _ENGINE
    if _ENGINE is None:
        import logging
        from rapidocr import RapidOCR
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
        _ENGINE = RapidOCR()
        logging.getLogger("RapidOCR").setLevel(logging.ERROR)
    return _ENGINE


# ---------------------------------------------------------------- 读图、校正

def load_image(path):
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def normalize_size(img, long_side=3000):
    h, w = img.shape[:2]
    s = long_side / max(h, w)
    if 0.8 < s < 1.25:
        return img
    return cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def line_masks(gray):
    h, w = gray.shape
    binv = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 35, 12)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(w // 35, 20), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(h // 50, 20)))
    hor = cv2.morphologyEx(binv, cv2.MORPH_OPEN, hk)
    ver = cv2.morphologyEx(binv, cv2.MORPH_OPEN, vk)
    # 把断开一点的线接上
    hor = cv2.dilate(hor, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 3)))
    ver = cv2.dilate(ver, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 15)))
    return hor, ver


def order_quad(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], np.float32)


def deskew(img):
    """照片：找最大的表格外框，做透视校正，让表格线横平竖直。扫描件基本不动。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    hor, ver = line_masks(gray)
    grid = cv2.bitwise_or(hor, ver)
    cnts, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return img
    c = max(cnts, key=cv2.contourArea)
    H, W = gray.shape
    if cv2.contourArea(c) < 0.15 * H * W:
        return img
    hull = cv2.convexHull(c)
    hull_area = cv2.contourArea(hull)
    quad = None
    for eps in (0.01, 0.02, 0.03, 0.05):
        ap = cv2.approxPolyDP(hull, eps * cv2.arcLength(hull, True), True)
        if len(ap) == 4 and abs(cv2.contourArea(ap) / hull_area - 1) < 0.03:
            quad = order_quad(ap)
            break
    if quad is None:
        # 外框不是干净的四边形（比如表格下面几行窄一截）：只按最小外接矩形转正
        rect = cv2.minAreaRect(c)
        ang = rect[2] if rect[2] < 45 else rect[2] - 90
        if abs(ang) < 0.3:
            return img
        M = cv2.getRotationMatrix2D(rect[0], ang, 1.0)
        return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    tl, tr, br, bl = quad
    w = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    h = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    x0, y0 = float(quad[:, 0].min()), float(quad[:, 1].min())
    dst = np.array([[x0, y0], [x0 + w, y0], [x0 + w, y0 + h], [x0, y0 + h]], np.float32)
    if np.abs(dst - quad).max() < 3:
        return img
    M = cv2.getPerspectiveTransform(quad, dst)
    out_w, out_h = int(max(W, x0 + w + 20)), int(max(H, y0 + h + 20))
    return cv2.warpPerspective(img, M, (out_w, out_h), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))


# ---------------------------------------------------------------- 找单元格

def _cluster(vals, tol):
    vals = sorted(vals)
    groups = [[vals[0]]]
    for v in vals[1:]:
        if v - groups[-1][-1] <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    m = {}
    for g in groups:
        c = round(sum(g) / len(g), 1)
        for v in g:
            m[v] = c
    return m


def find_tables(gray):
    """返回 [{bbox, cells:[{x0,top,x1,bottom}]}]，坐标为像素。"""
    H, W = gray.shape
    hor, ver = line_masks(gray)
    grid = cv2.bitwise_or(hor, ver)
    n, lab, st, _ = cv2.connectedComponentsWithStats(grid, connectivity=8)
    tables = []
    for i in range(1, n):
        x, y, w, h, a = st[i]
        if w < W * 0.25 or h < H * 0.05:
            continue
        sub = (lab[y:y + h, x:x + w] == i).astype(np.uint8) * 255
        free = cv2.bitwise_not(sub)
        m, clab, cst, _ = cv2.connectedComponentsWithStats(free, connectivity=4)
        cells = []
        for j in range(1, m):
            cx, cy, cw, ch, ca = cst[j]
            if cx == 0 or cy == 0 or cx + cw >= w or cy + ch >= h:
                continue  # 表格外面
            if cw < 8 or ch < 8 or ca < 0.5 * cw * ch:
                continue
            cells.append([x + cx, y + cy, x + cx + cw, y + cy + ch])
        if len(cells) < 2:
            continue
        # 单元格之间隔着一条线：各向外扩半条线宽，再把相近的边对齐，好让左右、上下相邻的格子边坐标相等
        gaps = []
        for a_ in cells:
            for b in cells:
                if 0 < b[0] - a_[2] < 30 and min(a_[3], b[3]) - max(a_[1], b[1]) > 10:
                    gaps.append(b[0] - a_[2])
        g = (np.median(gaps) if gaps else 6) / 2
        cells = [[c[0] - g, c[1] - g, c[2] + g, c[3] + g] for c in cells]
        tol = max(4, g * 1.5)
        xs = _cluster([v for c in cells for v in (c[0], c[2])], tol)
        ys = _cluster([v for c in cells for v in (c[1], c[3])], tol)
        cells = [dict(x0=xs[c[0]], top=ys[c[1]], x1=xs[c[2]], bottom=ys[c[3]], chars=[]) for c in cells]
        bbox = (min(c["x0"] for c in cells), min(c["top"] for c in cells),
                max(c["x1"] for c in cells), max(c["bottom"] for c in cells))
        tables.append({"bbox": bbox, "cells": cells})
    tables.sort(key=lambda t: t["bbox"][1])
    return tables


# ---------------------------------------------------------------- OCR

# OCR 常把科判层级字认成形近字；这些字不是层级字，换回去（己/巳、戊/戌 这种两个都是层级字的，留给上下文判断）
CONFUSE = {"已": "己", "戍": "戊", "王": "壬", "卵": "卯", "末": "未", "牛": "午", "幸": "辛", "康": "庚", "田": "甲"}
CONFUSE_RE = re.compile(rf"(^|[^一-鿿])([{''.join(CONFUSE)}])(?=[{NUMS}]+[、（(])")


def _split_box(txt, score, box):
    """一个框里的几个字按框的长边平分。"""
    box = np.array(box, dtype=float)
    x0, y0 = box[:, 0].min(), box[:, 1].min()
    x1, y1 = box[:, 0].max(), box[:, 1].max()
    n, out = len(txt), []
    for k, ch in enumerate(txt):
        if not ch.strip():
            continue
        if x1 - x0 >= y1 - y0 or n == 1:
            a, b = x0 + (x1 - x0) * k / n, x0 + (x1 - x0) * (k + 1) / n
            out.append(dict(text=ch, x0=a, x1=b, top=y0, bottom=y1, score=float(score)))
        else:
            a, b = y0 + (y1 - y0) * k / n, y0 + (y1 - y0) * (k + 1) / n
            out.append(dict(text=ch, x0=x0, x1=x1, top=a, bottom=b, score=float(score)))
    return out


def ocr_chars(img):
    r = engine()(img, return_word_box=True, return_single_char_box=True)
    chars = []
    if r.txts is None or not len(r.txts):
        return chars
    wr = r.word_results or ()
    for i, (txt, score, box) in enumerate(zip(r.txts, r.scores, r.boxes)):
        line = wr[i] if i < len(wr) else None
        if isinstance(line, (list, tuple)) and line and all(isinstance(x, (list, tuple)) for x in line):
            for item in line:
                chars += _split_box(item[0], item[1], item[2])
        else:  # 这一行没拿到逐字框：按整行框平分
            chars += _split_box(txt, score, box)
    return chars


def group_rows(chars):
    """把一个格子里的字分行：从上到下、行内从左到右。"""
    if not chars:
        return []
    hs = sorted(c["bottom"] - c["top"] for c in chars)
    tol = hs[len(hs) // 2] * 0.55
    rows = []
    for c in sorted(chars, key=lambda c: (c["top"] + c["bottom"]) / 2):
        cy = (c["top"] + c["bottom"]) / 2
        if rows and abs(rows[-1]["cy"] - cy) < tol:
            rows[-1]["cs"].append(c)
            rows[-1]["cy"] = sum((x["top"] + x["bottom"]) / 2 for x in rows[-1]["cs"]) / len(rows[-1]["cs"])
        else:
            rows.append({"cy": cy, "cs": [c]})
    return [sorted(r["cs"], key=lambda c: c["x0"]) for r in rows]


def chars_to_text(chars):
    return "".join(c["text"] for row in group_rows(chars) for c in row)


def rerecognize(img, chars):
    """折成好几行的格子（尤其竖排窄格「乙一/（入/造论/…」）：把各行裁下来横着接成一行再认一次。
    一行里只有一两个字时 OCR 没有上下文，容易把「乙一」认成「2-」；接成整句就准了。"""
    rows = group_rows(chars)
    if len(rows) < 2:
        return None
    H = 48
    parts = []
    for row in rows:
        x0 = int(max(0, min(c["x0"] for c in row) - 3))
        x1 = int(max(c["x1"] for c in row) + 3)
        y0 = int(max(0, min(c["top"] for c in row) - 3))
        y1 = int(max(c["bottom"] for c in row) + 3)
        crop = img[y0:y1, x0:x1]
        if crop.size == 0:
            return None
        s = H / crop.shape[0]
        parts.append(cv2.resize(crop, (max(1, int(crop.shape[1] * s)), H)))
        parts.append(np.full((H, 6, 3), 255, np.uint8))
    line = np.hstack(parts)
    try:
        from rapidocr.ch_ppocr_rec import TextRecInput
        r = engine()._load_rec_model()(TextRecInput(img=[line]))
    except Exception:  # noqa: BLE001  重认失败就用原来逐行的结果
        return None
    if not r.txts:
        return None
    txt = "".join(r.txts).replace(" ", "")
    n = sum(len(row) for row in rows)
    if abs(len(txt) - n) > max(1, n * 0.2):
        return None
    return txt


def _fix_parens(t):
    """OCR 常把全角括号认成 C、c、〔 等：夹在汉字中间的，按括号是否已打开换成（或）。"""
    out, depth = [], 0
    for i, ch in enumerate(t):
        if ch in "Cc〔[{<" and 0 < i < len(t) - 1 and "\u4e00" <= t[i - 1] <= "\u9fff" or ch in "（":
            ch = "）" if (depth > 0 and ch not in "（") else "（"
        elif ch in "〕]}>" and depth > 0:
            ch = "）"
        if ch == "（":
            depth += 1
        elif ch == "）":
            depth = max(0, depth - 1)
        out.append(ch)
    return "".join(out)


_DIG = str.maketrans({"1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九",
                      "-": "一", "—": "一", "－": "一", "一": "一"})


def fix_text(t):
    t = t.replace("(", "（").replace(")", "）").replace("／", "/")
    # 「己1（加行）」「乙-（」：层级字后面的序号被认成数字或横线
    t = re.sub(rf"(?<![\d表])([{LEVELS}])([1-9\-—－{NUMS}]{{1,3}})(?=[、（(])",
               lambda m: m.group(1) + m.group(2).translate(_DIG), t)
    t = _fix_parens(t)
    # 「（圆满结尾入分二」：括号开着、后面紧跟「分N」的「入/人/>」其实是右括号
    t = re.sub(rf"(（[^（）]*?)[入人>》](分[{NUMS}]+)", r"\1）\2", t)
    # 「辛四忏罪）分二」：左括号漏了，补上（只在开头或上一层「分N」「）」之后）
    t = re.sub(rf"(^|[{NUMS}）])([{LEVELS}][{NUMS}]{{1,3}})(?=[^、（）{NUMS}\s][^（）]{{0,40}}）分[{NUMS}])", r"\1\2（", t)
    t = CONFUSE_RE.sub(lambda m: m.group(1) + CONFUSE[m.group(2)], t)
    return t


def missed_ink(binv, cell, chars):
    """格子里有墨迹、却没被任何识别出的字盖住的比例（OCR 漏检了几行时会很高）。"""
    m = 6
    x0, y0 = int(cell["x0"] + m), int(cell["top"] + m)
    x1, y1 = int(cell["x1"] - m), int(cell["bottom"] - m)
    if x1 - x0 < 10 or y1 - y0 < 10:
        return 0.0
    ink = binv[y0:y1, x0:x1].copy()
    total = int(np.count_nonzero(ink))
    if total < 60:
        return 0.0
    for c in chars:
        a, b = int(c["x0"] - 4 - x0), int(c["x1"] + 4 - x0)
        t, u = int(c["top"] - 4 - y0), int(c["bottom"] + 4 - y0)
        ink[max(t, 0):max(u, 0), max(a, 0):max(b, 0)] = 0
    return np.count_nonzero(ink) / total


def _rec_line(parts):
    """几块行图横着接成一行，只做识别。"""
    H = 48
    out = []
    for crop in parts:
        if crop.size == 0:
            continue
        sc = H / crop.shape[0]
        out.append(cv2.resize(crop, (max(1, int(crop.shape[1] * sc)), H)))
        out.append(np.full((H, 8, 3), 255, np.uint8))
    if not out:
        return None
    try:
        from rapidocr.ch_ppocr_rec import TextRecInput
        r = engine()._load_rec_model()(TextRecInput(img=[np.hstack(out)]))
    except Exception:  # noqa: BLE001
        return None
    return "".join(r.txts).replace(" ", "") if r.txts else None


def reocr_cell(img, binv, cell):
    """整页识别漏了几行时：按墨迹的横向投影把格子切成一行行，接成一句再认。"""
    m = 5
    x0, y0 = int(cell["x0"] + m), int(cell["top"] + m)
    x1, y1 = int(cell["x1"] - m), int(cell["bottom"] - m)
    ink = binv[y0:y1, x0:x1]
    if ink.size == 0:
        return None
    prof = (ink > 0).sum(1)
    on = prof > 0
    bands, start = [], None
    for i, v in enumerate(list(on) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            # 「一」只有一横，很矮，但够宽；太矮又太窄的是噪点
            seg = ink[start:i]
            wid = np.ptp(np.where(seg.any(0))[0]) if seg.any() else 0
            if i - start >= 2 and (i - start >= 6 or wid >= 12):
                bands.append([start, i])
            start = None
    if not bands:
        return None
    hs = sorted(b - a for a, b in bands)
    med = max(hs[len(hs) * 3 // 4], 10)  # 一个字大约的高度
    # 一个字的几笔（「二」「三」上下几横）会分成几段：挨得近、并起来也不超过一个字高的并成一段
    merged = []
    for a, b in bands:
        if merged and a - merged[-1][1] < 0.5 * med and b - merged[-1][0] < 1.3 * med:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    parts = []
    for a, b in merged:
        cols = np.where((ink[a:b] > 0).sum(0) > 0)[0]
        if not len(cols):
            continue
        cy, hh = (a + b) / 2, max(b - a, med) / 2 + 3
        ya, yb = int(max(cy - hh, 0)), int(min(cy + hh, ink.shape[0]))
        parts.append(img[y0 + ya:y0 + yb, x0 + max(cols[0] - 3, 0):x0 + cols[-1] + 4])
    return _rec_line(parts)


def best_text(img, chars):
    """原来逐行认的结果和整格重认的结果，哪个像科判标题就用哪个；都像就用原来的。"""
    from pdf2kepan import parse_label
    a = fix_text(chars_to_text(chars))
    if parse_label(a) or not chars:
        return a
    b = rerecognize(img, chars)
    if b:
        b = fix_text(b)
        if parse_label(b):
            return b
    return a


def cell_text(img, binv, c):
    """一个格子的文字：逐行识别的结果，和整格接成一行重认的两种结果里挑最像科判标题的。"""
    from pdf2kepan import parse_label
    chars = c["chars"]
    orig = fix_text(chars_to_text(chars))
    multi = len(group_rows(chars)) >= 2
    miss = missed_ink(binv, c, chars)
    cands = [orig]
    if multi or miss > 0.12:
        for alt in (rerecognize(img, chars) if multi else None, reocr_cell(img, binv, c)):
            if alt:
                cands.append(fix_text(alt))
    labeled = [t for t in cands if parse_label(t)]
    if labeled:
        # 像科判的里面：字最多的（漏字最少）；一样多就用原来的
        return max(labeled, key=lambda t: (len(t), t == orig))
    if miss > 0.12 and len(cands) > 1:
        return max(cands, key=len)
    return orig


def parse_image(img, pno, warnings, log=None):
    """一页图片 → (tinfo, header_lines)，格式同 pdf2kepan.parse_page。"""
    img = normalize_size(img)
    img = deskew(img)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    tables = find_tables(gray)
    chars = ocr_chars(img)
    if log:
        log(f"第{pno}页：{len(tables)} 张表，{sum(len(t['cells']) for t in tables)} 个格子，{len(chars)} 个字")
    tinfo = []
    for t in tables:
        tinfo.append(dict(bbox=t["bbox"], cells=t["cells"], title=None, page=pno))
    outside = []
    for ch in chars:
        cx, cy = (ch["x0"] + ch["x1"]) / 2, (ch["top"] + ch["bottom"]) / 2
        hit = None
        for t in tinfo:
            for c in t["cells"]:
                if c["x0"] <= cx <= c["x1"] and c["top"] <= cy <= c["bottom"]:
                    hit = c
                    break
            if hit:
                break
        (hit["chars"] if hit else outside).append(ch)

    header = []
    rows = []
    for c in sorted(outside, key=lambda c: c["top"]):
        if rows and abs(rows[-1][0]["top"] - c["top"]) < (c["bottom"] - c["top"]) * 0.6:
            rows[-1].append(c)
        else:
            rows.append([c])
    for row in rows:
        text = fix_text("".join(c["text"] for c in sorted(row, key=lambda c: c["x0"])))
        ct = clean(text)
        if not ct or re.search(r"\d+/\d+$", ct):
            continue
        m = TITLE_RE.match(ct)
        if not m:
            # 紧挨在表格上方的那一行多半是表名，认坏了就整行裁下来再认一次
            bot = max(c["bottom"] for c in row)
            near = [t for t in tinfo if -25 <= t["bbox"][1] - bot < 120 and not t.get("id")]
            if near:
                # 整页识别可能把行首的「表10-2」漏了：横向按表格宽度裁
                x0 = int(max(0, min([c["x0"] for c in row] + [near[0]["bbox"][0]]) - 4))
                x1 = int(max([c["x1"] for c in row] + [near[0]["bbox"][2]]) + 4)
                y0 = int(max(0, min(c["top"] for c in row) - 4))
                alt = _rec_line([img[y0:int(bot) + 4, x0:x1]])
                if alt and TITLE_RE.match(clean(fix_text(alt))):
                    text = fix_text(alt)
                    ct = clean(text)
                    m = TITLE_RE.match(ct)
        if m:
            top = row[0]["top"]
            below = [t for t in tinfo if t["bbox"][1] >= top - 5]
            if below:
                tgt = min(below, key=lambda t: t["bbox"][1])
                tgt["title"] = text.strip()
                tgt["id"] = "表" + m.group(1)
                continue
        header.append(ct)
    binv = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 35, 20)
    for t in tinfo:
        for c in t["cells"]:
            c["text"] = cell_text(img, binv, c)
            if clean(c["text"]) in ("科判颂词", "颂词科判", "科判颂", "判颂词"):
                c["text"] = ""  # 表头
            c["ct"] = clean(c["text"])
            c["score"] = min((ch["score"] for ch in c["chars"]), default=1.0)
        if not t.get("id"):
            t["id"] = f"p{pno}"
            warnings.append(f"第{pno}页：表格没找到标题（表X）")
    return tinfo, header
