# 五分钟跑通一次真机 UI 采集

示例首页只有一个按钮。点一下，文字从 `Start` 变为 `Done`。下图是同一台 Android 17 真机两次截图的按钮区域。

![真机截图，左侧按钮显示 Start，点击后右侧按钮显示 Done](start-done.png)

## 准备手机

PC 端请使用当前工作树的源码。正式版 v1.4.0 的 Windows EXE 缺少本例使用的采集、回放和导出工具。[版本对照](../../README.md#快速开始)

准备好 PC 端 ReconBridge、已安装模块的 Android 真机和 ADB。示例使用 UI Automator，无需给测试 App 配置 LSPosed 作用域。若已装好示例，设置序列号后执行最后两行即可从初始状态开始。

在仓库根目录打开 PowerShell。先用 `adb devices -l` 找到状态为 `device` 的真机，把下面的序列号换成实际值。源码构建需要 JDK 17 和 Android SDK 34，首次构建另计下载时间。

```powershell
$serial = '<真机序列号>'
.\m5\tracer\gradlew.bat -p examples/ui-demo assembleDebug
$apk = (Get-ChildItem examples/ui-demo/build/outputs/apk/debug/*.apk).FullName
adb -s $serial install -r $apk
adb -s $serial shell am force-stop com.reconbridge.uidemo
adb -s $serial shell am start -W -n com.reconbridge.uidemo/.DemoActivity
```

## 采集、点击、导出

保持手机解锁，示例停留在前台。在能调用 ReconBridge PC 工具的客户端中执行以下步骤。多台真机在线时，把 MCP 服务进程的 `RECONBRIDGE_SERIAL` 配成上面选中的序列号。

1. 调用 `device_status()`，确认 `health.status` 为 `ok`。
2. 调用 `open_target(package_name="com.reconbridge.uidemo", auto_pull=False)`，记下返回的 `session_id`。以下用 `sid` 表示这个值。
3. 调用 `capture_ui(session_id=sid, screenshot=True)`。打开返回目录里的 `screenshot.png`，确认按钮显示 `Start`。
4. 调用下方工具点击按钮，再检查屏幕上的文字。查看 `receipts`，点击成功时第一步的 `input_sent` 为 `true`，第二步断言通过时 `ok` 为 `true`。

```python
replay_ui_steps(
    session_id=sid,
    steps=[
        {"action": "tap", "selector": {"text": "Start"}},
        {"action": "assert", "selector": {"text": "Done"}},
    ],
    execute=True,
    capture_events=False,
)
```

5. 再调用一次 `capture_ui(session_id=sid, screenshot=True)`，看第二张截图。调用 `export_investigation_report(session_id=sid)`，用浏览器打开返回的 `report_html`。报告列出快照与回放的结果；两张原图保存在各自快照的 `artifact_dir`。

如果点击回执同时显示 `input_sent=true` 和 `failure_stage=after_snapshot`，点击已发送，结果页采集失败。保持页面在前台，单独执行上面的 `assert` 步骤或重新采集快照。层级 JSON 中的 `hierarchy_attempts` 可查看采集次数。

## 2026-11-28 真机记录

| 项目 | 实测结果 |
| --- | --- |
| 环境 | 25019PNF3C，Android 17，设备模块 M5.8，Tracer 1.2.0，PC 使用仓库源码工具 |
| 连接 | 显式选择无线 ADB 真机，通过 ADB 端口转发访问 daemon，`/health` 返回 HTTP 200 |
| 采集与操作 | 两张 PNG 和两份层级均成功保存；点击后层级显示 `Done`。首次连续回放在后续断言处失败，单独重试只读断言通过 |
| 采集异常 | 排查时 4 次独立层级采集中有 1 次未生成 XML，随后读取文件得到 `No such file or directory`。发生频率和底层原因待查 |
| 构建产物复测 | Gradle `assembleDebug` 成功；安装该 APK 冷启动后捕获 `Start`。回放已发送点击，随后采集失败，单独再读层级确认按钮已变为 `Done` |
| PC 采集修复后 | 同一真机冷启动示例。点击后的层级在第 2 次采集时成功，其余 5 次快照均一次成功。只发送一次点击，`Done` 断言通过，前后截图和 HTML 报告均已生成 |
| 离线报告 | 定向断开无线 ADB，确认该设备不可达后导出 HTML、JSON 和 ZIP；ZIP 内清单校验通过 |
| 重连 | 重新连接原无线 ADB 地址，再次调用健康检查，返回 `ok` |

本轮覆盖上述示例路径。USB 物理拔插、全新安装设备模块、Native 和 Java 运行时功能仍待分别验收。

## 复测表单输入和错误选择器

安装同一个示例 APK 后，在 PowerShell 中打开表单测试页。重新执行这两行会将计数恢复为 0。

```powershell
adb -s $serial shell am force-stop com.reconbridge.uidemo
adb -s $serial shell am start -W -n com.reconbridge.uidemo/.FormActivity
```

表单使用合成密码。检查快照时，在 `hierarchy.json` 中找到 `com.reconbridge.uidemo:id/password`，其 `password` 应为 `true`，`text` 应为 `[redacted]`。

预览点击 `advance`，页面应保持 `Clicks 0`。实际点击后应显示 `Details` 和 `Clicks 1`，光标位于 `input` 的 `seed-` 末尾。输入 `QA 42`、按 ENTER、再按 BACK，依次核对 `seed-QA 42`、`Submitted`、`Ready`。两个控件的文字同为 `Duplicate`，可用来检查选择器歧义。每个反例后追加一次点击 `advance`，确认回放停止、计数保持原值。

## Windows 打包环境复测

| 检查 | 结果 |
| --- | --- |
| 正式版基线 | 本地 Windows ZIP 的 SHA-256 与 v1.4.0 Release 资产一致（`6631f8a8199d06a593e2e6b34c02dbb76dd7ad6a00a2cc0aaf5b92f06c566eff`）。解压后的 EXE 返回 79 个工具，缺少本例使用的采集、回放、导出工具。MCP 客户端关闭时，旧 EXE 打印了标准流已关闭的错误。 |
| 测试产物 | 用当前代码和项目 PyInstaller 配方构建，专项测试入口开放 5 个 MCP 工具。压缩后解压到独立目录，检查 ZIP CRC 和 EXE 散列，通过 stdio MCP 启动解压后的 EXE。 |
| 真机 UI | 首次采集时示例不在前台。重新打开后保存了 `Start` 截图。一次回放在输入前连续两次未取得 XML，回执为 `input_attempted=false`。再次执行后只发出一次点击，`Done` 断言通过，两步回放的前后层级均在第二次采集成功，最后保存了 `Done` 截图。 |
| 报告与诊断 | 用新的 EXE 进程指定无效 ADB 路径，成功导出已有会话的 HTML、JSON 和 ZIP，并逐项核验清单中的字节数和 SHA-256。浏览器打开 EXE 的控制台后，Wi-Fi 面板显示了真机实际监听的回环地址和端口。 |
| 手机端 MCP | 真机运行原先因缺少 token 跳过的用例，发现测试清单漏列已实现的 `inspect_jni_exports`。补齐后，带真机端点运行 PC 测试共 227 项通过。 |

本轮验证了专项测试 EXE 的上述功能。完整发行包的工具清单、在线安装、升级和卸载仍待新版发行候选包验收。
