"""N07/N08 运动缓动门禁（SDD-01 §M1/M2 钦定用例）：firmware/main/spring.h 移植仿真。

覆盖：原厂映射公式、临界阻尼无过冲、速度/加速度包线（从注入物理参数取值）、
静止吸附、速度分级气质排序、急停无抖动、行程/上限钳制、速度档表契约一致性、
蔫态/夜间修饰一致性、set_targets_deg 白名单门禁（插值器外直写即失败）。
spring.h 公式/常量改动时必须同步本文件的 Spring2Sim，保持逐行对应。
"""

import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE = ROOT / "firmware" / "main"
PROTOCOL = ROOT / "tests" / "PROTOCOL.md"

K_REF_DPS = 240.0  # configure 基准：240 dps -> norm 1000（原厂 speed 满档映射）

# 注入物理参数（契约值，PROTOCOL §0.1；真机标定只改这里与 spring.h 常量）。
LIMITS = {"omega_max": 240.0, "alpha_max": 4000.0}

# 速度分级表（PROTOCOL §速度分级 与 control.cpp kSlew*Dps 枚举的唯一真源对照）。
CLASS_TO_CONST = {
    "cmd": ("kSlewCmdDps", 240.0),
    "glance": ("kSlewGlanceDps", 120.0),
    "wobble": ("kSlewWobbleDps", 90.0),
    "pet": ("kSlewPetDps", 60.0),
    "look": ("kSlewLookDps", 40.0),
    "rub": ("kSlewRubDps", 110.0),
    "return": ("kSlewReturnDps", 25.0),
}
SPEED_CLASSES = [v[1] for v in CLASS_TO_CONST.values()]


class Spring2Sim:
    """与 firmware/main/spring.h 的 Spring2 逐行对应。"""

    def __init__(self):
        self.x = 0.0
        self.v = 0.0
        self.k = 650.0
        self.c = 2.0 * math.sqrt(650.0)
        self.vmax = 240.0
        self.rest_delta = 0.5
        self.rest_speed = 0.5
        self.omega_max = 240.0
        self.alpha_max = 4000.0

    def set_physical_limits(self, omega_max, alpha_max):
        self.omega_max = max(omega_max, 1.0)
        self.alpha_max = max(alpha_max, 1.0)

    def configure(self, dps):
        dps = max(dps, 1.0)
        dps = min(dps, self.omega_max)  # 物理上限钳制（先于映射）
        self.vmax = dps
        norm = min(dps / K_REF_DPS * 1000.0, 1000.0)
        s = norm / 1000.0
        self.k = 10.0 + s * s * 640.0
        self.c = 2.0 * math.sqrt(self.k)
        fast = norm > 800.0
        self.rest_delta = 0.5 if fast else 0.1
        self.rest_speed = 0.5 if fast else 0.1

    def teleport(self, x):
        self.x = x
        self.v = 0.0

    def update(self, dt, target):
        if dt <= 0.0:
            return self.x
        v = self.v + ((target - self.x) * self.k - self.v * self.c) * dt
        # 角加速度钳制（物理安全约束，先于速度帽）
        dv_max = self.alpha_max * dt
        dv = v - self.v
        if dv > dv_max:
            v = self.v + dv_max
        elif dv < -dv_max:
            v = self.v - dv_max
        v = max(-self.vmax, min(self.vmax, v))
        self.x += v * dt
        self.v = v
        if abs(target - self.x) < self.rest_delta and abs(self.v) < self.rest_speed:
            self.x = target  # 静止吸附：消尾部微写
            self.v = 0.0
        return self.x

    def settled(self, target):
        return abs(target - self.x) < self.rest_delta and abs(self.v) < self.rest_speed


def make(dps, x0=0.0):
    sp = Spring2Sim()
    sp.set_physical_limits(**LIMITS)
    sp.configure(dps)
    sp.teleport(x0)
    return sp


def run(dps, x0, target, dt=0.02, t_max=12.0):
    """完整仿真一段恒目标运动：返回 (采样[(t,x,v)], 首次静止时刻或 None)。"""
    sp = make(dps, x0)
    samples = []
    settle_t = None
    t = 0.0
    while t <= t_max:
        x = sp.update(dt, target)
        samples.append((t, x, sp.v))
        if settle_t is None and sp.settled(target):
            settle_t = t
        t += dt
    return samples, settle_t


# ---------------- 弹簧物理（N07） ----------------

def test_mapping_matches_original_formula():
    # 原厂 map_speed_to_spring_options：k=10+(s/1000)^2*640，c=2√k，s>800 阈值放宽。
    sp = make(240.0)  # norm=1000 满档
    assert sp.k == 650.0
    assert sp.c == 2.0 * math.sqrt(650.0)
    assert (sp.rest_delta, sp.rest_speed) == (0.5, 0.5)
    sp.configure(60.0)   # norm=250 -> k=10+0.0625*640=50
    assert sp.k == 50.0
    assert (sp.rest_delta, sp.rest_speed) == (0.1, 0.1)
    sp.configure(1.0)    # 底端：k=10+(1/240)^2*640≈10.0111
    assert abs(sp.k - 10.0111) < 1e-3
    assert sp.vmax == 1.0
    sp.configure(0.0)    # 非法输入按 1 dps 兜底，不僵死
    assert sp.vmax == 1.0


def test_no_overshoot_all_speed_classes():
    # 临界阻尼 ζ=1：任意速度档、140° 大行程都不许冲过目标（舵机安全）。
    for dps in SPEED_CLASSES:
        samples, settle_t = run(dps, -60.0, 80.0)
        xs = [x for _, x, _ in samples]
        assert max(xs) <= 80.0 + 1e-6, f"dps={dps} overshoot {max(xs)}"
        assert all(b >= a - 1e-9 for a, b in zip(xs, xs[1:])), f"dps={dps} non-monotonic"
        assert settle_t is not None, f"dps={dps} never settles"


def test_reverse_direction_no_overshoot():
    # 反向（抬头回平视等下行运动）同样单调无过冲。
    for dps in SPEED_CLASSES:
        samples, settle_t = run(dps, 80.0, -60.0)
        xs = [x for _, x, _ in samples]
        assert min(xs) >= -60.0 - 1e-6, f"dps={dps} overshoot {min(xs)}"
        assert all(b <= a + 1e-9 for a, b in zip(xs, xs[1:]))
        assert settle_t is not None


def test_envelope_within_physical_limits():
    # 速度/加速度包线（从注入参数取值）：任意档位 |ω|≤min(档,ω_max)、|Δω|≤α_max·dt。
    dt = 0.02
    for dps in SPEED_CLASSES:
        samples, settle_t = run(dps, -60.0, 80.0, dt=dt)
        vs = [v for _, _, v in samples]
        cap = min(dps, LIMITS["omega_max"])
        assert max(abs(v) for v in vs) <= cap + 1e-6, f"dps={dps} ω 超帽"
        for a, b in zip(vs, vs[1:]):
            assert abs(b - a) <= LIMITS["alpha_max"] * dt + 1e-6, f"dps={dps} α 超帽"
        assert settle_t is not None
        # 大行程下速度帽必须真的压上（中段匀速），否则速度分级语义丢失。
        assert max(abs(v) for v in vs) >= cap - 1e-6, f"dps={dps} 帽未生效"


def test_configure_clamps_to_omega_max():
    sp = make(300.0)   # 超物理上限的档位被钳到 ω_max
    assert sp.vmax == LIMITS["omega_max"]


def test_trajectory_continuity():
    # 相邻拍位移 ≤ ω_max·dt（任意输入序列，含中途换目标）。
    dt = 0.02
    sp = make(240.0, -100.0)
    prev = -100.0
    for want in [100.0] * 50 + [-80.0] * 50 + [45.0] * 100:
        x = sp.update(dt, want)
        assert abs(x - prev) <= LIMITS["omega_max"] * dt + 1e-6
        prev = x


def test_settle_snaps_exactly_and_stays():
    samples, settle_t = run(240.0, 0.0, 45.0)
    assert settle_t is not None
    tail = [x for t, x, _ in samples if t >= settle_t]
    assert all(x == 45.0 for x in tail)  # 吸附后逐值精确（消尾部微写）


def test_speed_class_ordering():
    # 速度分级气质：同一 45° 行程，档越高稳定越快（环视慢/快瞥快/回正缓）。
    # 只校验单调性，不写死具体档速——档速真源是 CLASS_TO_CONST（对照 control.cpp）。
    times = {}
    for dps in SPEED_CLASSES:
        _, settle_t = run(dps, 0.0, 45.0)
        times[dps] = settle_t
    desc = sorted(SPEED_CLASSES, reverse=True)
    for fast, slow in zip(desc, desc[1:]):
        assert times[fast] < times[slow], f"{fast}°/s 应快于 {slow}°/s"
    assert times[max(SPEED_CLASSES)] < 1.0   # 手动指令档：快而稳
    assert times[min(SPEED_CLASSES)] > 1.0   # 回正档：缓速扶正


def test_ease_in_out_profile():
    # 起步柔/落点缓冲：速度平滑爬升至峰值再衰减到 0，全程不超帽。
    samples, settle_t = run(60.0, 0.0, 45.0)
    vs = [v for _, _, v in samples]
    assert settle_t is not None
    assert max(vs) <= 60.0 + 1e-6
    assert vs[-1] == 0.0
    peak = max(range(len(vs)), key=lambda i: vs[i])
    assert 0 < peak < len(vs) - 2          # 有明确的加速段与减速段
    assert vs[-2] < vs[peak]               # 落点前已减速（非匀速撞停）


def test_retarget_mid_glide_converges():
    # 运动途中换目标：位置连续、向新目标收敛并静止（弹簧天然处理重定向）。
    sp = make(240.0)
    target = 100.0
    prev_x = 0.0
    for i in range(400):
        if i == 100:
            target = -50.0                 # 中途反转目标
        x = sp.update(0.02, target)
        assert abs(x - prev_x) <= LIMITS["omega_max"] * 0.02 + 1e-6
        prev_x = x
    assert sp.settled(-50.0)
    assert sp.x == -50.0


def test_estop_teleport_no_jitter():
    # 堵转急停：teleport 即刻钉死（速度清零），后续零抖动。
    sp = make(240.0)
    for _ in range(20):
        sp.update(0.02, 100.0)             # 运动中
    sp.teleport(sp.x)                      # 急停：对齐当前位置
    x_hold = sp.x
    assert sp.v == 0.0
    assert sp.update(0.02, x_hold) == x_hold
    assert sp.settled(x_hold)


def test_motion_tick_100hz_settles():
    # motion.cpp 回放/手势：100Hz tick、60°/s 档同样无过冲且静止。
    samples, settle_t = run(60.0, -28.0, 28.0, dt=0.01)
    xs = [x for _, x, _ in samples]
    assert max(xs) <= 28.0 + 1e-6
    assert settle_t is not None and settle_t < 3.0


def test_boot_centering_gentle():
    # 上电归中（kSlewBootDps=60，PROTOCOL §0.2）：从装配偏移姿态缓入中位。
    samples, settle_t = run(60.0, -95.0, 0.0, dt=0.02)
    xs = [x for _, x, _ in samples]
    assert max(xs) <= 1e-6
    assert settle_t is not None and settle_t < 4.0


def test_teleport_zeroes_velocity():
    sp = make(240.0, 30.0)
    assert sp.x == 30.0 and sp.v == 0.0
    assert sp.update(0.02, 30.0) == 30.0   # 目标即现值：保持静止
    assert sp.settled(30.0)


# ---------------- 契约一致性（N07/N08 门禁） ----------------

def test_physical_limits_match_firmware():
    src = (FIRMWARE / "spring.h").read_text(encoding="utf-8")
    assert f"kOmegaMaxDps = {LIMITS['omega_max']:.1f}f" in src
    assert f"kAlphaMaxDps2 = {LIMITS['alpha_max']:.1f}f" in src


def test_speed_class_table_matches_code():
    cpp = (FIRMWARE / "control.cpp").read_text(encoding="utf-8")
    proto = PROTOCOL.read_text(encoding="utf-8")
    for label, (const, dps) in CLASS_TO_CONST.items():
        assert f"constexpr float {const} = {dps:.1f}f" in cpp, f"control.cpp 缺 {const}"
        assert f"| {dps:.0f}°/s |" in proto, f"PROTOCOL 速度分级表缺 {label} {dps}"
    assert "ω_max=240°/s" in proto and "α_max=4000°/s²" in proto


def test_modifiers_match_code():
    # 蔫态：速度×0.5、幅度×0.6；夜间禁快档（≤90°/s）（SDD-01 §M2 / PROTOCOL 速度分级表）。
    cpp = (FIRMWARE / "control.cpp").read_text(encoding="utf-8")
    assert "slew_dps_ * 0.5f" in cpp            # submit 蔫态速度×0.5
    assert "spd * 0.5f" in cpp                  # 待机张望选档同步×0.5
    assert "low_batt_ ? 0.6f : 1.0f" in cpp     # 蔫态幅度×0.6
    assert re.search(r"night_ && eff_dps > kSlewWobbleDps", cpp)  # 夜间禁快档


def test_set_targets_deg_whitelist():
    # SDD-01 §M1 位置指令收口：插值器外只允许两处直写（submit 弹簧输出 / 堵转急停）。
    allowed = {
        "set_targets_deg(smooth_yaw_, smooth_pitch_, kGlideMs, spd_raw)",
        "set_targets_deg(tyaw_, tpitch_, 0)",
    }
    offenders = []
    for path in sorted(FIRMWARE.glob("*.cpp")):
        for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "set_targets_deg(" not in line or "::set_targets_deg" in line:
                continue                        # servo_bus.cpp 定义体不算调用
            call = line.strip().rstrip(";")
            call = call[call.index("set_targets_deg("):]
            if call not in allowed:
                offenders.append(f"{path.name}:{ln}: {line.strip()}")
    assert not offenders, "set_targets_deg 白名单外调用: " + "; ".join(offenders)
