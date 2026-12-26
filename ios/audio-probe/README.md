# LucimaTools iPhone 后台综合测试 0.2.2

支持 iOS 15 及以上。只需跑一次 70 分钟综合测试，无需重做已完成的短测。

1. 将 `build/ios-integrated/LucimaCombinedProbe-0.2.2-unsigned.ipa` 自行签名并安装。签名工具需一并签署内嵌的 Python 和扩展框架。打开后确认左上角为 v0.2.2。
2. 从手机桌面打开，保持默认的「综合」和「70 分钟」，点开始。如有网络授权提示，请允许联网。自检时保持前台，看到绿色「可以锁屏了」后锁屏。无需连接电脑。
3. 到页面显示的预计结束时间后再打开，点「复制报告」。即使自检失败或中途被打断，也可复制已有信息。每种模式仅保留最近一份记录。

若点开始后应用意外退出，重新打开即可查看最后记录的自检阶段，直接点「复制报告」，无需再次启动。阶段名只标明中断前正在进行的步骤，不能替代系统崩溃日志。

综合模式播放有限时长的轻声海浪，可与音乐混播，锁屏后仍可能听到声音，会增加耗电。收到音频中断、点击停止或到期后结束。苹果对后台音频有[用途要求](https://developer.apple.com/app-store/review/guidelines/#software-requirements)，本包仅供实验。

## 如何解读提前结束

0.2.1 将[播放器的成功结束回调](https://developer.apple.com/documentation/avfaudio/avaudioplayerdelegate/audioplayerdidfinishplaying(_:successfully:))直接记作「到时结束」。0.2.2 用连续时钟核实截止时间。若播放提前结束，会显示剩余时间并保留已采集的数据，不会自动重播。覆盖安装后，旧记录中用时短于计划的「到时结束」也会标明提前结束。

复制报告包含本次结束来源、前后台状态、触发时刻、音频计划及片段位置。若收到音频路由变更通知，还会提供次数、最近一次的时间和原因，不记录设备名。路由变化与提前结束时间接近只能作为排查线索。片段位置只代表当前 6 秒音频内的位置，播放结束后可能归零。

## 测量内容

- 原生、网页和 CPython 各尝试每秒记录一次。统计只覆盖应用处于后台的区间，按包含设备睡眠的连续时钟计算。每段首尾的停顿都计入，恢复时不会补次数。网页按原生端收到消息的时间计数。
- 长测会记录第 3、10、60 分钟的累计情况，未能按时采样会标明。Python 独立线程用一次 `threading.Event.wait` 等待 3,601 秒，对照秘密商店免费刷新的冷却时长。报告标明实际触发时的前后台状态及延迟。
- 网页约每 30 秒请求一次本机 Python 服务。Python 在第 15 秒、其后约每 5 分钟及结束前 30 秒分别执行本机 HTTP、WebSocket 收发和外部 HTTPS 检查，共 15 轮。超过计划 15 秒未开始的检查会跳过。只把开始和结束都处于同一后台时段的成功请求计为后台成功。
- 唯一外部请求是用 HTTPX 读取 [Apple 网络连通性测试页](https://www.apple.com/library/test/success.html)。预检也会请求一次，首次失败可重试一次。HTTP 和 WebSocket 服务只监听 127.0.0.1。网页与本机服务的前台连通性也会单独记录。
- 会记录起止电量、是否观察到接入电源或低电量模式、网页进程重启次数。电量变化包含设备其他活动的消耗。系统中断或进程被结束时可能仅保留最后一个检查点，正常运行期间约每 15 秒保存一次。

不读取账号，不访问游戏服务器，不执行游戏任务，不上传测试报告。结果能检验本机运行环境、定时器和抽样连接，不能证明公网 WebSocket 长连接、实际游戏业务或全天挂机稳定。保留的「仅音频」和「无音频」选项只测原生和网页计时。

## 从源码构建

macOS 上需完整 Xcode、Python 3.10+ 和 Pillow。初次运行从 BeeWare 发布页和 PyPI 下载锁定的 Python 3.13 iOS 支持包及纯 Python 依赖并校验 SHA-256。在项目根目录运行以下命令。产物未签名。

```sh
python3 ios/audio-probe/build.py
```

也可用 `--binary` 封装已链接对应 Python.framework 的 iPhone arm64 可执行文件。编译时应使用工具链的 `<objc/NSObject.h>`。打包脚本会拒绝实例变量与对象头重叠的程序。离线测试依赖项目的 httpx、websockets、Python Playwright 和 WebKit。

```sh
cc -std=c11 -Wall -Wextra -Werror ios/audio-probe/test_clock.c -o build/ios-integrated/test_clock
build/ios-integrated/test_clock
python3 ios/audio-probe/test_scenario.py
python3 ios/audio-probe/test_probe.py
```
