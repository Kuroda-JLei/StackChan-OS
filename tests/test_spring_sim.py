"""N07 弹簧内核回归：firmware/main/spring.h 的逐行 Python 移植仿真。

真机窗口外的数值验证（本机无 C++ 宿主编译器）：覆盖原厂映射公式、临界阻尼
无过冲、vmax 速度分级封顶、静止吸附、各速度档气质排序。spring.h 的公式或
常量改动时必须同步本文件的 Spring2Sim，保持逐行对应。
"""

import math

K_REF_DPS = 240.0  # configure 基准：240 dps -> norm 1000（原厂 speed 满档映射）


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

    def configure(self, dps):
        dps = max(dps, 1.0)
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
        v = max(-self.vmax, min(self.vmax, v))
        self.x += v * dt
        self.v = v
        if abs(target - self.x) < self.rest_delta and abs(self.v) < self.rest_speed:
            self.x = target  # 静止吸附：消尾部微写
            self.v = 0.0
        return self.x

    def settled(self, target):
        return abs(target - self.x) < self.rest_delta and abs(self.v) < self.rest_speed


# 与 control.cpp 的 kSlew*Dps 速度档一一对应（回正/环视/摸头/摇摆/快瞥/指令）。
SPEED_CLASSES = [25.0, 40.0, 60.0, 90.0, 120.0, 240.0]


def run(dps, x0, target, dt=0.02, t_max=12.0):
    """完整仿真一段恒目标运动：返回 (采样[(t,x,v)], 首次静止时刻或 None)。"""
    sp = Spring2Sim()
    sp.configure(dps)
    sp.teleport(x0)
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


def test_mapping_matches_original_formula():
    # 原厂 map_speed_to_spring_options：k=10+(s/1000)^2*640，c=2√k，s>800 阈值放宽。
    sp = Spring2Sim()
    sp.configure(240.0)  # norm=1000 满档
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


def test_vmax_cap_respected_and_engaged():
    for dps in SPEED_CLASSES:
        samples, _ = run(dps, -60.0, 80.0)
        vmax_seen = max(abs(v) for _, _, v in samples)
        assert vmax_seen <= dps + 1e-6, f"dps={dps} vmax violated: {vmax_seen}"
        # 大行程下帽必须真的压上（中段匀速），否则速度分级语义丢失。
        assert vmax_seen >= dps - 1e-6, f"dps={dps} cap never engaged: {vmax_seen}"


def test_settle_snaps_exactly_and_stays():
    samples, settle_t = run(240.0, 0.0, 45.0)
    assert settle_t is not None
    tail = [x for t, x, _ in samples if t >= settle_t]
    assert all(x == 45.0 for x in tail)  # 吸附后逐值精确（消尾部微写）


def test_speed_class_ordering():
    # 速度分级气质：同一 45° 行程，档越高稳定越快（环视慢/快瞥快/回正缓）。
    times = {}
    for dps in SPEED_CLASSES:
        _, settle_t = run(dps, 0.0, 45.0)
        times[dps] = settle_t
    assert times[240.0] < times[120.0] < times[60.0] < times[25.0]
    assert times[240.0] < 1.0   # 手动指令档：快而稳
    assert times[25.0] > 1.0    # 回正档：缓速扶正


def test_ease_in_out_profile():
    # 起步柔/落点缓冲：速度平滑爬升至峰值再衰减到 0，全程不超 vmax。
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
    sp = Spring2Sim()
    sp.configure(240.0)
    sp.teleport(0.0)
    target = 100.0
    prev_x = 0.0
    for i in range(400):
        if i == 100:
            target = -50.0                 # 中途反转目标
        x = sp.update(0.02, target)
        assert abs(x - prev_x) <= 240.0 * 0.02 + 1e-6  # 位置增量受 vmax 约束
        prev_x = x
    assert sp.settled(-50.0)
    assert sp.x == -50.0


def test_motion_tick_100hz_settles():
    # motion.cpp 回放/手势：100Hz tick、60°/s 档同样无过冲且静止。
    samples, settle_t = run(60.0, -28.0, 28.0, dt=0.01)
    xs = [x for _, x, _ in samples]
    assert max(xs) <= 28.0 + 1e-6
    assert settle_t is not None and settle_t < 3.0


def test_boot_centering_gentle():
    # 上电归中（kSlewBootDps=60）：从装配偏移姿态缓入中位，无过冲。
    samples, settle_t = run(60.0, -95.0, 0.0, dt=0.02)
    xs = [x for _, x, _ in samples]
    assert max(xs) <= 1e-6
    assert settle_t is not None and settle_t < 4.0


def test_teleport_zeroes_velocity():
    sp = Spring2Sim()
    sp.configure(240.0)
    sp.teleport(30.0)
    assert sp.x == 30.0 and sp.v == 0.0
    assert sp.update(0.02, 30.0) == 30.0   # 目标即现值：保持静止
    assert sp.settled(30.0)
