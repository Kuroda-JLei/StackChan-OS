#pragma once

namespace m5 {
class PY32IOExpander_Class;
}

// 12-LED ring driven through the PY32 expander. Presets 1..5, 0 = off.
// Morandi presets: 1 IcyBlue 2 Amber 3 Mint 4 SunsetPink 5 Moonlight.
void rgb_start(m5::PY32IOExpander_Class* py32);
void rgb_set_preset(int preset);
int rgb_preset_for_emotion(const char* emotion);
