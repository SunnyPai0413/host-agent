// Shared visibility rules for every view. Valid zeroes, abnormal states and explicit
// collection failures are meaningful; missing/unconfigured/unsupported/placeholder
// strings (unknown, N/A, 未识别, 尚未采集, …) are not.

import { isNum } from "./format.js";

const PLACEHOLDER_STRINGS = new Set([
  "unknown", "unknown/unknown", "unknown / unknown", "unk",
  "n/a", "na", "n.a.", "not available", "not applicable",
  "none", "null", "nil", "undefined",
  "unavailable", "unsupported", "not supported", "not collected", "not configured", "unconfigured",
  "no data", "nodata", "-", "--", "—", "–",
  "未知", "未知状态", "状态未知", "未知类型", "未识别", "未识别设备",
  "尚未采集", "未采集", "未配置", "不支持", "设备不支持", "不适用", "无数据", "暂无数据", "暂无",
]);

export function isPlaceholderString(value) {
  if (typeof value !== "string") return false;
  const s = value.trim().toLowerCase();
  if (!s) return true;
  if (PLACEHOLDER_STRINGS.has(s)) return true;
  return /^unknown(\s*\/\s*unknown)?$/.test(s) || /^n\s*\/\s*a$/.test(s);
}

export function hasText(value) {
  return typeof value === "string" && !isPlaceholderString(value);
}

export function textOrNull(value) {
  return hasText(value) ? value.trim() : null;
}

export function hasNumber(value) {
  return isNum(value);
}

/** True for any renderable cell value (including the real number 0). */
export function isRenderable(value) {
  if (value === null || value === undefined || value === false) return false;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value === "string") return hasText(value);
  if (Array.isArray(value)) return value.length > 0;
  return true;
}

export function hasAny(...values) {
  return values.some(isRenderable);
}

export function hasNumAny(obj, keys) {
  return Boolean(obj) && keys.some((key) => isNum(obj[key]));
}

export function hasTextAny(obj, keys) {
  return Boolean(obj) && keys.some((key) => hasText(obj[key]));
}

export function hasEntries(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length > 0;
}

export function hasItems(value) {
  return Array.isArray(value) && value.length > 0;
}

export function compact(items) {
  return items.flat(Infinity).filter(isRenderable);
}
