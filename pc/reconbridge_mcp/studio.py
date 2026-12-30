"""Generate read-only Studio snapshots, script-free by default."""
import argparse
import html
import json
import hashlib
import zipfile
from pathlib import Path
from .review import review, compare, migrate, METRICS, calibrated_timeline, compatibility_matrix, _matrix
from . import dependencies, scenario_review


def esc(value):
    return html.escape(str(value))


def raw(obj):
    return "<pre>" + esc(json.dumps(obj, ensure_ascii=False, indent=2)) + "</pre>"


HEADER = '''<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>ReconBridge Studio</title><style>
body{font:15px/1.65 system-ui;color:#183442;background:#eff4f5;margin:auto;max-width:1080px;padding:4vw}
nav{background:#103546;padding:15px;position:sticky;top:0;display:flex;gap:2vw;flex-wrap:wrap}
nav a{color:white}a{color:#00665f}section,details{background:white;padding:14px;margin:10px 0;border-radius:8px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}h2,details{scroll-margin-top:100px}
summary{cursor:pointer}strong{color:#a03516}article{border-left:3px solid #108779;padding-left:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}
.grid section{margin:0}.bar{height:8px;background:#c8dbdd;margin:5px 0 16px}
.bar i{display:block;height:100%;background:#226280}.after i{background:#008775}
h1,section,summary{overflow-wrap:anywhere}section:target{scroll-margin-top:100px}
:target{outline:2px solid #108779}small{color:#486172}</style><body>
<small>ReconBridge Studio　/　离线快照</small>'''


def _dependency_section(graph):
    if not graph:
        return ""
    items = dependencies.inventory(graph)
    direct = sum(item["direct"] for item in items.values())
    parts = [f'<section><b>Gradle 运行时依赖</b><p>{esc(graph["module"])} · {esc(graph["configuration"])}'
             f'　直接引入 {direct} 项　仅传递引入 {len(items) - direct} 项</p>']
    if graph["issues"]:
        parts.append("<strong>解析不完整，以下为已解析的组件。</strong>" + raw(graph["issues"]))
    parts.append("<details><summary>组件版本和引入来源</summary>")
    for name, item in list(items.items())[:1000]:
        parents = ["当前模块" if p == dependencies.ROOT else p for p in item["parents"]]
        parts.append(f'<p><b>{esc(name)}</b>　{esc(", ".join(item["versions"]) or "项目模块")}<br>'
                     f'<small>由 {esc("、".join(parents))} 引入</small></p>')
    if len(items) > 1000:
        parts.append("<p>仅展示前 1000 项，完整关系见 JSON。</p>")
    parts.append("</details></section>")
    return "".join(parts)


def _dependency_delta(diff):
    if not diff:
        return ""
    if diff["status"] != "compared":
        return "<section><strong>依赖图不完整或范围不同，暂停依赖增删判断。</strong>" + raw(diff["reasons"]) + "</section>"
    parts = [f'<section><b>运行时依赖变化</b><p>新增 {len(diff["added"])} 项　移除 {len(diff["removed"])} 项'
             f'　版本或来源变化 {len(diff["changed"])} 项</p>']
    for name, change in list(diff["changed"].items())[:1000]:
        values = []
        for side in ("before", "after"):
            item = change[side]
            source = "直接" if item["direct"] else "传递"
            values.append(esc(", ".join(item["versions"]) or "项目模块") + "（" + source + "）")
        parts.append(f'<p><b>{esc(name)}</b>　{values[0]} → {values[1]}</p>')
    parts.append("<details><summary>全部变化与引入来源</summary>" + raw(diff) + "</details></section>")
    return "".join(parts)


def render(report):
    data = review(report)
    s = data["session"]
    graph = s.get("evidence_graph") or {}
    nodes = graph.get("nodes", {})
    if not isinstance(nodes, dict):
        nodes = {}
    sections = ["设备与组件", "会话管理", "事件时间线", "证据关系图", "离线报告"]
    nav = "".join(f'<a href="#p{i}">{title}</a>' for i, title in enumerate(sections))
    page = [HEADER,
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
    if isinstance(s.get("sampling"), dict):
        job = s["sampling"]
        page.append(f'<p>采样任务 {esc(job.get("state"))}　已完成 {esc(job.get("cursor"))} / '
                    f'{esc(job.get("rounds"))} 轮　剩余尝试次数 {esc(job.get("budget"))}</p>')
        if job.get("uncommitted_attempts"):
            page.append("<strong>未纳入结果的采样目录，保留待核查</strong>" + raw(job["uncommitted_attempts"]))
    pending = [item for item in data["receipts"] if item["receipt"]["effect_unknown"]]
    if pending:
        page.append(f'<details><summary><strong>效果待核实 {len(pending)} 项，禁止自动重试</strong></summary>'
                    + raw(pending) + "</details>")
    if data.get("pending_cleanup"):
        page.append("<strong>临时文件清理尚未确认</strong>" + raw(data["pending_cleanup"]))
    if s.get("pending"):
        page.append("<strong>待核实</strong>" + raw(s["pending"]))
    page.append(raw(data["gaps"]) + "</section>")
    page.append("<details><summary>会话详情</summary>" + raw(s) + "</details>")
    heading(2)
    if data["aligned_timelines"]:
        visible = {}
        for track in data["tracks"]:
            if len(visible) >= 2000:
                break
            for row in track["rows"][:2000-len(visible)]:
                visible[row["index"]] = row
        for group in data["aligned_timelines"]:
            page.append("<details open><summary>同一轨迹内的开机时间轴 · " + esc(group["trace_id"]) + "</summary>")
            page.append("<small>相对首条已对齐事件的毫秒数。约等号表示使用时钟锚点估算。</small><ol>")
            for idx in group["ordered_indices"]:
                row = visible.get(idx)
                if row is None:
                    continue
                delta = (row["boot_ns"] - group["origin_boot_ns"]) / 1e6
                mark = "" if row.get("alignment_method") == "boot clock" else "≈"
                page.append(f'<li><a href="#r{idx}">{mark}{delta:.3f} ms　{esc(row.get("kind"))}</a></li>')
            page.append("</ol></details>")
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
    if report.get("bundle_verified_files"):
        page.append(f'<small>已核对归档清单中的 {esc(report["bundle_verified_files"])} 个文件</small>')
    if data.get("incidents"):
        page.append("<section>应用崩溃与 ANR 记录" + raw(data["incidents"]) + "</section>")
    for i, run in enumerate(data["runs"]):
        if run.get("trace_summary"):
            trace = run["trace_summary"]
            if trace.get("longest_wakeups"):
                page.append("<section><b>主线程唤醒至运行耗时（最长 5 次）</b>")
                top = trace["longest_wakeups"][:5]
                peak = max(point["ms"] for point in top)
                for point in top:
                    width = 100 * point["ms"] / peak if peak else 0
                    page.append(f'<p>{point["ms"]:.4g} ms</p><div class="bar"><i style="width:{width:.2f}%"></i></div>')
                    page.append(_sample_links(data, "", [{"round": 0, "ref": point["refs"], "value": ""}], timing=True))
                page.append("</section>")
            for key in ("main_lock_wait_max_ms", "main_io_wait_max_ms", "dropped_display_frames",
                        "kernel_io_wait_max_ms", "unclassified_sleep_max_ms"):
                if key in run:
                    page.append(f'<section><b>{METRIC_NAMES[key]}</b>　{esc(run[key])} {METRICS[key]}'
                                + _sample_links(data, "", [{"round": i, "ref": run.get("refs", {}).get(key),
                                                            "value": "原始记录"}]) + "</section>")
            page.append("<section><b>Perfetto 帧与调度</b><p>按应用表面逐帧统计。主线程延迟从调度唤醒开始，"
                        "到线程首次获得 CPU 为止。</p>" + raw(run["trace_summary"]) + "</section>")
    if data["sampled_peak_rss"]:
        page.append("<section>采样 RSS 峰值（MiB）" + raw(data["sampled_peak_rss"]) + "</section>")
    heading(4)
    page.append(_dependency_section(data.get("dependency_graph")))
    if data.get("packaged_evidence"):
        page.append("<details><summary>Gradle 与 APK 文件及 Maven 标记核对</summary>"
                    "<p>缺少标记不能证明依赖被裁剪。版本冲突需要核对构建产物。</p>"
                    + raw(data["packaged_evidence"]) + "</details>")
    page.append("<ul>" + "".join(links) + "</ul>")
    page.append("<section><b>性能中位数</b>")
    available = [(key, v) for key, v in data["performance"].items() if v["n"]]
    if not available:
        page.append("<p>没有有效样本，无法计算。</p>")
    for key, value in available:
        label = f'{esc(METRIC_NAMES.get(key, key))}　{value["median"]:.5g} {value["unit"]}　共 {value["n"]} 轮'
        page.append(f'<details><summary>{label}</summary>')
        if len(data["runs"]) > 1:
            values = {r["round"]: r["value"] for r in value["samples"]}
            peak = max(max(values.values()), 0)
            page.append("<small>按轮次显示，灰色空位表示该轮无有效样本。</small>"
                        '<div style="display:flex;align-items:end;height:68px;gap:2px;overflow:auto">')
            for n in range(min(500, len(data["runs"]))):
                v = values.get(n)
                height = 3 if v is None or not peak else max(3, min(64, 64 * v / peak))
                color = "#b5bfc8" if v is None else "#007769"
                tip = "不可计算" if v is None else f"{v:.5g} {value['unit']}"
                page.append(f'<span title="第 {n+1} 轮　{tip}" style="background:{color};height:{height:.1f}px;'
                            'flex:1 0 5px;max-width:50px"></span>')
            page.append("</div>")
            if len(data["runs"]) > 500:
                page.append("<small>趋势图只展示前 500 轮。</small>")
        page.append(_sample_links(data, "", value["samples"]) + "</details>")
    page.append("</section><details><summary>性能样本与失败轮次</summary>" + raw(data["performance"]) + raw(data["failed_rounds"]) + "</details>")
    if remaining:
        page.append("<details><summary>分享内容预览</summary>" + raw(report) + "</details>")
    page.append("</body></html>")
    return "".join(page)



METRIC_NAMES = {
    "kernel_io_wait_max_ms": "主线程内核标记 I/O 等待峰值", "unclassified_sleep_max_ms": "主线程未归因睡眠峰值",
    "dropped_display_frames": "关联显示帧丢弃数", "main_lock_wait_max_ms": "主线程锁等待峰值",
    "main_io_wait_max_ms": "主线程 I/O 等待峰值",
    "main_wakeup_median_ms": "主线程唤醒至运行中位数", "main_wakeup_max_ms": "主线程唤醒至运行最长时间",
    "dropped_surface_frames": "系统标记丢弃的 SurfaceFrame 数",
    "cold_start_ms": "冷启动耗时", "warm_start_ms": "温启动耗时", "hot_start_ms": "热启动耗时",
    "main_wait_ms": "主线程等待", "rendered_frames": "绘制帧数", "janky_frames": "卡顿帧数",
    "jank_pct": "卡顿帧占比", "rss_mib": "常驻内存", "pss_mib": "按比例分摊内存",
    "java_mb": "Java 堆", "native_mb": "原生堆", "peak_memory_mb": "峰值内存",
    "cpu_pct": "CPU 使用率", "ui_pass_pct": "UI 通过率", "dropped_frames": "丢帧数",
    "threads": "线程数", "fds": "文件描述符", "gc_ms": "GC 耗时", "crashes": "崩溃次数", "anr": "ANR 次数",
}


def _embedded(doc, prefix):
    content = render(doc).removeprefix(HEADER).removesuffix("</body></html>")
    return content.replace('href="#', f'href="#{prefix}-').replace(' id="', f' id="{prefix}-')


def _sample_links(data, prefix, samples, timing=False):
    by_ref = {}
    target = prefix + "-" if prefix else ""
    for position, row in enumerate(r for t in data["tracks"] for r in t["rows"]):
        ref = str(row["ref"])
        by_ref[ref] = None if ref in by_ref or position >= 2000 else row["index"]
    result = []
    for sample in samples:
        refs = sample["ref"] if isinstance(sample["ref"], list) else [sample["ref"]]
        links = []
        for ref in refs[:32]:
            idx = by_ref.get(str(ref))
            if ref is not None and idx is not None:
                links.append(f'<a href="#{target}r{idx}">{esc(ref)}</a>')
            elif ref is not None:
                links.append(esc(ref))
        if len(refs) > 32:
            links.append(f"另有 {len(refs)-32} 条记录，见 JSON")
        label = "唤醒 → 运行" if timing else f'第 {sample["round"] + 1} 轮　{esc(sample["value"])}'
        result.append(f'<li>{label}　{" · ".join(links)}</li>')
    return "<ul>" + "".join(result) + "</ul>"


def _scenario_section(result):
    if not result:
        return ""
    parts = ["<h2>场景差分</h2><section>仅统计已提供的场景记录，不能据此判定性能变化的原因。"]
    if result.get("reasons"):
        parts.append("<p>报告与场景基线不一致，已暂停比较。</p>" + raw(result["reasons"]))
    for kind, label, shared in (("methods", "方法", "in_both"), ("graph", "调用图节点", "common_nodes")):
        item = result.get(kind)
        if not item:
            continue
        if item["status"] != "compared":
            parts.append(f"<p>{label}无法比较 · {esc(item['reason'])}</p>")
            continue
        c = item["counts"]
        parts.append("<small>" + ("已匹配双方会话记录" if item.get("binding") == "matched_session_refs"
                                 else "归属仅由差分文件声明") + "</small>")
        parts.append(f'<p><b>{label}</b>　{esc(item["scenarios"][0])} → {esc(item["scenarios"][1])}<br>'
                     f'仅基线 {c["only_in_a"]}　仅候选 {c["only_in_b"]}　共同 {c[shared]}<br>')
        if kind == "methods":
            parts.append(f'参数有变化的共同方法 {c["differing_args"]} 个</p>')
        else:
            parts.append(f'仅基线有 {c["only_edges_a"]} 条边，仅候选有 {c["only_edges_b"]} 条边</p>')
    return "".join(parts) + "</section>"


def render_comparison(before, after, scenario_diffs=None):
    diff = compare(before, after, scenario_diffs)
    reports = diff["reports"]
    versions = [esc(v if v is not None else "未知") for v in diff["versions"]]
    page = [HEADER, '<h1 id="top">版本对比</h1>',
            '<nav><a href="#metrics">性能</a><a href="#static">安装包</a>'
            '<a href="#a">基线回执</a><a href="#b">候选回执</a></nav><h2>采样范围</h2><div class="grid">']
    for i, data in enumerate(reports):
        title = ("基线", "候选")[i]
        failures = "、".join(str(n+1) for n in data["failed_rounds"]) or "无"
        page.append(f'<section><b>{title} · {versions[i]}</b><br>{esc(data["session"].get("package"))}'
                    f'<br>共 {len(data["runs"])} 轮　失败轮次 {failures}<br>'
                    f'缺口与排除项 {len(data["gaps"])} · {esc(data["integrity"])}</section>')
    page.append("</div>")
    differences = diff["environment_changes_or_missing"]
    if differences:
        page.append("<section><strong>环境不同或信息不全，已暂停计算差值。</strong>" + raw(differences) + "</section>")
    if any(r.get("incidents") for r in reports):
        page.append("<section><b>事件日志标记 · 基线 → 候选</b>")
        for kind, pair in diff["incident_counts"].items():
            page.append(f"<p>{kind}　" + " → ".join("未提供" if n is None else esc(n) for n in pair) + "</p>")
        page.append("<small>仅统计所提供日志中的匹配记录，不代表崩溃率。</small></section>")
    page.append(_matrix_table(diff["compatibility_matrix"], "ab"))
    page.append(_scenario_section(diff["scenario_changes"]))
    page.append(_calibrated(reports, "ab"))
    page.append('<h2 id="metrics">性能中位数</h2><p>差值为候选减去基线。两侧各需至少 3 个有效样本。'
                '条形长度仅在同一指标内比较。</p><div class="grid">')
    displayed = 0
    for key, unit in METRICS.items():
        pair = [r["performance"][key] for r in reports]
        if not any(item["n"] for item in pair):
            continue
        displayed += 1
        scale = max(abs(item["median"] or 0) for item in pair) or 1
        page.append(f'<section><b>{esc(METRIC_NAMES.get(key, key))} · {unit}</b>')
        for i, item in enumerate(pair):
            name = ("基线", "候选")[i]
            if not item["n"]:
                page.append(f"<p>{name}　不可计算</p>")
                continue
            width = 100 * (abs(item["median"]) / scale)
            style = "bar after" if i else "bar"
            page.append(f'<p>{name}　{item["median"]:.5g}　<small>{item["n"]} 个样本 · '
                        f'{item["range"][0]:.5g} 至 {item["range"][1]:.5g}</small></p>'
                        f'<div class="{style}"><i style="width:{width:.3f}%"></i></div>')
        delta = diff["median_delta"].get(key)
        if delta is not None:
            page.append(f'<b>差值 {delta:+.5g} {"个百分点" if unit == "%" else unit}</b>')
        else:
            page.append("<small>差值不可计算</small>")
        page.append("<details><summary>样本与原始记录</summary>")
        for i, item in enumerate(pair):
            if item["n"]:
                page.append(("基线", "候选")[i] + _sample_links(reports[i], "ab"[i], item["samples"]))
        page.append("</details></section>")
    if not displayed:
        page.append("<section>双方均无可计算的性能样本。</section>")
    page.append('</div><h2 id="static">安装包变化</h2>')
    if diff["apk_bytes_delta"] is not None:
        page.append(f'<section>安装包体积变化　{diff["apk_bytes_delta"]:+,} 字节</section>')
    page.append(_dependency_delta(diff["dependency_changes"]))
    if not any(r["apk"] for r in reports):
        page.append("<section>未提供安装包数据。</section>")
    else:
        page.append(raw({"变化字段": diff["static_changes"], "文件和权限": diff["changes"],
                         "体积（字节）": diff["static"]["bytes"]}))
        page.append("<details><summary>原始元数据</summary>" + raw(diff["static"]) + "</details>")
    for prefix, doc in (("a", before), ("b", after)):
        page.append(f'<hr><a id="{prefix}" href="#top">↑ 返回版本对比</a>' + _embedded(doc, prefix))
    return "".join(page) + "</body></html>"


def _matrix_table(rows, prefixes):
    parts = ['<h2>设备兼容性矩阵</h2><p>按会话列出采样覆盖情况。采集完整不代表用例通过。</p>',
             '<section style="overflow:auto"><table style="width:100%;text-align:left"><thead><tr>']
    for heading in ("设备 / 类型 / 连接", "型号 / Android / ABI", "应用 / 版本", "组件 / 用例", "有效轮次 / 总数", "缺口", "指标"):
        parts.append(f"<th>{heading}</th>")
    parts.append("</tr></thead><tbody>")
    for row in rows:
        link = prefixes[row["report_index"]]
        def fields(*keys):
            return "<br>".join(esc(row[k] or "未记录") for k in keys)
        parts.append(f'<tr><td><a href="#{link}">{fields("device_id","device_type","transport")}</a></td>'
                     f'<td>{fields("model","android","abi")}</td><td>{fields("package","version")}</td>'
                     f'<td>{fields("component_version","case_id")}</td><td>{row["valid"]} / {row["runs"]}</td>'
                     f'<td>{row["gaps"]}</td><td><details><summary>详情</summary>{raw(row)}</details></td></tr>')
    return "".join(parts) + "</tbody></table></section>"


def _calibrated(reports, prefixes):
    points = calibrated_timeline(reports)
    if not points:
        return ""
    parts = ["<h2>校准时间线</h2><section>以首条记录为起点，显示锚点估算时间和声明误差。"
             "误差区间重叠时无法确定先后。未校准事件保留在各会话分轨。<ol>"]
    visible = []
    for report in reports:
        indices = set()
        for track in report["tracks"]:
            indices.update(r["index"] for r in track["rows"][:2000-len(indices)])
        visible.append(indices)
    for point in points[:2000]:
        i = point["report"]
        delta = (point["unix_ns"] - points[0]["unix_ns"]) / 1e6
        label = f'{delta:.3f} ± {point["uncertainty_ns"]/1e6:.3f} ms　{esc(point["device_id"])} · {esc(point["kind"])}'
        if point["index"] in visible[i]:
            label = f'<a href="#{prefixes[i]}-r{point["index"]}">{label}</a>'
        parts.append("<li>" + label + "</li>")
    parts.append(f"</ol>显示 {min(len(points), 2000)} / {len(points)} 条</section>")
    return "".join(parts)


def dashboard(documents):
    if not 1 <= len(documents) <= 32:
        raise ValueError("select 1 to 32 sessions")
    sessions = [(review(doc), doc) for doc in documents]
    sessions.sort(key=lambda item: str(item[0]["session"].get("updated_at") or
                                       item[0]["session"].get("created_at") or "").zfill(20), reverse=True)
    cards, pages = [], []
    for i, (data, doc) in enumerate(sessions):
        session = data["session"]
        title = " · ".join(esc(session.get(k) or "—") for k in ("package", "version", "session_id"))
        device = " / ".join(esc(session.get(k) or "—") for k in ("device_id", "model", "android", "abi"))
        failures = sum(row.get("ok") is False for t in data["tracks"] for row in t["rows"])
        cards.append(f'<section><a href="#s{i}"><b>{title}</b></a><br>{device}<br>'
                     f'采集状态 {data["integrity"]}　缺口与排除项 {len(data["gaps"])}　失败记录 {failures}　'
                     f'<a href="#s{i}-p2">时间线</a> · <a href="#s{i}-p4">回执</a></section>')
        content = _embedded(doc, f"s{i}")
        pages.append(f'<hr><a id="s{i}" href="#home">↑ 返回会话列表</a>' + content)
    cards.insert(0, _matrix_table(_matrix([data for data, _ in sessions]), [f"s{i}" for i in range(len(sessions))]))
    cards.append(_calibrated([data for data, _ in sessions], [f"s{i}" for i in range(len(sessions))]))
    return HEADER + f'<h1 id="home">会话总览 · {len(cards)}</h1>' + "".join(cards + pages) + "</body></html>"


def _load_bundle(path):
    # Read only in memory, never extract archive paths or run embedded HTML.
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = {item.filename for item in entries}
        if len(entries) > 104 or len(names) != len(entries):
            raise ValueError("duplicate or excessive bundle entries")
        if sum(item.file_size for item in entries) > 128 * 1024 * 1024:
            raise ValueError("bundle expanded size exceeds 128 MiB")
        if not {"manifest.json", "report.json"} <= names:
            raise ValueError("bundle requires report and manifest")
        if archive.getinfo("manifest.json").file_size > 1024 * 1024:
            raise ValueError("bundle manifest exceeds 1 MiB")
        manifest = json.loads(archive.read("manifest.json"))
        files = manifest.get("files", {})
        if manifest.get("schema_version") != 1 or set(files) != names - {"manifest.json"}:
            raise ValueError("bundle manifest and entries differ")
        for name, expected in files.items():
            if archive.getinfo(name).file_size != expected["bytes"]:
                raise ValueError("bundle length mismatch")
            digest = hashlib.sha256()
            with archive.open(name) as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    digest.update(block)
            if digest.hexdigest() != expected["sha256"]:
                raise ValueError("bundle digest mismatch")
        doc = json.loads(archive.read("report.json"))
        # Legacy exports stored their events only in the attachments.
        if "events" not in doc:
            doc["events"] = []
            for name in sorted(files):
                if name.startswith("events/") and name.endswith(".jsonl"):
                    content = archive.read(name)
                    try:
                        rows = json.loads(content)
                    except json.JSONDecodeError:
                        rows = [json.loads(line) for line in content.splitlines() if line.strip()]
                    if isinstance(rows, dict):
                        rows = [rows]
                    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                        raise ValueError("invalid archived event rows")
                    doc["events"].extend(rows)
                elif name.startswith("events/") and name.endswith(".json"):
                    window = json.loads(archive.read(name))
                    doc.setdefault("windows", []).append(window)
                    doc.setdefault("gaps", []).extend(window.get("issues") or [])
                elif name.startswith("workflow/") and name.endswith("-events.json"):
                    doc["events"].extend(json.loads(archive.read(name)).get("events", []))
        doc["bundle_verified_files"] = len(files)
        return doc


def load_report(path):
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("report exceeds 64 MiB")
    if path.suffix.lower() == ".zip":
        return migrate(_load_bundle(path))
    doc = migrate(json.loads(path.read_text(encoding="utf-8-sig")))
    doc.pop("bundle_verified_files", None)
    return doc


def interactive(page):
    """Enable local UI with a hash-pinned script. No network access."""
    import base64
    script = r"""
const q = document.querySelector("#find"), errors = document.querySelector("#issues");
const rows = [...document.querySelectorAll("article details[id]")];
const items = rows.map(row => [row, row.textContent.toLowerCase(), !!row.querySelector("strong")]);
function filter() {
  const key = q.value.trim().toLowerCase();
  let count = 0;
  for (const [row, text, issue] of items) {
    row.hidden = (errors.checked && !issue) || !text.includes(key);
    if (!row.hidden) count++;
  }
  for (const track of document.querySelectorAll("article")) {
    if (track.querySelector("details[id]")) track.hidden = !track.querySelector("details[id]:not([hidden])");
  }
  document.querySelector("#matches").textContent = count + " / " + rows.length + " 条记录";
}
q.oninput = errors.onchange = filter;
document.querySelector("#reset").onclick = () => { q.value = ""; errors.checked = false; filter(); };
function reveal() {
  const row = document.getElementById(location.hash.slice(1));
  if (row && rows.includes(row)) {
    if (row.hidden) document.querySelector("#reset").click();
    row.open = true;
    row.scrollIntoView();
  }
}
window.addEventListener("hashchange", reveal);
filter(); reveal();
const live = document.querySelector("#live"), statusLine = document.querySelector("#liveStatus");
let generation = 0;
live.onclick = async () => {
  const id = ++generation;
  if (live.dataset.active) {
    delete live.dataset.active; live.textContent = "读取监控日志"; statusLine.textContent = "已停止"; return;
  }
  try {
    const [handle] = await window.showOpenFilePicker({multiple:false});
    if (id !== generation) return;
    live.dataset.active = "1"; live.textContent = "停止刷新";
    async function refresh() {
      if (generation !== id) return;
      try {
        const file = await handle.getFile();
        const bytes = await file.slice(-262144).arrayBuffer();
        const tail = new TextDecoder(new Uint8Array(bytes)[1] === 0 || new Uint8Array(bytes)[0] === 255
          ? "utf-16le" : "utf-8").decode(bytes);
        if (generation !== id) return;
        const lines = tail.trim().split(/\r?\n/);
        const row = JSON.parse(lines[lines.length-1]);
        if (!row.service_instance_id || !row.device || !Number.isFinite(row.at)) throw Error();
        const stamp = new Date(row.at * 1000).toLocaleTimeString();
        const rss = Number.isFinite(row.rss_bytes) ? (row.rss_bytes / 1048576).toFixed(1) : "—";
        const tasks = Array.isArray(row.tasks) ? row.tasks.slice(0,64) : [];
        document.querySelector("#liveTasks").textContent = tasks.map(t =>
          String(t.id).slice(0,8) + "　" + t.state + "　" + t.cursor + "/" + t.total +
          (t.verify ? "　待核实" : "") + (t.cleanup ? "　待清理 " + t.cleanup : "")).join("\n");
        statusLine.textContent = [stamp, row.device, row.phase, "RSS " + rss + " MiB",
          "CPU " + (row.cpu_pct ?? "—") + "%", "排队 " + (row.queued ?? "—"),
          "丢弃 " + (row.subscriber_dropped_total ?? "—"), row.gap || ""].join("　");
      } catch { if (generation === id) statusLine.textContent = "未读到完整的监控记录，等待刷新"; }
      if (generation === id) setTimeout(refresh, 2000);
    }
    refresh();
  } catch { statusLine.textContent = "未选择文件或浏览器不支持本地文件访问"; }
};
"""
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    controls = """<section aria-label="时间线筛选"><label>查找事件或回执
<input id="find" type="search" placeholder="关键词、线程或事件编号"></label>
<label><input id="issues" type="checkbox"> 仅失败或未解析</label>
<button id="reset">重置</button> <output id="matches"></output>
<hr><button id="live">读取监控日志</button> <output id="liveStatus">选择本地 JSONL，每 2 秒更新最新一条</output><pre id="liveTasks"></pre></section>"""
    return (page.replace("default-src 'none';", f"default-src 'none';script-src 'sha256-{digest}';", 1)
            .replace("</style>", "input,button{font:inherit;padding:.35em;border:1px solid #789;border-radius:5px}"
                     "button{background:#00665f;color:white;cursor:pointer}input[type=search]{max-width:100%}</style>", 1)
            .replace("<body>", "<body>" + controls, 1)
            .replace("</body>", "<script>" + script + "</script></body>", 1))


def _request_cli(args):
    from .sdk import execute, failure
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args(args)
    try:
        with opts.request.open("rb") as source:
            data = source.read(64 * 1024 * 1024 + 1)
        if len(data) > 64 * 1024 * 1024:
            response = failure("REQUEST_TOO_LARGE", "read", "request exceeds 64 MiB")
        else:
            response = execute(json.loads(data.decode("utf-8-sig")))
    except OSError as exc:
        response = failure("READ_FAILED", "read", type(exc).__name__)
    except (ValueError, RecursionError):
        response = failure("INVALID_JSON", "read", "expected a UTF-8 JSON request")
    with opts.out.open("x", encoding="utf-8") as out:
        json.dump(response, out, indent=2, allow_nan=False)
    if not response["ok"]:
        raise SystemExit(2)


def main(args):
    if args and args[0] == "--request":
        return _request_cli(args)
    parser = argparse.ArgumentParser()
    parser.add_argument("report", type=Path)
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--matrix", action="store_true", help="export compatibility rows for selected reports")
    parser.add_argument("--include", type=Path, action="append", default=[])
    parser.add_argument("--scenario-diffs", type=Path, help="paired offline scenario comparisons")
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--compare-dependencies", type=Path)
    parser.add_argument("--apk", type=Path)
    parser.add_argument("--compare-apk", type=Path)
    parser.add_argument("--aapt2", type=Path)
    parser.add_argument("--event-log", type=Path)
    parser.add_argument("--compare-event-log", type=Path)
    parser.add_argument("--trace", type=Path, action="append", default=[])
    parser.add_argument("--pid", type=int, action="append", default=[])
    parser.add_argument("--compare-trace", type=Path, action="append", default=[])
    parser.add_argument("--compare-pid", type=int, action="append", default=[])
    parser.add_argument("--html", action="store_true")
    parser.add_argument("--interactive", action="store_true", help="interactive HTML with local log viewer")
    parser.add_argument("--out", required=True, type=Path)
    opts = parser.parse_args(args)
    opts.html = opts.html or opts.interactive
    if opts.matrix and (opts.compare or len(opts.include) > 127):
        parser.error("--matrix supports up to 128 sessions without --compare")
    if opts.include and (opts.html or not opts.matrix) and (not opts.html or opts.compare or len(opts.include) > 31):
        parser.error("--include requires --html and at most 31 additional reports")
    if opts.scenario_diffs and not opts.compare:
        parser.error("--scenario-diffs requires --compare")
    if opts.compare_dependencies and not opts.compare:
        parser.error("--compare-dependencies requires --compare")
    if opts.compare_event_log and not opts.compare:
        parser.error("--compare-event-log requires --compare")
    if opts.compare_apk and not opts.compare:
        parser.error("--compare-apk requires --compare")
    if (opts.apk or opts.compare_apk) and not opts.aapt2:
        parser.error("APK metadata needs a trusted --aapt2 executable")
    if len(opts.trace) != len(opts.pid) or len(opts.trace) > 30:
        parser.error("provide up to 30 matching --trace and --pid pairs")
    if len(opts.compare_trace) != len(opts.compare_pid) or len(opts.compare_trace) > 30 or (opts.compare_trace and not opts.compare):
        parser.error("--compare-trace requires --compare and --compare-pid")
    from . import sdk
    doc = sdk.load(opts.report)
    if opts.dependencies:
        doc = sdk.with_dependencies(doc, opts.dependencies)

    def add_trace(target, path, pid):
        from .imports import attach_trace
        try:
            attach_trace(target, path, pid)
        except ImportError:
            parser.error("Perfetto import needs the optional perfetto and protobuf packages")

    if opts.apk:
        doc = sdk.with_apk(doc, opts.apk, opts.aapt2)
    for path, pid in zip(opts.trace, opts.pid):
        add_trace(doc, path, pid)
    if opts.event_log:
        doc = sdk.with_event_log(doc, opts.event_log)
    if opts.compare:
        other = sdk.load(opts.compare)
        if opts.compare_dependencies:
            other = sdk.with_dependencies(other, opts.compare_dependencies)
        if opts.compare_apk:
            other = sdk.with_apk(other, opts.compare_apk, opts.aapt2)
        if opts.compare_event_log:
            other = sdk.with_event_log(other, opts.compare_event_log)
        for path, pid in zip(opts.compare_trace, opts.compare_pid):
            add_trace(other, path, pid)
        scenarios = scenario_review.load_diffs(opts.scenario_diffs) if opts.scenario_diffs else None
        result = (render_comparison if opts.html else compare)(doc, other, scenarios)
    elif opts.matrix and not opts.html:
        result = {"rows": compatibility_matrix([doc] + [load_report(p) for p in opts.include])}
    elif opts.include or opts.matrix:
        result = dashboard([doc] + [load_report(p) for p in opts.include])
    else:
        result = render(doc) if opts.html else review(doc)
    if opts.interactive:
        result = interactive(result)
    with opts.out.open("x", encoding="utf-8", newline="\n") as out:
        out.write(result if opts.html else json.dumps(result, ensure_ascii=False, indent=2))
