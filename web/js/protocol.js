export const DEFAULT_LIMITS = Object.freeze({ yaw: [-128, 128], pitch: [3, 68], safe_margin: 5 });
export const CENTER_POSE = Object.freeze({ yaw: 0, pitch: 45 });

export function clamp(value, min, max) {
  return Number.isFinite(value) ? Math.min(Math.max(value, min), max) : min;
}

export function getSafeBounds(limits = DEFAULT_LIMITS) {
  const range = (axis) => {
    const fallback = DEFAULT_LIMITS[axis];
    const supplied = limits?.[axis];
    if (!Array.isArray(supplied) || supplied.length !== 2 || !supplied.every(Number.isFinite)
        || supplied[0] >= supplied[1]) return fallback;
    const lo = Math.max(fallback[0], supplied[0]), hi = Math.min(fallback[1], supplied[1]);
    return lo < hi ? [lo, hi] : fallback;
  };
  const inset = (raw) => {
    const margin = Math.min(Math.max(5, Number.isFinite(limits?.safe_margin) ? limits.safe_margin : 5), (raw[1] - raw[0]) / 2);
    return [raw[0] + margin, raw[1] - margin];
  };
  const yaw = range('yaw'), pitch = range('pitch');
  return { yaw: inset(yaw), pitch: inset(pitch), mechanicalYaw: yaw, mechanicalPitch: pitch };
}

export function clampSafePose(yaw, pitch, limits = DEFAULT_LIMITS) {
  const bounds = getSafeBounds(limits);
  const round = (value) => Math.round(value * 100) / 100;
  return { yaw: round(clamp(Number(yaw), ...bounds.yaw)), pitch: round(clamp(Number(pitch), ...bounds.pitch)) };
}
