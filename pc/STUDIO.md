# ReconBridge Studio 离线审阅

从项目根目录运行以下命令。独立版只依赖 Python 3.10 及以上版本的标准库，本次使用 Python 3.11.15。

```powershell
python scripts/package_studio.py
python dist/studio-offline/reconbridge-studio.pyz pc/samples/studio/gap.json --html --out review.html
python dist/studio-offline/reconbridge-studio.pyz pc/samples/studio/complete.json --compare pc/samples/studio/gap.json --out comparison.json
```

打包目录中的 sample.html 可离线直接打开。命令行要求输出文件尚不存在。在安装 PC 依赖的环境中，从 pc 目录运行 `python -m reconbridge_mcp --review` 加同样的参数即可。省略 `--html` 和 `--compare` 可导出统一审阅 JSON。

## 阅读和分享

Studio 对一个报告生成静态快照。点击离线报告中的记录可定位时间线，展开后查看回执。HTML 最多展开列出 2000 行，完整输入仍在 JSON 中。缺少时钟时保留原始顺序。已标注时钟的事件在各自轨道内排序。相同设备、进程实例与任务编号下只有一个入队候选时才关联。未声明的接收时间、时钟误差、进程实例及版本保留为空。原始 Perfetto 二进制可按下文导入受支持的记录。

MCP 使用 `preview_report` 检查内容，再用相同参数调用 `export_investigation_report`。两次调用分别读取当前会话，期间有新写入时请重新核对。参数示例为

```json
{"session_id":"012345abcdef","sensitive_fields":["comment","message","address"],"exclude":["workflow/example/record.json"],"exclude_attachments":false}
```

字段按不区分大小写的完整键名过滤。exclude 按预览中的附件相对路径排除。exclude_attachments 省略独立附件及其事件内容，仍保留会话和工作流回执摘要。文件名、路径和未指定的自由文本可能含身份信息。独立 CLI 直接展示输入，分享前须用已过滤的数据。若旧版 report.json 缺少独立事件，可直接打开原 support-bundle.zip。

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

后续写操作携带 task_id 和 payload.revision，使用最近返回的 revision。queue 和 get 可查看设备队列和单项状态。pause、resume 用于未开始的步骤，cancel 保留已完成效果及清理清单。begin 消耗预算，副作用步骤还要求 confirmed 为 true，并在执行前进入 verify。finish 通过 payload.receipt 记录回执。只读成功需 ok 为 true。外部效果核实后还需 verified 为 true。确认没有生效需同时提供 verified、no_effect 为 true 和 ok 为 false 才能进入暂停状态。未知效果禁止再次 begin。日志本身不派发设备操作。手工任务、采样队列、绑定设备的 UI 回放共用占用检查。未接入的独立工具不受此检查约束。超时限制新步骤开始，不能中断正在运行的外部调用。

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


## 多会话和外部数据

在项目根目录使用打包后的离线入口。每次输出到新文件。以下示例只读本地文件。

```powershell
$studio = "dist/studio-offline/reconbridge-studio.pyz"
python $studio pc/samples/studio/complete.json --include pc/samples/studio/gap.json --html --out sessions.html
python $studio old.json --compare new.json --apk old.apk --compare-apk new.apk --aapt2 $sdkAapt2 --out diff.json
python -m pip install -r pc/requirements-studio.txt
python $studio report.json --trace sample.perfetto-trace --pid 1234 --event-log events.txt --html --out trace.html
```

- --include 可重复，单页上限 32 个会话。先按更新时间、缺失时按创建时间排序。打包样页见 dist/studio-offline/sessions.html。
- $sdkAapt2 指向可信的 Android SDK Build Tools 中的 aapt2 可执行文件。比较 APK 包名和可用版本信息后，读取 Manifest、权限、资源及打包的原生库和版本标记。资源与依赖按文件散列比较，无法还原完整 Gradle 依赖树。不要从输入报告加载可执行文件。
- --trace 限制 64 MiB 和 5 万条事件。只导入指定 PID 下支持的 TrackEvent、进程 RSS 和部分 ftrace 标记。以最近的 ClockSnapshot 计算 boot_ns，保留原始时间与偏移波动，不将波动当作误差上界。无锚点时不推断跨时钟关系。PID 复用仍应人工核对。支持最多四层 DEFLATE 或单帧 Zstandard 混合嵌套，所有层及同级压缩块共享 64 MiB 展开上限。Python 3.14 以前需安装 backports.zstd。嵌套超过四层、截断、多帧拼接或缺少解码器会记录缺口，停用该轨迹的帧和调度汇总。峰值仅指已观察样本。
- --event-log 最多读取 4 MiB 的本地 Android events 文本，仅保留与包名及其子进程匹配的 am_crash、am_anr 类型、行号、PID 和汇总数。最多展示 100 条。缺少标记不能证明未发生异常。原始日志、堆栈和异常消息不会随摘要输出。

## 任务核实和资源限制

- capture_event_window 的 session_bytes 在首次指定后固定，按该会话所有现存事件 JSONL 文件字节数累计。单次采集仍受 max_events 和 seconds 限制。占满后拒绝继续写入事件，记录跳过原因与区间。此上限不包含报告、索引和 UI 附件。
- task_checkpoint 的 interrupt_read 可以把中断的只读步骤移入 paused。resume 后需重新 begin，仍消耗预算。已完成步骤不重复。
- 需要核实可见页面时，用 capture_ui 的 bind_process=true 取得主进程实例标识，创建任务时将它用作 instance，并预先在步骤中写入 expected_hierarchy_sha256。index_session 的 device_id 应与设备序列号一致。未知效果发生后重新获取绑定进程的快照，用 verify_snapshot 提交 revision、session_id 和 artifact_id。只有开始之后、同设备同实例且指纹一致的成功快照能推进。系统限制访问进程信息、发生重启或页面变化时无法据此确认，保留待核实状态。业务操作成功仍需独立验证。

## 统一真机阶段再执行的采样

在 pc 目录使用 python -m reconbridge_mcp --sample-memory。用重复的 --device 显式指定 ADB 序列号，--package 指定自有应用，--out 指定写入目录。--count、--interval、--timeout 默认分别为 3 次、1 秒、60 秒。每个设备独立运行，最多 8 台，写入单独的 report.json。读取 dumpsys meminfo 的 Java Heap、Native Heap、TOTAL PSS 和 TOTAL RSS。只计算主进程的采样值。指定设备断开、主进程 PID 变化或超时后停止该设备的采样。Ctrl+C 发出取消信号，已启动的单次查询最多等待约 5 秒。现场测试前确认 ADB 在 PATH 内。


## 版本对比页与旧归档导入

打包产物 comparison.html 提供跨版本静态示例。下列命令在项目根目录执行，仅使用离线文件。

```powershell
$studio = "dist/studio-offline/reconbridge-studio.pyz"
python $studio pc/samples/studio/complete.json --compare pc/samples/studio/gap.json --html --out diff.html
python $studio support-bundle.zip --html --out restored.html
```

性能图按单个指标缩放。展开“样本与原始记录”可以定位具有唯一编号的事件和回执。界面轮次从 1 开始，JSON 保留从 0 开始的下标。不同设备或脚本、环境字段缺失、有效样本不足时保留两边数值并暂停计算差值。百分比之差使用百分点。

报告、对比和多会话入口均可读取 ZIP。读取上限为归档文件本身 64 MiB、展开后总量 128 MiB、104 项。工具在内存中核对清单、长度和 SHA-256，不释放附件到目录。清单校验不能验证归档来源。旧版仅在报告未提供 events 时从独立附件恢复事件，避免重复统计。审阅 JSON 也可重新导入，恢复轨道、事件、附件回执和原有采集缺口。

## 统一真机阶段的性能采样

进入 pc 目录后，以 python -m reconbridge_mcp --sample-performance 为入口。--device 可重复指定 1 至 8 个 ADB 序列号，--package 选择自有应用，--out 指定结果目录。--case-id 标识用例。默认只观察已运行的主进程，--rounds 默认 1，--window 默认 2 秒，--timeout 默认每台设备 60 秒。每台设备独立保存 report.json。

只有显式提供 --launch-activity 才会在每一轮发起一次启动请求。该操作可能改变页面。不会强制停止进程，也不会清空统计。按系统实际回报的 LaunchState 和 TotalTime 分组，不根据轮次猜测冷、温或热启动。超时、结果不明或进程变化时终止该设备剩余轮次。启动回执不代表页面业务已经完成。

绘制帧数和卡顿帧数取同一主进程、同一统计起点的 gfxinfo 计数差。卡顿比例等于卡顿帧增量除以绘制帧增量。它不代表丢帧数。统计重置、没有新帧或无法解析时，帧指标留空并写入缺口。内存样本来自窗口结束时的 meminfo，单位 MiB。中断前的独立有效数据仍可查看。采样尚未在设备上验证。

## 持久化采样队列

采样任务与手工 task_checkpoint 日志分别保存。工作区相同时，Standard 和 Full 模式的 sampling_queue 工具与 CLI 使用相同的任务和报告。队列仅调度帧计数与内存观察，不接收任意命令、启动 Activity 或提交 UI 输入。

统一真机阶段可从 pc 目录使用 `python -m reconbridge_mcp --jobs`，指定子命令、--project 和 --device。仅 identify 和 run 会查询设备。其余操作读取或写入本地工作目录。

| 子命令 | 参数及行为 |
| --- | --- |
| identify | --package 指定自有测试应用。返回主进程 PID 和实例标识。读取权限不足时停止。 |
| enqueue | --package 与 --instance 绑定目标。--rounds 默认 3，--window 默认 2 秒，--timeout 从入队起默认 600 秒，--retries 默认 1 次额外手动恢复机会。 |
| list | 查看 task_id、revision、轮次进度、剩余预算及历史回执。 |
| run | 在前台处理启动时的队列快照。可重复 --device 指定最多 8 台设备，同一设备在该工作区只有一个执行器。新加入的任务留待下一次 run。 |
| pause、resume、cancel | 均需 --task-id 和最新 --revision。暂停或取消会终止当前本地查询。恢复只将任务标为就绪，再次 run 才继续。 |
| report | --task-id 选择任务，--out 指向尚不存在的 JSON 文件。省略输出路径时打印到标准输出。可交给 Studio 审阅。 |

MCP 的 action 可取 list、enqueue、pause、resume、cancel、report 和 index。index 将报告摘要写入项目历史。MCP 不会直接触发采样。CLI 和 MCP 都不会在设备断开后自动换机。

每轮前后核对实例与 PID，回执保存路径和 SHA-256。恢复时复用已完成轮次，报告合并前校验散列和环境。执行器异常退出后，再次运行会将遗留的 reading 状态转为暂停，保留已消耗的尝试次数。超时或预算耗尽后不能继续调度。没有提交回执的目录列在 sampling.uncommitted_attempts，存放于工作目录的 .studio/jobs/任务编号/尝试目录 下，供人工复核，不自动删除。即使轮次已结束，出现缺口时 complete 仍为 false。

## 工作流附件配额

调用 index_session 时可以在 metadata 指定 attachment_budget_bytes，例如 67108864 表示 64 MiB。未设置时不额外限制，0 表示不保存工作流附件。新限额从下一次写入开始生效，不会删除现有文件。限额累计 .workflow 下的 UI 快照、回放事件、异步分析及 Perfetto 轨迹，不计 record.json、独立事件流、导出报告或队列目录。独立事件流继续使用 session_bytes。

超限时保存跳过项的名称、请求大小、已用字节和时间。若回放前置快照无法保存，该次输入不会发送。若发送后无法保存，需先核实外部效果。工作流目录缺少最终回执时，预览标记该操作仍在进行或已中断。Perfetto 临时文件清理未获确认时，报告显示待复核路径。

## 主机资源监测

默认运行 scripts/studio_baseline.py 仅依赖标准库。循环模式另需 psutil，本轮使用 7.2.2。从项目根目录运行以下命令可在标准输出获得 JSONL 格式的周期记录。--duration 是总运行秒数，--interval 是周期之间的等待秒数。每个周期都包含五个离线阶段。

```powershell
python scripts/studio_baseline.py --duration 60 --interval 0.5
```

## Perfetto 帧和主线程调度

打包目录中的 scheduling.html 展示合成示例，点击耗时记录可回到对应的唤醒和切入事件。示例由 scripts/studio_trace_fixture.py 生成。进入项目根目录后，使用以下方式比较两个自有应用版本的本地报告。

```powershell
$studio = "dist/studio-offline/reconbridge-studio.pyz"
python $studio old.json --trace old.trace --pid 1234 --compare new.json --compare-trace new.trace --compare-pid 4567 --html --out trace-diff.html
```

每一侧可按相同顺序重复提供轨迹和 PID，最多 30 对。单文件最多 64 MiB、50 万个包和 5 万条保留事件，所有压缩块展开总量最多 64 MiB。每侧合并轨迹时累计最多 10 万条事件。重复的轨迹编号会被拒绝。若进程表包含可用包名，将与会话做交叉核对；无进程表时仍需自行确认 PID。每份包含帧、调度记录或显式等待区间的轨迹贡献一轮独立指标。跨版本差值沿用同环境和双方各 3 个有效样本的阈值。比较帧数前请确保采集窗口和用例长度相同。

- dropped_surface_frames 仅统计目标 PID 的 ActualSurfaceFrameStart 中标为 PRESENT_DROPPED 的帧。同一应用可有多个 Surface，不能据此推算屏幕丢帧数。没有相关记录、呈现状态未知、cookie 重复或采集丢包时不计算总数。
- main_wakeup_median_ms 和 main_wakeup_max_ms 表示主线程 sched_waking 到下一次 sched_switch 切入的时间。支持普通 ftrace 和 CompactSched。匹配不完整、时钟不兼容或存在调度丢包时不计算。这个间隔不能证明锁竞争、I/O 等待或具体业务原因。
- 每个设备和轨迹独立排序。默认 ftrace 时钟使用开机时间。其他受支持时钟使用最近的快照或对应的 ftrace 时钟锚点估算，保留原始时间、锚点距离和偏移波动。未对齐记录只出现在原始分轨。

协议依据见 [Android FrameTimeline](https://android.googlesource.com/platform/external/perfetto/%2B/master/protos/perfetto/trace/android/frame_timeline_event.proto)、[TracePacket](https://android.googlesource.com/platform/external/perfetto/+/master/protos/perfetto/trace/trace_packet.proto) 和 [FtraceEventBundle](https://github.com/google/perfetto/blob/main/protos/perfetto/trace/ftrace/ftrace_event_bundle.proto)。

## Python 离线 SDK

使用 Python 3.10 及以上版本，基础功能不依赖 MCP 或 ADB。打包需要 pip 和 setuptools 77 以上版本。脚本只在临时目录离线构建并测试安装，不发布到外部仓库。

```powershell
python scripts/package_sdk.py
python -m pip install --no-index dist/review-sdk/reconbridge_sdk-1.1.0-py3-none-any.whl
```

```python
import reconbridge_sdk as sdk

before = sdk.load("pc/samples/studio/complete.json")
after = sdk.load("pc/samples/studio/gap.json")
print(sdk.compare(before, after)["median_delta"])
print(sdk.capabilities())
with open("sdk-diff.html", "x", encoding="utf-8") as page:
    page.write(sdk.render_comparison(before, after))
```

sdk.with_trace(report, path, pid) 返回包含轨迹的新副本。原始轨迹解析需要可选的 trace 依赖，版本见 pc/requirements-studio.txt。sdk.analyze、sdk.migrate、sdk.dashboard、sdk.render 与 Studio 共用实现。sdk.ReviewPlugins 支持声明输入字段的本地回调。安装后也可以用 python -m reconbridge_sdk 运行相同的离线命令行。版本号 1.1.0 仅指 Python 离线接口，与设备端和项目版本独立。

## 比较两个版本的 Gradle 依赖

在可信项目的两个版本中各运行一次以下命令。Gradle 会执行项目构建脚本，离线模式要求插件和依赖已缓存。请替换初始化脚本路径及模块名。任务仅导出依赖，不打包 APK。

```powershell
.\gradlew.bat --offline --no-configuration-cache -I C:\ReconBridge\scripts\studio-dependencies.gradle :app:studioReleaseDependencies
```

默认输出为 app/build/reports/studio/releaseRuntimeClasspath.json。多渠道项目可指定 -PstudioConfiguration=demoReleaseRuntimeClasspath，输出文件名随配置改变。再次运行会覆盖同路径的图，请分别保存两版结果。

在 ReconBridge 根目录用内置样例复现比较，或直接打开 dist/studio-offline/dependency-comparison.html。

```powershell
$studio = "dist/studio-offline/reconbridge-studio.pyz"
$s = "pc/samples/studio"
python $studio "$s/complete.json" --dependencies "$s/dependencies-before.json" --compare "$s/gap.json" --compare-dependencies "$s/dependencies-after.json" --html --out deps.html
```

省略 --html 可输出 JSON。Python 调用 sdk.with_dependencies(report, path) 返回附带 dependency_graph 的副本。sdk.compare 和 MCP compare_reports 的 dependency_changes 按组件比较解析版本、直接引入状态和上游组件。约束边仅保留在原始图中。任一侧缺图、包含解析问题、模块或配置不一致、双方已知包名不同都会返回 incomplete，暂停增删判断。

图只覆盖 Gradle 解析到的组件关系。所选配置直接声明的本地文件依赖会标记为缺口，子模块内嵌文件、原生库和最终 APK 经裁剪保留的内容需另行核对。单个图文件上限 8 MiB。运行 python scripts/check_studio_gradle.py <gradle可执行文件路径> 可用临时 Maven 仓库离线验证版本冲突和未解析依赖。

## 在版本报告中查看场景差分

打开 dist/studio-offline/scenario-comparison.html 查看合成示例。使用同一份样例生成 JSON 的命令如下。

```powershell
$s = "pc/samples/studio"
python dist/studio-offline/reconbridge-studio.pyz "$s/complete.json" --compare "$s/gap.json" --scenario-diffs "$s/scenario-diffs.json" --out scenarios.json
```

以 pc/samples/studio/scenario-diffs.json 为模板。schema_version 设为 1。methods 填写已有 diff_scenarios 返回的对象，graph 填写已有 diff_call_graph_scenarios 返回的对象，可以只提供其中一类。CLI 只读取本地 JSON，文件上限 8 MiB。SDK 的 compare、render_comparison 以及 MCP compare_reports 接受同样的 scenario_diffs 对象。

- before 和 after 分别填写基线和候选会话的 session_id、version、package、script 与 case_id 字符串。两侧的 methods 和 graph 分别填写对应差分中的 a 和 b 场景名称。确认各自采集完整后将对应的 methods_complete 或 graph_complete 设为 true。附件缺失与独立场景是否完整需要分别核对。
- 会话绑定或设备环境检查失败时暂停场景比较。单类记录缺失、来源报错、顺序不匹配或调用图范围不一致时，另一类有效统计仍保留。查看 scenario_changes 获取状态、计数和阻塞原因。未提供的类型不会计为零。
- 差分输入可能包含参数原文，请保存在受控目录。输出仅保留场景名称、汇总计数和状态，原会话本身仍可能含敏感信息。无会话引用的旧差分只能依赖提供者声明。两个版本的命中次数或覆盖差异不能单独证明性能变化的原因。

## 服务资源与任务恢复

diagnose_target 的 versions 区分 PC 离线 SDK 版本、守护程序版本、磁盘 module.prop 版本、协议版本、服务实例、已安装 Tracer 版本码与各进程实际报告的组件。resource_status 表示监控能力。旧服务或未上报的进程字段保持未知。服务实例与应用进程实例是不同的标识。

在 pc 目录运行以下命令。监控只使用环境中已配置的 RECONBRIDGE_URL 和 RECONBRIDGE_TOKEN，需指向已有的可信服务。不会启停设备端口。将参数替换为项目名、设备标识及上述 service_instance_id。device 是调用方给出的归档标签，连接由 URL 指定，实例不匹配即停止。

```powershell
python -m reconbridge_mcp.monitor --project demo --device deviceA --instance SERVICE_ID --phase idle --duration 3600 --interval 5
```

可选阶段有 idle、capture、burst、reconnect、cleanup。阶段名称仅用于标注，程序不会制造负载。周期输出 JSONL，包含服务 RSS、线程数、累计 CPU 时间、单核口径 CPU 百分比、事件序号、覆盖数、订阅队列及丢弃量、主机剩余空间。首条及缺口后的首条不推算 CPU 使用率。上游丢失量未知。请求失败记录缺口，服务实例变化停止采样，历史写入失败输出失败记录并关闭连接。每项目每设备保留最近 1440 条，task_overview 返回最近 60 条。需要更长历史时将标准输出另行保存。

task_overview(project, device) 同时列出普通任务与采样任务的进度、预算、完成效果、待核实项及待清理资源。相同工作区及设备标识下，开始步骤时跨项目检查占用。过期读任务在下一次申请占用时回收，迟到回执因版本过期被拒。任务处于 verify 或取消后仍需核实时，其他任务不能抢占设备。读取独立 UI 快照仍可用于核实。

- task_checkpoint 的 recover 适用于确认原执行者已经退出的普通任务。中断读取转为暂停，预算或时间已耗尽时过期。已完成回执保留，未核实的操作不会自动重发。采样工作进程退出后的恢复仍通过 --jobs run 的设备锁处理。
- cancel 保留 effects 与 cleanup。finish 可用 receipt.pending_cleanup 补充资源名称。cleanup_done 需 resource 与 evidence_ref，记录实际回收证据，不删除原始文件。resolve 需 confirmed 为 true、布尔值 applied 及 evidence_ref。已取消任务补记核实结果后仍保持取消。
- replay_ui_steps 在有设备序列号时记录任务编号、设备和进程，执行前写入检查点。普通回执只确认输入和快照。若要核实计数，在输入步骤或手工任务步骤中加入 `"counter":{"resource_id":"org.demo:id/count","before":0}`。要求目标包内唯一、非密码的十进制计数节点。初值不符时不发送输入，操作后仅恰好增加一次才确认。若超时，使用绑定进程的新 capture_ui 快照和 verify_snapshot。系统检查采集时间、实例、文件散列及节点，无法核实时保留 verify。界面计数无法证明后台交易已提交。

## 交互工作台与跨版本核对

从仓库根目录运行下列示例，或直接打开 dist/studio-offline/interactive.html。默认 --html 导出仍无脚本。--interactive 会生成带固定脚本散列的本地 HTML，不启动服务器。SDK 也可用 sdk.interactive 包装自身生成的页面。

```powershell
$s = "pc/samples/studio"
python dist/studio-offline/reconbridge-studio.pyz "$s/complete.json" --include "$s/gap.json" --include "$s/scheduling.json" --interactive --out workspace.html
```

- 输入关键词筛选展开前的事件详情，勾选“仅失败或未解析”可缩小范围。从索引跳转到被隐藏的回执时自动清除筛选。筛选只作用于各会话页面渲染的前 2000 条记录。
- Chrome 或 Edge 支持本地文件访问时，可选择由 monitor 输出的 JSONL。每两秒读取最后 256 KiB，显示最新一条服务资源记录。点击停止可结束刷新。同时显示任务状态、待核实和清理数量。原报告和历史统计保持不变。请使用 UTF-8 或 Windows PowerShell 默认的 UTF-16LE。
- 多会话或版本比较时，可在 session.clock_anchors 数组中提供下列格式的锚点。每个设备、轨迹只接受一个锚点。以 unix_ns 加事件 boot_ns 与锚点 boot_ns 的差值进行估算。仅纳入 radius_ns 范围内的同设备同轨迹 Perfetto 事件。uncertainty_ns 应由采集者提供，覆盖整个有效区间的时钟偏差和漂移。缺少同步证据时保持分轨。校准不放宽性能比较的同设备要求。

```json
{"device_id":"deviceA","trace_id":"demo","boot_ns":1000000000,"unix_ns":1800000000000000000,"radius_ns":5000000000,"uncertainty_ns":3000000}
```

session.scenario_refs 可按 methods 和 graph 分别保存归属记录。每条包含 name、session_id、version、package、case_id、script 及 complete。两侧都与差分匹配后显示 matched_session_refs，若仅一侧提供或内容冲突则暂停该类统计。两侧均未提供时显示 declared。可通过 index_session 的 metadata 补录上述两种字段，补录信息仍需核实来源。

版本比较结果含 apk_bytes_delta、changes.embedded 与 incident_counts。--event-log 和 --compare-event-log 分别导入两份日志。缺失数据保留 null，日志匹配数不能代替崩溃率。项目编号不符或只填写一侧时不计算性能中位数差。

同时提供 Gradle 图与 APK 时，packaged_evidence 按 META-INF/maven 下的 pom.properties 比较已解析版本和包内标记。仅接受路径与 groupId、artifactId 一致的简单属性记录，每份上限 64 KiB，合计 4 MiB。assets、res/raw、DEX 和嵌入归档按文件散列比较，不递归解包。已移除元数据或被合并进 DEX 的库标记为未确认，需要结合构建侧证据判断是否被裁剪。

## 性能诊断与多设备总览

在仓库根目录执行下列命令导出兼容性矩阵。直接打开 dist/studio-offline/interactive.html 可查看内置样例，compatibility.json 为对应的命令行输出。

```powershell
$s = "pc/samples/studio"
python dist/studio-offline/reconbridge-studio.pyz "$s/complete.json" --include "$s/gap.json" --include "$s/scheduling.json" --matrix --out devices.json
```

SDK 的 compatibility_matrix 和同名 MCP 工具接受最多 128 份报告。每行代表一次会话，保留设备、连接方式、型号、系统、ABI、应用与组件版本、用例、脚本、有效轮次、缺口、失败轮次及分指标样本量、中位数和范围。missing 列出未明确记录的条件。complete 描述采样完整性，不能作为用例通过结论。HTML 最多 32 份会话，点击设备进入原报告。展开性能中位数可看前 500 轮趋势和原始记录，空位不补零。

在 pc 目录可通过下列命令只读检查 1 至 8 台设备。MCP 对应 device_fleet(project, devices)。普通任务列出待核实效果和清理项，采样任务另行校验报告归属及文件摘要。单份报告缺失或损坏时显示 unavailable，不影响其他报告。

```powershell
python -m reconbridge_mcp --jobs fleet --project demo --device deviceA --device deviceB
```

采样入队时可声明 --device-type physical 或 emulator，--transport usb 或 wireless_adb。MCP 的 sampling_queue 使用 device_type 和 transport。默认 unknown 和 adb 表示类型或链路未细分。声明不改变实际连接，仍以明确的 ADB 序列号为准。直连 Wi-Fi 会话可在报告中标注 wifi，不通过 ADB 队列执行。对比时已声明的设备类型或连接方式不一致会暂停差值计算。

- dropped_display_frames 通过 [Perfetto 帧协议](https://android.googlesource.com/platform/external/perfetto/%2B/HEAD/protos/perfetto/trace/perfetto_trace.proto) 的 display_frame_token 关联显示帧，同一显示帧只计算一次。仅覆盖目标应用相关显示帧。缺失或重复映射、状态未知、丢包时不推算。合成样例中 1 个应用表面丢帧与 1 个显示帧丢弃分别统计，不相加。
- main_lock_wait_max_ms 与 main_io_wait_max_ms 取主线程 TrackEvent 显式标注的 lock_wait、io_wait 区间最大值，单位毫秒。按原始包顺序配对同一轨道上的嵌套 BEGIN 和 END。时钟不一致、区间未结束或数据缺失时保留缺口。不从调度延迟推断原因。样例中两个峰值分别为 7 ms 和 4 ms。

## 离线 SDK 统一接口

Python 包版本为 1.1.0，JSON 请求使用 api_version 1。报告使用独立的 schema_version，读取旧会话、v1 与 v2 报告，写出 v2。兼容范围为离线分析接口，设备协议版本按健康信息单独协商。既有 Python 函数、CLI 位置参数和 MCP 工具保留。安装 wheel 后也可运行 reconbridge-review。

以下请求可直接保存为 UTF-8 JSON。也可使用 dist/studio-offline/sdk-request.json 查询能力清单。

```json
{
  "api_version": 1,
  "operation": "analyze",
  "params": {
    "report": {
      "schema_version": 1,
      "session": {"package":"org.example.demo","session_id":"example"},
      "artifacts": [{"artifact_id":"step-1","receipts":[
        {"ok":false,"input_attempted":true,"failure_stage":"input","error":"timeout"}
      ]}]
    }
  }
}
```

- Python 使用 sdk.execute(request)，MCP 使用 sdk_request 并传入 request 对象。Lite、Standard 和 Full 均提供这一入口。
- 在仓库根目录运行 `python dist/studio-offline/reconbridge-studio.pyz --request request.json --out response.json`。也可以在 pc 目录用 `python -m reconbridge_mcp --review --request request.json --out response.json`。安装独立 wheel 后使用 `python -m reconbridge_sdk --request request.json --out response.json`。请求文件上限 64 MiB，输出路径必须尚不存在。
- 成功返回 api_version、ok 和 result。失败返回 stage、error_code、message、input_attempted、effect_unknown 和 retryable 等字段。请求模式的 CLI 写出失败响应后退出码为 2。命令行参数错误及输出文件创建失败由本地程序单独报告。
- capabilities 的 parameters 列出各操作必填及可选字段。操作包括 migrate、analyze、compare、matrix、render、render_comparison、dashboard、negotiate、normalize_receipt、plugin_compatibility 及 capabilities。JSON 入口只接受内联数据。load、with_apk、with_trace、with_dependencies、with_event_log 和插件执行仅在本地 Python 中可用。with_apk 需要调用方指定可信 aapt2。
- negotiate 接收 health、required 和可选的 not_loaded 名称列表。required 为能力名到最低版本的映射。输出区分 not_loaded、unsupported、version_mismatch 和 ready。未连接设备时不可将模拟输入视为实测。
- 插件清单中 requires 声明可读字段，capabilities 可选，声明所需的离线 SDK 功能。min_schema 和 max_schema 对应迁移后的报告版本。插件回调仍只接受已声明字段的副本。插件代码必须由可信调用方在本地注册。
- 任务日志和离线报告共用 normalize_receipt。保留原始错误和失败阶段。已尝试输入且失败、又无可靠的未生效证据时标为效果未知，禁止自动重试。报告的 receipts 列出标准回执，原始记录保留在 tracks 中。人工核实不能由错误码替代。

运行 scripts/package_studio.py 和 scripts/package_sdk.py 后，使用同一 PC Python 环境运行 `python scripts/check_sdk_contract.py` 验证清单、隔离安装、成功及失败响应。该检查使用本地样例，不连接手机。

## SDK 1.1 工作区与批量调度

Python 端通过 `sdk.Workspace(root)` 打开本地 SQLite 工作区。与 PC 端共享任务时传入相同的 .studio 目录。离线 JSON 接口不接受调用方指定的工作目录、回调或设备命令。

- overview(project, device) 汇总任务和资源历史。checkpoint 复用任务日志。watch 使用调用方提供的 get(path) 和 emit(row) 适配器读取服务状态并输出监测记录，服务实例变化时停止。接入时要为网络读取设置超时。Studio 每次刷新展示最多 64 条活动或待处理任务。
- batch(project, items) 及 MCP task_batch 支持 pause、resume、cancel、recover 和 expire。每项含 device、package、instance、task_id、revision、action。一次最多 128 项、8 台设备。每台设备按输入顺序处理，不同设备可并行。逐项返回结果，不自动回滚其他已完成项。recover 仅用于确认原执行者已退出的情形。
- Python 的 batch 还可传入 readers 字典。read 操作仅允许 effect 为 false 且显式登记 reader 的任务步骤。读取函数接收 project、device、package、instance、deadline，须核对目标并遵守截止时间，返回不超过 512 个字符的证据引用。超时结果不推进进度。回调在本机运行，不受沙箱保护，不可用于不可信代码。网络端不能注册回调。
- --sample-memory 和 --sample-performance 使用包名作为默认项目，占用同一设备时拒绝新请求。独立采样的 observation- 前缀标识一次采样，不作为应用进程身份证明。启动确认未知会保留核实状态。若外部操作已开始，取消不能撤回已发送的输入。

### 无应用标注时的证据

提供完整调度数据时，主线程从睡眠切出到被唤醒的间隔与唤醒后的调度延迟分别计算。只有唯一、同时间域的 sched_blocked_reason 标记 io_wait 时才报告 kernel_io_wait_max_ms。没有唯一原因时记录 unclassified_sleep_max_ms，不认为是锁竞争。轨迹丢失时不计算。原始调度记录可从报告回溯。

导出 Gradle 图时可追加 `-PstudioArtifactHashes=true`。首次使用建议配合 --offline 验证本地缓存。脚本计算解析到的外部组件文件 SHA-256。文件在 APK 中原样保留且散列仅属于一个组件时列入 exact_files，多个组件共享散列则列入 ambiguous_files。DEX 合并、重打包及裁剪会改变原始字节，未匹配不证明删除。
