// Shared visibility rules for every view. Valid zeroes, abnormal states and explicit
// collection failures are meaningful; missing/unconfigured/unsupported values are not.

import { isNum } from "./format.js";

export function hasText(value) {
  return typeof value === "string" && value.trim() !== "";
}

export function hasNumber(value) {
  return isNum(value);
}

/** True for any renderable cell value (including the real number 0). */
export function isRenderable(value) {
  if (value === null || value === undefined || value === false) return false;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value === "string") return value.trim() !== "";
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
