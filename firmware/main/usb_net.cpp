#include "usb_net.h"

#include <cstring>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_netif_defaults.h"
#include "esp_netif_ip_addr.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/pbuf.h"

#include "tinyusb.h"
#include "tinyusb_default_config.h"
#include "tinyusb_net.h"

static const char* TAG = "usb_net";

namespace {

esp_netif_t* s_netif = nullptr;
bool s_started = false;
char s_ip[16] = "0.0.0.0";

// esp_netif_attach() dereferences the handle as esp_netif_driver_base_t, so
// the handle must point to a real object carrying post_attach + netif. Keep
// one statically; post_attach is null (nothing to do after attach).
esp_netif_driver_base_t s_driver_base = {};

// ---------------------------------------------------------------------------
// esp_netif <-> tinyusb_net glue
//
// esp_netif (lwIP) owns the IP stack; tinyusb_net owns the USB NCM data path.
// TX: lwIP hands us a pbuf chain via transmit_wrap -> we copy it into a flat
//     bounce buffer and push it out over NCM.
// RX: tinyusb_net hands us a raw frame -> we hand it to esp_netif_receive,
//     which copies it into lwIP and calls driver_free_rx_buffer when done.
// ---------------------------------------------------------------------------

// Bounce buffer for TX: NCM wants a contiguous frame, lwIP gives a pbuf chain.
// One outstanding TX at a time is enough for a control link.
uint8_t s_tx_buf[1600];
void* s_tx_netstack_buf = nullptr;

esp_err_t netif_transmit(void* /*h*/, void* buffer, size_t len)
{
    // transmit (non-wrap) is only used by lwIP when no netstack buffer is
    // involved; treat the payload as one contiguous frame.
    if (len > sizeof(s_tx_buf)) {
        return ESP_ERR_INVALID_SIZE;
    }
    return tinyusb_net_send_sync(buffer, (uint16_t)len, nullptr, pdMS_TO_TICKS(50));
}

esp_err_t netif_transmit_wrap(void* /*h*/, void* /*buffer*/, size_t len, void* netstack_buffer)
{
    if (len > sizeof(s_tx_buf)) {
        return ESP_ERR_INVALID_SIZE;
    }
    // lwIP hands us the pbuf chain as netstack_buffer; flatten it into the
    // bounce buffer because NCM wants one contiguous frame.
    pbuf* pb = (pbuf*)netstack_buffer;
    if (!pb || pb->tot_len != len) {
        return ESP_ERR_INVALID_ARG;
    }
    const u16_t copied = pbuf_copy_partial(pb, s_tx_buf, len, 0);
    if (copied != len) {
        return ESP_FAIL;
    }
    return tinyusb_net_send_sync(s_tx_buf, (uint16_t)len, nullptr, pdMS_TO_TICKS(50));
}

void netif_free_rx(void* /*h*/, void* buffer)
{
    // tinyusb_net RX buffers come from its own pool; renew is handled inside
    // tinyusb_net's recv path, so nothing to free here.
    (void)buffer;
}

esp_err_t on_net_recv(void* buffer, uint16_t len, void* /*ctx*/)
{
    if (!s_netif) {
        return ESP_ERR_INVALID_STATE;
    }
    return esp_netif_receive(s_netif, buffer, len, nullptr);
}

void on_net_init(void* /*ctx*/)
{
    ESP_LOGI(TAG, "NCM netif up (tinyusb side)");
}

void on_usb_event(tinyusb_event_t* event, void* /*arg*/)
{
    if (!s_netif) {
        return;
    }
    switch (event->id) {
        case TINYUSB_EVENT_ATTACHED:
            ESP_LOGI(TAG, "USB attached to host");
            esp_netif_action_connected(s_netif, nullptr, 0, nullptr);
            break;
        case TINYUSB_EVENT_DETACHED:
            ESP_LOGI(TAG, "USB detached from host");
            esp_netif_action_disconnected(s_netif, nullptr, 0, nullptr);
            std::strcpy(s_ip, "0.0.0.0");
            break;
        default:
            break;
    }
}

void on_got_ip(void* /*arg*/, esp_event_base_t base, int32_t id, void* data)
{
    if (id != IP_EVENT_GOT_IP6) {
        ip_event_got_ip_t* e = (ip_event_got_ip_t*)data;
        if (e->esp_netif == s_netif) {
            snprintf(s_ip, sizeof(s_ip), IPSTR, IP2STR(&e->ip_info.ip));
            ESP_LOGI(TAG, "USB netif got IP: %s", s_ip);
        }
    }
}

}  // namespace

esp_err_t usb_net_start(void)
{
    if (s_started) {
        return ESP_OK;
    }
    s_started = true;

    // esp_netif_init + event loop are already created by transport_tcp; guard
    // against double-init harmlessly.
    esp_err_t err = esp_netif_init();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        ESP_LOGE(TAG, "esp_netif_init: %s", esp_err_to_name(err));
        return err;
    }

    // Derive a locally-administered MAC from the chip's base MAC.
    uint8_t mac[6] = {};
    esp_read_mac(mac, ESP_MAC_WIFI_SOFTAP);
    mac[0] |= 0x02;  // locally administered
    mac[0] &= ~0x01; // unicast

    static const esp_netif_ip_info_t ip_zero = {};
    esp_netif_inherent_config_t inherent = {};
    inherent.flags = (esp_netif_flags_t)(ESP_NETIF_DHCP_CLIENT | ESP_NETIF_FLAG_GARP | ESP_NETIF_FLAG_EVENT_IP_MODIFIED);
    std::memcpy(inherent.mac, mac, 6);
    inherent.ip_info = &ip_zero;
    inherent.if_key = "USB_NCM";
    inherent.if_desc = "usb-ncm";
    inherent.route_prio = 60;  // below Wi-Fi STA, above nothing critical

    esp_netif_driver_ifconfig_t driver = {};
    driver.handle = &s_driver_base;
    driver.transmit = netif_transmit;
    driver.transmit_wrap = netif_transmit_wrap;
    driver.driver_free_rx_buffer = netif_free_rx;

    esp_netif_config_t cfg = {};
    cfg.base = &inherent;
    cfg.driver = &driver;
    cfg.stack = ESP_NETIF_NETSTACK_DEFAULT_ETH;  // lwIP stack for an Ethernet-like if

    s_netif = esp_netif_new(&cfg);
    if (!s_netif) {
        ESP_LOGE(TAG, "esp_netif_new failed");
        return ESP_FAIL;
    }

    err = esp_netif_attach(s_netif, driver.handle);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "esp_netif_attach: %s", esp_err_to_name(err));
        return err;
    }

    // Feed USB frames into lwIP.
    tinyusb_net_config_t net = {};
    std::memcpy(net.mac_addr, mac, 6);
    net.on_recv_callback = on_net_recv;
    net.on_init_callback = on_net_init;
    err = tinyusb_net_init(&net);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "tinyusb_net_init: %s", esp_err_to_name(err));
        return err;
    }

    // Bring the USB NCM device up on the OTG port.
    tinyusb_config_t tusb = TINYUSB_DEFAULT_CONFIG(on_usb_event);
    err = tinyusb_driver_install(&tusb);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "tinyusb_driver_install: %s", esp_err_to_name(err));
        return err;
    }

    // FW-4：NCM 是 ETH 型 netif，取到 IP 发的是 IP_EVENT_ETH_GOT_IP；
    // 原来注册 STA 事件，on_got_ip 永远不触发，usb_net_ip() 一直是 0.0.0.0。
    esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, on_got_ip, nullptr);

    err = esp_netif_dhcpc_start(s_netif);
    if (err != ESP_OK && err != ESP_ERR_ESP_NETIF_DHCP_ALREADY_STARTED) {
        ESP_LOGE(TAG, "dhcpc_start: %s", esp_err_to_name(err));
        return err;
    }

    ESP_LOGI(TAG, "USB NCM device up; waiting for host ICS DHCP");
    return ESP_OK;
}

const char* usb_net_ip(void)
{
    return s_ip;
}
