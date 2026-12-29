# ReconBridge Studio 离线审阅

从项目根目录运行以下命令。独立版只依赖 Python 3.10 及以上版本的标准库，本次使用 Python 3.11.15。

```powershell
python scripts/package_studio.py
python dist/studio-offline/reconbridge-studio.pyz pc/samples/studio/gap.json --html --out review.html
python dist/studio-offline/reconbridge-studio.pyz pc/samples/studio/complete.json --compare pc/samples/studio/gap.json --out comparison.json
```

打包目录中的 sample.html 可离线直接打开。命令行要求输出文件尚不存在。在安装 PC 依赖的环境中，从 pc 目录运行 `python -m reconbridge_mcp --review` 加同样的参数即可。省略 `--html` 和 `--compare` 可导出统一审阅 JSON。

## 阅读和分享

Studio 对一个报告生成静态快照。点击离线报告中的记录可定位时间线，展开后查看回执。HTML 最多展开列出 2000 行，完整输入仍在 JSON 中。缺少时钟时保留原始顺序。已标注时钟的事件在各自轨道内排序。相同设备、进程实例与任务编号下只有一个入队候选时才关联。未声明的接收时间、时钟误差、进程实例及版本保留为空。原始 Perfetto 二进制需先转换成带时间与来源的事件。

MCP 使用 `preview_report` 检查内容，再用相同参数调用 `export_investigation_report`。两次调用分别读取当前会话，期间有新写入时请重新核对。参数示例为

```json
{"session_id":"012345abcdef","sensitive_fields":["comment","message","address"],"exclude":["workflow/example/record.json"],"exclude_attachments":false}
```

字段按不区分大小写的完整键名过滤。exclude 按预览中的附件相对路径排除。exclude_attachments 省略独立附件及其事件内容，仍保留会话和工作流回执摘要。文件名、路径和未指定的自由文本可能含身份信息。独立 CLI 直接展示输入，分享前须用已过滤的数据。旧版 report.json 不包含 ZIP 内独立事件，需从原会话重新导出才能看到这些记录。

review_session 的 cleanup_preview 汇总本会话已知证据目录、导出目录和整个工作区共享索引的文件数与字节数。单个目录树扫描最多 500 项，异常见 issues，不会删除数据。已声明 device_id 的报告在会话导出目录下按设备散列分开。

## 分组和项目索引

启动前设置环境变量 RECONBRIDGE_PROFILE 为 lite、standard 或 full，默认 full。capability_inventory 列出已加载与未加载项。diagnose_target 单列设备上报的协议、守护服务、组件、安装版本码和进程信息。仅比较可比的版本码。旧服务未返回的字段不作推断。

index_session 接受 session_id 和可选 metadata，补充人工提供的环境、轮次和结论。原会话保持不变。上下文和版本历史写入工作目录下的 .studio/review.sqlite。后续 preview_report、review_session 和导出会合并最新上下文，analyst_fields 标明人工字段。project_history 按 project 和可选 version 查找最近记录、待办、反例引用和待复验项。project 默认使用包名。示例上下文为

```json
{
  "version":"2","device_id":"synthetic-A","android":"17","model":"Demo",
  "component_version":"sample","abi":"arm64","script":"demo-1","case_id":"UI-05",
  "transport":"usb","device_type":"emulator","pending":["核实页面变化"],
  "runs":[{"ok":true,"intervals":{"main_wait_ms":["start","finish"]}}],
  "conclusions":[{"status":"PARTIAL","evidence_ids":["start"],"integrity":"unknown"}]
}
```

状态支持 CONFIRMED、PARTIAL、INFERRED、CONFLICTED、UNKNOWN、INVALIDATED。确认项需提供 verified_conditions，冲突项至少两个证据引用。验证条件和引用由录入者核实。历史修订保留在追加式索引中。

compare_reports 接收 before 和 after 两份报告。APK 元数据使用 apk 下的 bytes、manifest、permissions、resources、dependencies。环境、脚本及用例须完整且相同，两个版本每项至少各 3 个有效样本才显示中位数差值。阈值是本次实现的默认选择。差值不能证明因果。轮次 ok 必须为 true，complete 为 false 时整轮排除，missing 数组可单独排除受影响的指标。intervals 通过唯一事件编号引用同实例、同毫秒时钟的起止事件。已录入的数值优先，失败轮次从 0 编号。性能指标清单位于 reconbridge_mcp/review.py 的 METRICS。

## 任务日志

task_checkpoint 接受 project、device、package、instance、action、task_id 和 payload。使用 create 时省略 task_id，payload 示例为

```json
{"steps":[{"input_summary":"检查计数","expected":"记录初值","effect":false},{"input_summary":"确认一次","expected":"计数加一","effect":true}],"budget":3,"timeout_s":300,"cleanup":["关闭测试会话"]}
```

后续写操作携带 task_id 和 payload.revision，使用最近返回的 revision。queue 和 get 可查看设备队列和单项状态。pause、resume 用于未开始的步骤，cancel 保留已完成效果及清理清单。begin 消耗预算，副作用步骤还要求 confirmed 为 true，并在执行前进入 verify。finish 通过 payload.receipt 记录回执。只读成功需 ok 为 true。外部效果核实后还需 verified 为 true。确认没有生效需同时提供 verified、no_effect 为 true 和 ok 为 false 才能进入暂停状态。未知效果禁止再次 begin。日志不派发设备操作，也不能阻止绕过日志直接调用原工具。超时限制新步骤开始，不能中断正在运行的外部调用。

## SDK 与复验

review.migrate 读取 v1、v2 和旧会话。review.review 与 review.compare 提供共用计算。ReviewPlugins.register 接受 name、min_schema、max_schema、requires 以及受信任的本地 Python 回调。run 仅传入声明的数据副本，不从报告加载代码。回调在本进程执行，没有沙箱。

```powershell
python scripts/profile_baseline.py
python scripts/studio_baseline.py
python scripts/generate_tool_catalog.py --check
Set-Location pc
python -m pytest -q -rs --ignore=test_mobile_mcp_e2e.py
```

详见[主机验收记录和剩余范围](../docs/validation/studio-host.md)。
