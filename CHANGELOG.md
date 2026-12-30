# 变更日志

## v1.5.0（2026-12-30）

本版汇总自上一正式版 `v1.4.1`（`6684b4a`）以来的全部改动。设备模块版本由 `M5.8`（`versionCode=6`）升级至 `M5.9`（`versionCode=7`），PC Review SDK / Studio 正式发布 `1.1.0`，LSPosed Tracer 保持 `1.2.0`（无代码变更）。

### 核心修复：Zygisk 与 KernelSU 兼容性
- 修复 KernelSU 默认 `umount modules` 导致非 root 目标应用在 `postAppSpecialize` 中无法加载 `libshadowhook.so` / `sh_init()` 失败（错误码 12）的 P0 阻断缺陷：
  - `module/sepolicy.rule` 新增 `allow zygote ksu unix_stream_socket connectto`。
  - `m3/zygisk/module.cpp` 改为在 `preAppSpecialize`（挂载卸载前）探测配置并完成 `dlopen` 与 `sh_init()`，关闭临时探测 FD 后再由 `postAppSpecialize` 建立长连接；无配置应用保持零开销退出。
  - 重新编译打包 `arm64-v8a` 与 `x86_64` 守护进程及 Zygisk 动态库（`ReconBridge-M5.9.zip`）。

### PC Studio、Review SDK 1.1.0 与统一契约
- 新增离线 Studio（`reconbridge-studio.pyz`）与交互式 Studio HTML 页面，支持多会话审阅、已校验归档导入、校准时间线、设备矩阵与兼容性矩阵。
- 新增独立 Python 离线 Review SDK（`reconbridge_sdk-1.1.0-py3-none-any.whl`），提供 `Workspace` 工作区控制、按设备并发的批量任务、只读适配器与统一请求契约（API v1 / 报告 schema v2），并通过 `studio-contract.yml` 与 `scripts/check_sdk_contract.py` 验证 SDK / CLI / MCP / Studio 输出逐字节一致。
- 新增 MCP 工具分层配置文件（Full 116 / Standard 34 / Lite 20）、持久化任务日志（Task Journal）、UI 回执边界恢复与有界服务资源监控（服务实例变更自动停止旧采样）。

### 性能采样、轨迹解析与版本对比
- 新增内存与性能采样队列持久化、工作流附件预算控制与视觉对比报告。
- 新增 Android 帧统计（区分 Display / Surface 帧）、调度器延迟、锁等待与未标注 I/O 等待指标分析，以及 Zstandard 压缩轨迹解码。
- 新增已解析 Gradle 依赖对照（结合 APK 原样组件哈希）与配对离线场景对比汇总。

### 跨平台安装器、WebConsole 与真机体验
- 修复 Linux/macOS 源码安装脚本 `install.sh` 的执行权限及 macOS 系统 Bash `${TARGET}` 变量解析问题。
- 修复 Windows PowerShell 5.1 读取中文 `install.ps1` 的 UTF-8 解析问题并透传失败退出码。
- Windows 在线安装器（`install-online.ps1`）先解压校验升级包、仅停止本目录进程，升级包缺失 EXE 时保留旧安装；卸载脚本（`uninstall.ps1`）在客户端注销失败时报错并保留程序文件。
- PC WebConsole 切换到 Wi-Fi 时通过 ADB 诊断所选手机配置地址、端口与实际监听地址，并在仅监听回环时给出手机 WebUI 设置路径。
- 修复 Android 真机偶发缺失 UI 层级 XML 时的采集错误：自动重试一次层级采集，保留输入回执并明确报告失败步骤。
- 新增[五分钟真机 UI 示例](examples/ui-demo/README.md)、Android 异步关联测试夹具（`tests/android-async/`）、真机回归交接清单与 2026-11-29 / 2026-12-30 真机验收证据归档。

## 1.4.1（2026-11-30）

本版汇总自上一正式版 `v1.4.0`（`fa76624`）至 `e0d604c` 的 16 个提交。Tracer 源码版本由 1.0.1 更新至 1.2.0，设备模块源码中的版本标记由 M3.3 更新至 M5.8。[完整提交差异](https://github.com/lm060719/reconbridge/compare/v1.4.0...e0d604c18fb9fb2fb509883e5fc2b23953ff8cfa)

### 操作记录与诊断

- 新增 Android 页面层级和截图采集、按节点回放，以及每一步的前后快照和事件窗口。节点匹配不唯一、页面发生变化或输入失败时，回放停止并保留该步回执。仓库增加了可重复操作的 Android 示例应用。
- 新增操作示范的记录、比较与计划预览。执行记录区分返回确认和业务结果，并记录重复请求、异常及截断信息。
- 诊断结果汇总工具、设备服务及运行时组件的状态。事件增加序号和服务实例标识；缓冲区覆盖、订阅丢弃、读取截断或服务重启时，报告会标出记录可能缺失的位置。
- 异步报告按进程实例、任务身份、命名空间和成功入队记录关联任务。缺少证据的任务保留为未解析，其余记录仍可导出。

### Native 与 JNI

- Native 运行时分别报告配置、实际安装和引擎错误状态，支持运行中更新配置。移除时等待正在执行的调用结束，再回收槽位；共享库卸载、重新加载及撤除失败均有对应状态记录。
- ARM64 和 x86_64 增加标量 `float`、`double` 及其与整数混合签名的支持。结构体、向量和可变参数签名仍在支持范围之外。
- JNI 观察记录区分注册、替换、注销和库卸载，支持检查静态 JNI 导出。查询结果反映已观察到的绑定历史，覆盖范围取决于采集窗口。

### 离线报告与 Android SDK

- 会话可导出为 HTML、JSON 和脱敏故障 ZIP。清单记录附件的长度和 SHA-256，列出缺失、过大或因链接而跳过的文件。每个附件在读取和序列化后均检查 2 MiB 上限，原始截图、XML 和二进制文件默认排除。
- 接入 APK 摘要、清单、权限和文件列表检查，支持有时长与缓冲区上限的 Perfetto 采集。修复 Tracer 图标资源解析，以及 Windows 上 SDK 路径含空格、APK 路径含中文时的分析失败。

### 构建与验证

- 增加 Windows、Linux、macOS 的 PC 侧回归，补充双架构构建、原生调用约定和库生命周期测试，并修复 Linux x86_64 测试夹具的编译问题。
- 在本次汇总的末次代码提交 `e0d604c` 上，Windows 本地回归为 227 项通过、1 项手机端端到端测试跳过；两份 APK 的四类元数据输出均已与原生 Android SDK 对照。仓库另附 55 项真机验收清单，供逐项记录结果。

## 2026-10-10：Native 物理撤钩与持续库生命周期

- Native 状态 v3：在途调用结束后执行引擎撤钩，回收 64 个逻辑槽位，失败保留资源并报告。
- 不可变 RX 入口与代次校验隔离旧调用；保留入口最多 4096 个，引擎自身内存保留限制详见说明。
- ARM64 接入 linker fini/init，x86_64 接入 dlclose 前后观察；区分卸载中、已卸载与存活库。
- JNI 映射 v3 使用共同观察序号，防止延迟卸载事件误伤新注册；PC 诊断展示撤钩/loader 异常。
- 增加两种 CPU 网关执行与真实 Dobby 安装/撤钩 CI；本轮仍未部署真机。
- 说明：[NATIVE_LIFECYCLE.md](pc/NATIVE_LIFECYCLE.md)；[验证日志](docs/validation/2026-10-10/native-lifetime/README.md)。

## 2026-10-10：UI、异步关联、报告与 Android 工具

- 新增 UI 层级/截图采集、精确选择器回放、前后快照与逐步事件窗口；变化/歧义/输入失败时停止。
- Tracer 1.2.0 增加可选 span 与弱引用任务身份关联；重复提交、TTL 和淘汰保留不确定性。
- PC 按进程实例、任务 ticket 与成功入队证据重建关联，不凭时间邻近推断因果。
- 新增离线 HTML/JSON 报告与脱敏故障 ZIP，导出清单 SHA-256 自检，排除原始 XML/图像/二进制。
- 接入 SDK apkanalyzer、设备 UI Automator 与有界 Perfetto 采集；PC 工具 103 个，手机仍为 49。
- Python 本地 211 passed / 1 skipped；Tracer 58 tests，debug APK 构建成功。
- CI 三平台回归，Linux 使用实际构建的 Tracer APK 检查四种 apkanalyzer 操作。
- 说明：[UI_ASYNC_WORKFLOW.md](pc/UI_ASYNC_WORKFLOW.md)；[验证与完整日志索引](docs/validation/2026-10-10/ui-async-tools/README.md)。
- 按用户安排未进行设备部署/联调；手势录制、自动 coroutine/Binder 传播、Perfetto 指标解码不在本次实现范围。

## 2026-10-09：动作学习、可观测性、JNI 注册观察与跨平台构建

本次将工作区中此前未提交的动作学习基础，与后续补齐的诊断、事件、JNI 和构建工作一起纳入版本控制。
提交前基线：`2703bd8`（master）。构建产物不代表已经完成真机兼容性验证。

### 动作学习基础

- PC 提供操作采集、多次示范比较、动态参数绑定、计划预览、单次执行、结果验证、导出与安装。
- Tracer 1.1.0 增加持久化执行预留、业务键去重、次数/间隔限制及结果确认。
- 捕获 Java 抛异常和字符串截断信息，避免误判示范/执行结果。
- Runtime Program 权限扫描覆盖 guarded actions；冻结版收集新增模块。
- stdio 使用既有标准流，避免冻结进程退出时包装器关闭底层句柄。
- 说明：[ACTION_LEARNING.md](pc/ACTION_LEARNING.md)。

### 统一诊断与事件完整性

- 新增 `diagnose_target`，汇总工具、daemon、安装版本、期望/实际 Hook、pending 类和 native observer 状态。
- 每条 daemon 事件附加递增序号与重启标识；快照原子读取事件和游标。
- 报告缓冲覆盖、请求截断、订阅队列丢弃与游标失效。
- 新增 `event_stream_status` 与按调查会话落盘的 `capture_event_window`。
- 动作示范遇到旧 daemon、重启或丢失时标记不完整并阻止生成可执行计划。
- 完整性仅覆盖 daemon 已收到的事件，上游丢失仍未知。

### JNI 注册观察

- 新增 `configure_jni_capture` / `inspect_jni_bindings`；PC 和手机 MCP 均可调用。
- 原生观察器记录成功 RegisterNatives 的 Java 类、方法、签名、地址、模块与偏移。
- 独立有界缓存保存注册历史；安装结果由 native runtime 回报。
- 仅观察启用后的注册，不枚举历史/静态绑定；未跟踪注销和卸载，地址可能过期。
- 原函数返回值与待处理异常保持不变；native 执行器跳过 Java/runtime targets。
- 说明：[OBSERVABILITY.md](pc/OBSERVABILITY.md)。

### 平台与构建

- jadx/Ghidra 在 Linux/macOS 直接执行脚本；Windows 批处理正确引用带空格及特殊字符的参数。
- 修复 Unix native 工具默认目录、按平台查找 adb、macOS JDK Contents/Home 布局。
- macOS 不再错误声称施加进程硬内存上限；保留超时、日志、并发和 JVM 堆预算。
- 新增跨平台 NDK 构建脚本和仅接受新构建产物的模块打包器。
- 校验源码指纹、NDK/API 一致性、ELF 架构、SHA-256、ZIP 路径和设备脚本换行。
- CI 新增三平台 PC 测试、NDK 双架构编译、验证后模块打包和 artifact 上传。
- 工具清单由注册信息生成，并由 CI 检查：PC 94 个、手机端 48 个。
- 说明：[BUILD_VALIDATION.md](BUILD_VALIDATION.md)、[TOOL_CATALOG.md](pc/TOOL_CATALOG.md)。

### 验证与交付记录

- PC：176 项测试通过。
- Tracer：54 项单元测试通过，debug APK 构建成功。
- C++：事件广播器并发/截断/重启测试、JNI 返回值/异常保持测试通过。
- NDK r27c：arm64-v8a/x86_64 的 daemon 与 Zygisk 编译成功。
- 模块 ZIP：打包与独立完整性校验通过。
- 本机真实 jadx 启动成功；Ghidra 启动到 Java headless usage（help 调用按工具行为返回 1）。
- 上一轮冻结版 MCP 通过 stdio 初始化和 94 工具枚举；后续跨平台修复以本次源码/CI 为准。
- 本地验证原始输出和产物摘要：[验证记录](docs/validation/2026-10-09/README.md)。
- 未执行真机部署/验证；按用户指示留待后续。远端 CI 结果以 GitHub Actions 记录为准。

### 后续工作

native Hook 物理撤钩/回收与浮点支持；UI 采集/回放；异步关联；报告/故障包；
JNI 静态导出与注销/卸载跟踪；apkanalyzer/UI Automator/Perfetto 接入。

## 2026-10-09：后续 native Hook 安装状态与错误反馈

- 第一批提交 `415d394` 已推送到 `master`，远端 8 个 CI 任务全部通过。
- Native Runtime 回报引擎状态、配置解析结果及每条 Hook 的真实安装结果。
- 修正非空 ShadowHook pending 句柄被误判为安装成功的问题，接入符号完成回调。
- 区分 pending/installing/installed/failed/timeout/rejected，保留错误码、原因和可获得的地址。
- x86_64 超时显式报告；永久安装失败停止重试。arm64 offset 注册加载回调后再次扫描，避免漏过加载窗口。
- 并发回调只允许一次安装；较晚到达的 pending 返回值不能覆盖安装完成结果。
- 无效配置与超出 slot 限制可见；引擎加载失败保持诊断连接至进程结束。
- PC 诊断对比期望与实际 native ID，不再把仅有 JNI/旧状态的连接认定为 Hook 健康。
- 更新双架构设备二进制、文档及 CI 宿主测试。
- 本地 Python 回归 189 项通过，新增 C++ 状态并发/异步顺序回归通过；详见 [后续验证记录](docs/validation/2026-10-09/native-status/README.md)。
- 仍未执行真机测试；native 实时卸载/替换、库卸载跟踪及浮点 ABI 支持留待后续。

## 2026-10-09：Native 运行中新增、停用与替换

- Native 连接声明 H(kind=native)，接收 R 完整配置并回报 v2 实际状态。
- 配置解析、唯一性和容量校验成功后原子切换；无效更新保留上一版本。
- 同一点复用跳板；代理对一次调用持有固定配置版本，事件附 native_config_revision。
- 移除采用透传停用，保留跳板和在途调用引用；不声明物理撤钩或槽位回收已完成。
- Dobby 安装改为单线程；稳定槽位不重用，停用/重新启用不重复消耗容量。
- daemon 握手补发最新配置，配置合并、写入和下发串行化；回复区分投递成功与实际生效。
- PC 正确区分支持实时更新的 native 与 Java 连接，并提示 JNI 变更仍需重启。
- 增加实际代理分派并发测试和 daemon socketpair 集成测试，更新双架构构建及工具文档。
- 本地 Python 193 项通过，C++ 实时配置/代理分派测试通过；完整记录见 [本批验证](docs/validation/2026-10-09/native-live/README.md)。
- 真机、Native 物理撤钩、库卸载和浮点支持仍未完成。

## 2026-10-10：Native float / double 标量 ABI

- 新增 AAPCS64 / SysV AMD64 汇编网关，保存并恢复整数、浮点参数及返回值。
- 显式完整 signature 支持最多 8 个 int64/ptr/float/double 参数与标量或 void 返回值。
- 支持 float/double 采集、参数替换、返回值替换；采集保留 bits，NaN/Inf 使用 null + special。
- 禁用按保留签名透传，同一点签名变化拒绝并要求重启，在途调用保持原配置。
- 双架构真实 CPU ABI 测试加入 CI，包含混合/满寄存器/栈参数、特殊值与异常展开。
- 构建入口纳入汇编，打包指纹覆盖 .S；更新双架构设备产物。
- 用法：[NATIVE_FLOAT.md](pc/NATIVE_FLOAT.md)；验证：[本批记录](docs/validation/2026-10-10/native-float/README.md)。
- 仍待真机验收、物理撤钩与库卸载跟踪；可变参数、结构体/向量不在本次范围。

## 2026-10-10：JNI 映射生命周期与静态导出

- JNI observer v2 同时观察成功 RegisterNatives / UnregisterNatives，分别报告安装与 partial 状态。
- 弱引用类身份区分同名不同 ClassLoader，发现回收后清理引用，身份 ID 不复用。
- daemon 映射缓存标记 superseded/unregistered/class_collected/runtime_disconnected/identity_unknown，连接隔离 PID 重用。
- 查询时检查地址的可执行映射与模块路径；明确不等于当前 VM 绑定已验证或持续卸载通知。
- PC/手机新增 inspect_jni_exports：只读扫描 ELF .dynsym、解析 JNI 转义和重载参数，保留未知返回类型。
- 更新 JNI 假表语义、生命周期缓存、ELF 边界、真实 ELF 样本与 socket 协议测试；工具清单更新为 PC 95 / 手机 49。
- 用法：[JNI_MAPPINGS.md](pc/JNI_MAPPINGS.md)；日志：[本批验证](docs/validation/2026-10-10/jni-mappings/README.md)。
- Android 真机验收继续暂缓；持续 linker 卸载通知、历史绑定枚举、sectionless ELF 仍不覆盖。
