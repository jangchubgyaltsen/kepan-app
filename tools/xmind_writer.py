#!/usr/bin/env python3
"""把科判树（pdf2kepan.py / kepan2xmind.py 输出的 JSON）写成 XMind 文件。

同时写 content.json（XMind 2020 及以后、XMind Zen）和 content.xml（XMind 8），两种版本都能打开。

用法:
    python3 tools/xmind_writer.py data/fzx.json -o 佛子行.xmind [--verses note|topic|none]
"""
import argparse
import json
import os
import re
import time
import uuid
import zipfile
from xml.sax.saxutils import escape


def _id():
    return uuid.uuid4().hex[:26]


def _verse_text(n):
    return "\n".join(v["text"] for v in n.get("verses", []) if v.get("text"))


def _wrap_verse(text):
    """颂词每两句换一行，导图上不会拉成很长一条。"""
    sents = re.findall(r"[^，。！？；?!]+[，。！？；?!]?", text)
    if len(sents) < 3:
        return text
    return "\n".join("".join(sents[i:i + 2]) for i in range(0, len(sents), 2))


REF_RE = re.compile(r"[（(]\s*(?:表\s*[\d\-]+|\d+\s*表)\s*[）)]")


def topic_title(n):
    """导图上的科判标题：去掉「（表5-1）」「（3表）」这类分表引用，「第五品 正知正念」前加空格。"""
    t = REF_RE.sub("", n.get("raw") or n.get("name") or "")
    t = re.sub(r"(?<=\S)(第[一二三四五六七八九十]+品)", r" \1", t)
    return t.strip()


def build_topic(n, verses="note", flagged=None):
    """科判节点 → XMind topic（dict 形式，content.json 用）。"""
    t = {"id": _id(), "class": "topic", "title": topic_title(n)}
    kids = [build_topic(c, verses, flagged) for c in n.get("children", [])]
    vt = _verse_text(n)
    if vt and verses == "note":
        t["notes"] = {"plain": {"content": vt}}
    elif vt and verses == "topic":
        vs = [{"id": _id(), "class": "topic", "title": _wrap_verse(v["text"]),
               "style": {"id": _id(), "properties": {"fo:color": "#8a5a00", "fo:font-style": "italic"}}}
              for v in n.get("verses", []) if v.get("text")]
        before = [x for x, v in zip(vs, n["verses"]) if v.get("pos") == "before"]
        after = [x for x in vs if x not in before]
        kids = before + kids + after
    if kids:
        t["children"] = {"attached": kids}
    if flagged is not None and id(n) in flagged:
        t["markers"] = [{"markerId": "flag-red"}]
        t["labels"] = ["待核对"]
        msg = "；".join(flagged[id(n)])
        t.setdefault("notes", {"plain": {"content": ""}})
        t["notes"]["plain"]["content"] = ("【待核对】" + msg + "\n" + t["notes"]["plain"]["content"]).strip()
    return t


def _topic_xml(t):
    out = [f'<topic id="{t["id"]}"><title>{escape(t["title"])}</title>']
    if t.get("markers"):
        out.append("<marker-refs>" + "".join(f'<marker-ref marker-id="{m["markerId"]}"/>' for m in t["markers"]) + "</marker-refs>")
    if t.get("labels"):
        out.append("<labels>" + "".join(f"<label>{escape(x)}</label>" for x in t["labels"]) + "</labels>")
    if t.get("notes"):
        out.append(f'<notes><plain>{escape(t["notes"]["plain"]["content"])}</plain></notes>')
    kids = t.get("children", {}).get("attached", [])
    if kids:
        out.append('<children><topics type="attached">' + "".join(_topic_xml(k) for k in kids) + "</topics></children>")
    out.append("</topic>")
    return "".join(out)


def write_xmind(tree_json, path, title=None, verses="note", flagged=None, modern=False):
    meta = tree_json.get("meta", {})
    title = title or meta.get("name") or meta.get("title") or tree_json.get("id") or "科判"
    roots = tree_json["tree"]
    # 最外层只有一个「全论分三」这类无序号节点时，把书名并进去，免得多一层
    if len(roots) == 1 and not roots[0].get("level"):
        root = build_topic(roots[0], verses, flagged)
        root["title"] = f"{title}\n{root['title']}"
    else:
        root = {"id": _id(), "class": "topic", "title": title,
                "children": {"attached": [build_topic(n, verses, flagged) for n in roots]}}
    root["structureClass"] = "org.xmind.ui.logic.right"
    sheet = {"id": _id(), "class": "sheet", "title": title, "rootTopic": root}

    ts = str(int(time.time() * 1000))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
           '<xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" xmlns:fo="http://www.w3.org/1999/XSL/Format" '
           'xmlns:svg="http://www.w3.org/2000/svg" xmlns:xhtml="http://www.w3.org/1999/xhtml" '
           f'xmlns:xlink="http://www.w3.org/1999/xlink" timestamp="{ts}" version="2.0">'
           f'<sheet id="{sheet["id"]}" timestamp="{ts}">'
           + _topic_xml(root).replace("<topic ", '<topic structure-class="org.xmind.ui.logic.right" ', 1)
           + f"<title>{escape(title)}</title></sheet></xmap-content>")
    meta_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
                '<meta xmlns="urn:xmind:xmap:xmlns:meta:2.0" version="2.0">'
                '<Creator><Name>kepan2xmind</Name><Version>1.0</Version></Creator></meta>')
    manifest_xml = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
                    '<manifest xmlns="urn:xmind:xmap:xmlns:manifest:1.0" password-hint="">'
                    '<file-entry full-path="content.xml" media-type="text/xml"/>'
                    '<file-entry full-path="META-INF/" media-type=""/>'
                    '<file-entry full-path="META-INF/manifest.xml" media-type="text/xml"/>'
                    '<file-entry full-path="meta.xml" media-type="text/xml"/>'
                    '</manifest>')
    # 只写 XMind 8 的老格式：XMind 8 / 3.x 能直接打开，XMind 2020 以后的新版也能打开（会自动转换）。
    # 新格式（content.json）老版本认不出，所以 modern=True 时才另外加上。
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("content.xml", xml)
        z.writestr("meta.xml", meta_xml)
        z.writestr(zipfile.ZipInfo("META-INF/"), "")
        z.writestr("META-INF/manifest.xml", manifest_xml)
        if modern:
            z.writestr("content.json", json.dumps([sheet], ensure_ascii=False))
            z.writestr("metadata.json", json.dumps({"creator": {"name": "kepan2xmind", "version": "1.0"}}))
            z.writestr("manifest.json", json.dumps({"file-entries": {"content.json": {}, "metadata.json": {}}}))
    base = os.path.splitext(path)[0]
    write_opml(root, base + ".opml")
    write_markdown(root, base + ".md")
    return path


def write_mm(root, path):
    """同时写一份 FreeMind（.mm）：XMind 各版本都能「文件 → 导入 → FreeMind」，别的导图软件也大多认。"""
    def node(t):
        attrs = f'TEXT="{escape(t["title"], {chr(34): "&quot;", chr(10): "&#xa;"})}"'
        inner = ""
        if t.get("notes"):
            inner += ('<richcontent TYPE="NOTE"><html><head/><body>'
                      + "".join(f"<p>{escape(x)}</p>" for x in t["notes"]["plain"]["content"].split("\n"))
                      + "</body></html></richcontent>")
        if t.get("markers"):
            inner += '<icon BUILTIN="flag"/>'
        inner += "".join(node(k) for k in t.get("children", {}).get("attached", []))
        return f"<node {attrs}>{inner}</node>"
    with open(path, "w", encoding="utf-8") as f:
        f.write('<map version="1.0.1">' + node(root) + "</map>")
    return path


def _one_line(s):
    return re.sub(r"\s*\n\s*", " ", s).strip()


def write_opml(root, path):
    """OPML：新版 XMind「文件 → 导入 → OPML」可用。颂词备注写在 _note 里。"""
    q = {chr(34): "&quot;", chr(10): "&#10;"}

    def node(t, ind):
        a = f'text="{escape(_one_line(t["title"]), q)}"'
        if t.get("notes"):
            a += f' _note="{escape(t["notes"]["plain"]["content"], q)}"'
        kids = t.get("children", {}).get("attached", [])
        if not kids:
            return f"{ind}<outline {a}/>\n"
        return f"{ind}<outline {a}>\n" + "".join(node(k, ind + "  ") for k in kids) + f"{ind}</outline>\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<opml version="2.0">\n'
                f'<head><title>{escape(_one_line(root["title"]))}</title></head>\n<body>\n'
                + node(root, "  ") + "</body>\n</opml>\n")
    return path


def write_markdown(root, path):
    """Markdown：中心主题用「#」，下面各层用缩进列表；新版 XMind「文件 → 导入 → Markdown」可用。"""
    lines = ["# " + _one_line(root["title"]), ""]

    def walk(t, d):
        for k in t.get("children", {}).get("attached", []):
            lines.append("  " * d + "- " + _one_line(k["title"]))
            walk(k, d + 1)
    walk(root, 0)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("json")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--title")
    ap.add_argument("--verses", default="note", choices=["note", "topic", "none"],
                    help="颂词放在备注里（默认）、作为子主题显示，或不要")
    a = ap.parse_args()
    write_xmind(json.load(open(a.json, encoding="utf-8")), a.out, a.title, a.verses)
    print("已写出", a.out)


if __name__ == "__main__":
    main()
