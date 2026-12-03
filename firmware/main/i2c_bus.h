#pragma once

#include "driver/i2c_master.h"

namespace i2c_bus {

// Create the shared I2C master bus (SDA=12, SCL=11) once.
bool init();

// Handle for peripherals that attach their own devices.
i2c_master_bus_handle_t handle();

}  // namespace i2c_bus
