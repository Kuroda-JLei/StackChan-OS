# 固件故障交接：Wi-Fi 初始化 OOM 导致 abort 重启循环

- 日期：2026-12-04
- 设备：M5Stack CoreS3（ESP32-S3, QFN56 rev v0.2, 16MB flash / 8MB PSRAM）
- 工具链：ESP-IDF v5.5.4（编译时间 Dec 4 2026 22:58:07）
- 固件：`stackchan-os.bin`，已烧录并通过 hash 校验（1107008 字节）
- 状态：**未修复**，设备上电即 2.24 秒一次重启循环

## 一句话结论

Wi-Fi 初始化阶段内部 RAM 耗尽，触发 IDF 内部 `ESP_ERROR_CHECK` 断言后 abort，形成重启循环；
连 8 秒的 USB-Serial-JTAG 窗口都走不到（2.24 秒就挂）。

## 实测日志（COM3 @115200）

```
cam_hal: FB-OVF
I (2213) serial: USB serial channel up
I (2233) Si12T: Si12T setup done
E (2238) event: create task for loop failed
E (2239) wifi:alloc pm_beacon_offset fail

W (2240) wifi_init: Failed to unregister Rx callbacks
E (2240) wifi_init: Failed to deinit Wi-Fi driver (0x3001)
E (2240) wifi_init: Failed to deinit Wi-Fi (0x3001)
ESP_ERROR_CHECK failed: esp_err_t 0x103 (ESP_ERR_INVALID_STATE) at 0x42055431
file: "/IDF/components/esp_wifi/src/wifi_default.c" line 424
func: esp_netif_create_default_wifi_sta
expression: esp_wifi_set_default_wifi_sta_handlers()
ESP-ROM:esp32s3-20210327
rst:0xc (RTC_SW_CPU_RST)
```

因果链：`create task for loop failed` + `alloc pm_beacon_offset fail` 均为内存分配失败 →
默认事件循环没建起来 → `esp_wifi_init()` 同样失败（返回值被丢弃）→
`esp_netif_create_default_wifi_sta()` 返回 `0x103 ESP_ERR_INVALID_STATE` →
IDF 内部断言 → `rst:0xc` abort。

## 崩溃点代码

`firmware/main/transport_tcp.cpp` `wifi_common_init()` 第 206–211 行，四个调用的返回值全部被忽略：

```cpp
esp_netif_init();
esp_event_loop_create_default();     // 这里失败，无人处理
s_wifi_events = xEventGroupCreate(); // 也可能返回 NULL
wifi_init_config_t wcfg = WIFI_INIT_CONFIG_DEFAULT();
esp_wifi_init(&wcfg);                // 这里也失败，无人处理
```

随后 `wifi_init_sta()` 第 246 行：`s_sta_netif = esp_netif_create_default_wifi_sta();` 直接踩空。

## 两个独立缺陷

1. **内存（根因）**：`firmware/main/camera_link.cpp:100` 每帧 `malloc(96 + b64_cap)`，
   QVGA JPEG 经 base64 后约 40–85 KB/帧，5fps 反复分配释放，全部走内部 RAM（本机总可用约 269 KB）。
   而 `esp_camera` 的帧缓冲用的是 PSRAM（`camera_link.cpp:67-71`，`CAMERA_FB_IN_PSRAM`）。
   Wi-Fi 初始化恰恰需要内部 RAM，被饿死。
2. **健壮性**：`wifi_common_init()` 不做任何返回值检查，把一次本可降级的 OOM 放大成 abort 重启环。

## 已排除

- 不是摄像头引脚/PID 问题：`cam_hal: FB-OVF` 说明 GC0308 已经出流；FB-OVF 只是"帧产出快于消费"的提示，不是崩溃原因。
- 不是烧录问题：`Wrote 1107008 bytes` + `Hash of data verified` 均通过。

## 待实证（不要直接猜）

- 在 `wifi_common_init()` 前后打印 `heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)`
  与 `heap_caps_get_largest_free_block(...)`，区分"总量不够"还是"碎片化没有大块"。
- 确认 `firmware/main/display.cpp:105` 那 153 KB 显示帧缓冲最终落在 PSRAM 还是内部 RAM（代码先试 SPIRAM 再回退）。

## 建议方向（未实施）

- 帧线缓冲改 `heap_caps_malloc(cap, MALLOC_CAP_SPIRAM)`，或启动时一次性分配复用，消除每帧碎片。
- `firmware/main/main.cpp:138-152`：把网络初始化提到 `camera_link_init()` 之前。
- `wifi_common_init()` 全部检查返回值，失败降级为"无 Wi-Fi 但串口可用"，不要 abort。

## 复现方式

设备已烧好，上电即循环。抓日志：

```
& C:\Users\jss18\.espressif\python_env\idf5.5_py3.11_env\Scripts\python.exe D:\jss18\AI\StackChan-OS\firmware\build\serial_dump.py
```

该脚本打开 COM3 @115200 抓 12 秒；循环周期 2.24 秒，任意一次抓取都能拿到完整崩溃现场。

## 相关文件

- `firmware/main/transport_tcp.cpp:201-250`（Wi-Fi 初始化与 STA 建链）
- `firmware/main/camera_link.cpp:96-115`（帧线缓冲分配）
- `firmware/main/camera_link.cpp:67-71`（摄像头 fb 配置，PSRAM）
- `firmware/main/main.cpp:138-152`（app_main 初始化顺序）
- `firmware/main/display.cpp:105`（显示帧缓冲分配）
