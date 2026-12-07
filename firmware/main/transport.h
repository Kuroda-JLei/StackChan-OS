#pragma once

#include <stdint.h>

// Start the USB-serial (USB Serial/JTAG) control channel.
void transport_serial_start();

// Start the Wi-Fi soft-AP + TCP control server.
void transport_tcp_start();

// Device AP IP (for status UI); empty until started.
const char* transport_device_ip();

// T1 (PROTOCOL wifi_cfg): persist new STA credentials to NVS and hand them to
// the single-flight reconfiguration worker. The radio switches >=300 ms later
// so the wifi_cfg_ack can still leave on the old link. Void by contract: the
// outcome arrives asynchronously as event name=wifi (connecting / connected /
// failed_ap). The control core rejects reconfiguration with E_BUSY while
// transport_tcp_wifi_busy() is true, before it ever reaches here.
void transport_tcp_wifi_configure(const char* ssid, const char* pass);

// True while a wifi_cfg reconfiguration is pending or actively switching.
bool transport_tcp_wifi_busy();

// USB-serial TX observability. Writes to this link are non-blocking: the send
// runs from tick()/on_line() while the engine mutex is held, so waiting for a
// host that stopped draining the CDC ring used to freeze the whole control
// loop (no state frames, frozen fb_ok, head parked). Frames are periodic, so a
// full ring drops the frame and counts it here instead of stalling the device.
uint32_t transport_serial_tx_ok();
uint32_t transport_serial_tx_drop();
