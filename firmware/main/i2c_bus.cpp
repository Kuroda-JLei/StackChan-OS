#include "i2c_bus.h"

#include "board_pins.h"
#include "esp_log.h"

static const char* TAG = "i2c";

namespace i2c_bus {

static i2c_master_bus_handle_t s_bus = nullptr;

bool init()
{
    if (s_bus) {
        return true;
    }
    i2c_master_bus_config_t cfg = {};
    cfg.i2c_port                    = I2C_NUM_1;
    cfg.sda_io_num                  = boards::kI2cSda;
    cfg.scl_io_num                  = boards::kI2cScl;
    cfg.clk_source                  = I2C_CLK_SRC_DEFAULT;
    cfg.glitch_ignore_cnt           = 7;
    cfg.flags.enable_internal_pullup = 1;

    esp_err_t err = i2c_new_master_bus(&cfg, &s_bus);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "i2c_new_master_bus failed: %s", esp_err_to_name(err));
        s_bus = nullptr;
        return false;
    }
    return true;
}

i2c_master_bus_handle_t handle()
{
    return s_bus;
}

}  // namespace i2c_bus
