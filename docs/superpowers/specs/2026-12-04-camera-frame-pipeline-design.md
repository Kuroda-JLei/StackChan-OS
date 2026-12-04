# 机身摄像头出帧链路设计（方案一：STA 连 PC 热点）

- 日期：2026-12-04（v2：吸收 backend-integration 评审 5 条 + 运行时评审 2 条，技术指控已逐条源码验证）
- 状态：有条件批准 → 本版落实全部条件后冻结
- 范围：机身 GC0308 抓帧 → Wi-Fi STA 推后端 → Web 视觉页看到画面。**本轮不做**人脸跟头闭环喂数（vision_pid.provide_error 下一轮再接）。

## 1. 背景与约束

- 真机链路现状：机身 soft-AP `StackChan-OS`/`stackchan123`，TCP 8765 单客户端（stale 2s 驱逐），serial 115200 备用；两通道同一换行 JSON 协议。
- USB NCM 网卡 Code 10 未解（方案三降为顺带支线，不修 RNDIS；长期链路 = Wi-Fi）。
- 契约唯一真源：tests/PROTOCOL.md + tests/P4_CONTRACT.md。**先改契约再改实现**。
- UI 已冻结：Web 侧只允许 chat.js 逻辑级接入，不动 HTML/CSS/布局。
- Key/凭据只走本地文件与环境变量，绝不入库。
- pytest 回归基线 222 passed / 2 skipped，不得破。
- 基线构建已验证绿（2026-12-04，stackchan-os.bin 0xebce0，分区余量 77%）。

## 2. 端到端数据流

```
GC0308 --(DVP)--> ESP32-S3 camera_link
  抓 RGB565 → fmt2jpg 片上进 JPEG → base64（线上 ≤96KB，b64 解码后 ≤64KB）
  → 仅 TCP 通道推 {"type":"frame","fmt":"jpg","seq":n,"t":ms,"b64":...}（≤5fps）
backend/app.py Hub.on_device_msg: kind=="frame" 且 link 为 tcp: → vision_api.ingest_frame 缓存
Web 视觉页: GET /camera/frame（image/jpeg，只读后台缓存，不直连设备）
```

- 契约帧定义已存在（PROTOCOL.md:119），本轮不改其语义。
- **契约文本同步（先改契约）**：PROTOCOL.md:27 的 caps 封闭列举（`rgb`/`emotion`/`night`/`motion`/`face`）漏了 P4 段（:104）已声明的 `camera`，先补上再实现。

## 3. 固件改动（主会话实现）

### 3.1 组件与构建
- `idf_component.yml` 增加 `espressif/esp32-camera: "2.1.9"`（钉死版本；dependencies.lock 入库 git）。
- `CMakeLists.txt` SRCS += `camera_link.cpp`；REQUIRES += esp32-camera。
- **禁止设置 `CONFIG_SCCB_HARDWARE_I2C_DRIVER_LEGACY`**：IDF≥5.4 时 esp32-camera 默认编译 sccb-ng.c（用 `i2c_master_get_bus_handle` 附着已建总线）；legacy 分支会 `i2c_driver_install` 抢同一端口，与本项目 i2c_master 总线冲突（已读 v2.1.9 源码证实）。
- 新建 `main/Kconfig.projbuild`：`STACKCHAN_WIFI_STA_SSID`/`STACKCHAN_WIFI_STA_PASSWORD`（默认空）、`STACKCHAN_CAMERA_ENABLE`（默认 y）。凭据真值写本地 sdkconfig（.gitignore 已覆盖），defaults 永不放凭据。

### 3.2 引脚（board_pins.h，来源：CoreS3 官方原理图 Sch_M5_CoreS3_v1.0，非猜线）
- PWDN=-1  RESET=-1  XCLK=GPIO2  SIOD/SIOC=-1（走 `sccb_i2c_port=1` 复用 i2c_bus 的 I2C_NUM_1，SDA=12/SCL=11，与 AXP2101/AW9523/PY32 同总线；GC0308 SCCB 地址 0x21 与现有 0x34/0x58/0x6F 无冲突）
- Y9..Y2 = 47,48,16,15,42,41,40,39  VSYNC=46  HREF=38  PCLK=45
- bring-up 第一步：读 sensor PID（写 0xfe=0x00 后读 0x00）校验接线并打日志。

### 3.3 camera_link 模块（camera_link.h/cpp）
- `camera_link_init()`：esp_camera_init(QVGA/RGB565, xclk 20MHz, fb PSRAM, fb_count=2)；失败 → LOGW + false，caps 不含 camera，**绝不阻塞 boot/transport**。
- `camera_link_task`（核1，优先级3，栈8192）：200ms 周期抓帧 → fmt2jpg(quality≈12) → b64 ≤96KB 且 TCP 有客户端 → 经 control links_ 广播 frame；串口通道永不推。
- **线程安全**：camera_link_task（核1）与控制核 tick 都会触达 links_，广播路径必须持锁串行化（实现注意点，写入代码注释）。
- 5fps 硬顶；帧过大自动降 quality 重编一档。

### 3.4 transport_tcp.cpp 加 STA + mDNS
- STA（Kconfig 凭据非空时）连 PC 热点；10s 无 IP → 回退 soft-AP（现状）。STA 成功不开 AP。
- **mDNS**：STA 拿到 IP 后 `mdns_init()` 发布主机名 `stackchan.local`（服务 `_stackchan._tcp` 8765）；后端 `STACKCHAN_LINK=tcp:stackchan.local:8765`（device_link 按主机名解析，零扫描）。
- 过渡期备选：PC 热点端 `arp -a` 查 IP 写 .env（文档化）。不做后端子网扫描。
- 断线指数退避重连（封顶 60s，与 video_stream.py 镜像）。8 秒 NCM 窗口不动。
- **热点实测结论（2026-12-04 本机核实）**：
  - 宿主 = 本 PC 的 Windows 移动热点（icssvc 注册表 SSID/密码与 Orca 记录一致）；**当前为关**（icssvc Stopped，与 Orca 当时记录 `State: Off` 一致）。
  - 频段：热点关着读不到广播频段；PC 上游 Wi-Fi 是 5GHz，若热点为"任何可用"频段，单网卡共享极可能落在 5GHz → ESP32-S3（仅 2.4GHz）扫不到。**bring-up 前置条件：开热点并在 Windows 设置里显式选 2.4GHz**。
  - 网络形态：Windows 热点 NAT，客户端 192.168.137.x，PC 网关 192.168.137.1，默认无客户端隔离，mDNS 广播可跨 PC↔机身。

### 3.5 caps
- `control.cpp hello_json`：camera 可用时 caps 追加 `"camera"`。不加任何其他 hello 字段（hello 附 `ip` 的方案已否决：鸡生蛋问题——后端连上才收得到 hello，用它做发现无意义）。

## 4. 后端改动（两处小改 + 测试）

- **TCP 读缓冲上限（必修）**：`device_link.py _TcpClient.start` 的 `asyncio.open_connection` 默认 limit=64KiB，`readline()` 遇 ~88-96KB 的合法帧行会 LimitOverrunError → 断链。改为 `limit=256*1024`。（运行时评审指出，已读源码证实。）
- **串口防御（一行）**：app.py Hub.on_device_msg 的 frame 分支加 `if hub.link.spec.startswith("tcp:")` 才 ingest（契约规定串口永不推帧是设备义务，后端防御一行）。
- **IP 发现**：`.env` 用 `STACKCHAN_LINK=tcp:stackchan.local:8765`（mDNS）；解析失败再手配 IP。
- 不加 device_kind 适配测试（与 camera 无关，已从设计删除）。

## 5. Web 改动（逻辑级，UI 红线内）
- `chat.js`：设备为 firmware 且 caps 含 camera 时，轮询 `GET /camera/frame`（≤2fps）渲染到既有 #visionStage；404/无帧保持现状。
- 不动 HTML/CSS/布局/颜色/交互结构。

## 6. 验证计划（先测试后动工，评审条件③）

1. 新增端到端链路测试：模拟器 TCP 口推 `frame` → Hub.on_device_msg → ingest_frame → GET /camera/frame 回 200 image/jpeg（现有测试只到 vision_api 单元级，没覆盖 Hub 路由——核心缺口）。
2. 新增：串口链路收到 frame 的防御性忽略测试；ingest >96KB / 坏 b64 忽略不计帧。
3. 模拟器 stackchan_sim.py caps 若加 `camera`，同步断言用例。
4. `pwsh ./flash.ps1 -BuildOnly` 绿；pytest 222/2 基线不破。
5. 真机 bring-up（设备在手）：PID 读取 → 串口日志 → 推流 → Web 画面验收（烧录走既有 8 秒窗口程序）。

## 7. 风险与回退

- SCCB 总线复用：已源码验证 sccb-ng 路径可行；若组件管理器解析到其他版本导致 legacy 分支生效，构建期即可发现（i2c 驱动冲突报错），回退钉 2.1.9。
- 热点频段风险（评审补）：若热点实际广播在 5GHz，机身扫不到 SSID → 10s 超时自动回退 soft-AP（设计内回退，零风险）；bring-up 步骤含"热点显式 2.4GHz"确认；替代路径=手机 2.4GHz 热点（改 sdkconfig 凭据即可）。
- STA 与 NCM 共存：lwip 多 netif 标准形态；异常时 Kconfig 可关 NCM 单独验证。
- 回退：`STACKCHAN_CAMERA_ENABLE=n` 或 STA SSID 置空即回现状，零代码回滚。

## 8. 分工

- 主会话：契约文本同步、caps、固件全部（camera_link/引脚/STA/mDNS/Kconfig/构建）、device_link limit 修复、串口防御、端到端测试、真机 bring-up。
- backend-integration：评审与监督（本轮已完成）；后续后端疑难咨询。
- frontend-integration：chat.js 视觉页帧显示（逻辑级，待固件链路通了再派）。