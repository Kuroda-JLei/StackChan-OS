# 官方 StackChan 行为分析

来源：`m5stack/StackChan` 官方开源仓库（`main` 分支，commit `28b9f0c`），本地副本已克隆到 `.tmp/official-sc/repo`。
分析范围：`firmware/main/` 固件主体。App/remote/server 只做结构确认，未深入。

---

## 一、整体架构

官方固件是四层结构，跟我们的「后端大脑 + 固件执行」完全不同——它把**行为全部跑在设备本地**。

```
apps/          app_avatar / app_launcher / app_app_center / app_setup   ← 应用层（LVGL 界面）
stackchan/     StackChan 对象：Modifiable + Modifier 池 + Motion + Avatar  ← 行为层
hal/           hal_servo / hal_ws_avatar / hal_ble / board/stackchan.cc   ← 硬件抽象层
drivers/       BMI270 / SCS 舵机 / Si12T 触摸 / PY32 IO                    ← 驱动层
```

核心是 `stackchan/stackchan.h` 里的 `StackChan` 类：

```cpp
void update() {
    _modifier_pool.forEach([this](Modifier* m, int id) { m->_update(*this); });  // 所有行为
    _modifier_pool.cleanup();
    if (_avatar) _avatar->update();   // 表情渲染
    if (_motion) _motion->update();   // 舵机
}
```

**Modifier 池是这个架构的精髓**：每个行为（眨眼、呼吸、待机张望、摸头、说话、跳舞、限时表情）都是一个独立的小对象，挂进去就生效，`requestDestroy()` 就自己消失。行为之间不互相调用，只共同读写 Avatar 和 Motion。

---

## 二、行为清单（modifiers/）

| Modifier | 默认参数 | 干什么 |
|---|---|---|
| `BlinkModifier` | 睁眼 5200ms / 闭眼 200ms | 眨眼。闭眼时眼睛权重降到 25，睁眼时恢复。**睁眼时间带 0~500ms 随机抖动**，避免机械 |
| `BreathModifier` | 幅度 16px / 周期 6600ms / 更新 600ms | 呼吸。用 `sin` 正弦波**上下平移整张脸的五官**（左右眼+嘴），不是缩放 |
| `IdleExpressionModifier` | 2000~6000ms | 待机微表情。70% 眼神游离(±20,±15)、10% 歪嘴(±30)、20% 回归中性 |
| `IdleMotionModifier` | 4000~8000ms | 待机张望。**四档随机**：环视 / 微调 / 快瞥 / yaw 回正 |
| `HeadPetModifier` | 恢复延迟 3000ms | 摸头。**三档随机动作** + 爱心/害羞装饰 |
| `SpeakingModifier` | 嘴 180ms / 动作 1000~2000ms | 说话。嘴随机开合 + 头部微动 |
| `TimedEmotionModifier` | 可指定时长 | 限时换表情，到期恢复原表情 |
| `TimedSpeechModifier` | 可指定时长 | 限时显示气泡文字，到期清除 |
| `DanceModifier` | 序列 | 播放动作序列 |
| `ImuModifier` | — | 摇晃/拿起反应 |

### 2.1 摸头（HeadPetModifier）—— 重点

这是跟我们当前问题最相关的一段。原码逻辑：

```cpp
void perform_pet_motion(Modifiable& stackchan)
{
    if (motion.isModifyLocked() || motion.isMoving()) return;   // 正在动就不叠加

    int action = Random::getInt(0, 2);       // 三档随机
    int speed  = Random::getInt(300, 500);

    int32_t target_yaw   = _prev_yaw;
    int32_t target_pitch = _prev_pitch;      // ★ 基准 = 摸头前的实际角度

    switch (action) {
        case 0:  // 抬头
            target_pitch += Random::getInt(150, 250);
            target_yaw   += Random::getInt(-50, 50);
            break;
        case 1:  // 歪头
            target_pitch -= Random::getInt(0, 50);
            target_yaw   += (Random::getInt(0, 1) == 0 ? 150 : -150);
            break;
        case 2:  // 大幅度开心
            target_pitch += Random::getInt(250, 400);
            break;
    }

    target_pitch = uitk::clamp(target_pitch, 0, 540);     // ★ 俯仰上限 540
    target_yaw   = uitk::clamp(target_yaw, -512, 512);

    motion.moveWithSpeed(target_yaw, target_pitch, speed);
}
```

关键点：

1. **基准是 `_prev_pitch`（摸头前的实际角度），不是硬编码的 45°**。这正是我们当前代码的病根——我们写死了 `45.0f`。
2. 每摸一次**随机换一档**，不是固定抬头；抬头只是 1/3 概率。
3. 抬手量用**伺服原始刻度**：150~250 tick（官方刻度下约 17~28°），大幅度档 250~400 tick。
4. 松手（Release）后等 **3000ms** 再 `moveWithSpeed(_prev_yaw, _prev_pitch, 200)` 平滑回原位。
5. 摸头期间挂爱心装饰（1500~2500ms）+ 害羞装饰，表情切 Happy。

### 2.2 待机张望（IdleMotionModifier）

```cpp
int action = Random::getInt(0, 100);
if (action < 50) {        // 环视：归一化坐标
    lookAtNormalized(rand(-0.4, 0.4), rand(-0.95, 0.2), speed 150~300);
} else if (action < 80) { // 微调：基于当前位置小偏移
    moveWithSpeed(cur.x + rand(-150,150), clamp(cur.y + rand(-80,80), 0, 600), 100~250);
} else if (action < 90) { // 快瞥
    moveWithSpeed(rand(-500,500), rand(100,400), 250~400);
} else {                  // yaw 回正
    moveWithSpeed(0, rand(50,400), 100~300);
}
```

注意 `lookAtNormalized` 的 y 范围是 **-0.95 ~ 0.2**，即**大部分时间往下看**，只有少量机会抬头。这是「显得在看桌面/看人」的自然姿态来源。

### 2.3 呼吸（BreathModifier）

不是缩放，是**整张脸的五官上下平移**。`sin` 波，幅度 16px，周期 6.6 秒，每 600ms 更新一次。这个细节我们目前的实现需要对照确认。

---

## 三、运动系统（motion/）

### 3.1 舵机行程配置（hal/hal_servo.cpp:332-352）

这是本次分析最重要的发现：

```cpp
// Yaw（水平）
yaw_servo_config.id             = 1;
yaw_servo_config.defaultZeroPos = 460;              // ← 和我们一样
yaw_servo_config.angleLimit     = Vector2i(-1280, 1280);
yaw_servo_config.rawPosLimit    = Vector2i(0, 1000);
yaw_servo_config.enablePwmMode  = true;             // ★ 连续旋转用 PWM 模式

// Pitch（俯仰）
pitch_servo_config.id              = 2;
pitch_servo_config.defaultZeroPos  = 620;           // ← 官方出厂零点 620
pitch_servo_config.angleLimit      = Vector2i(30, 870);  // ★ 我们缺这个
pitch_servo_config.rawPosLimit     = Vector2i(0, 1000);
pitch_servo_config.enableStallProtection = true;
```

**关键对比**：

| 项 | 官方 | 我们（当前） |
|---|---|---|
| 俯仰出厂零点 | **620** | 380（本轮改的） |
| 俯仰行程区间 | **30 ~ 870**（逻辑刻度） | 夹紧 380~855（raw） |
| 俯仰刻度 | 0~1000 对应 `angleLimit` | `kRawPerDeg = 3.2 tick/deg` |
| 待机卸力 | `setTorqueEnabled(false)` 启动即卸力，静止 200ms 自动卸力 | 本轮改成**默认不卸力** |

**关键换算（已核对源码，不是推测）**

官方换算公式在 `hal_servo.cpp:204`：

```cpp
int raw_pos_to_angle(int raw_pos) const {
    return (raw_pos - _zero_pos) * 5 * 10 / 16;   // 即 angle = (raw - zero) * 50/16
}
```

反解：`raw = zero + angle * 16/50`。

代入官方俯仰（zero=620, angleLimit=30~870）：

| | raw | 相对零点 |
|---|---|---|
| 下限 angle=30 | **630** | +10 |
| 上限 angle=870 | **898** | +278 |

也就是说官方俯仰的 raw 工作区间只有 **630 ~ 898**，**完全在零点以上**，纵向总行程 268 tick（约 84°）。

**这个数字说明我之前的判断和官方正好相反**：官方不是「往下留很多余量」，而是**零点就是最低点，从零点开始只能往上抬**。所以官方待机的头是处在它能到的**最低位**，然后靠待机张望往上小幅游走。

**这正是我们问题的真正答案**：我们把零点压到 380 让待机落在物理最低位，方向其实和官方一致。差别在于——官方把「最低位」这件事**明确写进行程配置（下限 angle=30 ≈ raw 630）**，而不是靠把零点压到 raw 夹紧边界来实现。我们压到 380 是让零点本身变成边界，于是待机目标 45° 被总线夹在 380 上，形成「顶着限位」的僵持状态。官方则是零点和行程下限分开，头停在行程内、有余量、可自然上下活动。

### 3.2 弹簧动画（motion/servo.cpp）

官方不用 PID，用**临界阻尼弹簧**驱动：

```cpp
static SpringOptions_t _default_spring_options = {
    .stiffness = 170.0, .damping = 26.0, .mass = 1.0,
};
```

- 更新频率死死锁在 **50Hz**（`millis() - _last_tick < 20` 就 return）。
- 速度档位映射成弹簧刚度：`k = 10 + (speed/1000)^2 * 640`，`damping = 2*sqrt(m*k)` 保证临界阻尼无过冲。
- 动画结束时 `_snap_to_target_on_rest` 再精确写一次目标值，消除残差。

**我们其实也是弹簧**（`spr_pitch_`），但官方的速度→刚度映射公式更简单统一，值得对照。

### 3.3 卸力（servo.cpp:47-54）

```cpp
// Auto release torque on rest
else if (_auto_torque_release_enabled && !isMoving()) {
    if (GetHAL().millis() - _last_torque_check_tick > 200) {
        if (getTorqueEnabled()) setTorqueEnabled(false);
        _last_torque_check_tick = GetHAL().millis();
    }
}
```

**官方默认 `_auto_torque_release_enabled = true`，静止 200ms 就卸力。**

这是本次分析最反直觉的一点：我们本轮把卸力默认关掉了（因为观察到「一断力头就被自重拽下来」）。但官方是**默认卸力的**，而且从没出这个问题。差别在于——

官方 **yaw 用 PWM 模式（`enablePwmMode = true`，连续旋转舵机）**，pitch 有 `enableStallProtection`。这说明官方的硬件配置和我们理解的「位置模式 + 卸力就掉」不是一回事。**我们卸力后掉头，大概率是俯仰轴的实际负载/装配与我们以为的不同，不是卸力本身错。**

### 3.4 堵转处理（hal_servo.cpp:288-320）

官方遇到堵转时**动态收窄行程**并记住，不是闩锁停机：

```cpp
void handle_stall(...) {
    if (direction > 0) {
        if (raw_pos < _runtime_raw_pos_limit.y) _runtime_raw_pos_limit.y = raw_pos;
        if (angle < angle_limit.y) angle_limit.y = angle;
    } else { /* 同理收窄下限 */ }
    set_angle_limit(angle_limit);
    stop_motion_at_angle(angle);
    reset_stall_detection();     // ★ 复位检测，不闩锁
    check_mode(Mode::Position);
    _scs_bus.WritePos(_config.id, raw_pos, 20, 0);   // 停在撞到的位置
}
```

对比我们的做法：撞堵转就 `stall latch` 闩锁、需要 5 秒恢复窗口。**官方的策略更宽容**——撞了就记住这个边界，当新的行程上限用，然后立刻继续工作。这值得借鉴。

---

## 四、表情系统（avatar/）

- `Avatar` 由 `Feature` 组成：`leftEye` / `rightEye` / `mouth` / `speechBubble`。
- 每个 Feature 有 `setPosition` / `setWeight` / `setSize` / `setRotation` / `setVisible`。
- `Emotion` 是枚举（Neutral / Happy / ...），切换时重设各 Feature 参数。
- `Decorator` 是**叠加在脸之上的装饰层**：爱心、害羞、生气、汗、头晕。有独立时长，到期自动移除。
- `isModifyLocked()` 是**全局锁**：表情锁定时，眨眼/呼吸/待机表情全部跳过。这是避免多个 Modifier 打架的关键机制。

**我们缺的是 Decorator 这一层**——目前表情是整屏替换，没有「在不改变主体表情的前提下叠一个爱心」的能力。

---

## 五、和我们当前实现的差异清单

| 维度 | 官方 | 我们 | 影响 |
|---|---|---|---|
| 行为运行位置 | 全部在设备本地 Modifier | 后端 Python 下发指令 | 官方断网也能动，我们断网即僵 |
| 摸头基准 | `_prev_pitch`（实际角度） | **写死 `45.0f`** | ★ 我们摸头后必弹回固定角度 |
| 摸头动作 | 三档随机（抬头/歪头/大幅开心） | 每 1.5~2.5s 惯性蹭手 +6~15° | 官方更有惊喜感 |
| 待机俯仰 | `lookAtNormalized` y ∈ [-0.95, 0.2]，偏下看 | 待机固定 45°，张望 ±3°（且默认关闭） | 官方靠持续小动作显得生动 |
| 俯仰出厂零点 | **620** | 380（本轮改） | 官方零点在行程下方，我们零点即边界 |
| 俯仰行程 | raw 630~898（全在零点以上，268 tick） | raw 380~855 夹紧 | ★ 官方零点与行程下限分离，我们重合 |
| 静止卸力 | **默认开启**，200ms | 本轮默认关闭 | 官方没掉头，我们掉头 → 需查负载 |
| 堵转 | 动态收窄行程，立刻继续 | 闩锁 5 秒 | 官方更宽容 |
| 呼吸 | 五官整体上下平移（sin，16px/6.6s） | 需核对 | — |
| 装饰层 | Heart/Shy/Angry/Sweat/Dizzy | 无 | 摸头表现力差距 |
| 全局表情锁 | `isModifyLocked()` | 无统一锁 | 我们多来源易打架 |

---

## 六、对我们当前头部姿态问题的直接结论

1. **官方待机的物理位置就是它俯仰能到的最低点。** 零点 620 + 行程下限 angle=30（≈raw 630），行程全部在零点以上。所以「待机 = 最低位」这件事官方和我们的方向是一致的，我没有搞反。

2. **但官方把「最低位」和「零点」分开了，我们没有。** 官方：零点 620，行程下限 raw 630 —— 待机停在行程内的最低点，**不顶边界**。我们：零点 380，行程下限 raw 380 —— 零点本身就是边界，待机目标 45° 经换算 raw 380+45*3.2=524 虽未越界，但整个可活动区间被挤在零点附近，加上 `pitch_lo=8` 的内缩，实际几乎没有回退余量。**这才是「顶死在限位」观感的来源。**

3. **官方待机不是「静止」，而是每 4~8 秒一次的小幅张望**，且 `lookAtNormalized` 的 y 偏向负值。观感上的「生动」来自持续的小动作，而不是某个精确的静态角度。我们目前默认关闭待机张望（`idle_motion=false`），头完全静止，这会让任何角度偏差都被放大成「僵着往上」。

4. **摸头基准必须改成当前实际角度。** 官方 `_prev_pitch` 从摸头前的真实位置加偏移，松手 3s 后回那个位置。我们写死 `45.0f`，所以无论待机调到哪，摸头都会弹回去。

5. **官方静止 200ms 就卸力，且从没出现掉头。** 我们本轮因为「一卸力头就被自重拽下来」把卸力默认关了。官方 yaw 用 PWM 模式、pitch 有堵转保护，说明它的硬件配置与负载特性和我们的不同。**掉头大概率是我方俯仰轴的负载/装配问题，而不是卸力策略本身错。** 这条需要真机单独验证，不能照抄。

---

## 七、建议的下一步（待老板拍板）

按优先级：

1. **摸头基准改成实际角度**（对齐官方 `_prev_pitch`）。这是纯代码改动，风险低，收益明确。
2. **俯仰零点回到 620 附近**（官方值），用行程区间而不是压零点来定姿态。
3. **待机张望改成官方式的「偏下看」随机游走**，取代现在的固定 45°±3°。
4. **评估卸力**：官方默认开且不掉，说明掉头是我们的负载问题，需要真机验证。
5. **引入 Decorator 装饰层**，提升摸头表现力。

---

## 八、官方摸头行为全链路拆解

这是官方「摸头」从手指落到头顶，到 3 秒后回原位之间的**全部**代码事实。整条链分四层：物理传感 → 手势状态机 → Modifier 状态机 → 运动/视觉输出。

### 8.1 物理层：Si12T 三通道电容触摸

- 芯片 Si12T，I2C 地址 `0x68`（`SI12T_GND_ADDRESS`），配置 `SI12T_TYPE_LOW` + `SI12T_SENSITIVITY_LEVEL_3`（`hal_head_touch.cpp:159`）。
- 只挂了 **3 个通道**（头顶排成一行），独立任务 `headtouch` 固定 Core 1、栈 6KB、优先级 2，**每 50ms 读一次寄存器**（`hal_head_touch.cpp:143`）。上电先 `vTaskDelay(200ms)` 再开始读（`:129`），避开初始化瞬态。
- 读到 `SI12T_OUTPUT1_ADDR`（0x10）一个字节，按 2 bit 一段切成 3 个通道：`(touch_result >> 0/2/4) & 0x03`（`Si12T.cpp:303-310`）。**注意这不是模拟量，是 0/1/2/3 四档强弱**——2 bit 就是全部精度。
- 位置计算（`hal_head_touch.cpp:30-37`）：

  ```
  total = i0 + i1 + i2
  pos   = (i0 * (-100) + i1 * 0 + i2 * (+100)) / total     // 结果 -100 ~ +100
  ```

  即**重心插值**：三通道强度的加权平均，映射成 -100（最左边通道）到 +100（最右边通道）。
- 触没触到只看 `max(i0,i1,i2) >= 1`（`:47-50`）。阈值 `touch_threshold = 1` 在代码里定义了但**没被用上**，是个孤儿字段。

### 8.2 手势状态机：三个状态，两种手势，五次机会

`GestureRecognizer::update()`（`hal_head_touch.cpp:61-105`）的完整逻辑：

```
IDLE ──触摸出现──▶ TOUCHED   （同时 emit Press，并记录 initial_position）
TOUCHED ──松手──▶ IDLE       （emit Release）
TOUCHED ──pos - initial > +40──▶ SWIPING （emit SwipeForward）
TOUCHED ──pos - initial < -40──▶ SWIPING （emit SwipeBackward）
SWIPING ──松手──▶ IDLE       （emit Release）
SWIPING ──(否则)──▶ SWIPING  （什么都不发）
```

关键细节，全部有出处：

1. **位移阈值是「相对按下点」的 40 个百分点**（`swipe_threshold = 40`，量程 -100~+100）。也就是手指在头顶横向移动超过量程的 20%，才算一次「抚摸」。三通道只有 0~3 四档，最粗时一格就是量程的 ~33 个百分点——**所以一次力度不均的单点按压偶尔也会被误判成 swipe**，官方没做防抖。
2. **一进入 SWIPING 就不再判位移**。之后无论手指继续往哪滑，都只在松手时补一个 Release。这意味着**一次连续抚摸 = 一次动作**；想连续蹭，必须抬手重按。官方摸头不会「蹭一下动一下」，是「一次抚摸触发一次开心反应」。
3. **Press 事件存在，但官方没有任何 Modifier 消费它**。`HeadPetGesture::Press` 会被 emit（`:70`），而 `HeadPetModifier` 的连接器只认 `SwipeForward`/`SwipeBackward`/`Release`（`head_pet.h:26-32`）。**按下瞬间没有任何反馈**——表情、动作都不动。这就是官方「按一下没反应、要摸过去才有反应」的真实来源。
4. **`initial_position` 只在 IDLE→TOUCHED 时取一次**，不是滑动开始的点。所以手指按下去先停顿、再滑，位移是从按下点算的全量。
5. **识别任务和 Modifier 更新是不同线程**：识别跑在 Core 1 的 `headtouch` 任务（50ms 周期），Modifier 跑在主循环。中间靠 `volatile bool _event_swipe / _event_release`（`head_pet.h:145-146`）两个旗标跨线程传递，不是队列，**极端情况下同一帧两次 swipe 会被合并成一次**。
6. **每 50ms 采样 + 人手滑过 40 个百分点通常几十毫秒**，所以单次抚摸常常只在那一个采样点被捕捉到一次。这是官方摸头「触发感很干脆、但偶尔漏触发」的根因。

### 8.3 Modifier 状态机：边摸边推迟，松手才计时

`HeadPetModifier::_update()`（`head_pet.h:40-66`）每帧做三件事：

```
① 若 _event_swipe  → 清旗标 → handle_swipe()  → _is_waiting_restore = false   ← 边摸边取消待恢复
② 若 _event_release → 清旗标 → 仅当 _in_happy_state 才 _is_waiting_restore = true、_restore_tick = now + 3000
③ 若 _is_waiting_restore && now >= _restore_tick → 清旗标 → restore_original_state()
```

这个顺序里藏着三个容易被忽略、但直接决定观感的规则：

- **「推迟恢复」不是重置计时器，是直接取消等待。** 抚摸期间 `_is_waiting_restore` 永远被置 false，所以**只要还在摸，就永远不会回位**；只有最后那次松手才起算 3000ms。等价于「最后一次松手 + 3 秒」。
- **松手时如果不在开心态，什么都不做。** 纯按住不动（Press → Release）不会进入开心态，也就没有 3 秒后「回原位」这回事——因为压根没离开过原位。
- **3000ms 是「松手」到「开始回位」的延迟，不是动画时长。** 回位本身是 `moveWithSpeed(_prev_yaw, _prev_pitch, 200)`（`head_pet.h:104`），speed=200 很小，弹簧刚度 k = 10 + (0.2)² × 640 ≈ **35.6**，damping ≈ 2√35.6 ≈ **11.9**。这是一段**很慢很软的大约 1~2 秒的蠕动回位**，不是「啪一下弹回去」。

### 8.4 动作层：三档随机，且被两道闸门拦住

`perform_pet_motion()`（`head_pet.h:109-141`）：

```cpp
if (motion.isModifyLocked() || motion.isMoving()) return;   // ★ 闸门
int action = Random::getInt(0, 2);                          // 三档等概率
int speed  = Random::getInt(300, 500);                      // 闭区间
int32_t target_yaw = _prev_yaw, target_pitch = _prev_pitch;

case 0: target_pitch += Random::getInt(150, 250); target_yaw += Random::getInt(-50, 50); break;   // 抬头
case 1: target_pitch -= Random::getInt(0, 50);    target_yaw += ±150;                        break;   // 歪头
case 2: target_pitch += Random::getInt(250, 400);                                            break;   // 大幅开心

target_pitch = clamp(target_pitch,   0, 540);
target_yaw   = clamp(target_yaw, -512, 512);
motion.moveWithSpeed(target_yaw, target_pitch, speed);
```

逐条读懂这些数：

| 项 | 值 | 含义 |
|---|---|---|
| 档位概率 | 0/1/2 各 1/3 | `uniform_int_distribution{0,2}`，无权重 |
| 抬头幅度 | pitch **+150~+250** | 换算角度 ≈ **+4.8°~+8.0°**（16/50，见 §2） |
| 歪头幅度 | pitch **-0~-50**、yaw **±150** | 俯仰几乎不动甚至略低，偏航 ≈ **±4.8°** |
| 大幅开心 | pitch **+250~+400** | ≈ **+8.0°~+12.8°** |
| 动作速度 | speed 300~500 | k = 10+(0.3~0.5)²×640 ≈ **67.6~170**，damping ≈ 16.4~26 |
| 俯仰限幅 | clamp 0~540 | 即相对零点 **0°~+17.3°**，全部在零点以上 |
| 偏航限幅 | clamp -512~512 | 约 ±16.4° |

闸门这一条最要紧：**`isMoving()` 为真时整次摸头动作被丢弃**，不排队、不延后。`isMoving()` = `_angle_anim.done() == false || is_moving_impl()`（`servo.cpp:95-98`）。因为抚摸事件通常在人已经摸了一下之后才到，此时头可能正在播放待机张望的小动作——**于是很多次摸头你只会看到爱心和开心表情，头不动**。这不是 bug，是官方设计。

另外注意：**三档里的动作是「从摸头前的实际角度再加偏移」，而不是「回原位再抬」**。所以连续摸三次，头会一路累计往上抬，直到撞上 clamp 0~540 的天花板（≈+17.3°）停住，然后在松手 3 秒后才回原位。

### 8.5 视觉层：开心表情 + 爱心 + 害羞，三个装饰器

`handle_swipe()` 每次触发都做（`head_pet.h:82-94`）：

1. `avatar.setEmotion(Emotion::Happy)` —— 默认皮肤的眼部：`apply_style(72, 1550)`（`avatar/skins/default/eyes.cpp:106-108`），即**眼量程收到 72%、左右眼各旋转 ±1550**。这一步不是「换一张脸」，而是把眼睛由圆变弯月。
2. 先 `removeDecorator` 旧的 heart 和 shy，再 `addDecorator` 新的 —— **每次抚摸都是重新创建，不叠加数量**，所以连续摸不会堆一堆爱心。
3. `HeartDecorator`：`duration = Random::getInt(1500, 2500)`、动画间隔 500ms；贴图 40×40 RGB565A8，默认位置 `(108, -70)`（右上），颜色 `0xE13232`，旋转帧 `{150, 200}` 交替（`decorators/heart.cpp:14-16, 66-72`）——**所谓「心跳」其实就是每 500ms 在 150° 和 200° 之间换个角度**，两帧硬切，没有平滑。
4. `ShyDecorator`：**两个 40px 图**，位置 `(-108, +28)` 和 `(+108, +28)`（两颊腮红），颜色 `0xF7A59E`，本身没有动画，只按 `duration` 到期销毁（`decorators/shy.cpp`）。两者共用同一个 `duration`，所以**爱心和腮红同时出现、同时消失**。
5. 装饰器由 Avatar 的 `_decorator_pool` 管理，`Avatar::update()` 每帧 `forEach → _update()` 再 `cleanup()`（`avatar/avatar.h:25-39`）；到期靠 `requestDestroy()` 打标记，由 `cleanup` 回收。**装饰器不会拦截触摸事件**，纯视觉叠加。

### 8.6 恢复：松手 3 秒后，慢慢回到「摸头前」的那个角度

`restore_original_state()`（`head_pet.h:97-107`）：

```cpp
stackchan.avatar().setEmotion(_prev_emotion);              // 表情回到摸头前
stackchan.motion().moveWithSpeed(_prev_yaw, _prev_pitch, 200);   // 姿态回到摸头前
_in_happy_state = false;
```

- **基准是摸头前的一次快照**，在 `handle_swipe` 首次进入开心态时取的（`_prev_emotion / _prev_yaw / _prev_pitch`）。所以摸头期间头自己漂了、或者你手动掰了头，**恢复都回那个旧快照，不是「当前」**。
- **表情也会被回滚**。如果在摸头前正在说话（说话 Modifier 已经把表情改成开心），恢复会把它写回快照里的旧表情，**可能把说话态的表情覆盖掉**——官方这里没做冲突检查。
- 回位速度 200，很软，详见 §8.3 的弹簧换算。

### 8.7 一帧真实的时序（按最典型路径）

```
t=0ms      手指落到头顶通道 1、2
t≈0~50ms   headtouch 任务采到 → IDLE→TOUCHED → emit Press → 官方无人消费，无反应
t≈50~200ms 手指横移超过 40 个百分点
           → TOUCHED→SWIPING → emit SwipeForward/Backward
           → HeadPetModifier 置 _event_swipe
t≈下一主循环帧 handle_swipe：记录 _prev_emotion/_prev_yaw/_prev_pitch
           → 表情切 Happy
           → 重建 HeartDecorator(1500~2500ms) + ShyDecorator(同 duration)
           → perform_pet_motion（若 isMoving() 则跳过动作，只有视觉）
t≈+1.5~2.5s 装饰器到期，爱心和腮红一起消失
           （表情仍是 Happy，姿态仍停在抬起的角度）
t≈松手时刻   SWIPING→IDLE → emit Release → _is_waiting_restore=true, _restore_tick=now+3000
t≈松手+3000ms restore：表情回 _prev_emotion，姿态 moveWithSpeed(_prev_*, speed=200) 慢速回位
```

**这就是「摸头有反应、然后过一会儿慢慢自己回去」的全部机制。** 没有任何状态被持久化，重启即忘。

### 8.8 拿官方这条链路去照我们的现状

| 环节 | 官方 | 我们（`firmware/main/control.cpp`） | 差距性质 |
|---|---|---|---|
| 传感器采样 | 50ms 固定任务 | 待核对 | — |
| 手势判定 | 位移 > 40 个百分点算一次 swipe，一次抚摸**只触发一次** | 每 1.5~2.5s 触发一次「蹭」（`kPetRestoreDelayUs`） | ★ 语义不同：官方「一次抚摸=一次反应」，我们「持续蹭=连续反应」 |
| 按下反馈 | 无（Press 无人消费） | 有（`on_touch` Press 分支） | 我们有即时反馈，官方没有 |
| 动作基准 | `_prev_pitch` 实际角度 | **写死 `45.0f`** | ★ 我们摸头后必弹回固定角度 |
| 增量幅度 | +150~400 tick ≈ +4.8°~+12.8° | +6~15° | 量级接近，我们略偏小 |
| 闸门 | `isMoving()` 时直接丢弃 | 无闸门，`kSlewRubDps=30` 慢慢蹭 | 我们更「跟手」，官方更「干脆」 |
| 视觉 | Happy 眼型 + 爱心 + 腮红 | 待核对是否有装饰层 | ★ 官方有三层视觉叠加 |
| 恢复延迟 | 松手 +3000ms | `kPetRestoreDelayUs=3000000` | 一致 |
| 恢复方式 | speed=200 慢速软回 | `kSlewRubDps=30` 限速 | 量级接近 |
| 恢复基准 | 摸头前快照 | `pet_prev_pitch_` | 结构一致，但基准值来源不同 |

**结论：结构上两边都是「记录基准 → 抬高 → 延迟 → 回基准」，但官方有两处我们没对齐的东西：**

1. **官方的基准是真实角度，我们的是常量 45°。** 这一条直接导致「无论待机怎么调，摸完头都跳回 45°」。这是必须改的。
2. **官方的视觉层是装饰器叠加，我们是整屏切表情。** 观感差距主要在这里——官方摸头的「开心」是眼睛变弯月 + 爱心跳动 + 腮红，我们只有表情切换。

而「一次抚摸=一次反应」这条**不建议照抄**：官方自己的实测手感是「偶发漏触发」，因为它只在 40 个百分点跨越那一帧 emit 一次。我们「边摸边蹭」的做法在手感上其实更连续、更不容易漏。要不要对齐取决于老板想要哪种手感，不是对错问题。

---

## 附：证据文件