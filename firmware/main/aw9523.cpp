#include "aw9523.h"

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char* TAG = "aw9523";

bool AW9523::init(i2c_master_bus_handle_t bus, uint8_t addr)
{
    i2c_device_config_t cfg = {};
    cfg.dev_addr_length = I2C_ADDR_BIT_LEN_7;
    cfg.device_address  = addr;
    cfg.scl_speed_hz    = 400000;
    if (i2c_master_bus_add_device(bus, &cfg, &dev_) != ESP_OK) {
        ESP_LOGE(TAG, "add_device failed");
        dev_ = nullptr;
        return false;
    }

    // Verified AW9523 configuration (P0/P1 latches + directions).
    write_reg(0x02, 0b00000111);  // output latch P0
    write_reg(0x03, 0b10001111);  // output latch P1
    write_reg(0x04, 0b00011000);  // config P0 (1=input)
    write_reg(0x05, 0b00001100);  // config P1 (1=input)
    write_reg(0x11, 0b00010000);  // GCR: P0 push-pull
    write_reg(0x12, 0b11111111);  // LED mode off
    write_reg(0x13, 0b11111111);
    ESP_LOGI(TAG, "AW9523 ready");
    return true;
}

void AW9523::reset_lcd()
{
    // P1.1 low -> high resets the ILI9342 panel.
    write_reg(0x03, 0b10000001);
    vTaskDelay(pdMS_TO_TICKS(20));
    write_reg(0x03, 0b10000011);
    vTaskDelay(pdMS_TO_TICKS(10));
}

bool AW9523::write_reg(uint8_t reg, uint8_t val)
{
    uint8_t buf[2] = {reg, val};
    return dev_ && i2c_master_transmit(dev_, buf, sizeof(buf), 100) == ESP_OK;
}
