// GENERATED from protocol/actions.v1.json
//   registry version=1 intent_version=1 (2026-12-09)
//   by tools/gen_action_registry.py -- do not edit by hand; stale gate: tests/test_action_registry.py
#pragma once

#include <cstdint>

namespace action_registry {

// MotionEngine::GStep alias target (motion.h uses using-alias):
//   gesture (space=relative): {yaw offset deg, pitch offset deg, step ms} from baseline pose;
//   dance   (space=absolute): {yaw deg, pitch deg, step ms} absolute poses.
struct Step {
    int8_t a;   // relative: dyaw / absolute: yaw
    int8_t b;   // relative: dpitch / absolute: pitch
    uint16_t ms;
};

struct Gesture {
    const char* name;
    const Step* steps;
    uint8_t len;
    uint16_t duration_ms;   // sum of step ms (N73 scheduler)
    uint16_t settle_ms;     // tail settle window
};

inline constexpr Step kSteps_greet[] = {{18,6,240}, {-18,2,260}, {13,6,240}, {-8,0,240}, {0,0,320}};
inline constexpr Step kSteps_nod[] = {{0,-9,220}, {0,7,240}, {0,0,300}};
inline constexpr Step kSteps_shake_head[] = {{16,0,280}, {-16,0,300}, {9,0,260}, {0,0,320}};
inline constexpr Step kSteps_tilt[] = {{15,-4,380}, {15,-4,620}, {0,0,420}};
inline constexpr Step kSteps_curious_tilt[] = {{18,10,380}, {18,10,700}, {0,0,420}};
inline constexpr Step kSteps_think[] = {{9,15,520}, {9,15,560}, {0,0,480}};
inline constexpr Step kSteps_stretch[] = {{0,20,560}, {-11,14,420}, {11,14,420}, {0,20,380}, {0,0,640}};
inline constexpr Step kSteps_sing[] = {{-15,4,260}, {15,4,260}, {-13,0,260}, {13,0,260}, {-9,6,260}, {9,6,260}, {0,0,380}};
inline constexpr Step kSteps_snooze[] = {{0,-7,430}, {0,-2,430}, {0,-12,560}, {0,-2,500}, {0,0,700}};
inline constexpr Step kSteps_scan[] = {{-50,0,550}, {50,0,800}, {-30,0,600}, {30,0,600}, {0,0,450}};
inline constexpr Step kSteps_dance[] = {{-28,56,260}, {28,40,260}, {-22,54,260}, {22,46,260}, {-14,60,260}, {14,34,260}, {0,45,260}};

// ---- social gestures (space=relative, GESTURE mode, baseline-relative keyframes) ----
inline constexpr Gesture kGestures[] = {
    {"greet", kSteps_greet, 5, 1300, 200},
    {"nod", kSteps_nod, 3, 760, 200},
    {"shake_head", kSteps_shake_head, 4, 1160, 200},
    {"tilt", kSteps_tilt, 3, 1420, 200},
    {"curious_tilt", kSteps_curious_tilt, 3, 1500, 200},
    {"think", kSteps_think, 3, 1560, 200},
    {"stretch", kSteps_stretch, 5, 2420, 200},
    {"sing", kSteps_sing, 7, 1940, 200},
    {"snooze", kSteps_snooze, 5, 2620, 200},
    {"scan", kSteps_scan, 5, 3000, 200},
};
inline constexpr int kGestureCount = sizeof(kGestures) / sizeof(kGestures[0]);

// ---- dance (space=absolute, DANCE mode, absolute pose sequence) ----
inline constexpr const Step* kDance = kSteps_dance;
inline constexpr int kDanceLen = 7;

// ---- motion frame name set (hello.motion_names[], PROTOCOL P4) ----
inline constexpr const char* kMotionNames[] = {"teach_start","teach_stop","play","dance","clear","stop","greet","nod","shake_head","tilt","curious_tilt","think","stretch","sing","snooze","scan"};
inline constexpr int kMotionNameCount = sizeof(kMotionNames) / sizeof(kMotionNames[0]);

}  // namespace action_registry
