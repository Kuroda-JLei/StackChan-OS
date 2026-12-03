#pragma once

#include <cstdint>
#include "driver/i2c_master.h"

// AW9523 16-bit IO expander on the shared I2C bus.
// P0 uses it only to drive the ILI9342 reset line (P1.1).
class AW9523 {
public:
    bool init(i2c_master_bus_handle_t bus, uint8_t addr);
    void reset_lcd();

private:
    bool write_reg(uint8_t reg, uint8_t val);
    i2c_master_dev_handle_t dev_ = nullptr;
};
