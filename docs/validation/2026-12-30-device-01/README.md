# ReconBridge 真机回归记录（批次 `2026-12-30-device-01`）

- **开始时间**：2026-12-30 21:29:10 +08:00
- **结束时间**：2026-12-30 22:33:00 +08:00
- **操作人**：Antigravity（自动化真机回归执行）
- **工作目录**：`F:\Desktop\project\CS\逆向模块`
- **基准提交 / 工作区**：基准 `3b6e657`（含交接前未提交改动 + 本轮实机修复 `m3/zygisk/module.cpp` 与 `module/sepolicy.rule`）
- **主机环境**：Windows 11，Python 3.11.15（`pc/.hostenv`），Android SDK 34/37，Build-Tools 37.0.0，NDK `27.3.13750724`，JDK `21.0.13`
- **设备矩阵**：
  - **DEV-A（环境 A）**：Xiaomi `25019PNF3C`（`xuanyuan`），Android 17 / API 37，`arm64-v8a`，KernelSU `ksud 3.3.2 (uapi: 7)` + `magic_mount_rs` + `susfs4ksu_unified` + `zygisksu`（ZygiskNext）+ `zygisk_lsposed`（LSPosed），USB 连接 + 隔离 WLAN（`192.168.x.x`），初始电量 60% / 温度 34.6°C / `/data` 可用 360G
  - **DEV-B（环境 B）**：未连接（缺第二台真机，双机相关子项记 `BLOCKED`）
  - **环境 C（x86_64 Android）**：未提供（x86_64 专属子项记 `N/A` 或 `BLOCKED`）

## 候选产物与 SHA-256

| 产物 | 版本 / 说明 | SHA-256 |
|---|---|---|
| `dist/ReconBridge-Studio-1.1.0-rc1-5845d4809896.zip` | PC Studio RC1（含 SDK 1.1.0 / 离线工具） | `5845d4809896688ec7172bab28deaf56fd8efe1b7133b83f5d3bb38dd5947c79` |
| `dist/ReconBridge-M5.8.zip`（本轮最终修复构建） | KernelSU 模块（含 `preAppSpecialize` 修复） | `814c56c171efa33b9c60aa7a29f52e4cfce86caaaacf1ce0654927aa70f72afb` |
| `module/bin/reconbridge_daemon` | ARM64 守护进程（与设备磁盘及运行中 `/proc/<pid>/exe` 一致） | `85f6f70926c60da3b0cd78d2e13cc51cf925913d0e2c4dc66230648f15f4a400` |
| `module/zygisk/arm64-v8a.so` | ARM64 Zygisk 注入层（与设备磁盘一致） | `7175a911876f1e163070c8274a57eac4c107889eb239866fb59de9967f7e1585` |
| `com.reconbridge.tracer`（设备已装） | Tracer 1.2.0（签名指纹 `a894c6f4...`，与本机 debug keystore 一致） | 基线备份于 `build/device-baseline-20261230/device_tracer.apk` |
| `build/android-fixture/rb-fixture-v1-release.apk` | ARM64 Release 综合测试夹具 v1.0.0（`-O2` + 本地 debug 签名） | `217421e325ea25535d3777101ea3cba1b12d17af003da79b37e3d83f09fc40a5` |
| `build/android-fixture/rb-fixture-v2-release.apk` | ARM64 Release 综合测试夹具 v2.0.0（用于 `DIFF-01`） | `601c3b467e1fc30ee894fe990032bb594b26016195096bf637a2e70a6d2d65c2` |
| `build/android-fixture/rb-control-release.apk` | ARM64 Release 隔离对照包（用于 `ENV-02`） | `02e582ba2d24af3055c6101f29f3717b7b5c3f526f1f9dc1349313ebed6d8975` |

> 注：本机下载 Gradle 8.13 超时，未重新生成 Tracer APK；已核对 `m5/tracer/app/src` 最后修改时间（2026-10-10）与设备已装 Tracer 1.2.0 一致。

## 本轮发现并修复的实机缺陷

1. **已修复（P0 阻断）—— KernelSU `umount modules` 导致非 root 目标应用加载 `libshadowhook.so` 失败**：
   - **现象**：首次升级模块并运行 Native 套件时，`runtime_hook_status` 报 `engine.status=failed`，错误为 `dlopen failed: library "libshadowhook.so" not found`；随后仅用 FD 回退加载 `libshadowhook.so` 后 `sh_init()` 报错误码 12（`Init linker mod failed`）。
   - **根因**：KernelSU 默认对非 root 目标应用执行 `umount modules`，导致 `postAppSpecialize` 时 `/system/lib64/libshadowhook.so` 与 `libshadowhook_nothing.so` 在应用挂载命名空间中已被卸载（`zygote64` 的 `mountinfo` 中仍存在）。
   - **修复**：
     - [module/sepolicy.rule](../../../module/sepolicy.rule)：新增 `allow zygote ksu unix_stream_socket connectto`。
     - [m3/zygisk/module.cpp](../../../m3/zygisk/module.cpp)：在 `preAppSpecialize`（KernelSU `umount` 之前）向 `@reconbridge_inject` 探测本包是否有 Hook 配置并立即关闭临时 socket（避免跨 `AppSpecialize` 遗留 FD）；无配置应用零开销退出，有配置应用在 `preAppSpecialize` 挂载可见期直接完成 `dlopen` + `sh_init()`，再由 `postAppSpecialize` 建立长连接与落地下发配置。
   - **复测**：重编打包、通过 `ksud module install` 升级并重启 DEV-A 后，`shadowhook` 状态恢复 `ready`，`loader` 状态 `installed`（`shadowhook_linker_fini_init`），随后 `ENV-01/02`、`NAT-01..06`、`FP-01..03`、`LDR-01..04`、`JNI-01..06`、`STB-01`、`STB-04` 全部实机通过。

2. **待修复（P0 实机缺陷）—— `FP-04` C++ 异常跨 ZygiskNext 匿名网关展开触发 `SIGABRT`**：
   - **现象**：对 `rb_throw_cpp` 安装 Native Hook 后抛出 `std::runtime_error("rb_cpp_exc")`（已在夹具 JNI 包装层 `try/catch`），进程仍触发 `Fatal signal 6 (SIGABRT)`：`Abort message: 'terminating due to uncaught exception of type std::runtime_error: rb_cpp_exc'`。
   - **复现堆栈**：`#05 __cxa_throw -> #06 librb_fixture.so (rb_throw_cpp+96) -> #07 pc 000000000003fe34 <anonymous:2cd5b47000>`。
   - **根因**：ZygiskNext 将注入的 `arm64-v8a.so` 映射到匿名内存并从 `dl_iterate_phdr` 隐藏，导致 `libunwind` 无法为 `rb_native_call` 找到 `.eh_frame` 展开表（尽管 `native_bridge.S` 已编写 `.cfi_startproc` 指令），展开失败调用 `std::terminate()`。
   - **影响**：在 ZygiskNext ARM64 环境下，不得 Hook 会向调用者抛出 C++ 异常的 Native 函数；如需支持，需在注入层初始化时显式注册 `.eh_frame`（`__register_frame`）或为 C++ 异常路径增加专门机制。

---

## 新增功能真机验收（12 项）

| 编号 | 本轮结论 | 实测摘要 | 证据 |
|---|---|---|---|
| REL-01 | **PARTIAL** | 已完成从上一兼容版（2026-10-10 M5.8）经 `ksud module install` 升级到最新构建、重启启动、配置保留与三处 SHA-256 一致性核对；干净环境全新安装、回滚与卸载复验待单独窗口执行。 | [ENV-01/env-01.json](ENV-01/env-01.json) |
| RES-01 | **PASS** | 实测空闲、突发（20 次查询）、采集中、守护进程重启（`service_instance_id` 变更）、停止后五段健康状态，对照 `/proc/<pid>/status`（VmRSS、Threads、FD 数、`/data/adb/reconbridge` 磁盘占用）全部核实。 | [RES-01/res-01.json](RES-01/res-01.json) |
| RES-02 | **NOT_RUN** | 30 分钟冒烟 / 8 小时 / 24 小时长期稳定性测试需专用长稳窗口执行。 | — |
| TASK-01 | **PARTIAL** | 单机排队、pause、resume、begin/finish、未确认副作用拒绝、过期修订（stale revision）拒绝、cancel 及清理记录全部 PASS；双机并发因缺少 DEV-B 记 `BLOCKED`。 | [TASK-01/task-01.json](TASK-01/task-01.json) |
| TASK-02 | **BLOCKED** | 重启后 DEV-A 处于锁屏状态（`NotificationShade`），无法抓取前台可见层级完成实机点击与 `verify_snapshot`；解锁屏幕后可立即复跑。 | — |
| STUDIO-01 | **PASS** | 在断连离线模式下导出 `support-bundle.zip`，使用独立 `dist/studio-offline/reconbridge-studio.pyz` 重新打开并生成 HTML 报告，核对清单长度与 SHA-256 全部一致。 | [STUDIO-01/studio-01.json](STUDIO-01/studio-01.json) · [STUDIO-01/studio-01.html](STUDIO-01/studio-01.html) |
| STUDIO-02 | **PASS** | 在 DEV-A 采集真实 Perfetto 轨迹（1s/3s/5s），核对远端临时文件清理且旁置文件保留，使用 `reconbridge-studio.pyz --trace --pid --html` 成功解析生成轨迹审阅页。 | [STUDIO-02/studio-02.json](STUDIO-02/studio-02.json) · [STUDIO-02/trace-review.html](STUDIO-02/trace-review.html) |
| DIFF-01 | **PASS** | 使用自有 Release 夹具 `v1.0.0` 与 `v2.0.0` 两版 APK（每版 3 个有效样本），通过 `reconbridge-studio.pyz --compare --apk --compare-apk --aapt2` 完成真实 APK 与轮次对比。 | [DIFF-01/diff-01.json](DIFF-01/diff-01.json) |
| PERF-01 | **PASS** | 在 DEV-A 实测 `--sample-memory`（3 轮 `complete=true, gaps=[]`）与 `--sample-performance`（2 轮，锁屏无新帧时如实记录缺口不伪造指标）。解锁前台流畅/卡顿帧对比待解锁后补采。 | [PERF-01/perf-01.json](PERF-01/perf-01.json) |
| DEV-01 | **BLOCKED** | 仅连接单台真机 DEV-A，缺少 DEV-B 无法验证双机矩阵、单机断连与串机隔离。 | — |
| API-01 | **PASS** | `scripts/check_sdk_contract.py` 全量通过，核对 Python SDK wheel、CLI、MCP 与 Studio pyz 对相同输入的输出逐字节一致及 schema/错误语义。 | [API-01/api-01.json](API-01/api-01.json) |
| API-02 | **PASS** | 在 DEV-A 独立执行 `pytest pc/test_mobile_mcp_e2e.py` 通过（49 工具清单、`device_status`、`remote_shell`、`recent_events`、`toolchain_status`、文件下载/Range 206/401 鉴权）。 | [ENV-04/env-04.json](ENV-04/env-04.json) |

**补充 12 项汇总**：`PASS 7` · `PARTIAL 2`（`REL-01`、`TASK-01`）· `BLOCKED 2`（`TASK-02`、`DEV-01`）· `NOT_RUN 1`（`RES-02`）· `FAIL 0`。

---

## 原始用例逐项记录（55 项）

| 编号 | 优先级 | 验收项 | 上轮 | 本轮 | 证据 / 说明 |
|---|---|---|---|---|---|
| ENV-01 | P0 | 部署版本与能力一致 | 部分 | **PASS** | [ENV-01/env-01.json](ENV-01/env-01.json)（候选/磁盘/运行中 daemon exe 三方 SHA-256 一致；`shadowhook=ready`，`loader=installed`，`jni_mappings=3`，`resource_status=1`） |
| ENV-02 | P0 | 冷启动、目标作用域与多进程 | 待测 | **PASS** | [ENV-02/env-02.json](ENV-02/env-02.json)（主进程 + `:worker` 子进程均命中替换 555；`com.example.reconbridge.control` 隔离未误改；重启后新 PID/实例生效） |
| ENV-03 | P1 | adb、Wi-Fi 与多设备选择 | 部分 | **PARTIAL** | [ENV-03/env-03.json](ENV-03/env-03.json)（USB ADB + Wi-Fi 直连 401/200 + 配置逐字节恢复 + HTTP 正常但 ADB 不可用时 UI/Perfetto 明确报错均 PASS；双机选择因缺 DEV-B `BLOCKED`） |
| ENV-04 | P1 | 手机 MCP 与 PC MCP 入口 | 通过 | **PASS** | [ENV-04/env-04.json](ENV-04/env-04.json)（PC Full 116 / Standard 34 / Lite 20；手机 MCP 49 工具 + E2E PASS + 401 鉴权拒绝） |
| NAT-01 | P0 | 新增、替换与真实命中 | 待测 | **PASS** | [NAT-01/nat-01.json](NAT-01/nat-01.json)（基线 10 → 99 → 123，同 PID，事件记录与 `hook_id` 吻合） |
| NAT-02 | P0 | 空闲时物理撤钩 | 待测 | **PASS** | [NAT-02/nat-02.json](NAT-02/nat-02.json)（入口 64 字节安装前/后/撤钩后逐字节恢复一致，`slots_used=0`，返回值恢复 10，撤钩后零新事件） |
| NAT-03 | P0 | 在途调用结束后撤钩 | 待测 | **PASS** | [NAT-03/nat-03.json](NAT-03/nat-03.json)（屏障阻塞 >5 秒期间不恢复入口/不回收槽位，释放后旧调用返回 888，随后物理撤钩恢复 57） |
| NAT-04 | P0 | 同进程连续复用超过 64 个点 | 待测 | **PASS** | [NAT-04/nat-04.json](NAT-04/nat-04.json)（不重启进程连续完成 132 轮安装/调用/撤钩/回收 + 回收槽位挂载浮点目标验证） |
| NAT-05 | P0 | 64 槽容量边界与恢复 | 待测 | **PASS** | [NAT-05/nat-05.json](NAT-05/nat-05.json)（满 64 槽后第 65 个被拒且 `retained_previous_config=true`；删除并等回收到 63 后新增成功） |
| NAT-06 | P0 | 无效配置与别名冲突 | 待测 | **PASS** | [NAT-06/nat-06.json](NAT-06/nat-06.json)（批内重复 ID、>8 参数、非法类型、符号+offset 同址别名均不破坏既有有效 Hook） |
| FP-01 | P0 | 整数、指针与浮点混合参数 | 待测 | **PASS** | [FP-01/fp-01.json](FP-01/fp-01.json)（`rb_mix` 与 `rb_mix_ptr` 替换浮点参数与返回值、事件位模式与结果全部准确） |
| FP-02 | P0 | 8 参数和 x86_64 栈传参 | 待测 | **PASS** | [FP-02/fp-02.json](FP-02/fp-02.json)（ARM64 8 整数/8 浮点/8 混合带权校验循环通过；x86_64 栈传参子项在环境 A 记 `N/A`） |
| FP-03 | P1 | NaN、Inf、负零与舍入 | 待测 | **PASS** | [FP-03/fp-03.json](FP-03/fp-03.json)（`+0/-0/±Inf/NaN payload/次正规数` 位模式与 JSON 合法性通过，非法 NaN 替换拒绝） |
| FP-04 | P0 | void、C++ 异常与透传 | 待测 | **FAIL** | [FP-04/fp-04.json](FP-04/fp-04.json)（void 副作用与禁替返回 PASS；C++ 异常跨 ZygiskNext 匿名网关展开触发 `SIGABRT`，详见上方缺陷说明） |
| LDR-01 | P0 | 未加载库和无效符号 | 待测 | **PASS** | [LDR-01/ldr-01.json](LDR-01/ldr-01.json)（未加载 `librb_delayed.so` 保持 `pending`、`dlopen` 后自动 `installed` 命中；无效符号经 ~200 次维护转 `failed`） |
| LDR-02 | P0 | 真实卸载与仅减引用 | 待测 | **PASS** | [LDR-02/ldr-02.json](LDR-02/ldr-02.json)（双次 `dlopen` 关闭第一个句柄不报卸载，关闭最后一个句柄后上报 `native_library_unloaded`） |
| LDR-03 | P0 | 卸载后重载和路径歧义 | 待测 | **PASS** | [LDR-03/ldr-03.json](LDR-03/ldr-03.json)（100 次卸载/重载循环通过，含 1 次真实同基址重载 `same_base_reuses=1`） |
| LDR-04 | P0 | 依赖库、析构内关闭和存活库重装 | 待测 | **PASS** | [LDR-04/ldr-04.json](LDR-04/ldr-04.json)（`librb_outer.so` + `librb_dep.so` 依赖卸载无死锁且双双上报 `native_library_unloaded`；x86_64 子项环境 A `N/A`） |
| LDR-05 | P1 | 观察能力缺失与边界标识 | 待测 | **BLOCKED** | 缺少回调/符号不可用的兼容环境或专用故障注入构建（主机已覆盖） |
| JNI-01 | P0 | 观察器安装与成功注册 | 待测 | **PASS** | [JNI-01/jni-01.json](JNI-01/jni-01.json)（`observer_version=2`，Register/Unregister 均 `installed`，`JniTarget.dynNative` 映射信息准确） |
| JNI-02 | P0 | 重注册与注销 | 待测 | **PASS** | [JNI-02/jni-02.json](JNI-02/jni-02.json)（重注册旧项 `superseded`、注销 `unregistered`，`include_inactive=False` 返回空） |
| JNI-03 | P0 | 同名类与进程身份隔离 | 待测 | **PASS** | [JNI-03/jni-03.json](JNI-03/jni-03.json)（双 `InMemoryDexClassLoader` 同名类产生不同 `class_id`，单独注销其一不影响另一实例，含 `:worker` 子进程） |
| JNI-04 | P1 | 类回收与缓存边界 | 待测 | **PASS** | [JNI-04/jni-04.json](JNI-04/jni-04.json)（弱引用类经 GC 回收且后续 JNI 观察记录回收状态） |
| JNI-05 | P0 | 库卸载导致映射失效 | 待测 | **PASS** | [JNI-05/jni-05.json](JNI-05/jni-05.json)（动态库卸载后旧映射转 `module_unloaded`，重载再注册新映射生效，`current_bindings_verified=false`） |
| JNI-06 | P1 | Java_* 静态导出与地址解释 | 待测 | **PASS** | [JNI-06/jni-06.json](JNI-06/jni-06.json)（真实 ELF 导出短/长重载/下划线/数组符号准确识别，非法 ELF `/system/etc/hosts` 返回 400） |
| JAV-01 | P0 | 重载、替换、异常和 live unhook | 待测 | **BLOCKED** | DEV-A 当前 `com.reconbridge.tracer` 在 LSPosed 中的作用域为空且设备已锁屏，需解锁并在 LSPosed 勾选夹具作用域后执行 |
| JAV-02 | P1 | 动态类、Activity 切换与上下文 | 待测 | **BLOCKED** | 同 `JAV-01`，需先在 LSPosed 启用夹具作用域 |
| UI-01 | P0 | 层级、截图与证据文件 | 通过 | **PASS** | [UI-01/ui-01.json](UI-01/ui-01.json)（XML/JSON/PNG 长度与 SHA-256 核对通过，密码字段 `[redacted]`，`atomic_snapshot=false`，切桌面采集失败） |
| UI-02 | P0 | 预览与唯一选择器执行 | 通过 | **BLOCKED** | 本轮首次执行已通过前 5 步及 `%` 规则拒绝，重启后设备锁屏暂阻塞完整 8 步复采（2026-11-29 已通过，解锁后可立即复采） |
| UI-03 | P0 | 歧义、禁用与页面变化 | 通过 | **PASS** | [UI-03/ui-03.json](UI-03/ui-03.json)（缺失、重名、禁用、过期哈希 4 组反例均停止且未发送输入，表单计数不变） |
| UI-04 | P0 | 输入超时不重复发送 | 通过 | **BLOCKED** | 重启后设备锁屏暂阻塞本轮复采（2026-11-29 已通过，解锁后可与 `TASK-02` 一并复跑） |
| UI-05 | P1 | UI 步骤关联事件窗口 | 部分 | **BLOCKED** | 已在夹具实现 `TriggerEvent` 原生事件按钮，重启后设备锁屏暂阻塞前台点击，解锁后可立即验证带已知事件窗口 |
| ASY-01 | P0 | 同一任务对象跨线程匹配 | 待测 | **BLOCKED** | 需先在 LSPosed 启用夹具作用域（夹具 `JobQueue` 已就绪） |
| ASY-02 | P0 | 重复提交与入队失败 | 待测 | **BLOCKED** | 同 `ASY-01` |
| ASY-03 | P1 | TTL、容量、弱引用与包装任务 | 通过 | **BLOCKED** | 锁屏下 MIUI 节流导致 61s `LimitsProbe` 超过 90s 超时（2026-11-29 已通过，亮屏解锁后复跑） |
| ASY-04 | P0 | 进程重启与 namespace 隔离 | 通过 | **PASS** | [ASY-04/asy-04.json](ASY-04/asy-04.json)（本轮真机实测 `32 events, 8 full edges; 6 partial edges, 2 unresolved`） |
| EVT-01 | P0 | 序号、重复内容与包过滤 | 待测 | **PASS** | [EVT-01/evt-01.json](EVT-01/evt-01.json)（相同内容调用独立成条，序号严格单调递增） |
| EVT-02 | P0 | 缓冲覆盖、慢订阅与条数截断 | 待测 | **PASS** | [EVT-02/evt-02.json](EVT-02/evt-02.json)（`limit=0` 不报 `limit_truncated`，`limit=1` 如实截断，`upstream_loss=unknown`） |
| EVT-03 | P0 | daemon 重启和 Runtime 通道断开 | 待测 | **PASS** | [EVT-03/evt-03.json](EVT-03/evt-03.json)（受控重启守护进程后 `stream_id` 变更、`cursor_reset=true`，目标进程存活不自动重连） |
| ACT-01 | P0 | 示范、参数绑定、预览和一次执行 | 待测 | **BLOCKED** | 需先在 LSPosed 启用夹具作用域（夹具 `ActionTarget` 已就绪） |
| ACT-02 | P0 | 防重复、次数/间隔与不确定执行 | 待测 | **BLOCKED** | 同 `ACT-01` |
| ACT-03 | P0 | 计划兼容性、安装和包权限 | 待测 | **BLOCKED** | 同 `ACT-01`（同版本不同哈希 `rb-fixture-v1-alt-release.apk` 已构建就绪） |
| RPT-01 | P1 | 真实会话离线导出 | 部分 | **PASS** | [RPT-01/rpt-01.json](RPT-01/rpt-01.json)（在无效 ADB + 不可达 HTTP 离线子进程中成功导出并核验全部 ZIP 清单条目与 SHA-256） |
| RPT-02 | P0 | 内容转义与脱敏范围 | 通过 | **PASS** | 本轮主机 `pytest` 379 passed 复验通过（延续 2026-11-29 专项证据） |
| RPT-03 | P1 | 附件上限、符号链接与缺失文件 | 通过 | **PASS** | 本轮主机 `pytest` 复验通过（Windows 符号链接权限分支仍 `skipped`，与主机记录一致） |
| SDK-01 | P1 | 真实 apkanalyzer 与跨平台路径 | 通过 | **PASS** | [SDK-01/sdk-01.json](SDK-01/sdk-01.json)（本机 Android SDK 真实 `apkanalyzer` 校验 `summary/manifest/permissions/files` 及损坏 APK 报错） |
| SDK-02 | P1 | Perfetto 采集和远端清理 | 通过 | **PASS** | [SDK-02/sdk-02.json](SDK-02/sdk-02.json)（1s/3s/5s 采集、非法参数拒绝、远端临时文件清理且旁置文件保留） |
| SDK-03 | P1 | 拉包、索引与静态到运行时链路 | 待测 | **PASS** | [SDK-03/sdk-03.json](SDK-03/sdk-03.json)（`open_target(auto_pull=True)` 拉取 `base.apk` + `prepare_index` + `search_target`） |
| STB-01 | P0 | 多线程调用与配置并发更新 | 待测 | **PASS** | [STB-01/stb-01.json](STB-01/stb-01.json)（8 线程并发调用整数/浮点函数 + 10 轮交错更新/撤钩，总计 `1,664,228` 次调用、`bad=0`、零崩溃） |
| STB-02 | P1 | 长时间运行与资源趋势 | 待测 | **NOT_RUN** | 需 30 分钟 / 8 小时 / 24 小时专用长稳窗口 |
| STB-03 | P1 | 入口上限和 x86_64 引擎内存保留 | 待测 | **NOT_RUN** | 4096 入口上限长测待专用窗口；x86_64 Dobby 子项在环境 A `N/A` |
| STB-04 | P0 | 清理、重启和新会话恢复 | 待测 | **PASS** | [STB-04/stb-04.json](STB-04/stb-04.json)（全量清理 Hook 并重启目标应用后，新会话 NAT-01/02 与 JNI-01 冒烟全部恢复正常） |
| DBG-01 | P2 | 引擎撤钩失败不回收槽位 | 待测 | **BLOCKED** | 需专用故障注入测试构建（主机已覆盖） |
| DBG-02 | P2 | 计数前延迟入口与失效库上下文 | 待测 | **BLOCKED** | 需专用调试暂停夹具与故障注入构建（主机已覆盖） |
| DBG-03 | P2 | JNI 失败语义与卸载事件乱序 | 待测 | **BLOCKED** | 需专用 JNI/loader 故障注入构建（主机已覆盖） |

**原 55 项汇总**：`PASS 34` · `PARTIAL 1`（`ENV-03`）· `FAIL 1`（`FP-04`）· `BLOCKED 17` · `NOT_RUN 2`（`STB-02`、`STB-03`）。

---

## 清理状态与剩余风险

### 清理结果
- 已卸载本轮临时测试应用：`com.example.reconbridge.fixture`、`com.example.reconbridge.control`、`com.reconbridge.asyncfixture`（保留原有 `com.reconbridge.uidemo` 与 `com.reconbridge.tracer`）。
- 已清空全部临时 Hook 配置与 ADB 端口转发（`adb forward --remove-all`），恢复 `svc power stayon false`。
- `/data/adb/reconbridge/config.conf` 与测试前基线逐字节一致；`docs/validation/2026-12-30-device-01/` 下全部证据已完成序列号（`DEV-A`）与 token（`[REDACTED]`）脱敏。
- 设备当前保留已验证修复的 `ReconBridge-M5.8.zip`（SHA-256 `814c56c1...`）；原始基线备份保留在本地 `build/device-baseline-20261230/`（未提交）。

### 结论与剩余风险
- **整体结论**：**未宣告全量回归通过**（存在 1 项 P0 实机缺陷 `FP-04`，且有若干依赖解锁屏幕 / LSPosed 作用域 / 双机 / 长稳窗口的阻塞或未执行项）。
- **下次复测入口**：
  1. **修复 `FP-04`**：在 Zygisk 注入层初始化时为 `arm64-v8a.so` 的 `.eh_frame` 调用 `__register_frame`（或排查 ZygiskNext 匿名映射展开支持）后在 DEV-A 复测 `rb_throw_cpp`。
  2. **解锁 DEV-A 屏幕并配置 LSPosed 作用域**：在 LSPosed Manager 中为 `com.reconbridge.tracer` 勾选 `com.example.reconbridge.fixture`，一次跑完 `UI-02`/`UI-04`/`UI-05`/`TASK-02`/`ASY-03` 以及 `JAV-01..02`/`ASY-01..02`/`ACT-01..03`。
  3. **接入第二台真机 DEV-B**：补齐 `ENV-03` 双机、`TASK-01` 双机并发与 `DEV-01`。
  4. **长稳与发布恢复窗口**：执行 `RES-02` / `STB-02`（30m → 8h → 24h）、`STB-03` 与 `REL-01` 干净安装/回滚/卸载闭环。
