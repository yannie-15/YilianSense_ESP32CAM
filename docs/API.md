# v0.1.0 设备与接收协议

正式入口为 `python run.py`，不要求协作者手工调用接口。本版本关闭旧固件的HTTP读取/视频流服务。以下协议用于维护与兼容性检查。

电脑向导会先完成独立编译、BOOT/RESET操作提示、烧录与正常启动确认。接收器可达后仍需用户确认开始收图，才发送 `start`；取消只清理会话，不发送 `start`。设备协议与默认采样计划保持不变。

## USB 串口

115200 baud，逐行JSON，UTF-8内容可用JSON Unicode转义。设备事件带 `protocol: "yiliansense/1"`。主机不保存原始串口流。

| 主机command | 设备事件/行为 |
| --- | --- |
| hello | ready，包含firmware、device_id、camera_ready |
| configure | 接收ssid/password/receiver_url/token/duration_seconds/interval_seconds；返回configured |
| start | 热点及接收器就绪后重建相机管线、最多两次试取JPEG；成功返回started并开始计时，失败camera_startup_failed |
| stop | 停止、释放帧缓冲、关闭Wi-Fi并清理RAM会话，返回stopped |

`receiver_url` 为 `http://<本机IPv4>:<自动选择端口>`，不带路径。凭证只经USB发送，不接受CLI参数或源码配置。设备连接热点后产生 `connected`，成功POST接收器 `/hello` 后产生 `reachable`。采集进度事件为 `captured` 或 `failed`，带从1开始的 `sequence`/`index`。运行结束 `complete` 携带 `planned`、`succeeded`、`failed`。错误只发送有限错误码，不回显输入。

采集计划限制：`2 <= interval_seconds <= duration_seconds <= 86400`，`floor(duration/interval) <= 1000`。第n张在开始后的 `n * interval` 秒采集，最多同帧同序号上传3次。完成事件在所有计划序号处理完且时长达到设置值后产生。

## 本机HTTP接收器

仅绑定所选本机热点IPv4，随机可用端口；`X-Session-Token` 为当轮随机Token，所有POST均需验证。Token不写入磁盘。HTTP无加密，仅用于受控手机热点。

| 路径 | 内容 | 结果 |
| --- | --- | --- |
| POST /hello | JSON设备元数据与计划数量 | 200确认可达；计划不一致409 |
| POST /capture | image/jpeg、X-Capture-Sequence | 201保存完整图片；相同序号同内容200幂等返回 |

`/capture` 需要先完成 `/hello`。同序号不同内容409；错误Token401；无效/不完整JPEG400；超大内容413；内容类型错误415；保存失败500。最大JPEG为2MiB，接收超时10秒；不支持chunked请求。未保存成功不ACK为成功，不增加计数。接收时进行完整JPEG解码，再以电脑收齐请求体时的本地日期存储。

每轮Token即会话标识；序号仅用于当轮重试去重，不等同于磁盘文件编号。图片使用 `YYYY-MM-DD/capture_HH-MM_NN.jpg`，按电脑实际收到完整图片时的本地日期和分钟命名，同一分钟按既有最大编号续号，换分钟从01开始。旧格式文件保留原样；幂等重试保留首次保存的文件名。该格式也适用于未来每10秒一次的采集，目前默认间隔不变。`CaptureServer` 的完成事件只代表图片已足数，最终验收仍需要设备complete及实际运行时长。
