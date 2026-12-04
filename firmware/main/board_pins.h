// Hardware pin map — verified against the working StackChan CoreS3 firmware.
// Only pins actually used by P0 are listed; do not guess unused ones.
#pragma once

#include "driver/gpio.h"
#include "driver/uart.h"

namespace boards {

// Shared I2C master bus (AXP2101 / AW9523 / PY32 / FT6336 / BMI270 ...)
constexpr gpio_num_t kI2cSda = GPIO_NUM_12;
constexpr gpio_num_t kI2cScl = GPIO_NUM_11;

// ILI9342C 320x240 display on SPI3
constexpr gpio_num_t kLcdMosi = GPIO_NUM_37;
constexpr gpio_num_t kLcdSclk = GPIO_NUM_36;
constexpr gpio_num_t kLcdCs   = GPIO_NUM_3;
constexpr gpio_num_t kLcdDc   = GPIO_NUM_35;
constexpr int kLcdWidth  = 320;
constexpr int kLcdHeight = 240;

// TTL servo bus (Feetech SCS protocol, half-duplex single-wire)
constexpr uart_port_t kServoUart = UART_NUM_1;
constexpr gpio_num_t kServoTx  = GPIO_NUM_6;
constexpr gpio_num_t kServoRx  = GPIO_NUM_7;
constexpr int kServoBaud = 1000000;

// I2C device addresses (7-bit)
constexpr uint8_t kAddrAxp2101 = 0x34;
constexpr uint8_t kAddrAw9523  = 0x58;
constexpr uint8_t kAddrPy32    = 0x6F;

// GC0308 camera (CoreS3 built-in). Pin source: official schematic
// Sch_M5_CoreS3_v1.0.pdf (EEPW mirror) - do not re-derive by probing.
// PWDN/RESET are tied on-board (-1). SCCB rides the shared I2C bus above
// (SDA=12/SCL=11) via esp32-camera sccb_i2c_port=1; no dedicated SCCB pins.
constexpr gpio_num_t kCamXclk  = GPIO_NUM_2;
constexpr gpio_num_t kCamY9    = GPIO_NUM_47;
constexpr gpio_num_t kCamY8    = GPIO_NUM_48;
constexpr gpio_num_t kCamY7    = GPIO_NUM_16;
constexpr gpio_num_t kCamY6    = GPIO_NUM_15;
constexpr gpio_num_t kCamY5    = GPIO_NUM_42;
constexpr gpio_num_t kCamY4    = GPIO_NUM_41;
constexpr gpio_num_t kCamY3    = GPIO_NUM_40;
constexpr gpio_num_t kCamY2    = GPIO_NUM_39;
constexpr gpio_num_t kCamVsync = GPIO_NUM_46;
constexpr gpio_num_t kCamHref  = GPIO_NUM_38;
constexpr gpio_num_t kCamPclk  = GPIO_NUM_45;

}  // namespace boards
