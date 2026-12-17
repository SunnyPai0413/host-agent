// Registry of values the dashboard has a slot for but the backend does not collect yet.
// All previously listed gaps have been implemented by the agent; device/service-specific
// limitations are documented in README ("剩余限制") and rendered as typed empty states.
//
// Missing-value kinds (see ui/components.js `missing`):
//   not_collected – 尚未采集: backend has no such field yet
//   unsupported   – 设备不支持 / 角色不适用
//   unavailable   – 暂时不可用: backend defines the field but returned no value right now
//   stale         – 数据过期: value exists but its timestamp is older than the allowed age

export const MISSING_KINDS = {
  not_collected: "尚未采集",
  unsupported: "设备不支持",
  unavailable: "暂时不可用",
  stale: "数据过期",
};

export const GAPS = {};

export function gapInfo(id) {
  return GAPS[id] || null;
}
