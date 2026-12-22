# -*- coding: utf-8 -*-
"""AI 实操题预评：解析学生上传的成果文件（docx / xlsx / pptx / 图片 / txt），
调用 OpenAI 兼容接口按评分要点逐条给出建议分与理由。

只依赖标准库（zipfile + xml.etree + urllib），离线考试环境无需额外安装包。
注意：AI 只负责“预评”，分数是否最终生效由教师在批改界面确认/修改。
"""
import base64
import colorsys
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

MAX_FACTS_CHARS = 16000

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
XDR_NS = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
DGM_NS = "http://schemas.openxmlformats.org/drawingml/2006/diagram"


class AIGradeError(Exception):
    """AI 预评过程中的可读错误（配置、解析、网络、返回格式）"""


def _w(tag):
    return "{%s}%s" % (W_NS, tag)


def _wp(tag):
    return "{%s}%s" % (WP_NS, tag)


def _s(tag):
    return "{%s}%s" % (S_NS, tag)


def _r(tag):
    return "{%s}%s" % (R_NS, tag)


def _a(tag):
    return "{%s}%s" % (A_NS, tag)


def _p(tag):
    return "{%s}%s" % (P_NS, tag)


def _c(tag):
    return "{%s}%s" % (C_NS, tag)


def _xdr(tag):
    return "{%s}%s" % (XDR_NS, tag)


def _dgm(tag):
    return "{%s}%s" % (DGM_NS, tag)


def _clip(text, limit):
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（内容过长已截断）"


CN_SIZES = {42: "初号", 36: "小初", 26: "一号", 24: "小一", 22: "二号", 18: "小二",
            16: "三号", 15: "小三", 14: "四号", 12: "小四", 10.5: "五号", 9: "小五"}
ALIGN_MAP = {"center": "居中", "left": "左对齐", "right": "右对齐", "both": "两端对齐",
             "distribute": "分散对齐", "start": "左对齐", "end": "右对齐"}


def _size_name(half_points):
    pt = half_points / 2.0
    label = CN_SIZES.get(pt)
    return "%gpt%s" % (pt, ("（%s）" % label) if label else "")


# ---------------------------------------------------------------- Word (docx)

DOCX_PAPER = {tuple(sorted(k)): v for k, v in {
    (11906, 16838): "A4", (16838, 23811): "A3", (10318, 14570): "B5",
    (12240, 15840): "Letter", (16838, 11906): "A4",
}.items()}
DOCX_WRAP = {"wrapSquare": "四周型环绕", "wrapTight": "紧密型环绕",
             "wrapThrough": "穿越型环绕", "wrapTopAndBottom": "上下型环绕",
             "wrapNone": "无环绕"}
DOCX_FIELDS = {"PAGE": "页码", "NUMPAGES": "总页数", "DATE": "日期", "TIME": "时间",
               "AUTHOR": "作者", "TITLE": "标题", "TOC": "目录", "REF": "交叉引用"}


def _resolve_part(base_part, target):
    """按 base_part 所在目录解析 OOXML 包内的相对目标路径"""
    if target.startswith("/"):
        return target.lstrip("/")
    base_dir = base_part.rsplit("/", 1)[0]
    parts = base_dir.split("/") if base_dir else []
    for seg in target.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg and seg != ".":
            parts.append(seg)
    return "/".join(parts)


def _docx_rpr_attrs(rPr):
    d = {}
    if rPr is None:
        return d
    fonts = rPr.find(_w("rFonts"))
    if fonts is not None:
        ea = fonts.get(_w("eastAsia"))
        asc = fonts.get(_w("ascii"))
        if ea:
            d["ea"] = ea
        if asc:
            d["ascii"] = asc
    sz = rPr.find(_w("sz"))
    if sz is not None and sz.get(_w("val")):
        try:
            d["sz"] = int(float(sz.get(_w("val"))))
        except ValueError:
            pass
    for tag, key in (("b", "b"), ("i", "i")):
        e = rPr.find(_w(tag))
        if e is not None:
            d[key] = e.get(_w("val")) not in ("0", "false", "off")
    u = rPr.find(_w("u"))
    if u is not None:
        d["u"] = u.get(_w("val")) not in ("none", "0", "false")
    color = rPr.find(_w("color"))
    if color is not None:
        val = (color.get(_w("val")) or "").strip()
        if val and val.lower() != "auto":
            d["color"] = "#" + val.upper()
    return d


def _docx_ppr_attrs(pPr):
    d = {}
    if pPr is None:
        return d
    jc = pPr.find(_w("jc"))
    if jc is not None and jc.get(_w("val")):
        d["jc"] = jc.get(_w("val"))
    st = pPr.find(_w("pStyle"))
    if st is not None and st.get(_w("val")):
        d["pStyle"] = st.get(_w("val"))
    sp = pPr.find(_w("spacing"))
    if sp is not None:
        if sp.get(_w("line")):
            d["line"] = sp.get(_w("line"))
            d["lineRule"] = sp.get(_w("lineRule")) or "auto"
    ind = pPr.find(_w("ind"))
    if ind is not None:
        for attr in ("firstLineChars", "firstLine", "hangingChars", "hanging",
                     "leftChars", "left"):
            v = ind.get(_w(attr))
            if v:
                d[attr] = v
    return d


def _docx_rprops_text(d):
    parts = []
    if d.get("ea"):
        parts.append("中文字体=%s" % d["ea"])
    if d.get("ascii") and d.get("ascii") != d.get("ea"):
        parts.append("西文字体=%s" % d["ascii"])
    if d.get("sz"):
        parts.append("字号=%s" % _size_name(int(d["sz"])))
    if d.get("b"):
        parts.append("加粗")
    if d.get("i"):
        parts.append("斜体")
    if d.get("u"):
        parts.append("下划线")
    if d.get("color"):
        parts.append("字体颜色=%s" % d["color"])
    return parts


def _docx_styles(z):
    """解析 styles.xml：文档默认格式、段落/字符样式（含 basedOn 继承链）、表格样式边框"""
    info = {"doc_r": {}, "doc_p": {}, "styles": {}, "table_borders": {}, "default_para": ""}
    try:
        root = ET.fromstring(z.read("word/styles.xml"))
    except (KeyError, ET.ParseError):
        return info
    dd = root.find(_w("docDefaults"))
    if dd is not None:
        info["doc_r"] = _docx_rpr_attrs(dd.find(".//" + _w("rPr")))
        info["doc_p"] = _docx_ppr_attrs(dd.find(".//" + _w("pPr")))
    for st in root.findall(_w("style")):
        sid = st.get(_w("styleId")) or ""
        typ = st.get(_w("type")) or ""
        if not sid:
            continue
        if typ in ("paragraph", "character"):
            if typ == "paragraph" and st.get(_w("default")) in ("1", "true"):
                info["default_para"] = sid
            name_node = st.find(_w("name"))
            based = st.find(_w("basedOn"))
            info["styles"][sid] = {
                "name": (name_node.get(_w("val")) if name_node is not None else "") or "",
                "basedOn": (based.get(_w("val")) if based is not None else "") or "",
                "p": _docx_ppr_attrs(st.find(_w("pPr"))),
                "r": _docx_rpr_attrs(st.find(_w("rPr"))),
            }
        elif typ == "table":
            tb = st.find(".//" + _w("tblBorders"))
            if tb is not None:
                info["table_borders"][sid] = tb
    return info


def _docx_style_attrs(styles, sid):
    """按 basedOn 链合并样式属性，返回 (p_attrs, r_attrs, 样式名, 链上样式ID列表)"""
    table = (styles or {}).get("styles") or {}
    chain, seen, cur = [], set(), sid
    while cur and cur in table and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        cur = table[cur].get("basedOn") or ""
    p_attrs, r_attrs = {}, {}
    for key in reversed(chain):
        p_attrs.update(table[key].get("p") or {})
        r_attrs.update(table[key].get("r") or {})
    name = (table.get(sid) or {}).get("name") or ""
    return p_attrs, r_attrs, name, chain


def _docx_paragraph(p, styles=None):
    text = "".join((t.text or "") for t in p.iter(_w("t"))).strip()
    pPr = p.find(_w("pPr"))
    direct_p = _docx_ppr_attrs(pPr)
    style_id = direct_p.get("pStyle") or (styles or {}).get("default_para") or ""
    style_p, style_r, style_name, _chain = _docx_style_attrs(styles, style_id)
    eff_p = dict((styles or {}).get("doc_p") or {})
    eff_p.update(style_p)
    eff_p.update({k: v for k, v in direct_p.items() if k != "pStyle"})
    facts = []
    if eff_p.get("jc"):
        src = "" if "jc" in direct_p else "（来自样式 %s）" % (style_name or style_id)
        facts.append("对齐=%s%s" % (ALIGN_MAP.get(eff_p["jc"], eff_p["jc"]), src))
    if eff_p.get("line"):
        try:
            lv = float(eff_p["line"])
            rule = eff_p.get("lineRule") or "auto"
            if rule == "auto":
                desc = "%g倍" % round(lv / 240.0, 2)
            elif rule == "exact":
                desc = "固定值%g磅" % (lv / 20.0)
            else:
                desc = "最小值%g磅" % (lv / 20.0)
            src = "" if "line" in direct_p else "（来自样式）"
            facts.append("行距=%s%s" % (desc, src))
        except (TypeError, ValueError):
            pass
    ind = eff_p
    if ind.get("firstLineChars"):
        try:
            if float(ind["firstLineChars"]):
                facts.append("首行缩进=%g字符" % (float(ind["firstLineChars"]) / 100.0))
        except ValueError:
            pass
    elif ind.get("firstLine"):
        try:
            if float(ind["firstLine"]):
                facts.append("首行缩进=%g磅" % (float(ind["firstLine"]) / 20.0))
        except ValueError:
            pass
    elif ind.get("hangingChars") or ind.get("hanging"):
        try:
            if ind.get("hangingChars") and float(ind["hangingChars"]):
                facts.append("悬挂缩进=%g字符" % (float(ind["hangingChars"]) / 100.0))
            elif ind.get("hanging") and float(ind["hanging"]):
                facts.append("悬挂缩进=%g磅" % (float(ind["hanging"]) / 20.0))
        except ValueError:
            pass
    if ind.get("leftChars"):
        try:
            if float(ind["leftChars"]):
                facts.append("左缩进=%g字符" % (float(ind["leftChars"]) / 100.0))
        except ValueError:
            pass
    elif ind.get("left"):
        try:
            if float(ind["left"]):
                facts.append("左缩进=%g磅" % (float(ind["left"]) / 20.0))
        except ValueError:
            pass
    if direct_p.get("pStyle"):
        facts.append("段落样式=%s%s" % (direct_p["pStyle"],
                                       ("（%s）" % style_name) if style_name else ""))
    fields = []
    for instr_el in p.iter(_w("instrText")):
        code = (instr_el.text or "").strip().upper().split()
        if code and code[0] not in fields:
            fields.append(code[0])
    for fld in p.iter(_w("fldSimple")):
        code = (fld.get(_w("instr")) or "").strip().upper().split()
        if code and code[0] not in fields:
            fields.append(code[0])
    if fields:
        facts.append("域=" + "、".join("%s(%s)" % (DOCX_FIELDS.get(f, f), f) for f in fields))
    base_r = dict((styles or {}).get("doc_r") or {})
    base_r.update(style_r)
    if pPr is not None:
        base_r.update(_docx_rpr_attrs(pPr.find(_w("rPr"))))
    props_set = []
    for r in p.findall(".//" + _w("r")):
        run_text = "".join((x.text or "") for x in r.findall(_w("t"))).strip()
        if not run_text:
            continue
        rPr = r.find(_w("rPr"))
        direct_r = _docx_rpr_attrs(rPr)
        rstyle_id = ""
        if rPr is not None:
            rs = rPr.find(_w("rStyle"))
            if rs is not None and rs.get(_w("val")):
                rstyle_id = rs.get(_w("val"))
        rstyle_r = {}
        if rstyle_id:
            _, rstyle_r, _, _ = _docx_style_attrs(styles, rstyle_id)
        eff = dict(base_r)
        eff.update(rstyle_r)
        eff.update(direct_r)
        desc = " ".join(_docx_rprops_text(eff))
        if not desc:
            desc = "未显式指定字符格式（可能继承样式/主题）"
        elif not direct_r and not rstyle_id:
            desc = "继承格式: " + desc
        if desc not in props_set:
            props_set.append(desc)
    drawings = list(p.iter(_w("drawing")))
    picts = list(p.iter(_w("pict")))
    img_desc = []
    for d in drawings:
        anchor = d.find(".//" + _wp("anchor"))
        inline = d.find(".//" + _wp("inline"))
        if anchor is not None:
            wrap = "无环绕"
            for ch in list(anchor):
                tg = ch.tag.split("}")[-1]
                if tg in DOCX_WRAP:
                    wrap = DOCX_WRAP[tg]
                    break
            if wrap == "无环绕":
                wrap = "衬于文字下方" if anchor.get("behindDoc") in ("1", "true") else "浮于文字上方"
            pos = "位置=(x=%.1fcm, y=%.1fcm)" % (
                int(anchor.get("x") or 0) / 360000.0, int(anchor.get("y") or 0) / 360000.0) \
                if anchor.get("x") and anchor.get("y") else ""
            kind = wrap + ((" " + pos) if pos else "")
        elif inline is not None:
            kind = "嵌入型"
        else:
            kind = "图片"
        size = ""
        for ext in d.iter(_wp("extent")):
            cx, cy = ext.get("cx"), ext.get("cy")
            try:
                if cx and cy:
                    size = " %g×%g厘米" % (int(cx) / 360000.0, int(cy) / 360000.0)
                    break
            except ValueError:
                pass
        alt = ""
        docPr = d.find(".//" + _wp("docPr"))
        if docPr is not None:
            descr = (docPr.get("descr") or docPr.get("title") or "").strip()
            if descr:
                alt = " 替代文字=“%s”" % descr[:60]
        img_desc.append(kind + size + alt)
    line = "文本: " + (("“%s%s”" % (text[:200], "…" if len(text) > 200 else "")) if text else "（空段落）")
    if facts:
        line += " | " + " | ".join(facts)
    if props_set:
        line += " || 字符格式: " + " / ".join(props_set)
    if drawings or picts:
        line += " || 图片数=%d%s" % (len(drawings) + len(picts),
                                   (" " + "；".join(img_desc)) if img_desc else "")
    return line


def _docx_table(tbl, styles=None):
    lines = []
    tblPr = tbl.find(_w("tblPr"))
    border_desc = "未显式设置边框"
    style_name = ""
    style_id = ""
    style_borders = None
    if tblPr is not None:
        ts = tblPr.find(_w("tblStyle"))
        if ts is not None and ts.get(_w("val")):
            style_id = ts.get(_w("val"))
            style_name = " 表格样式=%s" % style_id
            style_borders = ((styles or {}).get("table_borders") or {}).get(style_id)
        tb = tblPr.find(_w("tblBorders"))
        border_src = ""
        if tb is None and style_borders is not None:
            tb = style_borders
            border_src = "（来自表格样式）"
        if tb is not None:
            sides = []
            for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
                e = tb.find(_w(side))
                if e is not None:
                    val = e.get(_w("val"))
                    sides.append("%s=%s" % (side, "有" if val not in (None, "none", "nil") else "无"))
            if sides:
                border_desc = "、".join(sides) + border_src
    grid = tbl.find(_w("tblGrid"))
    col_count = len(grid.findall(_w("gridCol"))) if grid is not None else 0
    extra = []
    if style_name:
        extra.append(style_name.strip())
    if col_count:
        extra.append("列数=%d" % col_count)
    if tblPr is not None:
        jc = tblPr.find(_w("jc"))
        if jc is not None and jc.get(_w("val")):
            extra.append("表格对齐=%s" % ALIGN_MAP.get(jc.get(_w("val")), jc.get(_w("val"))))
        tw = tblPr.find(_w("tblW"))
        if tw is not None and tw.get(_w("w")) and (tw.get(_w("type")) or "dxa") == "dxa":
            try:
                extra.append("表格宽度=%g厘米" % round(int(tw.get(_w("w"))) / 567.0, 1))
            except ValueError:
                pass
    rows = tbl.findall(_w("tr"))
    lines.append("表格: 行数=%d%s；边框: %s" % (
        len(rows), ("；" + "；".join(extra)) if extra else "", border_desc))
    for ri, tr in enumerate(rows, 1):
        cells = []
        trPr = tr.find(_w("trPr"))
        if trPr is not None and trPr.find(_w("tblHeader")) is not None:
            lines.append("第%d行: （表头行）" % ri)
        for tc in tr.findall(_w("tc")):
            tcPr = tc.find(_w("tcPr"))
            flags = []
            if tcPr is not None:
                gs = tcPr.find(_w("gridSpan"))
                if gs is not None and gs.get(_w("val")):
                    flags.append("跨%s列" % gs.get(_w("val")))
                vm = tcPr.find(_w("vMerge"))
                if vm is not None:
                    flags.append("纵向合并起始" if vm.get(_w("val")) == "restart" else "纵向合并延续")
                shd = tcPr.find(_w("shd"))
                if shd is not None:
                    fill = (shd.get(_w("fill")) or "").strip()
                    if fill and fill.lower() not in ("auto",):
                        flags.append("底纹=%s" % fill)
                tcb = tcPr.find(_w("tcBorders"))
                if tcb is not None:
                    flags.append("单元格边框已设置")
            paragraphs = tc.findall(_w("p"))
            cell_text = " / ".join(
                "".join((t.text or "") for t in p.iter(_w("t"))).strip()
                for p in paragraphs if "".join((t.text or "") for t in p.iter(_w("t"))).strip())
            p0 = paragraphs[0] if paragraphs else None
            if p0 is not None:
                pPr = p0.find(_w("pPr"))
                if pPr is not None:
                    jc = pPr.find(_w("jc"))
                    if jc is not None and jc.get(_w("val")):
                        flags.append("对齐=%s" % ALIGN_MAP.get(jc.get(_w("val")), jc.get(_w("val"))))
            run_descs = []
            for r in tc.iter(_w("r")):
                run_txt = "".join((x.text or "") for x in r.findall(_w("t"))).strip()
                if not run_txt:
                    continue
                props = _docx_rprops_text(_docx_rpr_attrs(r.find(_w("rPr"))))
                if props:
                    d = " ".join(props)
                    if d not in run_descs:
                        run_descs.append(d)
            if run_descs:
                flags.append("字符格式: %s" % " / ".join(run_descs[:3]))
            cells.append("“%s”%s" % (cell_text[:60], ("[" + "; ".join(flags) + "]") if flags else ""))
        lines.append("第%d行: %s" % (ri, " | ".join(cells)))
    return "\n".join(lines)


def _docx_section_lines(z, body, styles):
    """页面设置、页眉页脚、页码域等节级信息"""
    chunks = []
    sect = body.find(_w("sectPr"))
    if sect is None:
        return chunks
    page_bits = []
    pgSz = sect.find(_w("pgSz"))
    if pgSz is not None:
        try:
            w = int(pgSz.get(_w("w")) or 0)
            h = int(pgSz.get(_w("h")) or 0)
        except ValueError:
            w = h = 0
        if w and h:
            wcm, hcm = round(w * 2.54 / 1440.0, 1), round(h * 2.54 / 1440.0, 1)
            paper = DOCX_PAPER.get(tuple(sorted((w, h))))
            orient = "横向" if pgSz.get(_w("orient")) == "landscape" or w > h else "纵向"
            desc = "纸张=%gx%g厘米" % (wcm, hcm)
            if paper:
                desc += "（%s）" % paper
            desc += "，方向=%s" % orient
            page_bits.append(desc)
    pm = sect.find(_w("pgMar"))
    if pm is not None:
        vals = []
        for attr, label in (("top", "上"), ("bottom", "下"), ("left", "左"),
                            ("right", "右"), ("header", "页眉"), ("footer", "页脚")):
            v = pm.get(_w(attr))
            if v:
                try:
                    vals.append("%s%gcm" % (label, round(int(v) * 2.54 / 1440.0, 2)))
                except ValueError:
                    pass
        if vals:
            page_bits.append("页边距=" + " ".join(vals))
    cols = sect.find(_w("cols"))
    if cols is not None and cols.get(_w("num")):
        try:
            if int(cols.get(_w("num"))) > 1:
                page_bits.append("分栏=%s栏" % cols.get(_w("num")))
        except ValueError:
            pass
    if sect.find(_w("titlePg")) is not None:
        page_bits.append("首页不同=是")
    try:
        settings = ET.fromstring(z.read("word/settings.xml"))
        eo = settings.find(_w("evenAndOddHeaders"))
        if eo is not None and eo.get(_w("val")) not in ("0", "false", "off"):
            page_bits.append("奇偶页不同=是")
    except (KeyError, ET.ParseError):
        pass
    if page_bits:
        chunks.append("【页面设置】" + "；".join(page_bits))
    rels = {}
    try:
        rroot = ET.fromstring(z.read("word/_rels/document.xml.rels"))
        for rel in rroot:
            rels[rel.get("Id") or ""] = (rel.get("Type") or "", rel.get("Target") or "")
    except (KeyError, ET.ParseError):
        pass
    hf_types = {"default": "默认", "first": "首页", "even": "偶数页"}
    names = set(z.namelist())
    for tag, label in (("headerReference", "页眉"), ("footerReference", "页脚")):
        for ref in sect.findall(_w(tag)):
            rid = ref.get(_r("id")) or ""
            rtype = hf_types.get(ref.get(_w("type")) or "default",
                                 ref.get(_w("type")) or "默认")
            target = (rels.get(rid) or ("", ""))[1]
            if not target:
                chunks.append("【%s（%s）】引用缺失" % (label, rtype))
                continue
            part = _resolve_part("word/document.xml", target)
            if part not in names:
                chunks.append("【%s（%s）】文件缺失" % (label, rtype))
                continue
            try:
                hroot = ET.fromstring(z.read(part))
            except (KeyError, ET.ParseError):
                continue
            lines = []
            for hp in hroot.iter(_w("p")):
                has_text = bool("".join((t.text or "") for t in hp.iter(_w("t"))).strip())
                has_field = any(True for _ in hp.iter(_w("fldSimple"))) or \
                    any(True for _ in hp.iter(_w("instrText")))
                has_img = hp.find(".//" + _w("drawing")) is not None
                if not (has_text or has_field or has_img):
                    continue
                lines.append("  " + _docx_paragraph(hp, styles))
            if lines:
                chunks.append("【%s（%s）】\n%s" % (label, rtype, "\n".join(lines)))
            else:
                chunks.append("【%s（%s）】已设置（无文字内容）" % (label, rtype))
    return chunks


def extract_docx(path, max_chars=MAX_FACTS_CHARS):
    with zipfile.ZipFile(path) as z:
        styles = _docx_styles(z)
        xml = z.read("word/document.xml")
        root = ET.fromstring(xml)
        body = root.find(_w("body"))
        chunks = []
        if body is not None:
            chunks.extend(_docx_section_lines(z, body, styles))

            def collect(parent):
                for child in list(parent):
                    if child.tag == _w("p"):
                        chunks.append(_docx_paragraph(child, styles))
                    elif child.tag == _w("tbl"):
                        chunks.append(_docx_table(child, styles))
                    elif child.tag == _w("sdt"):
                        content = child.find(_w("sdtContent"))
                        if content is not None:
                            collect(content)
            collect(body)
    return _clip("\n".join(c for c in chunks if c), max_chars)


# ---------------------------------------------------------------- Excel (xlsx)

XLSX_INDEXED = [
    "000000", "FFFFFF", "FF0000", "00FF00", "0000FF", "FFFF00", "FF00FF", "00FFFF",
    "000000", "FFFFFF", "FF0000", "00FF00", "0000FF", "FFFF00", "FF00FF", "00FFFF",
    "800000", "008000", "000080", "808000", "800080", "008080", "C0C0C0", "808080",
    "9999FF", "993366", "FFFFCC", "CCFFFF", "660066", "FF8080", "0066CC", "CCCCFF",
    "000080", "FF00FF", "FFFF00", "00FFFF", "800080", "800000", "008080", "0000FF",
    "00CCFF", "CCFFFF", "CCFFCC", "FFFF99", "99CCFF", "FF99CC", "CC99FF", "FFCC99",
    "3366FF", "33CCCC", "99CC00", "FFCC00", "FF9900", "FF6600", "666699", "969696",
    "003366", "339966", "003300", "333300", "993300", "993366", "333399", "333333",
]
XLSX_BUILTIN_FMTS = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%",
    11: "0.00E+00", 12: "# ?/?", 13: "# ??/??", 14: "m/d/yyyy", 22: "m/d/yyyy h:mm",
    37: "#,##0;(#,##0)", 38: "#,##0;[Red](#,##0)", 39: "#,##0.00;(#,##0.00)",
    40: "#,##0.00;[Red](#,##0.00)", 45: "mm:ss", 46: "[h]:mm:ss", 47: "mmss.0",
    48: "##0.0E+0", 49: "@",
}
XLSX_ALIGN = {"center": "居中", "left": "左对齐", "right": "右对齐", "fill": "填充",
              "justify": "两端对齐", "centerContinuous": "跨列居中",
              "distributed": "分散对齐", "general": "常规"}
XLSX_CHART_TYPES = {
    "barChart": "柱形图", "bar3DChart": "三维柱形图", "lineChart": "折线图",
    "line3DChart": "三维折线图", "pieChart": "饼图", "pie3DChart": "三维饼图",
    "doughnutChart": "圆环图", "scatterChart": "散点图", "areaChart": "面积图",
    "area3DChart": "三维面积图", "radarChart": "雷达图", "bubbleChart": "气泡图",
    "stockChart": "股价图", "surfaceChart": "曲面图", "surface3DChart": "三维曲面图",
}
XLSX_CF_TYPES = {
    "cellIs": "单元格值规则", "expression": "公式规则", "colorScale": "色阶",
    "dataBar": "数据条", "iconSet": "图标集", "top10": "前10项/后10项",
    "duplicateValues": "重复值", "containsText": "包含文本", "aboveAverage": "高于/低于平均值",
}


def _col_letter(n):
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s or "?"


def _xlsx_rels(z, part):
    folder, name = part.rsplit("/", 1)
    rel_path = folder + "/_rels/" + name + ".rels"
    if rel_path not in z.namelist():
        return {}
    try:
        root = ET.fromstring(z.read(rel_path))
    except (KeyError, ET.ParseError):
        return {}
    return {rel.get("Id") or "": (rel.get("Type") or "", rel.get("Target") or "")
            for rel in root}


def _xlsx_theme_colors(z):
    """Excel theme 索引顺序：0=lt1 1=dk1 2=lt2 3=dk2 4~9=accent1~6 10=hlink 11=folHlink"""
    out = ["000000"] * 12
    try:
        root = ET.fromstring(z.read("xl/theme/theme1.xml"))
    except (KeyError, ET.ParseError):
        return out
    scheme = root.find(".//" + _a("clrScheme"))
    if scheme is None:
        return out
    vals = {}
    for child in list(scheme):
        tag = child.tag.split("}")[-1]
        hexv = ""
        srgb = child.find(_a("srgbClr"))
        sysc = child.find(_a("sysClr"))
        if srgb is not None and srgb.get("val"):
            hexv = srgb.get("val").upper()
        elif sysc is not None:
            hexv = (sysc.get("lastClr") or "").upper()
        if hexv:
            vals[tag] = hexv
    order = ["lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3",
             "accent4", "accent5", "accent6", "hlink", "folHlink"]
    return [vals.get(k, "000000") for k in order]


def _xlsx_color(node, theme):
    if node is None:
        return ""
    rgb = (node.get("rgb") or "").strip().upper()
    if rgb:
        if len(rgb) == 8:
            rgb = rgb[2:]
        return "#" + rgb
    idx = node.get("indexed")
    if idx is not None:
        try:
            i = int(idx)
            if 0 <= i < len(XLSX_INDEXED):
                return "#" + XLSX_INDEXED[i]
        except ValueError:
            pass
    th = node.get("theme")
    if th is not None:
        try:
            i = int(th)
            if 0 <= i < len(theme):
                return "#" + theme[i]
        except ValueError:
            pass
    return ""


def _xlsx_styles(z, theme):
    st = {"fonts": [], "fills": [], "borders": [], "xfs": [], "numfmts": {}}
    try:
        root = ET.fromstring(z.read("xl/styles.xml"))
    except (KeyError, ET.ParseError):
        return st
    nf = root.find(_s("numFmts"))
    if nf is not None:
        for item in nf.findall(_s("numFmt")):
            try:
                st["numfmts"][int(item.get("numFmtId") or 0)] = item.get("formatCode") or ""
            except ValueError:
                pass
    fnode = root.find(_s("fonts"))
    if fnode is not None:
        for f in fnode.findall(_s("font")):
            name = f.find(_s("name"))
            sz = f.find(_s("sz"))
            b = f.find(_s("b"))
            it = f.find(_s("i"))
            u = f.find(_s("u"))
            st["fonts"].append({
                "name": name.get("val") if name is not None else "",
                "size": sz.get("val") if sz is not None else "",
                "bold": b is not None and b.get("val") not in ("0", "false"),
                "italic": it is not None and it.get("val") not in ("0", "false"),
                "underline": u is not None and u.get("val") not in ("none", "0", "false"),
                "color": _xlsx_color(f.find(_s("color")), theme),
            })
    if st["fonts"]:
        st["default_font"] = st["fonts"][0]
    fl = root.find(_s("fills"))
    if fl is not None:
        for f in fl.findall(_s("fill")):
            color, pattern = "", ""
            pf = f.find(_s("patternFill"))
            if pf is not None:
                pattern = pf.get("patternType") or ""
                color = _xlsx_color(pf.find(_s("fgColor")), theme) or \
                    _xlsx_color(pf.find(_s("bgColor")), theme)
            elif f.find(_s("gradientFill")) is not None:
                pattern = "gradient"
                color = "渐变填充"
            if pattern in ("none",):
                color = ""
            st["fills"].append({"color": color, "pattern": pattern})
    bn = root.find(_s("borders"))
    if bn is not None:
        for b in bn.findall(_s("border")):
            has = False
            sides = []
            for side in ("left", "right", "top", "bottom"):
                e = b.find(_s(side))
                if e is not None and (e.get("style") or "") not in ("", "none"):
                    has = True
                    sides.append(side)
            st["borders"].append({"has": has, "sides": sides})
    cx = root.find(_s("cellXfs"))
    if cx is not None:
        for xf in cx.findall(_s("xf")):
            al = xf.find(_s("alignment"))
            def _int_attr(name):
                try:
                    return int(xf.get(name) or 0)
                except ValueError:
                    return 0
            st["xfs"].append({
                "fontId": _int_attr("fontId"), "fillId": _int_attr("fillId"),
                "borderId": _int_attr("borderId"), "numFmtId": _int_attr("numFmtId"),
                "align": (al.get("horizontal") if al is not None else "") or "",
                "valign": (al.get("vertical") if al is not None else "") or "",
                "wrap": (al.get("wrapText") in ("1", "true")) if al is not None else False,
            })
    return st


def _xlsx_shared(z):
    try:
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
    except (KeyError, ET.ParseError):
        return []
    out = []
    for si in root.findall(_s("si")):
        parts = []
        direct = si.find(_s("t"))
        if direct is not None and direct.text:
            parts.append(direct.text)
        for r in si.findall(_s("r")):
            t = r.find(_s("t"))
            if t is not None and t.text:
                parts.append(t.text)
        out.append("".join(parts))
    return out


def _xlsx_numfmt(fmt_id, numfmts):
    code = numfmts.get(fmt_id) or XLSX_BUILTIN_FMTS.get(fmt_id, "")
    if not code or code == "General":
        return ""
    return "数字格式=%s" % code[:30]


def _xlsx_cell_flags(st, s_idx):
    flags = []
    xfs = st["xfs"]
    if not (0 <= s_idx < len(xfs)):
        return flags
    xf = xfs[s_idx]
    fonts, fills, borders = st["fonts"], st["fills"], st["borders"]
    dft = st.get("default_font") or {}
    if 0 <= xf["fontId"] < len(fonts):
        ft = fonts[xf["fontId"]]
        if ft["bold"]:
            flags.append("加粗")
        if ft["italic"]:
            flags.append("斜体")
        if ft["underline"]:
            flags.append("下划线")
        if ft["name"] and ft["name"] != dft.get("name"):
            flags.append("字体=%s" % ft["name"])
        if ft["size"] and str(ft["size"]) != str(dft.get("size")):
            flags.append("字号=%spt" % ft["size"])
        if ft["color"] and ft["color"] != dft.get("color"):
            flags.append("字体颜色=%s" % ft["color"])
    if 0 <= xf["fillId"] < len(fills) and fills[xf["fillId"]]["color"]:
        flags.append("底纹=%s" % fills[xf["fillId"]]["color"])
    if 0 <= xf["borderId"] < len(borders) and borders[xf["borderId"]]["has"]:
        flags.append("边框=%s" % ("、".join(borders[xf["borderId"]]["sides"]) or "有"))
    if xf["align"]:
        flags.append("对齐=%s" % XLSX_ALIGN.get(xf["align"], xf["align"]))
    if xf["valign"]:
        flags.append("垂直对齐=%s" % XLSX_ALIGN.get(xf["valign"], xf["valign"]))
    if xf["wrap"]:
        flags.append("自动换行")
    fmt = _xlsx_numfmt(xf["numFmtId"], st["numfmts"])
    if fmt:
        flags.append(fmt)
    return flags


def _xlsx_chart_summary(z, chart_part, cache):
    if chart_part in cache:
        return cache[chart_part]
    try:
        root = ET.fromstring(z.read(chart_part))
    except (KeyError, ET.ParseError):
        cache[chart_part] = ""
        return ""
    chart_el = root.find(_c("chart"))
    if chart_el is None:
        cache[chart_part] = ""
        return ""
    ctype, bar_dir = "", ""
    for child in list(chart_el):
        local = child.tag.split("}")[-1]
        if local.endswith("Chart") and local not in ("chart",):
            ctype = local
            if local.startswith("bar"):
                bar_dir = child.get("barDir") or ""
            break
    kind = XLSX_CHART_TYPES.get(ctype, ctype or "未识别")
    if ctype == "barChart" and bar_dir == "bar":
        kind = "条形图"
    bits = ["类型=" + kind]
    title = chart_el.find(_c("title"))
    if title is not None:
        ttext = "".join(x.text or "" for x in title.iter(_a("t"))).strip()
        if not ttext:
            tv = title.find(".//" + _c("v"))
            if tv is not None and tv.text:
                ttext = tv.text.strip()
        if ttext:
            bits.append("标题=" + ttext[:80])
    sers = list(chart_el.iter(_c("ser")))
    bits.append("系列数=%d" % len(sers))
    for si, ser in enumerate(sers[:2], 1):
        sn = ""
        tx = ser.find(_c("tx"))
        if tx is not None:
            sn = "".join(x.text or "" for x in tx.iter(_a("t"))).strip()
            if not sn:
                v = tx.find(".//" + _c("v"))
                if v is not None and v.text:
                    sn = v.text.strip()
        cats = []
        cat = ser.find(_c("cat"))
        if cat is not None:
            cats = [x.text or "" for x in cat.iter(_c("v"))][:8] or \
                [x.text or "" for x in cat.iter(_a("t"))][:8]
        vals = []
        val = ser.find(_c("val"))
        if val is not None:
            vals = [x.text or "" for x in val.iter(_c("v"))][:8]
        sbit = "系列%d%s" % (si, ("“%s”" % sn[:30]) if sn else "")
        if cats:
            sbit += " 类别=[%s]" % ",".join(c[:20] for c in cats)
        if vals:
            sbit += " 数值=[%s]" % ",".join(v[:15] for v in vals)
        bits.append(sbit)
    text = "；".join(bits)
    if len(text) > 400:
        text = text[:400] + "…"
    cache[chart_part] = text
    return text


def _xlsx_sheet_visuals(z, sheet_part, cache):
    lines = []
    rels = _xlsx_rels(z, sheet_part)
    names = set(z.namelist())
    for rid, (typ, target) in rels.items():
        if not typ.endswith("/drawing"):
            continue
        dpart = _resolve_part(sheet_part, target)
        if dpart not in names:
            continue
        try:
            droot = ET.fromstring(z.read(dpart))
        except (KeyError, ET.ParseError):
            continue
        pics = sum(1 for el in droot.iter() if el.tag.split("}")[-1] == "pic")
        if pics:
            lines.append("图片数=%d" % pics)
        drels = _xlsx_rels(z, dpart)
        n = 0
        for el in droot.iter(_c("chart")):
            rid2 = el.get(_r("id")) or ""
            target2 = (drels.get(rid2) or ("", ""))[1]
            if not target2:
                continue
            cpart = _resolve_part(dpart, target2)
            summary = _xlsx_chart_summary(z, cpart, cache)
            if summary:
                n += 1
                lines.append("图表%d: %s" % (n, summary))
    return lines


def extract_xlsx(path, max_chars=MAX_FACTS_CHARS):
    out = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        theme = _xlsx_theme_colors(z)
        shared = _xlsx_shared(z)
        st = _xlsx_styles(z, theme)
        rels = {}
        try:
            rr = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            for rel in rr:
                rels[rel.get("Id")] = rel.get("Target") or ""
        except (KeyError, ET.ParseError):
            pass
        sheets = []
        try:
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            for sh in wb.iter(_s("sheet")):
                target = rels.get(sh.get(_r("id")), "")
                if target.startswith("/"):
                    target = target.lstrip("/")
                elif target and not target.startswith("xl/"):
                    target = "xl/" + target
                sheets.append((sh.get("name") or "", target, sh.get("state") or ""))
        except (KeyError, ET.ParseError):
            pass
        if not sheets:
            sheets = [(os.path.basename(n).rsplit(".", 1)[0], n, "")
                      for n in sorted(names)
                      if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        chart_cache = {}
        for sname, target, state in sheets[:8]:
            if target not in names:
                continue
            try:
                root = ET.fromstring(z.read(target))
            except (KeyError, ET.ParseError):
                continue
            head = "工作表：%s" % (sname or os.path.basename(target))
            if state in ("hidden", "veryHidden"):
                head += "（%s）" % ("深度隐藏" if state == "veryHidden" else "隐藏")
            out.append(head)
            dim = root.find(_s("dimension"))
            if dim is not None and dim.get("ref"):
                out.append("数据范围=%s" % dim.get("ref"))
            dft = st.get("default_font") or {}
            dft_desc = " ".join(x for x in [dft.get("name") or "",
                                            ("%spt" % dft.get("size")) if dft.get("size") else ""] if x)
            if dft_desc:
                out.append("默认字体=%s（单元格未标注字体/字号时即取此默认值）" % dft_desc)
            for sv in root.iter(_s("sheetView")):
                pane = sv.find(_s("pane"))
                if pane is not None and (pane.get("state") or "").startswith("frozen"):
                    try:
                        xs = float(pane.get("xSplit") or 0)
                        ys = float(pane.get("ySplit") or 0)
                    except ValueError:
                        xs = ys = 0
                    froze = []
                    if ys >= 1:
                        froze.append("冻结首行" if ys == 1 else "冻结前 %g 行" % ys)
                    if xs >= 1:
                        froze.append("冻结首列" if xs == 1 else "冻结前 %g 列" % xs)
                    if froze:
                        out.append("冻结窗格=" + "、".join(froze))
                break
            af = root.find(_s("autoFilter"))
            if af is not None:
                fc = len(list(af.findall(_s("filterColumn"))))
                out.append("自动筛选=已启用（范围 %s%s）" % (
                    af.get("ref") or "?", "，%d 列筛选条件" % fc if fc else ""))
            col_bits = []
            for col in root.iter(_s("col")):
                w = col.get("width")
                if not w:
                    continue
                try:
                    wv = float(w)
                except ValueError:
                    continue
                if abs(wv - 8.43) <= 0.05:
                    continue
                try:
                    c1, c2 = int(col.get("min") or 0), int(col.get("max") or 0)
                except ValueError:
                    continue
                if c1 <= 0:
                    continue
                label = _col_letter(c1) if c1 == c2 else "%s:%s" % (_col_letter(c1), _col_letter(c2))
                hidden = "（隐藏）" if col.get("hidden") in ("1", "true") else ""
                col_bits.append("%s=%g%s" % (label, round(wv, 2), hidden))
            if col_bits:
                out.append("列宽: " + "，".join(col_bits[:24]) + ("…" if len(col_bits) > 24 else ""))
            heights = {}
            for row in root.iter(_s("row")):
                ht = row.get("ht")
                if ht:
                    try:
                        hv = round(float(ht), 2)
                    except ValueError:
                        continue
                    heights[hv] = heights.get(hv, 0) + 1
            if heights:
                out.append("行高: " + "，".join(
                    "%gpt×%d行" % (k, v) for k, v in
                    sorted(heights.items(), key=lambda kv: -kv[1])[:5]))
            cond = []
            for cf in root.iter(_s("conditionalFormatting")):
                sq = cf.get("sqref") or "?"
                for rule in cf.findall(_s("cfRule")):
                    typ = rule.get("type") or ""
                    op = rule.get("operator") or ""
                    fs = [(f.text or "").strip() for f in rule.findall(_s("formula"))]
                    bit = "%s=%s" % (sq, XLSX_CF_TYPES.get(typ, typ))
                    if op:
                        bit += "(%s)" % op
                    if fs:
                        bit += " 公式:" + ",".join(fs[:2])
                    cond.append(bit)
                    break
                if len(cond) >= 6:
                    break
            if cond:
                out.append("条件格式: " + "；".join(cond))
            dvs = []
            for dv in root.iter(_s("dataValidation")):
                if not dv.get("type"):
                    continue
                bit = "%s：类型=%s" % (dv.get("sqref") or "?", dv.get("type"))
                op = dv.get("operator")
                if op:
                    bit += "(%s)" % op
                f1 = dv.find(_s("formula1"))
                f2 = dv.find(_s("formula2"))
                fs = [(f.text or "").strip() for f in (f1, f2) if f is not None and f.text]
                if fs:
                    bit += " 公式:" + ",".join(fs)
                dvs.append(bit)
                if len(dvs) >= 5:
                    break
            if dvs:
                out.append("数据验证: " + "；".join(dvs))
            ss = root.find(_s("sortState"))
            if ss is not None:
                conds = []
                for sc in ss.findall(_s("sortCondition")):
                    conds.append("%s%s" % (sc.get("ref") or "?",
                                           "（降序）" if sc.get("descending") in ("1", "true") else "（升序）"))
                if conds:
                    out.append("排序: 范围=%s；%s" % (ss.get("ref") or "?", "，".join(conds[:4])))
            merged = [m.get("ref") for m in root.iter(_s("mergeCell")) if m.get("ref")]
            if merged:
                out.append("合并单元格: %s" % ", ".join(merged[:80]))
            visuals = _xlsx_sheet_visuals(z, target, chart_cache)
            out.extend(visuals)
            shared_formula = {}
            for row in root.iter(_s("row")):
                for c in row.findall(_s("c")):
                    f = c.find(_s("f"))
                    if f is not None and (f.get("t") or "") == "shared" and f.get("si") is not None and f.text:
                        shared_formula.setdefault(f.get("si"), (c.get("r") or "?", f.text,
                                                               f.get("ref") or ""))
            count = 0
            truncated = False
            for row in root.iter(_s("row")):
                cells = []
                for c in row.findall(_s("c")):
                    count += 1
                    if count > 600:
                        truncated = True
                        break
                    ref = c.get("r") or ""
                    typ = c.get("t") or ""
                    try:
                        s_idx = int(c.get("s") or 0)
                    except ValueError:
                        s_idx = 0
                    v = c.find(_s("v"))
                    val = (v.text if v is not None else "") or ""
                    if typ == "s":
                        try:
                            val = shared[int(val)]
                        except (ValueError, IndexError):
                            pass
                    elif typ == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(_s("t")))
                    elif typ == "b":
                        val = "是" if val in ("1", "true") else "否"
                    elif typ == "e":
                        val = "错误值(%s)" % val
                    if val == "":
                        desc = "%s=(空)" % ref
                    else:
                        desc = "%s=“%s”" % (ref, val[:120])
                    f = c.find(_s("f"))
                    if f is not None:
                        ftext = (f.text or "").strip()
                        ft = f.get("t") or ""
                        if ftext:
                            desc += " 公式=" + ftext[:120]
                            if ft == "shared" and f.get("ref"):
                                desc += "（共享公式，范围 %s）" % f.get("ref")
                        elif ft == "shared" and (f.get("si") in shared_formula):
                            r0, t0, _ = shared_formula[f.get("si")]
                            desc += " 公式=共享公式（同 %s：%s）" % (r0, t0[:100])
                    flags = _xlsx_cell_flags(st, s_idx)
                    if flags:
                        desc += "[" + ";".join(flags) + "]"
                    cells.append(desc)
                row_bits = []
                if row.get("hidden") in ("1", "true"):
                    row_bits.append("隐藏行")
                if cells:
                    out.append("第%s行%s: %s" % (
                        row.get("r") or "?",
                        ("（%s）" % "；".join(row_bits)) if row_bits else "",
                        " | ".join(cells)))
                if truncated:
                    out.append("…（单元格数量过多，已截断）")
                    break
            out.append("")
        if len(sheets) > 8:
            out.append("…（共 %d 个工作表，仅解析前 8 个）" % len(sheets))
    return _clip("\n".join(out).strip(), max_chars)


# ---------------------------------------------------------------- PowerPoint (pptx)

PPT_ALIGN = {"l": "左对齐", "ctr": "居中", "r": "右对齐", "just": "两端对齐",
             "dist": "分散对齐", "justLow": "两端对齐", "thaiDist": "分散对齐"}
PPT_PH = {"title": "标题占位符", "ctrTitle": "居中标题占位符", "subTitle": "副标题占位符",
          "body": "正文占位符", "obj": "内容占位符", "dt": "日期占位符",
          "ftr": "页脚占位符", "sldNum": "页码占位符", "pic": "图片占位符",
          "tbl": "表格占位符", "chart": "图表占位符", "clipArt": "剪贴画占位符",
          "media": "媒体占位符", "dgm": "SmartArt 占位符"}
PPT_GEOM = {
    "rect": "矩形", "roundRect": "圆角矩形", "ellipse": "椭圆", "triangle": "等腰三角形",
    "rtTriangle": "直角三角形", "diamond": "菱形", "parallelogram": "平行四边形",
    "trapezoid": "梯形", "pentagon": "五边形", "hexagon": "六边形", "heptagon": "七边形",
    "octagon": "八边形", "decagon": "十边形", "star4": "四角星", "star5": "五角星",
    "star6": "六角星", "star7": "七角星", "star8": "八角星", "rightArrow": "右箭头",
    "leftArrow": "左箭头", "upArrow": "上箭头", "downArrow": "下箭头",
    "leftRightArrow": "左右双向箭头", "upDownArrow": "上下双向箭头",
    "line": "直线", "cloud": "云形", "heart": "心形", "smileyFace": "笑脸",
    "sun": "太阳", "moon": "月亮", "lightningBolt": "闪电", "cube": "立方体",
    "can": "圆柱形", "donut": "圆环", "arc": "弧形", "blockArc": "块弧",
    "bracketPair": "双括号", "bracePair": "双大括号", "plus": "十字形",
    "flowChartProcess": "流程图形-处理", "flowChartDecision": "流程图形-决策",
    "flowChartTerminator": "流程图形-终止", "flowChartInputOutput": "流程图形-输入输出",
    "wedgeRectCallout": "矩形标注", "wedgeRoundRectCallout": "圆角矩形标注",
    "wedgeEllipseCallout": "椭圆标注", "cloudCallout": "云形标注",
}
PPT_ANIM_CLASS = {"entr": "进入", "exit": "退出", "emph": "强调", "path": "动作路径",
                  "verb": "命令", "media": "媒体"}
PPT_TRANS = {"fade": "淡出", "push": "推入", "wipe": "擦除", "split": "分割",
             "dissolve": "溶解", "cut": "切出", "random": "随机", "morph": "平滑",
             "zoom": "缩放", "cover": "覆盖", "pull": "覆盖", "wheel": "轮辐",
             "circle": "形状", "diamond": "菱形", "plus": "加号", "wedge": "楔形",
             "newsflash": "新闻快报", "comb": "梳理", "checkerboard": "棋盘",
             "blinds": "百叶窗", "box": "盒状", "strips": "条纹", "pan": "平移"}


def _ppt_rels(z, part):
    folder, name = part.rsplit("/", 1)
    rel_path = folder + "/_rels/" + name + ".rels"
    if rel_path not in z.namelist():
        return {}
    try:
        root = ET.fromstring(z.read(rel_path))
    except (KeyError, ET.ParseError):
        return {}
    out = {}
    for rel in root:
        out[rel.get("Id") or ""] = (rel.get("Type") or "", rel.get("Target") or "")
    return out


def _ppt_resolve(base_part, target):
    if target.startswith("/"):
        return target.lstrip("/")
    base_dir = base_part.rsplit("/", 1)[0]
    parts = base_dir.split("/") if base_dir else []
    for seg in target.split("/"):
        if seg == "..":
            if parts:
                parts.pop()
        elif seg and seg != ".":
            parts.append(seg)
    return "/".join(parts)


def _ppt_theme_colors(z):
    """读取主题配色与字体方案，用于解析 schemeClr / +mj-lt 等引用"""
    colors, fonts = {}, {}
    names = [n for n in z.namelist() if re.fullmatch(r"ppt/theme/theme\d+\.xml", n)]
    if not names:
        return colors, fonts
    try:
        root = ET.fromstring(z.read(names[0]))
    except (KeyError, ET.ParseError):
        return colors, fonts
    scheme = root.find(".//" + _a("clrScheme"))
    if scheme is not None:
        for child in list(scheme):
            tag = child.tag.split("}")[-1]
            srgb = child.find(_a("srgbClr"))
            sysc = child.find(_a("sysClr"))
            if srgb is not None and srgb.get("val"):
                colors[tag] = srgb.get("val").upper()
            elif sysc is not None:
                val = (sysc.get("lastClr") or "").upper()
                if val:
                    colors[tag] = val
    fscheme = root.find(".//" + _a("fontScheme"))
    if fscheme is not None:
        for key, tag in (("major", "majorFont"), ("minor", "minorFont")):
            node = fscheme.find(_a(tag))
            if node is None:
                continue
            latin = node.find(_a("latin"))
            ea = node.find(_a("ea"))
            fonts[key + "-latin"] = (latin.get("typeface") if latin is not None else "") or ""
            fonts[key + "-ea"] = (ea.get("typeface") if ea is not None else "") or ""
    return colors, fonts


def _ppt_apply_color_mods(hexv, el):
    """应用 DrawingML 颜色修饰（lumMod/lumOff/tint/shade）得到实际显示色"""
    try:
        r = int(hexv[0:2], 16) / 255.0
        g = int(hexv[2:4], 16) / 255.0
        b = int(hexv[4:6], 16) / 255.0
    except (ValueError, IndexError):
        return hexv
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    changed = False
    for ch in list(el):
        tag = ch.tag.split("}")[-1]
        if tag not in ("lumMod", "lumOff", "tint", "shade"):
            continue
        try:
            val = float(ch.get("val") or 0) / 100000.0
        except ValueError:
            continue
        if tag == "lumMod":
            l *= val
        elif tag == "lumOff":
            l += val
        elif tag == "tint":
            l = l + (1.0 - l) * val
        elif tag == "shade":
            l *= (1.0 - val)
        l = max(0.0, min(1.0, l))
        changed = True
    if not changed:
        return hexv
    r, g, b = colorsys.hls_to_rgb(h, l, s)
    return "%02X%02X%02X" % (int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5))


def _ppt_color(el, colors):
    if el is None:
        return ""
    tag = el.tag.split("}")[-1]
    if tag == "srgbClr":
        val = (el.get("val") or "").upper()
        if not val:
            return ""
        return "#" + _ppt_apply_color_mods(val, el)
    if tag == "schemeClr":
        val = el.get("val") or ""
        key = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2"}.get(val, val)
        hexv = colors.get(key)
        if not hexv:
            return "主题色(" + val + ")"
        mods = [ch.tag.split("}")[-1] for ch in list(el)
                if ch.tag.split("}")[-1] in ("lumMod", "lumOff", "tint", "shade")]
        hexv = _ppt_apply_color_mods(hexv, el)
        if mods:
            return "#" + hexv + "（主题色" + val + "变体）"
        return "#" + hexv
    if tag == "prstClr":
        return "预设色(" + (el.get("val") or "") + ")"
    if tag == "sysClr":
        val = (el.get("lastClr") or "").upper()
        return ("#" + val) if val else "系统色(" + (el.get("val") or "") + ")"
    return ""


def _ppt_color_child(node, colors):
    if node is None:
        return ""
    tag = node.tag.split("}")[-1]
    if tag in ("srgbClr", "schemeClr", "prstClr", "sysClr"):
        return _ppt_color(node, colors)
    for ch in list(node):
        c = _ppt_color(ch, colors)
        if c:
            return c
    return ""


def _ppt_fill_desc(node, colors):
    if node is None:
        return ""
    if node.find(_a("noFill")) is not None:
        return "无填充"
    solid = node.find(_a("solidFill"))
    if solid is not None:
        c = _ppt_color_child(solid, colors)
        return ("纯色 " + c) if c else "纯色"
    grad = node.find(_a("gradFill"))
    if grad is not None:
        stops = []
        for gs in grad.iter(_a("gs")):
            c = _ppt_color_child(gs, colors)
            if c and c not in stops:
                stops.append(c)
        return ("渐变（" + " → ".join(stops[:4]) + "）") if stops else "渐变填充"
    if node.find(_a("blipFill")) is not None:
        return "图片填充"
    patt = node.find(_a("pattFill"))
    if patt is not None:
        fg = _ppt_color_child(patt.find(_a("fgClr")), colors)
        return ("图案填充 " + fg) if fg else "图案填充"
    return ""


def _ppt_font_name(t, fonts):
    if not t:
        return ""
    if t.startswith("+mj"):
        key = "major-ea" if t.endswith("-ea") else "major-latin"
        return fonts.get(key) or t
    if t.startswith("+mn"):
        key = "minor-ea" if t.endswith("-ea") else "minor-latin"
        return fonts.get(key) or t
    return t


def _ppt_rpr_props(rpr, colors, fonts, base=None):
    props = dict(base or {})
    if rpr is None:
        return props
    if rpr.get("sz"):
        try:
            props["sz"] = round(float(rpr.get("sz")) / 100.0, 2)
        except ValueError:
            pass
    b = rpr.get("b")
    if b is not None:
        props["bold"] = b in ("1", "true")
    it = rpr.get("i")
    if it is not None:
        props["italic"] = it in ("1", "true")
    u = rpr.get("u")
    if u and u != "none":
        props["underline"] = True
    latin = rpr.find(_a("latin"))
    ea = rpr.find(_a("ea"))
    lt = _ppt_font_name((latin.get("typeface") if latin is not None else "") or "", fonts)
    et = _ppt_font_name((ea.get("typeface") if ea is not None else "") or "", fonts)
    if et:
        props["ea"] = et
    if lt:
        props["latin"] = lt
    solid = rpr.find(_a("solidFill"))
    if solid is not None:
        c = _ppt_color_child(solid, colors)
        if c:
            props["color"] = c
    return props


def _ppt_props_text(props):
    parts = []
    if props.get("ea"):
        parts.append("中文字体=%s" % props["ea"])
    if props.get("latin"):
        parts.append("西文字体=%s" % props["latin"])
    if props.get("sz") is not None:
        parts.append("字号=%gpt" % props["sz"])
    if props.get("bold") is True:
        parts.append("加粗")
    elif props.get("bold") is False:
        parts.append("非加粗")
    if props.get("italic"):
        parts.append("斜体")
    if props.get("underline"):
        parts.append("下划线")
    if props.get("color"):
        parts.append("颜色=%s" % props["color"])
    return "、".join(parts) if parts else "格式未直接指定"


def _ppt_paragraph(para, colors, fonts, base_def=None, base_align=""):
    pPr = para.find(_a("pPr"))
    align, spacing, lvl, bullet = base_align, "", 0, ""
    if pPr is not None:
        a = pPr.get("algn") or ""
        if a:
            align = PPT_ALIGN.get(a, a)
        try:
            lvl = int(pPr.get("lvl") or 0)
        except ValueError:
            lvl = 0
        ln = pPr.find(_a("lnSpc"))
        if ln is not None:
            pct = ln.find(_a("spcPct"))
            pts = ln.find(_a("spcPts"))
            if pct is not None and pct.get("val"):
                try:
                    spacing = "%g 倍" % round(float(pct.get("val")) / 100000.0, 2)
                except ValueError:
                    pass
            elif pts is not None and pts.get("val"):
                try:
                    spacing = "%g pt" % round(float(pts.get("val")) / 100.0, 2)
                except ValueError:
                    pass
        if pPr.find(_a("buNone")) is not None:
            bullet = "无项目符号"
        else:
            bch = pPr.find(_a("buChar"))
            bau = pPr.find(_a("buAutoNum"))
            if bch is not None and bch.get("char"):
                bullet = "项目符号=%s" % bch.get("char")
            elif bau is not None:
                bullet = "自动编号=%s（起始 %s）" % (bau.get("type") or "arabicPeriod",
                                                    bau.get("startAt") or "1")
    para_def = _ppt_rpr_props(
        pPr.find(_a("defRPr")) if pPr is not None else None, colors, fonts, base_def)
    runs = []
    for child in list(para):
        tag = child.tag.split("}")[-1]
        if tag in ("r", "fld"):
            txt = "".join((t.text or "") for t in child.iter(_a("t")))
            props = _ppt_rpr_props(child.find(_a("rPr")), colors, fonts, para_def)
            runs.append((txt, props))
        elif tag == "br":
            runs.append(("\n", None))
    raw_text = "".join(t for t, _ in runs)
    text = re.sub(r"[ \t]+", " ", raw_text).strip()
    view_text = text.replace("\n", "⏎")
    meta = []
    meta.append("对齐=" + align if align else "对齐=未直接设置")
    meta.append("行距=" + spacing if spacing else "行距=未直接设置")
    if lvl:
        meta.append("级别=%d" % (lvl + 1))
    if bullet:
        meta.append(bullet)
    meta_text = (" [" + "；".join(meta) + "]") if meta else ""
    real = [(t, p) for t, p in runs if p is not None and t.strip()]
    if not text:
        return {"text": "", "meta_text": meta_text, "runs": [], "line": ""}
    distinct = []
    for _, props in real:
        desc = _ppt_props_text(props)
        if desc not in distinct:
            distinct.append(desc)
    if len(distinct) <= 1:
        line = '文字="%s"（%s）' % (view_text, distinct[0] if distinct else "格式未直接指定")
    else:
        chunks = []
        for t, props in real:
            chunks.append('"%s"（%s）' % (t.strip().replace("\n", "⏎"), _ppt_props_text(props)))
        line = "多格式片段: " + "；".join(chunks)
    return {"text": text, "meta_text": meta_text, "runs": real, "line": line}


def _emu_cm(v):
    try:
        return round(float(v) / 360000.0, 1)
    except (TypeError, ValueError):
        return 0.0


def _ppt_xfrm_text(spPr, xfrm_parent=None):
    xfrm = None
    if xfrm_parent is not None:
        xfrm = xfrm_parent.find(_p("xfrm"))
    if xfrm is None and spPr is not None:
        xfrm = spPr.find(_a("xfrm"))
    if xfrm is None:
        return ""
    off = xfrm.find(_a("off"))
    ext = xfrm.find(_a("ext"))
    if off is None or ext is None:
        return ""
    return "位置=(x=%gcm, y=%gcm) 尺寸=%gx%gcm" % (
        _emu_cm(off.get("x")), _emu_cm(off.get("y")),
        _emu_cm(ext.get("cx")), _emu_cm(ext.get("cy")))


def _ppt_line_desc(spPr, colors):
    if spPr is None:
        return ""
    ln = spPr.find(_a("ln"))
    if ln is None:
        return ""
    if ln.find(_a("noFill")) is not None:
        return "边框=无"
    bits = []
    w = ln.get("w")
    if w:
        try:
            bits.append("%g磅" % round(int(w) / 12700.0, 2))
        except ValueError:
            pass
    solid = ln.find(_a("solidFill"))
    c = _ppt_color_child(solid, colors) if solid is not None else ""
    if c:
        bits.append(c)
    dash = ln.find(_a("prstDash"))
    if dash is not None and dash.get("val") and dash.get("val") != "solid":
        bits.append("线型=%s" % dash.get("val"))
    return ("边框=" + " ".join(bits)) if bits else ""


def _ppt_tx_styles(root, colors, fonts):
    """母版 txStyles 中标题/正文/其他样式的默认字符与段落格式"""
    out = {}
    tx = root.find(_p("txStyles"))
    if tx is None:
        return out
    for key, tag in (("title", "titleStyle"), ("body", "bodyStyle"), ("other", "otherStyle")):
        node = tx.find(_p(tag))
        if node is None:
            continue
        lvl = node.find(_a("lvl1pPr"))
        if lvl is None:
            continue
        props = _ppt_rpr_props(lvl.find(_a("defRPr")), colors, fonts, None)
        align = PPT_ALIGN.get(lvl.get("algn") or "", "")
        if props or align:
            out[key] = {"props": props, "align": align}
    return out


def _ppt_ph_styles(root, colors, fonts):
    """版式/母版中各类型占位符自带的 lstStyle 一级默认格式"""
    out = {}
    for sp in root.iter(_p("sp")):
        nv = sp.find(_p("nvSpPr"))
        if nv is None:
            continue
        ph = nv.find(".//" + _p("ph"))
        if ph is None:
            continue
        ptype = ph.get("type") or "body"
        tx = sp.find(_p("txBody"))
        if tx is None:
            continue
        lst = tx.find(_a("lstStyle"))
        if lst is None:
            continue
        lvl = lst.find(_a("lvl1pPr"))
        if lvl is None:
            continue
        props = _ppt_rpr_props(lvl.find(_a("defRPr")), colors, fonts, None)
        align = PPT_ALIGN.get(lvl.get("algn") or "", "")
        if (props or align) and ptype not in out:
            out[ptype] = {"props": props, "align": align}
    return out


def _ppt_ph_base(ctx, ph_type):
    """按 母版txStyles → 母版占位符 → 版式占位符 的优先级合并占位符默认格式"""
    if not ph_type or not ctx:
        return None, ""
    category = "title" if ph_type in ("title", "ctrTitle") else (
        "body" if ph_type in ("body", "subTitle", "obj", "") else "other")
    props, align = {}, ""
    for source in ((ctx.get("tx_styles") or {}).get(category),
                   (ctx.get("master_ph") or {}).get(ph_type),
                   (ctx.get("layout_ph") or {}).get(ph_type)):
        if not source:
            continue
        if source.get("props"):
            props.update(source["props"])
        if source.get("align"):
            align = source["align"]
    return (props or None), align


def _ppt_shape_lines(sp, colors, fonts, indent="", ctx=None):
    nv = sp.find(_p("nvSpPr"))
    name, ph_type, txbox = "", "", False
    if nv is not None:
        cnv = nv.find(_p("cNvPr"))
        if cnv is not None:
            name = cnv.get("name") or ""
        cnvsp = nv.find(_p("cNvSpPr"))
        if cnvsp is not None and cnvsp.get("txBox") in ("1", "true"):
            txbox = True
        ph = nv.find(".//" + _p("ph"))
        if ph is not None:
            ph_type = ph.get("type") or "obj"
    spPr = sp.find(_p("spPr"))
    geom_name = ""
    if spPr is not None:
        pg = spPr.find(_a("prstGeom"))
        if pg is not None and pg.get("prst"):
            geom_name = PPT_GEOM.get(pg.get("prst"), pg.get("prst"))
    if ph_type:
        kind = PPT_PH.get(ph_type, "占位符(" + ph_type + ")")
    elif txbox:
        kind = "文本框"
    else:
        kind = "形状" + (("(" + geom_name + ")") if geom_name else "")
    geo = _ppt_xfrm_text(spPr)
    fill = _ppt_fill_desc(spPr, colors) if spPr is not None else ""
    line_desc = _ppt_line_desc(spPr, colors)
    head = "%s[%s%s]" % (indent, kind, (' "%s"' % name) if name else "")
    if txbox and geom_name and geom_name != "矩形":
        head += " 形状=" + geom_name
    if geo:
        head += " " + geo
    if fill:
        head += " 填充=" + fill
    if line_desc:
        head += " " + line_desc
    paras = []
    base_def, base_align = _ppt_ph_base(ctx, ph_type)
    tx = sp.find(_p("txBody"))
    if tx is not None:
        for p in tx.findall(_a("p")):
            info = _ppt_paragraph(p, colors, fonts, base_def, base_align)
            if info["line"]:
                paras.append(info)
    if not paras:
        return [head + "（无文字）"]
    lines = [head]
    for i, info in enumerate(paras, 1):
        lines.append("%s  段落%d%s: %s" % (indent, i, info["meta_text"], info["line"]))
    return lines


def _ppt_table_lines(gf, colors, fonts, indent=""):
    tbl = gf.find(".//" + _a("tbl"))
    if tbl is None:
        return []
    tblPr = tbl.find(_a("tblPr"))
    style_id = ""
    if tblPr is not None:
        ts = tblPr.find(_a("tableStyleId"))
        if ts is not None and ts.text:
            style_id = ts.text.strip()
    rows = tbl.findall(_a("tr"))
    grid = tbl.find(_a("tblGrid"))
    col_count = len(grid.findall(_a("gridCol"))) if grid is not None else 0
    geo = _ppt_xfrm_text(None, gf)
    head = "%s[表格%s]%s 行数=%d 列数=%d%s" % (
        indent, (' "' + ((gf.find(".//" + _p("cNvPr")).get("name") or "") if gf.find(".//" + _p("cNvPr")) is not None else "") + '"') if gf.find(".//" + _p("cNvPr")) is not None else "",
        (" " + geo) if geo else "", len(rows), col_count,
        (" 表格样式ID=" + style_id) if style_id else "")
    lines = [head]
    all_sizes = {}
    for ri, tr in enumerate(rows, 1):
        tcs = tr.findall(_a("tc"))
        blocks, cell_lines, merged_hint = 0, [], []
        for ci, tc in enumerate(tcs, 1):
            span = tc.get("gridSpan") or ""
            rspan = tc.get("rowSpan") or ""
            hmerge = tc.get("hMerge") in ("1", "true")
            vmerge = tc.get("vMerge") in ("1", "true")
            if not hmerge:
                blocks += 1
            tcPr = tc.find(_a("tcPr"))
            fill = _ppt_fill_desc(tcPr, colors) if tcPr is not None else ""
            flags = []
            if hmerge:
                flags.append("hMerge=1（被横向合并）")
            if vmerge:
                flags.append("vMerge=1（被纵向合并）")
            if span and span != "1":
                flags.append("gridSpan=%s（横跨 %s 列）" % (span, span))
                merged_hint.append("第%d列单元格横跨%s列" % (ci, span))
            if rspan and rspan != "1":
                flags.append("rowSpan=%s（纵跨 %s 行）" % (rspan, rspan))
            cell_paras = []
            for p in tc.iter(_a("p")):
                info = _ppt_paragraph(p, colors, fonts)
                if info["line"]:
                    cell_paras.append(info)
                    for _, props in info["runs"]:
                        if props.get("sz") is not None:
                            key = "%gpt" % props["sz"]
                            all_sizes[key] = all_sizes.get(key, 0) + 1
            desc = "单元格(%d,%d)" % (ri, ci)
            if flags:
                desc += " " + "；".join(flags)
            if fill:
                desc += " 填充=" + fill
            if cell_paras:
                desc += " | " + " ‖ ".join((p["meta_text"] + " " + p["line"]) for p in cell_paras)
            elif not (hmerge or vmerge):
                desc += " | （空白）"
            cell_lines.append(indent + "  " + desc)
        try:
            rh = _emu_cm(tr.get("h"))
        except (TypeError, ValueError):
            rh = 0.0
        row_bits = ["行高=%gcm" % rh] if rh else []
        if col_count:
            row_bits.append("有效单元格数=%d（原 %d 列）" % (blocks, col_count))
        if merged_hint:
            row_bits.append("合并情况: " + "；".join(merged_hint))
        if ri == 1 and col_count and blocks < col_count:
            row_bits.append("首行 %d 个单元格合并为 %d 个有效单元格" % (len(tcs), blocks))
        lines.append("%s  第%d行%s" % (indent, ri, ("（" + "；".join(row_bits) + "）") if row_bits else ""))
        lines.extend(cell_lines)
    if all_sizes:
        if len(all_sizes) == 1:
            lines.append("%s  表格文字字号汇总: 全部为 %s（所有有文字的字号一致）" % (indent, next(iter(all_sizes))))
        else:
            dist = "、".join("%s×%d处" % (k, v) for k, v in sorted(all_sizes.items(), key=lambda kv: -kv[1]))
            lines.append("%s  表格文字字号汇总: %s（字号不统一）" % (indent, dist))
    else:
        lines.append("%s  表格文字字号汇总: 未直接指定" % indent)
    return lines


def _ppt_bg_desc(root, colors):
    cSld = root.find(_p("cSld"))
    if cSld is None:
        return ""
    bg = cSld.find(_p("bg"))
    if bg is None:
        return ""
    bgPr = bg.find(_p("bgPr"))
    if bgPr is not None:
        desc = _ppt_fill_desc(bgPr, colors)
        return desc or "已设置（类型未识别）"
    bgRef = bg.find(_p("bgRef"))
    if bgRef is not None:
        c = _ppt_color_child(bgRef, colors)
        return "主题背景引用 idx=%s%s" % (bgRef.get("idx") or "", (" 颜色=" + c) if c else "")
    return ""


def _ppt_transition_desc(root):
    trans = root.find(_p("transition"))
    if trans is None:
        for el in root.iter():
            if el.tag.split("}")[-1] == "transition":
                trans = el
                break
    if trans is None:
        return "无切换效果"
    effect = ""
    for ch in list(trans):
        tag = ch.tag.split("}")[-1]
        if tag in ("sndAc", "extLst"):
            continue
        effect = tag
        break
    label = PPT_TRANS.get(effect, effect)
    desc = "切换效果=%s" % (("%s(%s)" % (label, effect)) if effect else "未识别")
    adv = trans.get("advTm")
    if adv is not None:
        try:
            desc += "；自动换片=%g秒" % round(int(adv) / 1000.0, 1)
        except ValueError:
            desc += "；自动换片=" + adv
    if trans.get("advClick") in ("0", "false"):
        desc += "；单击不换片"
    spd = trans.get("spd")
    if spd:
        desc += "；速度=" + spd
    return desc


def _ppt_theme_name(z):
    names = [n for n in z.namelist() if re.fullmatch(r"ppt/theme/theme\d+\.xml", n)]
    if not names:
        return ""
    try:
        root = ET.fromstring(z.read(names[0]))
    except (KeyError, ET.ParseError):
        return ""
    return (root.get("name") or "").strip()


def _ppt_anim_desc(root):
    timing = root.find(_p("timing"))
    if timing is None:
        return "无动画"
    counts = {}
    for ctn in timing.iter(_p("cTn")):
        if not ctn.get("presetID"):
            continue
        label = PPT_ANIM_CLASS.get(ctn.get("presetClass") or "", "效果")
        counts[label] = counts.get(label, 0) + 1
    filters = []
    for el in timing.iter(_p("animEffect")):
        flt = el.get("filter") or ""
        if flt and flt not in filters:
            filters.append(flt)
    if not counts and not filters:
        return "无动画"
    bits = []
    if counts:
        bits.append("、".join("%s×%d" % (k, v) for k, v in counts.items()))
    if filters:
        bits.append("滤镜=" + "、".join(filters[:6]))
    return "有（" + "；".join(bits) + "）"


def _ppt_notes_text(z, slide_part):
    rels = _ppt_rels(z, slide_part)
    for _, (typ, target) in rels.items():
        if not typ.endswith("/notesSlide"):
            continue
        part = _ppt_resolve(slide_part, target)
        try:
            root = ET.fromstring(z.read(part))
        except (KeyError, ET.ParseError):
            return ""
        texts = []
        for sp in root.iter(_p("sp")):
            nv = sp.find(_p("nvSpPr"))
            ph_type = ""
            if nv is not None:
                ph = nv.find(".//" + _p("ph"))
                if ph is not None:
                    ph_type = ph.get("type") or ""
            if ph_type in ("sldImg", "sldNum", "dt", "ftr"):
                continue
            for p in sp.iter(_a("p")):
                t = "".join(x.text or "" for x in p.iter(_a("t"))).strip()
                if t:
                    texts.append(t)
        return " / ".join(texts)[:500]
    return ""


def _ppt_diagram_text(z, slide_part, rels, rid):
    target = (rels.get(rid) or ("", ""))[1]
    if not target:
        return ""
    part = _ppt_resolve(slide_part, target)
    try:
        root = ET.fromstring(z.read(part))
    except (KeyError, ET.ParseError):
        return ""
    texts = []
    for t in root.iter(_a("t")):
        value = (t.text or "").strip()
        if value and value not in texts:
            texts.append(value)
    return " / ".join(texts)[:400]


def _ppt_tree_lines(parent, colors, fonts, indent="", ctx=None):
    lines = []
    ctx = ctx or {}
    for child in list(parent):
        tag = child.tag.split("}")[-1]
        if tag == "sp":
            lines.extend(_ppt_shape_lines(child, colors, fonts, indent, ctx))
        elif tag == "pic":
            nv = child.find(_p("nvPicPr"))
            name = ""
            alt = ""
            if nv is not None:
                cnv = nv.find(_p("cNvPr"))
                if cnv is not None:
                    name = cnv.get("name") or ""
                    alt = (cnv.get("descr") or "").strip()
            spPr = child.find(_p("spPr"))
            geo = _ppt_xfrm_text(spPr)
            line_desc = _ppt_line_desc(spPr, colors)
            bits = []
            if geo:
                bits.append(geo)
            if line_desc:
                bits.append(line_desc)
            if alt:
                bits.append("替代文字=“%s”" % alt[:60])
            lines.append("%s[图片%s]%s" % (indent, (' "%s"' % name) if name else "",
                                          (" " + " ".join(bits)) if bits else ""))
        elif tag == "graphicFrame":
            if child.find(".//" + _a("tbl")) is not None:
                lines.extend(_ppt_table_lines(child, colors, fonts, indent))
                continue
            nv = child.find(_p("nvGraphicFramePr"))
            name = ""
            if nv is not None:
                cnv = nv.find(_p("cNvPr"))
                if cnv is not None:
                    name = cnv.get("name") or ""
            gdata = child.find(".//" + _a("graphicData"))
            uri = (gdata.get("uri") or "") if gdata is not None else ""
            geo = _ppt_xfrm_text(None, child)
            suffix = (" " + geo) if geo else ""
            if "chart" in uri:
                summary = ""
                chart_el = gdata.find(".//" + _c("chart")) if gdata is not None else None
                if chart_el is not None and ctx.get("z") is not None:
                    rid = chart_el.get(_r("id")) or ""
                    target = ((ctx.get("rels") or {}).get(rid) or ("", ""))[1]
                    if target:
                        cpart = _ppt_resolve(ctx.get("part") or "", target)
                        cache = ctx.setdefault("charts", {})
                        summary = _xlsx_chart_summary(ctx["z"], cpart, cache)
                lines.append("%s[图表%s]%s%s" % (
                    indent, (' "%s"' % name) if name else "", suffix,
                    (" " + summary) if summary else "（内容未解析，涉及图表的评分需人工核对）"))
            elif "diagram" in uri:
                text = ""
                rel_ids = None
                for el in (gdata.iter() if gdata is not None else []):
                    if el.tag.split("}")[-1] == "relIds":
                        rel_ids = el
                        break
                if rel_ids is not None and ctx.get("z") is not None:
                    rid = rel_ids.get(_r("dm")) or ""
                    text = _ppt_diagram_text(ctx["z"], ctx.get("part") or "",
                                             ctx.get("rels") or {}, rid)
                lines.append("%s[SmartArt图形%s]%s%s" % (
                    indent, (' "%s"' % name) if name else "", suffix,
                    (" 文本内容: " + text) if text else "（内容未解析，涉及 SmartArt 的评分需人工核对）"))
            else:
                kind = "图形框"
                lines.append("%s[%s%s]%s（内容未解析，涉及该图形的评分需人工核对）" % (
                    indent, kind, (' "%s"' % name) if name else "", suffix))
        elif tag == "grpSp":
            nv = child.find(_p("nvGrpSpPr"))
            name = ""
            if nv is not None:
                cnv = nv.find(_p("cNvPr"))
                if cnv is not None:
                    name = cnv.get("name") or ""
            lines.append("%s[组合%s]" % (indent, (' "%s"' % name) if name else ""))
            lines.extend(_ppt_tree_lines(child, colors, fonts, indent + "  ", ctx))
        elif tag == "AlternateContent":
            branches = list(child)
            for branch in branches:
                got = _ppt_tree_lines(branch, colors, fonts, indent, ctx)
                if got:
                    lines.extend(got)
                    break
    return lines


def extract_pptx(path, max_chars=MAX_FACTS_CHARS):
    out = []
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        name_set = set(names)
        colors, fonts = _ppt_theme_colors(z)
        theme_name = _ppt_theme_name(z)
        numbered = [n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        numbered.sort(key=lambda n: int(re.search(r"(\d+)", n).group(1)))
        slides = []
        pres = None
        try:
            pres = ET.fromstring(z.read("ppt/presentation.xml"))
            prels = _ppt_rels(z, "ppt/presentation.xml")
            for sld in pres.iter(_p("sldId")):
                rid = sld.get(_r("id")) or ""
                target = (prels.get(rid) or ("", ""))[1]
                if not target:
                    continue
                part = _ppt_resolve("ppt/presentation.xml", target)
                if part in name_set and part not in slides:
                    slides.append(part)
        except (KeyError, ET.ParseError):
            pass
        for n in numbered:
            if n not in slides:
                slides.append(n)
        total = len(slides)
        size_text = ""
        if pres is not None:
            try:
                sz = pres.find(_p("sldSz"))
                if sz is not None:
                    w, h = _emu_cm(sz.get("cx")), _emu_cm(sz.get("cy"))
                    ratio = ""
                    try:
                        r = float(sz.get("cx")) / float(sz.get("cy"))
                        if abs(r - 16.0 / 9.0) < 0.05:
                            ratio = "16:9"
                        elif abs(r - 4.0 / 3.0) < 0.05:
                            ratio = "4:3"
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass
                    size_text = "幻灯片尺寸=%gx%gcm%s" % (w, h, ("（%s）" % ratio) if ratio else "")
            except (KeyError, ET.ParseError):
                pass
        layout_cache = {}
        chart_cache = {}
        for idx, sn in enumerate(slides[:30], 1):
            try:
                root = ET.fromstring(z.read(sn))
            except (KeyError, ET.ParseError):
                continue
            slide_rels = _ppt_rels(z, sn)
            layout_name, layout_bg = "", ""
            layout_ph, tx_styles, master_ph = {}, {}, {}
            for _, (typ, target) in slide_rels.items():
                if typ.endswith("/slideLayout"):
                    lp = _ppt_resolve(sn, target)
                    if lp not in layout_cache:
                        lname, lbg, lph, mstyles, mph = "", "", {}, {}, {}
                        try:
                            lroot = ET.fromstring(z.read(lp))
                            lc = lroot.find(_p("cSld"))
                            lname = (lc.get("name") if lc is not None else "") or ""
                            lbg = _ppt_bg_desc(lroot, colors)
                            lph = _ppt_ph_styles(lroot, colors, fonts)
                        except (KeyError, ET.ParseError):
                            pass
                        for _, (mtyp, mtarget) in _ppt_rels(z, lp).items():
                            if mtyp.endswith("/slideMaster"):
                                mp = _ppt_resolve(lp, mtarget)
                                try:
                                    mroot = ET.fromstring(z.read(mp))
                                    mstyles = _ppt_tx_styles(mroot, colors, fonts)
                                    mph = _ppt_ph_styles(mroot, colors, fonts)
                                except (KeyError, ET.ParseError):
                                    pass
                                break
                        layout_cache[lp] = (lname, lbg, lph, mstyles, mph)
                    layout_name, layout_bg, layout_ph, tx_styles, master_ph = layout_cache[lp]
                    break
            head = ["幻灯片%d" % idx]
            if root.get("show") in ("0", "false"):
                head.append("隐藏页")
            if layout_name:
                head.append("版式=" + layout_name)
            bg = _ppt_bg_desc(root, colors)
            if bg:
                head.append("背景=" + bg)
            elif layout_bg:
                head.append("背景=未直接设置（版式默认：" + layout_bg + "）")
            else:
                head.append("背景=未直接设置")
            head.append(_ppt_transition_desc(root))
            head.append("动画=" + _ppt_anim_desc(root))
            out.append("；".join(head))
            notes = _ppt_notes_text(z, sn)
            if notes:
                out.append("备注: " + notes)
            spTree = root.find(_p("cSld") + "/" + _p("spTree"))
            ctx = {"z": z, "part": sn, "rels": slide_rels, "charts": chart_cache,
                   "layout_ph": layout_ph, "tx_styles": tx_styles, "master_ph": master_ph}
            if spTree is not None:
                out.extend(_ppt_tree_lines(spTree, colors, fonts, "", ctx))
        head_lines = ["总页数=%d" % total]
        meta_bits = []
        if theme_name:
            meta_bits.append("主题=" + theme_name)
        if size_text:
            meta_bits.append(size_text)
        if meta_bits:
            head_lines[0] += "；" + "；".join(meta_bits)
        if total > 30:
            head_lines.append("注意：共 %d 页，仅解析前 30 页，其余 %d 页的内容与设置需人工核对" % (
                total, total - 30))
        return _clip("\n".join(head_lines + out), max_chars)


# ---------------------------------------------------------------- 输入收集与提示词

TEXT_EXTS = ("txt", "csv", "md", "log", "json")
IMAGE_MIMES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
               "webp": "image/webp"}
MAX_IMAGE_BYTES = 6 * 1024 * 1024


def _decode_text(raw):
    """文本文件编码探测：BOM(UTF-8/UTF-16/UTF-32) → 无 BOM UTF-16 → UTF-8 → GB18030"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    if raw.startswith(b"\xff\xfe\x00\x00"):
        return raw.decode("utf-32-le", errors="replace")
    if raw.startswith(b"\x00\x00\xfe\xff"):
        return raw.decode("utf-32-be", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    if len(raw) >= 8:
        sample = raw[:2000]
        if sample.count(0) > len(sample) * 0.25:
            odd_zero = sample[1::2].count(0)
            even_zero = sample[0::2].count(0)
            codec = "utf-16-le" if odd_zero >= even_zero else "utf-16-be"
            return raw.decode(codec, errors="replace")
    for codec in ("utf-8", "gb18030"):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _sniff_ooxml(path, ext):
    """按压缩包内主文档判定真实类型，兼容 .doc/.xls/.ppt 实为 OOXML 或扩展名写错"""
    if ext in ("docx", "xlsx", "pptx"):
        return ext
    try:
        if not zipfile.is_zipfile(path):
            return ext
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "word/document.xml" in names:
                return "docx"
            if "xl/workbook.xml" in names:
                return "xlsx"
            if "ppt/presentation.xml" in names:
                return "pptx"
    except (OSError, zipfile.BadZipFile):
        return ext
    return ext


def collect_inputs(record, op, upload_dir, ai_cfg):
    """返回 (解析事实文本, 图片列表, 提示列表, 是否有可用解析内容)"""
    folder = os.path.join(upload_dir, str(record.get("id") or ""))
    files = op.get("files")
    if not isinstance(files, list) or not files:
        files = []
        if op.get("filename"):
            files = [{"filename": op.get("filename"), "display_name": op.get("display_name")}]
    facts, images, notes = [], [], []
    try:
        max_images = int((ai_cfg or {}).get("max_images") or 4)
    except (TypeError, ValueError):
        max_images = 4
    max_images = max(1, min(max_images, 8))
    vision_model = str((ai_cfg or {}).get("vision_model") or "").strip()
    valid_files = [it for it in files if isinstance(it, dict)]
    per_file = max(4000, MAX_FACTS_CHARS // max(1, len(valid_files)))
    for item in files:
        if not isinstance(item, dict):
            continue
        fname = str(item.get("filename") or "")
        display = str(item.get("display_name") or fname)
        path = os.path.join(folder, os.path.basename(fname))
        if not fname or not os.path.isfile(path):
            notes.append("文件缺失：%s" % display)
            continue
        ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
        actual = _sniff_ooxml(path, ext)
        if actual != ext and actual in ("docx", "xlsx", "pptx"):
            notes.append("提示：文件 %s 的扩展名为 .%s，实际为 %s 格式，已按 %s 解析"
                         % (display, ext or "无", actual, actual))
            ext = actual
        try:
            if ext == "docx":
                facts.append("【文件 %s｜Word(docx) 内容与格式解析】\n%s"
                             % (display, extract_docx(path, per_file)))
            elif ext == "xlsx":
                facts.append("【文件 %s｜Excel(xlsx) 内容解析】\n%s"
                             % (display, extract_xlsx(path, per_file)))
            elif ext == "pptx":
                facts.append("【文件 %s｜PowerPoint(pptx) 内容解析】\n%s"
                             % (display, extract_pptx(path, per_file)))
            elif ext in TEXT_EXTS:
                with open(path, "rb") as fh:
                    raw = fh.read(300000)
                txt = _decode_text(raw)
                limit = min(8000, per_file)
                if len(txt) > limit:
                    notes.append("文本文件 %s 较长，仅解析前 %d 字" % (display, limit))
                facts.append("【文件 %s｜%s 文本】\n%s"
                             % (display, ext.upper(), _clip(txt, limit)))
            elif ext in IMAGE_MIMES:
                if not vision_model:
                    if len(images) < max_images:
                        images.append({"name": display, "mime": "", "b64": "", "skipped": True})
                    else:
                        notes.append("图片数量超过 %d 张，已忽略：%s" % (max_images, display))
                    continue
                if len([im for im in images if not im.get("skipped")]) >= max_images:
                    notes.append("图片数量超过 %d 张，已忽略：%s" % (max_images, display))
                    continue
                if os.path.getsize(path) > MAX_IMAGE_BYTES:
                    notes.append("图片过大（>%dMB）未送模型：%s"
                                 % (MAX_IMAGE_BYTES // (1024 * 1024), display))
                    continue
                with open(path, "rb") as fh:
                    b64 = base64.b64encode(fh.read()).decode("ascii")
                images.append({"name": display, "mime": IMAGE_MIMES[ext], "b64": b64})
                facts.append("【图片 %s】内容见随附图片（模型按图片视觉内容识别）" % display)
            else:
                hint = ""
                if ext in ("doc", "xls", "ppt"):
                    hint = "（旧版 Office 二进制格式，请另存为 .%sx 后重新上传）" % ext
                notes.append("文件 %s（.%s）暂不支持自动解析%s，请人工核对"
                             % (display, ext or "无扩展名", hint))
        except Exception as exc:  # 单个文件解析失败不影响其他文件
            notes.append("文件 %s 解析失败：%s" % (display, exc))
    usable_images = [im for im in images if not im.get("skipped")]
    skipped_images = len(images) - len(usable_images)
    if skipped_images:
        notes.append("共上传 %d 张图片，但未配置视觉模型（系统设置 → AI 阅卷设置），"
                     "图片内容无法识别，涉及图片的评分要点需人工核对" % skipped_images)
    text = "\n\n".join(facts)
    if len(text) > MAX_FACTS_CHARS:
        text = text[:MAX_FACTS_CHARS] + "\n…（解析结果过长已截断）"
        notes.append("解析内容过长已截断，未覆盖部分的评分要点需人工核对")
    if notes:
        text += "\n\n【解析限制/提示】\n" + "\n".join("- " + n for n in notes)
    return text, usable_images, notes, bool(facts)


def item_caps(requirements, max_points):
    """从评分要点文字里解析单项上限（“共 X 分”“（X分）”“满分 X 分”），解析不到按本题满分兜底"""
    caps = []
    for req in requirements:
        text = str(req)
        cap = None
        for pat in (r"共\s*(\d+(?:\.\d+)?)\s*分",
                    r"[（(]\s*(?:共\s*)?(\d+(?:\.\d+)?)\s*分\s*[)）]",
                    r"满分\s*(\d+(?:\.\d+)?)\s*分"):
            m = re.search(pat, text)
            if m:
                try:
                    cap = float(m.group(1))
                except ValueError:
                    cap = None
                if cap is not None:
                    break
        if cap is None:
            cap = float(max_points)
        caps.append(min(cap, float(max_points)))
    return caps


SYSTEM_PROMPT = (
    "你是高校《计算机文化基础》课程的实操题阅卷老师。必须严格依据题目要求、评分要点和学生文件的解析事实打分，"
    "不得臆测解析事实中不存在的信息；解析事实写“未显式指定”“未直接设置”“未解析”或缺少某项证据时，"
    "该评分点不得给分，并在理由中注明需人工核对。"
    "逐项对照、先找证据再定分：格式类要点核对具体字体、字号、加粗、颜色、对齐、行距、缩进、项目符号、边框、底纹、合并单元格、"
    "数字格式、切换效果、自动换片时间等数值或名称；内容类要点核对文字、公式、数值、图表类型、数据系列与图片描述是否与要求一致；"
    "部分满足只给对应部分分，不因整体印象给分。解析事实中标注“继承格式”“来自样式”“版式默认”的属性按实际生效格式判定；"
    "标注“需人工核对”或“内容未解析”的项目不得臆断。"
    "批阅 PowerPoint 时逐项核对解析事实中的字体、字号、加粗、对齐、行距、文本框内容、项目符号、形状与填充/边框、表格合并/字号/底纹、"
    "背景填充、文字颜色、切换效果、自动换片时间、动画、备注、主题、页数和版式。"
    "输出必须是严格合法的 JSON 对象，不要输出任何解释文字或 markdown 代码块。"
)


def _parse_json(content):
    txt = (content or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[A-Za-z]*\s*", "", txt)
        txt = re.sub(r"\s*```\s*$", "", txt)
    try:
        data = json.loads(txt)
    except ValueError:
        start, end = txt.find("{"), txt.rfind("}")
        if start < 0 or end <= start:
            raise AIGradeError("AI 未返回 JSON：%s" % txt[:200])
        try:
            data = json.loads(txt[start:end + 1])
        except ValueError:
            raise AIGradeError("AI 返回的 JSON 解析失败：%s" % txt[:200])
    if not isinstance(data, dict):
        raise AIGradeError("AI 返回的 JSON 结构不正确")
    return data


def _normalize(data, caps, max_points):
    raw = data.get("items")
    if raw is None:
        raw = data.get("scores")
    if isinstance(raw, dict):
        mapped = []
        for i in range(len(caps)):
            entry = raw.get(str(i), raw.get(i))
            if entry is None:
                raise AIGradeError("AI 返回缺少评分要点 %d" % (i + 1))
            if not isinstance(entry, dict):
                entry = {"score": entry}
            entry = dict(entry)
            entry.setdefault("index", i)
            mapped.append(entry)
        raw = mapped
    if not isinstance(raw, list):
        raise AIGradeError("AI 返回中缺少评分要点得分列表")
    if len(raw) != len(caps):
        raise AIGradeError("AI 返回的评分要点数量（%d）与题目要点数量（%d）不一致" % (len(raw), len(caps)))
    scores, reasons = [], []
    for i, (entry, cap) in enumerate(zip(raw, caps)):
        if isinstance(entry, dict):
            score, reason = entry.get("score"), str(entry.get("reason") or "").strip()
        else:
            score, reason = entry, ""
        try:
            value = round(float(score), 1)
        except (TypeError, ValueError):
            raise AIGradeError("AI 返回第 %d 项的分数格式不正确" % (i + 1))
        scores.append(max(0.0, min(cap, value)))
        reasons.append(reason[:500])
    total = round(sum(scores), 1)
    if total > max_points and total > 0:
        factor = max_points / total
        scores = [round(v * factor, 1) for v in scores]
        total = round(sum(scores), 1)
        while total > max_points:
            idx = max(range(len(scores)), key=lambda k: scores[k])
            if scores[idx] <= 0:
                break
            scores[idx] = round(max(0.0, scores[idx] - 0.1), 1)
            total = round(sum(scores), 1)
    return scores, reasons


def is_configured(ai_cfg):
    cfg = ai_cfg or {}
    return bool(cfg.get("enabled") and str(cfg.get("api_key") or "").strip()
                and str(cfg.get("base_url") or "").strip()
                and str(cfg.get("model") or "").strip())


def _chat(messages, ai_cfg, model):
    base = str(ai_cfg.get("base_url") or "").strip().rstrip("/")
    key = str(ai_cfg.get("api_key") or "").strip()
    if not base or not key or not model:
        raise AIGradeError("AI 配置不完整：需要接口地址、API Key 与模型名称")
    url = base + "/chat/completions"
    payload = {"model": model, "messages": messages, "temperature": 0}
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key}, method="POST")
    timeout = int(ai_cfg.get("timeout") or 90)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise AIGradeError("AI 接口返回错误 %s：%s" % (exc.code, detail or exc.reason))
    except Exception as exc:
        raise AIGradeError("AI 接口请求失败：%s" % exc)
    try:
        result = json.loads(body)
        content = result["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise AIGradeError("AI 返回格式异常：%s" % body[:300])
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise AIGradeError("AI 返回内容为空")
    return content


def list_models(ai_cfg, base_url=None, api_key=None):
    """调用 OpenAI 兼容接口的 /models 拉取模型列表，供后台下拉选择"""
    cfg = ai_cfg or {}
    base = str(base_url or cfg.get("base_url") or "").strip().rstrip("/")
    key = str(api_key or cfg.get("api_key") or "").strip()
    if not base:
        raise AIGradeError("请先填写 API 地址（Base URL）")
    if not re.match(r"^https?://", base):
        raise AIGradeError("API 地址必须以 http:// 或 https:// 开头")
    headers = {"Accept": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(base + "/models", headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise AIGradeError("拉取模型失败：API Key 无效或无权限（HTTP %s）" % exc.code)
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise AIGradeError("拉取模型失败（HTTP %s）：%s" % (exc.code, detail or exc.reason))
    except Exception as exc:
        raise AIGradeError("无法连接 API 地址：%s" % exc)
    try:
        data = json.loads(body)
    except ValueError:
        raise AIGradeError("接口返回不是 JSON：%s" % body[:200])
    raw = []
    if isinstance(data, dict):
        for name in ("data", "models", "result"):
            if isinstance(data.get(name), list):
                raw = data[name]
                break
    elif isinstance(data, list):
        raw = data
    models = []
    for item in raw:
        if isinstance(item, str):
            mid = item
        elif isinstance(item, dict):
            mid = item.get("id") or item.get("model") or item.get("name") or ""
        else:
            mid = ""
        mid = str(mid).strip()
        if mid and mid not in models and len(mid) <= 120:
            models.append(mid)
    if not models:
        raise AIGradeError("该接口未返回可用模型，请确认 Base URL 是否正确（通常以 /v1 结尾）")
    return sorted(models, key=lambda x: x.lower())


def grade_operation(record, op, upload_dir, ai_cfg):
    """对单个学生的单道实操题做 AI 预评，返回 scores/reasons/summary/model/notes"""
    if not is_configured(ai_cfg):
        raise AIGradeError("AI 未配置：请在后台“系统设置 → AI 阅卷设置”中填写 API Key、接口地址、模型并勾选启用")
    requirements = [str(x) for x in (op.get("requirements") or [])]
    if not requirements:
        raise AIGradeError("该题没有评分要点，无法 AI 评分")
    try:
        max_points = float(op.get("max_points") or 0)
    except (TypeError, ValueError):
        raise AIGradeError("题目满分不合法")
    if max_points <= 0:
        raise AIGradeError("题目满分不合法")
    facts, images, notes, has_content = collect_inputs(record, op, upload_dir, ai_cfg)
    if not has_content and not images:
        detail = "；".join(notes) if notes else "未找到上传文件"
        raise AIGradeError("没有可分析的成果文件：%s" % detail)
    caps = item_caps(requirements, max_points)
    req_lines = ["%d. %s （本项上限 %g 分）" % (i + 1, req, caps[i])
                 for i, req in enumerate(requirements)]
    user_text = (
        "【题目】%s\n%s\n\n【评分要点】\n%s\n\n【学生上传文件解析事实】\n%s\n\n"
        "【输出要求】\n只输出一个 JSON 对象，不要 markdown 代码块。格式：\n"
        '{"items":[{"index":0,"score":1.5,"reason":"给分/扣分依据，引用文件中的具体证据"}],'
        '"summary":"一两句话总评"}\n'
        "规则：\n"
        "- items 必须正好 %d 项，index 从 0 开始依次对应各评分要点\n"
        "- 每项 score 取 0 到本项上限之间（保留 1 位小数）\n"
        "- 各项得分合计不得超过 %g 分\n"
        "- 解析事实中写“未显式指定/未直接设置/未解析/内容未解析”的项目不得假设满足，给 0 分并注明需人工核对\n"
        "- 解析事实中标注“继承格式/来自样式/版式默认”的属性按实际生效格式判定\n"
        "- 每项理由必须引用解析事实中的具体证据（文字、数值、属性）；缺少证据时给 0 分并注明需人工核对\n"
        % (op.get("title") or "", op.get("task") or "", "\n".join(req_lines),
           facts or "（无文本解析结果，仅见随附图片）", len(requirements), max_points)
    )
    model = str(ai_cfg.get("model") or "").strip()
    if images:
        vision_model = str(ai_cfg.get("vision_model") or "").strip()
        if vision_model:
            model = vision_model
        content_parts = [{"type": "text", "text": user_text}]
        for img in images:
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": "data:%s;base64,%s" % (img["mime"], img["b64"])},
            })
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": content_parts}]
    else:
        messages = [{"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_text}]
    content = _chat(messages, ai_cfg, model)
    data = _parse_json(content)
    scores, reasons = _normalize(data, caps, max_points)
    summary = str(data.get("summary") or "").strip()[:1000]
    manual = []
    for note in notes:
        text = str(note).strip()
        if text and not text.startswith("提示：") and text not in manual:
            manual.append(text)
    for i, reason in enumerate(reasons):
        if any(k in reason for k in ("人工核对", "人工复核", "人工判断", "需核实", "无法确认", "无法判断")):
            text = "第 %d 项评分要点：%s" % (i + 1, reason[:300])
            if text not in manual:
                manual.append(text)
    return {"scores": scores, "total": round(sum(scores), 1), "reasons": reasons,
            "summary": summary, "model": model, "notes": notes,
            "manual_review": manual, "needs_manual": bool(manual)}
