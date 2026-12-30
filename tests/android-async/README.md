# 真机异步关联验收

这个测试 APK 将 Tracer 的 `AsyncCorrelation.kt` 编译进自己的包，在 Android 主进程和私有的 `:worker` 进程内调用任务跟踪器。PC 使用项目的会话报告入口核对关联结果。此夹具覆盖任务跟踪和离线报告，LSPosed 安装及事件传输另行验收。

在仓库根目录使用 JDK 17、Android SDK 34 和安装了 PC 依赖的 Python。将序列号设为 `adb devices -l` 中状态为 `device` 的真机。以下命令会安装专用包 `com.reconbridge.asyncfixture`，每次检查会停掉并重新启动该包自己的进程。

```powershell
$serial = '<真机序列号>'
.\m5\tracer\gradlew.bat -p tests/android-async assembleDebug
adb -s $serial install -t tests/android-async/build/outputs/apk/debug/async-fixture-debug.apk
python tests/android-async/check.py $serial build/asy-04.json
python tests/android-async/check.py $serial build/asy-03.json --case ASY-03
```

- **ASY-04** 在重启前后各采一批数据。两组命名空间复用同一任务对象，使用不同的线程执行。回放先核对全部入队和执行记录，再删去两条入队返回记录，逐条检查预期关联和未解析任务。
- **ASY-03** 使用默认的 60 秒时限和 2,048 项容量。检查实际延迟、容量淘汰、弱引用释放和包装对象的身份，约需一分钟。

结果包含设备型号、已安装 APK 的 SHA-256 和测量数据。若本次新装了夹具，验收后可用 `adb -s $serial uninstall com.reconbridge.asyncfixture` 清理。
