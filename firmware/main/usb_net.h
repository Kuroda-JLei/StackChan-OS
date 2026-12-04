#pragma once

#include "esp_err.h"

// Start the USB NCM (Network Control Model) device so the host PC sees the
// StackChan as a USB network adapter. Combined with Windows ICS on the host,
// the device gets an IP via DHCP and can reach the internet through the PC's
// Wi-Fi. Idempotent: safe to call more than once.
esp_err_t usb_net_start(void);

// Current IPv4 address of the USB netif, or "0.0.0.0" when not up.
const char* usb_net_ip(void);
