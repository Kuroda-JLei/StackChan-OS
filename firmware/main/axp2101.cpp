#include "axp2101.h"

#include "esp_log.h"

static const char* TAG = "axp2101";

namespace {
constexpr uint8_t REG_POWER_STATUS = 0x01;
constexpr uint8_t REG_PWROFF       = 0x10;  // bit0 = PWROFF：置位即断 SYS
constexpr uint8_t REG_BATTERY_PCT  = 0xA4;
constexpr uint8_t REG_LDO_ONOFF    = 0x90;  // bit7 = DLDO1 enable (backlight)
constexpr uint8_t REG_DLDO1_VOLT   = 0x99;
constexpr uint8_t REG_CHG_CURRENT  = 0x62;
}  // namespace

bool AXP2101::init(i2c_master_bus_handle_t bus, uint8_t addr)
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

    // Verified Pmic bring-up sequence (rails, gauge, 700 mA charge current).
    int v = read_reg(REG_LDO_ONOFF);
    if (v < 0) {
        ESP_LOGE(TAG, "no response at 0x%02X", addr);
        // FW-8(b)：设备没应答就别留着句柄——否则控制核的 1Hz 电量轮询会一直发失败 I2C。
        i2c_master_bus_rm_device(dev_);
        dev_ = nullptr;
        return false;
    }
    write_reg(REG_LDO_ONOFF, (uint8_t)(v | 0b10110100));
    write_reg(0x97, (uint8_t)(0b11110 - 2));
    write_reg(0x69, 0b00110101);
    write_reg(0x30, 0b111111);
    write_reg(REG_LDO_ONOFF, 0xBF);
    write_reg(0x94, 33 - 5);
    write_reg(0x95, 33 - 5);
    write_reg(0x27, 0x00);

    // Charge current = 700 mA (enum value 9 in bits[4:0])
    int cc = read_reg(REG_CHG_CURRENT);
    if (cc >= 0) {
        write_reg(REG_CHG_CURRENT, (uint8_t)((cc & 0xE0) | 9));
    }
    set_brightness(100);  // 3.3V ceiling; ControlEngine takes over per power state
    ESP_LOGI(TAG, "AXP2101 ready");
    return true;
}

void AXP2101::set_brightness(int percent)
{
    if (!dev_) {
        return;
    }
    if (percent <= 0) {
        int v = read_reg(REG_LDO_ONOFF);
        if (v >= 0) {
            write_reg(REG_LDO_ONOFF, (uint8_t)(v & 0x7F));
        }
        return;
    }
    if (percent > 100) {
        percent = 100;
    }
    write_reg(REG_DLDO1_VOLT, (uint8_t)(20 + (percent * 8 / 100)));
    int v = read_reg(REG_LDO_ONOFF);
    if (v >= 0 && !(v & 0x80)) {
        write_reg(REG_LDO_ONOFF, (uint8_t)(v | 0x80));
    }
}

void AXP2101::power_off()
{
    if (!dev_) {
        return;
    }
    // 读改写只为不动 0x10 的其它位；读失败就直接写 bit0，关机比保留位重要。
    int v = read_reg(REG_PWROFF);
    write_reg(REG_PWROFF, (uint8_t)((v < 0 ? 0 : v) | 0x01));
}

bool AXP2101::read_power(bool& has_external, bool& charging, bool& discharging)
{
    uint8_t st = 0;
    if (!read_regs(REG_POWER_STATUS, &st, 1)) {
        return false;
    }
    const uint8_t dir = (st & 0b01100000) >> 5;
    if (dir == 3) {
        return false;
    }
    const bool charge_done = (st & 0b00000111) == 0b00000100;
    discharging        = (dir == 2);
    charging           = (dir == 1);
    has_external       = (dir != 2) || charge_done;
    return true;
}

bool AXP2101::read_battery(int& level)
{
    uint8_t pct = 0;
    if (!read_regs(REG_BATTERY_PCT, &pct, 1) || pct > 100) {
        return false;
    }
    level = pct;
    return true;
}

bool AXP2101::write_reg(uint8_t reg, uint8_t val)
{
    uint8_t buf[2] = {reg, val};
    return dev_ && i2c_master_transmit(dev_, buf, sizeof(buf), 100) == ESP_OK;
}

int AXP2101::read_reg(uint8_t reg)
{
    uint8_t v = 0;
    if (!read_regs(reg, &v, 1)) {
        return -1;
    }
    return v;
}

bool AXP2101::read_regs(uint8_t reg, uint8_t* buf, size_t len)
{
    if (!dev_) {
        return false;
    }
    return i2c_master_transmit_receive(dev_, &reg, 1, buf, len, 100) == ESP_OK;
}
