# 测试与验收计划

自动化测试：`python -m unittest discover -s tests -v`（使用项目 `.venv` 解释器）。测试使用临时目录、模拟串口及本机回环HTTP，不读取个人热点凭证、不替代实机证据。

接收器验证：完整JPEG解码、错误鉴权与大小限制、短传输、实际接收日期跨午夜、同日续号、并发会话不覆盖、同序号相同内容幂等、同序号不同内容拒绝、磁盘失败不确认成功。

启动器验证：默认60分钟/4分钟参数、USB候选与冲突处理、网络地址约束、串口逐行JSON协议、错误输入与凭证不落盘、完整采集/缺图/提前结束/重启的判定。

固件验证：`python run.py --build` 编译固定 `espressif32@6.12.0` 与 `ArduinoJson@6.21.5`。编译成功只证明构建可行。

实机短测：运行 `python run.py --duration 12 --interval 4`，应收到3张可打开JPEG；同日再跑确认原图不变，序号续增。检查运行报告，记录板型、传感器、Python、OS、固件提交与供电方式，不记录凭证。

实机正式验收：运行默认 `python run.py`；连通性预检后开始计时，4/8/.../60分钟各一张，共15张，设备无重启。报告 `duration_seconds=3600, interval_seconds=240, planned=15, received=15, elapsed_seconds>=3600, passed=true`，逐张可解码；有失败不勾选。不能用加速模拟、短测、历史图片或历史固件报告替代。

跨系统验收：在新的Windows/macOS/Linux环境从全新Clone按README执行。允许首次驱动/IO0接线/防火墙提示；普通单设备单网络只输入热点名称和隐藏密码。记录每个平台实测状态；只验证了跨平台路径代码不可声称跨系统部署通过。

发布审计与当前结果记录于 [RELEASE_READINESS.md](RELEASE_READINESS.md)。
