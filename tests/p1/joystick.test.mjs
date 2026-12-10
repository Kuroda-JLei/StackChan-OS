import assert from 'node:assert/strict';
import test from 'node:test';
import { VirtualJoystick } from '../../web/js/joystick.js';

class Element extends EventTarget {
  clientWidth = 164;
  style = {};
  attributes = {};
  captured = new Set();
  classList = { add() {}, remove() {}, toggle() {} };
  getBoundingClientRect() { return { x: 0, y: 0, width: 164, height: 164 }; }
  setAttribute(key, value) { this.attributes[key] = value; }
  setPointerCapture(id) { this.captured.add(id); }
  hasPointerCapture(id) { return this.captured.has(id); }
  releasePointerCapture(id) { this.captured.delete(id); }
}

function setup(t) {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const pad = new Element(), knob = new Element(), sent = [];
  knob.clientWidth = 48;
  const joystick = new VirtualJoystick(pad, knob, { onCommand: (pose) => sent.push(pose) });
  t.after(() => joystick.destroy());
  const pointer = (type, id = 1, x = 82, y = 82) => {
    const event = new Event(type, { cancelable: true });
    Object.assign(event, { pointerId: id, button: 0, clientX: x, clientY: y });
    pad.dispatchEvent(event);
  };
  return { joystick, pad, knob, sent, pointer };
}

test('locked joystick never captures a pointer or sends commands', (t) => {
  const { joystick, pad, sent, pointer } = setup(t);
  pointer('pointerdown');
  pointer('pointermove', 1, 164, 0);
  t.mock.timers.tick(200);
  assert.equal(joystick.isDragging, false);
  assert.equal(pad.captured.size, 0);
  assert.equal(sent.length, 0);
});

test('dragging clamps both axes and throttles intermediate commands', (t) => {
  const { joystick, sent, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown');
  for (let i = 0; i < 100; i++) pointer('pointermove', 1, 2000, -2000);
  assert.equal(sent.length, 1);
  t.mock.timers.tick(25);
  assert.equal(sent.length, 2);
  // 满偏就是对角线尽头：两条轴各自吃满也不用再缩成圆内点，夹紧仍按安全行程。
  assert.ok(sent.every(({ yaw, pitch }) => yaw >= -123 && yaw <= 123 && pitch >= 8 && pitch <= 63));
  t.mock.timers.tick(500);
  assert.equal(sent.length, 2);
});

test('unrelated pointer cancellation cannot interrupt the active finger', (t) => {
  const { joystick, sent, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1);
  pointer('pointerdown', 2);
  pointer('pointercancel', 2);
  pointer('lostpointercapture', 2);
  assert.equal(joystick.isDragging, true);
  pointer('pointermove', 1, 164, 82);
  pointer('pointerup', 1);
  assert.equal(sent.length, 2);
  assert.equal(sent[1].yaw, 123);
  assert.equal(joystick.isDragging, false);
});

for (const finish of ['pointercancel', 'lostpointercapture', 'lock', 'destroy']) {
  test(`${finish} discards queued motion and stops the cadence timer`, (t) => {
    const { joystick, pad, sent, pointer } = setup(t);
    joystick.setLocked(false);
    pointer('pointerdown');
    pointer('pointermove', 1, 164, 0);
    if (finish === 'lock') joystick.setLocked(true);
    else if (finish === 'destroy') joystick.destroy();
    else pointer(finish);
    t.mock.timers.tick(200);
    assert.equal(sent.length, 1);
    assert.equal(joystick.isDragging, false);
    assert.equal(pad.captured.size, 0);
  });
}

test('device synchronization never moves the knob under an active finger', (t) => {
  const { joystick, knob, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1, 140, 82);
  const held = knob.style.transform;
  joystick.syncFromDevice(-123, 8);
  assert.equal(knob.style.transform, held);
});

test('released knob holds its commanded pose for the hold window, then follows the device', (t) => {
  let clock = 0;
  t.mock.method(performance, 'now', () => clock);
  const { joystick, knob, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1, 140, 82);
  pointer('pointerup');
  const held = knob.style.transform;
  assert.ok(joystick.holdMs >= 1500, 'hold window must cover a slow servo transit');
  joystick.syncFromDevice(-123, 8);   // 舵机还在途中：回读不得把旋钮拽回
  assert.equal(knob.style.transform, held);
  clock = joystick.holdMs - 1;
  joystick.syncFromDevice(-123, 8);
  assert.equal(knob.style.transform, held);
  clock = joystick.holdMs + 1;        // 窗口过期：交回设备同步
  joystick.syncFromDevice(-123, 8);
  assert.notEqual(knob.style.transform, held);
});

test('cancelled drag hands the knob back immediately', (t) => {
  const { joystick, knob, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1, 140, 82);
  const held = knob.style.transform;
  pointer('pointercancel');            // 没有末帧指令，无需保护窗口
  joystick.syncFromDevice(-123, 8);
  assert.notEqual(knob.style.transform, held);
});

test('推到底 = 满偏：旋钮走完自己的行程就该拿到行程上沿的仰角', (t) => {
  const { joystick, sent, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1, 82, 82);
  // pad 164px、knob 48px → 行程 (164-48)/2-26 = 32px；从中心往上推满就是 82-32 = 50。
  pointer('pointermove', 1, 82, 50);
  t.mock.timers.tick(25);
  // limits 未从设备同步时按 DEFAULT_LIMITS(3..68, margin 5) → 上沿 63。
  assert.equal(sent.at(-1).pitch, 63, '满偏必须到行程上沿，不能只到 57°');
});

test('半程行程的抬头已经过半程角度（灵敏，不是图个线性）', (t) => {
  const { joystick, sent, pointer } = setup(t);
  joystick.setLocked(false);
  pointer('pointerdown', 1, 82, 82);
  pointer('pointermove', 1, 82, 66);   // 半程 16px
  t.mock.timers.tick(25);
  const up = sent.at(-1).pitch - 45;
  assert.ok(up > 9, `半程应超过 9°，实际 ${up}°`);
});
