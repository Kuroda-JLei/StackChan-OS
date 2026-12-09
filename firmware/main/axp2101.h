#pragma once

#include <cstdint>
#include "driver/i2c_master.h"

// Minimal AXP2101 PMIC driver: rail/backlight bring-up + battery/charging read.
class AXP2101 {
public:
    bool init(i2c_master_bus_handle_t bus, uint8_t addr);

    // brightness 0..100 (0 turns the DLDO1 backlight rail off)
    void set_brightness(int percent);

    // 软件关机：置 PWROFF 位，PMIC 立刻切断 SYS。与 M5Unified
    // AXP2101_Class::powerOff()（bitOn(0x10, 0x01)）走同一条路径。
    // 返回后若系统仍在跑，说明 PMIC 没断电（VBUS 并存等），调用方据此告警。
    void power_off();

    // Returns false on I2C error. level is 0..100.
    bool read_power(bool& has_external, bool& charging, bool& discharging);
    bool read_battery(int& level);

private:
    bool write_reg(uint8_t reg, uint8_t val);
    int  read_reg(uint8_t reg);  // -1 on error
    bool read_regs(uint8_t reg, uint8_t* buf, size_t len);

    i2c_master_dev_handle_t dev_ = nullptr;
};
