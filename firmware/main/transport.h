#pragma once

// Start the USB-serial (USB Serial/JTAG) control channel.
void transport_serial_start();

// Start the Wi-Fi soft-AP + TCP control server.
void transport_tcp_start();

// Device AP IP (for status UI); empty until started.
const char* transport_device_ip();
