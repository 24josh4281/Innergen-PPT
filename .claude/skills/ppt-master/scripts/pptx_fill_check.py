#!/usr/bin/env python3
"""
PPT Master - PPTX text fill check (CB08–CB11 on a finished .pptx)

The same rules as content_balance_check.py CB08–CB11, measured on the
DrawingML of an exported or hand-edited deck, so a deck the user changed in
PowerPoint can be checked without its SVG source:

  CB08 개체 안 여백 — multi-line text fills < 60% of its box's inner height
       (row of same-size boxes judged by its fullest box)
  CB09 표 행 여백 — multi-line table row whose fullest cell fills < 50%
  CB10 상자 글 작음 — multi-line box/cell text below 8 pt on a 10-inch slide
       (scaled with the slide width)
  CB11 표 정렬 섞임 — one non-TOC table mixes left and centred body cells
       (2026-12-07 user: one table, one alignment); `--fix` centres them
  CB12 같은 묶음 글자 크기 불일치 (ERROR) — boxes of one shape (same fill,
       width and height) carry different body sizes; `--fix` never grows one
       box alone: a size step goes to every sibling or none (2026-12-04 user)

Fill = Σ(lines × line pitch + space before) ÷ (height − top/bottom inset).
Lines are estimated from the box width (Hangul ≈ 0.93 em, Latin ≈ 0.5 em);
PowerPoint's single line is taken as 1.2 × size (checked against PowerPoint's
own BoundHeight on the 고객사 B 최종보고 tables). Thresholds live in
content_balance_check.py so the SVG gate and this check agree.

Usage:
    python3 scripts/pptx_fill_check.py deck.pptx [--pages 3,5-9] [--json out.json] [--strict]

`--strict` exits 1 when an ERROR (CB08, CB09, CB11, CB12) is left (use it as an export gate).

Dependencies: lxml
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
import zipfile
from pathlib import Path

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import content_balance_check as cb  # noqa: E402

NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "p": "http://schemas.openxmlformats.org/presentationml/2006/main"}
PT = 12700                      # EMU per point
SINGLE = 1.2                    # PowerPoint single line ≈ 1.2 × size
DEF_SIZE = 18.0


def _q(el, path):
    return el.find(path, NS)


def _char_em(ch: str) -> float:
    if unicodedata.east_asian_width(ch) in "WF":
        return 0.93
    if ch == " ":
        return 0.25
    if ch.isdigit():
        return 0.56
    return 0.62 if ch.isupper() else 0.5


def _para(p, width_pt: float) -> dict:
    """lines, pitch (pt), space before (pt), size (pt), algn, text, widest line (pt)."""
    szs = [int(r.get("sz")) / 100 for r in p.iter("{%s}rPr" % NS["a"]) if r.get("sz")]
    end = _q(p, "a:endParaRPr")
    if not szs and end is not None and end.get("sz"):
        szs = [int(end.get("sz")) / 100]
    size = max(szs) if szs else DEF_SIZE
    ppr = _q(p, "a:pPr")
    pitch = SINGLE * size
    bef = 0.0
    if ppr is not None:
        x = _q(ppr, "a:lnSpc/a:spcPct")
        if x is not None:
            pitch = SINGLE * size * int(x.get("val")) / 100000
        x = _q(ppr, "a:lnSpc/a:spcPts")
        if x is not None:
            pitch = int(x.get("val")) / 100
        x = _q(ppr, "a:spcBef/a:spcPts")
        if x is not None:
            bef = int(x.get("val")) / 100
    segs, cur = [], ""
    for el in p:
        tag = etree.QName(el).localname
        if tag == "br":
            segs.append(cur)
            cur = ""
        elif tag in ("r", "fld"):
            cur += "".join(t.text or "" for t in el.iter("{%s}t" % NS["a"]))
    segs.append(cur)
    text = "".join(segs)
    widths = [sum(_char_em(c) for c in s) * size for s in segs]
    lines = sum(max(1, -(-int(w) // max(1, int(width_pt)))) for w in widths) if text.strip() else 0
    return {"lines": lines, "pitch": pitch, "bef": bef if lines else 0.0, "size": size,
            "algn": ppr.get("algn") if ppr is not None else None, "text": text,
            "widest": min(max(widths, default=0.0), width_pt)}


def _block(paras: list[dict]) -> tuple[int, float, float]:
    """(lines, block height pt, min size pt) of non-empty paragraphs."""
    ps = [p for p in paras if p["lines"]]
    if not ps:
        return 0, 0.0, 0.0
    h = sum(p["lines"] * p["pitch"] for p in ps) + sum(p["bef"] for p in ps[1:])
    return sum(p["lines"] for p in ps), h, min(p["size"] for p in ps)


def _ins(bp, key, default):
    return int(bp.get(key)) / PT if bp is not None and bp.get(key) is not None else default


def _visible(sp) -> bool:
    sppr = _q(sp, "p:spPr")
    if sppr is None:
        return False
    if _q(sppr, "a:solidFill") is not None or _q(sppr, "a:gradFill") is not None:
        return True
    ln = _q(sppr, "a:ln")
    return bool(ln is not None and _q(ln, "a:noFill") is None and len(ln))


def _xfrm(el):
    off = el.find(".//a:xfrm/a:off", NS)
    ext = el.find(".//a:xfrm/a:ext", NS)
    if off is None or ext is None:
        off = el.find("p:xfrm/a:off", NS)
        ext = el.find("p:xfrm/a:ext", NS)
    if off is None or ext is None:
        return None
    return (int(off.get("x")) / PT, int(off.get("y")) / PT, int(ext.get("cx")) / PT, int(ext.get("cy")) / PT)


def _suggest(n: int, size: float, inner: float, free_w: float, widest: float, scale: float) -> str:
    new = size
    for target in (cb.BODY_STEP_PT * scale, cb.BODY_MIN_PT * scale):
        if target > new and widest * target / size <= free_w:
            new = target
            break
    p = max(SINGLE * new, min(cb.BOX_PITCH * new, inner * cb.FILL_GOAL / max(1, n)))
    fill = n * p / inner
    steps = [f"글자 {size:g}→{new:g}pt"] if new > size + 0.05 else []
    steps.append(f"줄간격 {p / new / SINGLE * 100:.0f}%")
    tail = "" if fill >= cb.BOX_FILL_MIN else ", 그래도 남으면 상자 높이를 줄여 본문 영역에 돌려주세요"
    return " · ".join(steps) + f"로 약 {min(fill, 1.0):.0%}" + tail


def _fill(sp) -> str | None:
    c = sp.find("p:spPr/a:solidFill/*", NS)
    return None if c is None else (c.get("val") or "").upper()


def _body_pt(rec: dict) -> float:
    """Body size of a box: the size most of its lines use (rounded to 0.1 pt)."""
    count: dict[float, int] = {}
    for part in rec["parts"]:
        for p in part[4]:
            if p["lines"]:
                s = round(p["size"], 1)
                count[s] = count.get(s, 0) + p["lines"]
    return max(count, key=lambda s: (count[s], -s)) if count else 0.0


def _first_text(rec: dict) -> str:
    return next((p["text"] for part in rec["parts"] for p in part[4] if p["text"].strip()), "")


def check_slide(root, sw: float, sh: float, page: int) -> list[dict]:
    scale = sw / 720.0                           # 10-inch slide = 720 pt
    floor = cb.BODY_MIN_PT * scale
    out: list[dict] = []
    shapes = []
    for sp in root.iter("{%s}sp" % NS["p"]):
        g = _xfrm(sp)
        if g is None:
            continue
        shapes.append((sp, g, _visible(sp)))
    containers = [(sp, g) for sp, g, vis in shapes
                  if vis and g[2] >= 30 * scale and g[3] >= 19 * scale and not (g[2] >= sw * 0.9 and g[3] >= sh * 0.5)]
    boxes: dict[int, dict] = {}                  # container id → measured text
    for sp, g, vis in shapes:
        tb = _q(sp, "p:txBody")
        if tb is None:
            continue
        bp = _q(tb, "a:bodyPr")
        l, t, r, _b = (_ins(bp, k, d) for k, d in (("lIns", 7.2), ("tIns", 3.6), ("rIns", 7.2), ("bIns", 3.6)))
        free_w = max(1.0, g[2] - l - r)
        wrap_w = 1e9 if bp is not None and bp.get("wrap") == "none" else free_w
        paras = [_para(p, wrap_w) for p in tb.findall("a:p", NS)]
        n, h, smin = _block(paras)
        if not n:
            continue
        if vis and any(c is sp for c, _ in containers):
            host, hg = sp, g
            top = g[1] + t
        else:                                    # overlay text box: measure against the box under it
            cx, cy = g[0] + g[2] / 2, g[1] + g[3] / 2
            under = [(c, cg) for c, cg in containers
                     if cg[0] - 0.5 <= cx <= cg[0] + cg[2] + 0.5 and cg[1] - 0.5 <= cy <= cg[1] + cg[3] + 0.5]
            if not under:
                continue
            host, hg = min(under, key=lambda u: u[1][2] * u[1][3])
            top = g[1] + t
        rec = boxes.setdefault(id(host), {"g": hg, "parts": [], "free_w": free_w, "host": host})
        widest = max((p["widest"] for p in paras), default=0.0)
        rec["parts"].append((top, top + h, n, smin, paras, widest))
        rec.setdefault("els", []).append({"sp": sp, "g": g, "wrap_w": wrap_w, "overlay": host is not sp})
        rec["free_w"] = min(rec["free_w"], free_w)
    rows: dict[tuple, list[tuple[dict, float, int]]] = {}
    for rec in boxes.values():
        parts = rec["parts"]
        n = sum(p[2] for p in parts)
        g = rec["g"]
        inner = max(1.0, g[3] - 2 * cb.BOX_INSET_Y * 0.75)
        if len(parts) == 1:
            block = parts[0][1] - parts[0][0]
        else:
            block = max(p[1] for p in parts) - min(p[0] for p in parts)
        rec.update(n=n, fill=block / inner, inner=inner, smin=min(p[3] for p in parts))
        rows.setdefault((round(g[1] / 1.5), round(g[3] / 1.5)), []).append((rec, rec["fill"], n))
    small = 0
    for members in rows.values():
        multi = [m for m in members if m[2] >= 2]
        if not multi:
            continue
        small += sum(1 for m in multi if m[0]["smin"] < floor - 0.05)
        rec, best, _ = max(multi, key=lambda m: m[1])
        if best >= cb.BOX_FILL_MIN:
            continue
        paras = [p for part in rec["parts"] for p in part[4] if p["lines"]]
        size = max(p["size"] for p in paras)
        g = rec["g"]
        what = f"상자 {len(members)}개(같은 줄, 높이 {g[3]:.0f}pt)" if len(members) > 1 else f"상자(높이 {g[3]:.0f}pt)"
        widest = max(part[5] for part in rec["parts"])
        out.append({"code": "CB08", "page": page, "fill": round(best, 2),
                    "msg": f"{what} 글이 상자 높이의 {best:.0%}만 채움('{paras[0]['text'][:14]}…') — "
                           + _suggest(rec["n"], size, rec["inner"], rec["free_w"], widest, scale),
                    "_group": [m[0] for m in multi], "_scale": scale})
    # ---- CB12: same-shape boxes (fill + width + height) must share one body size (2026-12-04 user)
    shapes_of: dict[tuple, list[dict]] = {}
    for rec in boxes.values():
        g = rec["g"]
        shapes_of.setdefault((_fill(rec["host"]), round(g[2] / 1.5), round(g[3] / 1.5)), []).append(rec)
    for recs in shapes_of.values():
        if len(recs) < 2 or not any(r["n"] >= 2 for r in recs):
            continue
        sizes = [(_body_pt(r), r) for r in recs]
        lo, hi = min(s for s, _ in sizes), max(s for s, _ in sizes)
        if hi - lo <= 0.25:
            continue
        sizes.sort(key=lambda sr: (sr[1]["g"][1], sr[1]["g"][0]))
        detail = ", ".join(f"'{_first_text(r)[:10]}' {s:g}pt" for s, r in sizes)
        out.append({"code": "CB12", "page": page, "fill": None,
                    "msg": f"같은 묶음 상자 {len(recs)}개의 글자 크기가 다름({detail}) — 한 크기로 맞추고, "
                           "남는 여백은 줄간격(최대 150%)이나 상자 높이로 채우세요(상자마다 글자 키우기 금지)"})
    # ---- tables
    for gf in root.iter("{%s}graphicFrame" % NS["p"]):
        tbl = gf.find(".//a:tbl", NS)
        if tbl is None:
            continue
        name = gf.find(".//p:cNvPr", NS).get("name")
        is_toc = bool(re.search(r"toc|목차", name or "", re.I))
        cols = [int(c.get("w")) / PT for c in tbl.findall("a:tblGrid/a:gridCol", NS)]
        trs = tbl.findall("a:tr", NS)
        col_cells: dict[int, list] = {}
        for ri, tr in enumerate(trs):
            rh = int(tr.get("h")) / PT
            best, n_max, row_sizes = 0.0, 0, []
            ci = 0
            for tc in tr.findall("a:tc", NS):
                span = int(tc.get("gridSpan", "1"))
                w = sum(cols[ci:ci + span])
                j = ci
                ci += span
                if tc.get("hMerge") or tc.get("vMerge") or int(tc.get("rowSpan", "1")) > 1:
                    continue
                pr = _q(tc, "a:tcPr")
                ml = _ins(pr, "marL", 7.2)
                mr = _ins(pr, "marR", 7.2)
                mt = _ins(pr, "marT", 3.6)
                mb = _ins(pr, "marB", 3.6)
                paras = [_para(p, max(1.0, w - ml - mr)) for p in tc.findall("a:txBody/a:p", NS)]
                n, h, smin = _block(paras)
                if not n:
                    continue
                if ri > 0:
                    col_cells.setdefault(j, []).append(paras)
                n_max = max(n_max, n)
                if n >= 2:
                    row_sizes.append(smin)
                best = max(best, h / max(1.0, rh - mt - mb))
            small += sum(1 for s in row_sizes if s < floor - 0.05)
            if n_max >= 2 and best < cb.TABLE_FILL_MIN:
                out.append({"code": "CB09", "page": page, "fill": round(best, 2),
                            "msg": f"표 '{name}' {ri + 1}행(높이 {rh:.0f}pt) 여러 줄 칸 글이 {best:.0%}만 채움 — "
                                   "글자 한 단계 키우기 · 줄간격 150%, 그래도 남으면 행 높이를 줄여 본문 영역에 돌려주세요"})
        # CB11 (2026-12-07 user rule): one table, one alignment — mixed left/centred columns read as unfinished.
        seen: dict[str, int] = {}
        for cells in col_cells.values():
            for ps in cells:
                for p in ps:
                    if p["text"].strip():
                        a = p["algn"] or "l"
                        seen[a] = seen.get(a, 0) + 1
        if len(seen) > 1 and not is_toc:
            out.append({"code": "CB11", "page": page, "fill": None,
                        "msg": f"표 '{name}' 정렬이 섞임(" + " · ".join(f"{a} {n}칸" for a, n in sorted(seen.items()))
                               + ") — 표 하나는 한 정렬(가운데)로 통일(--fix가 가운데로 맞춤)"})
    if small:
        out.append({"code": "CB10", "page": page, "fill": None,
                    "msg": f"여러 줄 상자·칸 글 {small}곳이 {floor:g}pt 미만 — 본문은 {floor:g}pt 이상, 칸이 남으면 {cb.BODY_STEP_PT * scale:g}pt"})
    return out


# ---- --fix: apply the user's recipe to a CB08 row group -----------------------
FIX_MAX_FILL = 0.92                     # never fill a box past this (no overflow)
FIX_TARGET = 0.78


def _retype(tb, f: float, pct: int | None) -> None:
    """Scale run sizes by f (0.5 pt steps) and set every paragraph to pct% line spacing."""
    for tag in ("rPr", "endParaRPr", "defRPr"):
        for r in tb.iter("{%s}%s" % (NS["a"], tag)):
            if r.get("sz"):
                r.set("sz", str(int(round(int(r.get("sz")) * f / 50.0)) * 50))
    if pct is None:
        return
    for p in tb.findall("a:p", NS):
        ppr = _q(p, "a:pPr")
        if ppr is None:
            ppr = etree.SubElement(p, "{%s}pPr" % NS["a"])
            p.remove(ppr)
            p.insert(0, ppr)
        old = _q(ppr, "a:lnSpc")
        if old is not None:
            ppr.remove(old)
        ln = etree.Element("{%s}lnSpc" % NS["a"])
        etree.SubElement(ln, "{%s}spcPct" % NS["a"]).set("val", str(pct * 1000))
        ppr.insert(0, ln)                    # lnSpc comes first in CT_TextParagraphProperties
        bef = _q(ppr, "a:spcBef/a:spcPts")
        if bef is not None:
            bef.set("val", str(int(round(int(bef.get("val")) * f))))


def _measure(rec: dict, f: float, pct: int | None) -> tuple[float, int]:
    """(fill, lines) of a box after _retype on copies."""
    tot_h, tot_n = 0.0, 0
    for el in rec["els"]:
        tb = etree.fromstring(etree.tostring(_q(el["sp"], "p:txBody")))
        _retype(tb, f, pct)
        n, h, _ = _block([_para(p, el["wrap_w"]) for p in tb.findall("a:p", NS)])
        tot_h += h
        tot_n += n
    return tot_h / rec["inner"], tot_n


def _size0(group: list[dict]) -> float:
    return max(p["size"] for r in group for part in r["parts"] for p in part[4] if p["lines"])


def _column_twins(root, groups: list[list[dict]], size0: float) -> bool:
    """True when a box outside these rows is a sibling — same fill and either the same column
    (x + width) or the same shape (width + height, CB12) — with the same body size. Then only
    line spacing may change, so siblings never mix text sizes (2026-12-03/04 user rule)."""
    fill = _fill
    mine = {id(el["sp"]) for g in groups for r in g for el in r["els"]}
    mine |= {id(r["host"]) for g in groups for r in g}
    cols = {(r["g"][0], r["g"][2], r["g"][3], fill(r["host"])) for g in groups for r in g}
    hosts = [(c, cg) for c, cg in ((sp, _xfrm(sp)) for sp in root.iter("{%s}sp" % NS["p"])) if cg]
    for sp in root.iter("{%s}sp" % NS["p"]):
        if id(sp) in mine:
            continue
        g, tb = _xfrm(sp), _q(sp, "p:txBody")
        if g is None or tb is None:
            continue
        host = sp
        if fill(sp) is None:                 # overlay text box: the smallest filled shape under it
            cx, cy = g[0] + g[2] / 2, g[1] + g[3] / 2
            under = [(c, cg) for c, cg in hosts if fill(c) is not None and
                     cg[0] <= cx <= cg[0] + cg[2] and cg[1] <= cy <= cg[1] + cg[3]]
            if under:
                host, g = min(under, key=lambda u: u[1][2] * u[1][3])
        if not any(abs(g[2] - w) <= 1.5 and fill(host) == f and (abs(g[0] - x) <= 1.5 or abs(g[3] - h) <= 1.5)
                   for x, w, h, f in cols):
            continue
        sizes = [p["size"] for p in (_para(p, 1e9) for p in tb.findall("a:p", NS)) if p["lines"]]
        if sizes and abs(max(sizes) - size0) <= 0.3:
            return True
    return False


def fix_family(groups: list[list[dict]], scale: float, lock_size: bool = False) -> list[str]:
    """Rows on one page that start from the same body size get ONE size and line spacing
    (user's order: text up to +2 pt on a 0.5 pt grid, then up to 1.5 lines), keeping every
    box's line count and staying under FIX_MAX_FILL. `lock_size` keeps the text size (column
    siblings outside the rows). Returns one note per row."""
    if any(len(r["els"]) != 1 for g in groups for r in g):
        return ["건너뜀: 한 상자에 글상자가 여러 개 — 직접 고치세요"] * len(groups)
    size0 = _size0(groups[0])
    recs = [r for g in groups for r in g]
    base = {id(r): _measure(r, 1.0, None) for r in recs}
    grid = {k * 0.5 * scale for k in range(16, 25)}          # 8 … 12 pt on a 10-inch slide
    sizes = [size0] if lock_size else sorted({size0} | {s for s in grid if size0 - 0.01 <= s <= size0 + 2.01})
    best = None
    for s in sizes:
        f = s / size0
        for pct in (None, 100, 110, 120, 130, 140, 150):
            res = {id(r): _measure(r, f, pct) for r in recs}
            if any(res[id(r)][1] > base[id(r)][1] for r in recs):
                continue                     # a new wrap: keep the user's line breaks
            tops = [max(res[id(r)][0] for r in g) for g in groups]
            if max(tops) > FIX_MAX_FILL:
                continue
            key = (-sum(abs(min(t, 0.85) - FIX_TARGET) for t in tops), s, pct or 0)
            if best is None or key > best[0]:
                best = (key, s, f, pct, tops)
    before = [max(base[id(r)][0] for r in g) for g in groups]
    if best is None or all(t <= b + 0.02 for t, b in zip(best[4], before)):
        return ["건너뜀: 줄바꿈 없이 키울 여유 없음 — 상자 높이를 줄이세요"] * len(groups)
    _, s, f, pct, tops = best
    for r in recs:
        _apply(r, f, pct)
    return [f"글자 {size0:g}→{s:g}pt · 줄간격 {pct or '유지'}{'%' if pct else ''} → 채움 {t:.0%}" for t in tops]


def _apply(r: dict, f: float, pct: int | None) -> None:
    el = r["els"][0]
    _retype(_q(el["sp"], "p:txBody"), f, pct)
    if el["overlay"]:                        # let the text box take the whole host box, centered
        hg = r["g"]
        off = el["sp"].find(".//a:xfrm/a:off", NS)
        ext = el["sp"].find(".//a:xfrm/a:ext", NS)
        off.set("y", str(int(round(hg[1] * PT))))
        ext.set("cy", str(int(round(hg[3] * PT))))
        _q(_q(el["sp"], "p:txBody"), "a:bodyPr").set("anchor", "ctr")


def center_tables(root) -> int:
    """CB11 fix: every paragraph of every non-TOC table on the slide centred. Returns paragraphs changed."""
    n = 0
    for gf in root.iter("{%s}graphicFrame" % NS["p"]):
        nv = _q(gf, "p:nvGraphicFramePr/p:cNvPr")
        if nv is not None and re.search(r"toc|목차", nv.get("name") or "", re.I):
            continue
        for p in gf.iter("{%s}p" % NS["a"]):
            if not "".join(t.text or "" for t in p.iter("{%s}t" % NS["a"])).strip():
                continue
            ppr = p.find("a:pPr", NS)
            if ppr is None:
                ppr = etree.SubElement(p, "{%s}pPr" % NS["a"])
                p.remove(ppr)
                p.insert(0, ppr)
            if ppr.get("algn") != "ctr":
                ppr.set("algn", "ctr")
                n += 1
    return n


def fix(path: Path, out: Path, pages: str | None = None) -> list[str]:
    """Write a copy of `path` with CB08 groups re-typed and CB11 tables centred. The source file is never changed."""
    if out.resolve() == path.resolve():
        raise SystemExit("--fix 는 원본을 덮어쓰지 않습니다: 다른 파일 이름을 주세요")
    z = zipfile.ZipFile(path)
    pres = etree.fromstring(z.read("ppt/presentation.xml"))
    sz = _q(pres, "p:sldSz")
    sw, sh = int(sz.get("cx")) / PT, int(sz.get("cy")) / PT
    rels = etree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels}
    order = [target[s.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")]
             for s in pres.findall("p:sldIdLst/p:sldId", NS)]
    keep = _pages(pages, len(order))
    changed: dict[str, bytes] = {}
    log = []
    for i, t in enumerate(order, 1):
        if i not in keep:
            continue
        name = t if t.startswith("ppt/") else "ppt/" + t.lstrip("/").replace("ppt/", "", 1)
        root = etree.fromstring(z.read(name))
        found = check_slide(root, sw, sh, i)
        if any(f["code"] == "CB11" for f in found):
            log.append(f"p{i}: 표 정렬 통일 → 가운데 {center_tables(root)}칸")
            changed[name] = b""
        hits = [f for f in found if f["code"] == "CB08"]
        if not hits:
            if name in changed:
                changed[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            continue
        families: dict[float, list[dict]] = {}
        for f in hits:
            families.setdefault(round(_size0(f["_group"]), 1), []).append(f)
        for fam in families.values():
            groups = [f["_group"] for f in fam]
            twins = _column_twins(root, groups, _size0(groups[0]))
            notes = fix_family(groups, fam[0]["_scale"], lock_size=twins)
            if twins:
                notes = [n + " (같은 열 상자와 글자 크기 맞춤)" for n in notes]
            for f, note in zip(fam, notes):
                log.append(f"p{i}: {f['msg'].split(' — ')[0]} → {note}")
        changed[name] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zo:
        for info in z.infolist():
            zo.writestr(info, changed.get(info.filename, z.read(info.filename)))
    return log


def _pages(spec: str | None, total: int) -> set[int]:
    if not spec:
        return set(range(1, total + 1))
    keep = set()
    for part in spec.split(","):
        a, _, b = part.partition("-")
        keep.update(range(int(a), int(b or a) + 1))
    return keep


def check(path: Path, pages: str | None = None) -> list[dict]:
    z = zipfile.ZipFile(path)
    pres = etree.fromstring(z.read("ppt/presentation.xml"))
    sz = _q(pres, "p:sldSz")
    sw, sh = int(sz.get("cx")) / PT, int(sz.get("cy")) / PT
    rels = etree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels}
    order = [target[s.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")]
             for s in pres.findall("p:sldIdLst/p:sldId", NS)]
    keep = _pages(pages, len(order))
    out = []
    for i, t in enumerate(order, 1):
        if i not in keep:
            continue
        name = "ppt/" + t.lstrip("/").replace("ppt/", "", 1) if not t.startswith("ppt/") else t
        out.extend(check_slide(etree.fromstring(z.read(name)), sw, sh, i))
    return out


# 2026-12-07 user: table-row whitespace (CB09) and mixed table alignment (CB11) kept coming back as
# warnings, so they block like CB08/CB12.
LEVEL = {"CB08": "ERROR", "CB09": "ERROR", "CB10": "WARN", "CB11": "ERROR", "CB12": "ERROR"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="CB08–CB11 text fill check on a finished PPTX")
    ap.add_argument("pptx", type=Path)
    ap.add_argument("--pages", help="e.g. 3,5-9")
    ap.add_argument("--json", type=Path)
    ap.add_argument("--strict", action="store_true", help="exit 1 when an ERROR code is left")
    ap.add_argument("--fix", type=Path, metavar="OUT.pptx",
                    help="write a copy with CB08 rows re-typed (size step, line spacing ≤150%%, no new wraps), then re-check it")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, OSError, ValueError):
            pass
    if args.fix:
        for line in fix(args.pptx, args.fix, args.pages):
            print(f"[FIX] {line}")
        args.pptx = args.fix
    found = check(args.pptx, args.pages)
    for f in found:
        print(f"[{LEVEL[f['code']]}] {f['code']} p{f['page']}: {f['msg']}")
    counts = {c: sum(f["code"] == c for f in found) for c in LEVEL}
    print(f"[pptx_fill] {args.pptx.name}: " + " · ".join(f"{c} {n}" for c, n in counts.items()))
    if args.json:
        public = [{k: v for k, v in f.items() if not k.startswith("_")} for f in found]
        args.json.write_text(json.dumps(public, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if args.strict and any(counts[c] for c, lv in LEVEL.items() if lv == "ERROR") else 0


if __name__ == "__main__":
    sys.exit(main())
