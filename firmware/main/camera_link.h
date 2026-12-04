#pragma once

// GC0308 capture -> TCP frame uplink (design v2 §3.3, PROTOCOL.md P4).
// Frames are pushed ONLY to the TCP link at <=5fps; the 115200 serial link
// never carries frames (contract hard rule). Init failure is a soft degrade:
// the "camera" cap simply disappears, boot/transport are never blocked.

// Probe + init the sensor. false = camera absent/broken (degrade, not fatal).
bool camera_link_init();

// True after a successful camera_link_init(); used by control hello caps.
bool camera_link_available();

// Start the capture/encode/push task (core 1). Call once after init succeeded.
void camera_link_start();
