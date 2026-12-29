"""Generate a standalone, script-free read-only Studio snapshot."""
import argparse
import html
import json
from pathlib import Path
from .review import review, compare


def esc(value):
    return html.escape(str(value))


def raw(obj):
    return "<pre>" + esc(json.dumps(obj, ensure_ascii=False, indent=2)) + "</pre>"


def render(report):
    data = review(report)
    s = data["session"]
    graph = s.get("evidence_graph") or {}
    nodes = graph.get("nodes", {})
    if not isinstance(nodes, dict):
        nodes = {}
    sections = ["设备与组件", "会话管理", "事件时间线", "证据关系图", "离线报告"]
    nav = "".join(f'<a href="#p{i}">{title}</a>' for i, title in enumerate(sections))
    page = ['''<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>ReconBridge Studio</title><style>
body{font:15px/1.65 system-ui;color:#183442;background:#eff4f5;margin:auto;max-width:1080px;padding:4vw}
nav{background:#103546;padding:15px;position:sticky;top:0;display:flex;gap:2vw;flex-wrap:wrap}
nav a{color:white}a{color:#00665f}section,details{background:white;padding:14px;margin:10px 0;border-radius:8px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}h2,details{scroll-margin-top:100px}
summary{cursor:pointer}strong{color:#a03516}article{border-left:3px solid #108779;padding-left:14px}
:target{outline:2px solid #108779}small{color:#486172}</style><body>
<small>ReconBridge Studio　/　离线快照</small>''',
            f'<h1>{esc(s.get("package", "—"))}　{esc(s.get("version", ""))}</h1><nav>{nav}</nav>']

    def heading(i):
        page.append(f'<h2 id="p{i}">{sections[i]}</h2>')

    heading(0)
    labels = {"device_id":"设备", "model":"型号", "android":"Android", "abi":"ABI",
              "transport":"连接方式", "component_version":"组件版本"}
    page.append("<section>" + "".join(f"<div>{label}　<b>{esc(s.get(k) or '未记录')}</b></div>"
                                    for k, label in labels.items()) + "</section>")
    if s.get("components"):
        page.append(raw(s["components"]))
    heading(1)
    page.append(f'<section>会话 {esc(s.get("session_id"))}　采集状态 {data["integrity"]}　缺口与排除项 {len(data["gaps"])}')
    resources = data["resources"]
    page.append(f'<p>事件 {resources["events"]} 条　附件 {esc(resources["attachment_bytes"] if resources["attachment_bytes"] is not None else "未知")} 字节</p>')
    if s.get("pending"):
        page.append("<strong>待核实</strong>" + raw(s["pending"]))
    page.append(raw(data["gaps"]) + "</section>")
    page.append("<details><summary>会话详情</summary>" + raw(s) + "</details>")
    heading(2)
    links = []
    remaining = 2000
    for track in data["tracks"]:
        if not remaining:
            break
        page.append("<article><small>" + esc(" · ".join(str(x) for x in track["track"] if x is not None)) + "</small>")
        for row in track["rows"][:remaining]:
            remaining -= 1
            label = esc(f'{row["timestamp"]}　{row.get("kind", "")}　{row["ref"]}')
            if row.get("ok") is False:
                label += " <strong>执行失败</strong>"
            if row.get("unresolved"):
                label += " <strong>关联未解析</strong>"
            idx = row["index"]
            page.append(f'<details id="r{idx}"><summary>{label}</summary>{raw(row)}</details>')
            links.append(f'<li><a href="#r{idx}">{label}</a></li>')
        page.append("</article>")
    if sum(len(t["rows"]) for t in data["tracks"]) > len(links):
        page.append("<strong>仅展示前 2000 条，完整记录见 JSON。</strong>")
    heading(3)
    for edge in graph.get("edges", []):
        if not isinstance(edge, dict) or "source" not in edge or "target" not in edge:
            continue
        labels = [nodes.get(edge[k], {}).get("label", edge[k]) for k in ("source", "target")]
        page.append(f'<section>{esc(labels[0])}　→ {esc(edge.get("relation"))} →　{esc(labels[1])}</section>')
    page.append(raw(data["conclusions"]))
    heading(4)
    page.append("<ul>" + "".join(links) + "</ul>")
    page.append("<section><b>性能中位数</b>")
    available = [(key, v) for key, v in data["performance"].items() if v["n"]]
    if not available:
        page.append("<p>没有有效样本，无法计算。</p>")
    for key, value in available:
        page.append(f'<p>{esc(key)}　{value["median"]} {value["unit"]}　共 {value["n"]} 轮</p>')
    page.append("</section><details><summary>性能样本与失败轮次</summary>" + raw(data["performance"]) + raw(data["failed_rounds"]) + "</details>")
    if remaining:
        page.append("<details><summary>分享内容预览</summary>" + raw(report) + "</details>")
    page.append("</body></html>")
    return "".join(page)


def main(args):
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--html", action="store_true")
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args(args)
    doc = json.loads(opts.report.read_text(encoding="utf-8-sig"))
    if opts.compare:
        if opts.html:
            parser.error("--compare outputs JSON only")
        result = compare(doc, json.loads(opts.compare.read_text(encoding="utf-8-sig")))
    else:
        result = render(doc) if opts.html else review(doc)
    with opts.out.open("x", encoding="utf-8") as out:
        out.write(result if opts.html else json.dumps(result, ensure_ascii=False, indent=2))

