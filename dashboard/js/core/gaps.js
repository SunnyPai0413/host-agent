// Single registry of values the dashboard has a slot for but the backend does not collect yet.
// Views reference entries by id; the same list is documented in README ("待补全的后端采集项").
//
// Missing-value kinds (see ui/components.js `missing`):
//   not_collected – 尚未采集: backend has no such field yet
//   unsupported   – 设备不支持 / 角色不适用: normally hidden, shown only where explicitly useful
//   unavailable   – 暂时不可用: backend defines the field but returned no value right now
//   stale         – 数据过期: value exists but its timestamp is older than the allowed age

export const MISSING_KINDS = {
  not_collected: "尚未采集",
  unsupported: "设备不支持",
  unavailable: "暂时不可用",
  stale: "数据过期",
};

const g = (label, page, fields, source) => ({ label, page, fields, source });

export const GAPS = {
  // Host identity
  "host.location": g("地理位置 / 可用区", "主机卡片 / 主机详情", "location / zone（Agent 上报或集中配置）", "Agent 未上报；仅读取 nodes.json 节点上的可选 location / zone 字段"),
  "host.os_version": g("操作系统版本", "主机卡片 / 主机详情", "os-release: NAME, VERSION_ID, BUILD_ID", "inventory.board.kernel / arch 仅含内核与架构"),
  "host.gpu_model": g("GPU 型号名称", "主机详情 · 概况 / 计算", "gpus[].name", "inventory.gpus[] 仅含 vendor_id / device_id / driver"),
  "host.deploy_commit": g("当前部署 Commit", "主机详情 · 服务与部署", "deployment.commit / flake_rev", "deployment 仅含 generation 与 current_system 路径"),

  // Compute
  "gpu.multi": g("多 GPU 独立指标", "主机详情 · 计算", "gpus[]: {card, util_pct, vram_*, temp_c, power_w}", "current.desktop.gpu_* 仅采集首个有数据的 DRM 设备"),
  "gpu.non_desktop": g("非 desktop 角色的 GPU 实时指标", "主机详情 · 计算", "gpu util / vram / temp / power", "GPU 采集仅随 desktop profile 注册"),

  // Storage
  "storage.array_state": g("RAID / 镜像阵列状态", "主机详情 · 存储", "md / ZFS vdev 拓扑与降级状态", "current.storage.pools[].health 仅为池级健康"),
  "disk.smart_collected_at": g("最近 SMART 采集时间", "SMART 浮窗", "storage.smart[dev].collected_at", "storage.ts 被 5s ZFS 快路径覆盖，不能代表 SMART 时间"),
  "disk.power_cycles": g("累计通电次数", "SMART 浮窗", "smart[dev].power_cycle_count", "未采集"),
  "disk.max_temp": g("SMART 历史最高温度", "SMART 浮窗", "smart[dev].temperature.lifetime_max", "仅可由历史曲线推导窗口内最高值"),
  "disk.read_await": g("读取 IO 平均延迟", "SMART 浮窗", "disk.devices[dev].read_await_ms", "仅有读写合并的 await_ms"),
  "disk.write_await": g("写入 IO 平均延迟", "SMART 浮窗", "disk.devices[dev].write_await_ms", "仅有读写合并的 await_ms"),
  "disk.bad_sector_trend": g("坏扇区变化趋势", "SMART 浮窗", "时序 disk.reallocated_sectors / pending_sectors", "未采集独立指标"),
  "disk.media_error_trend": g("介质错误变化趋势", "SMART 浮窗", "时序 disk.media_errors", "disk.smart_errors 为混合计数，不可映射"),
  "disk.error_log": g("SMART 错误日志", "SMART 浮窗", "smartctl -l error 条目", "未采集"),

  "smart.hdd.05": g("重映射扇区数 (05)", "SMART 浮窗 · HDD", "ata_smart_attributes id=5 raw", "仅合并进 smart_errors_raw"),
  "smart.hdd.197": g("当前待处理扇区数 (197)", "SMART 浮窗 · HDD", "id=197 raw", "仅合并进 smart_errors_raw"),
  "smart.hdd.198": g("离线不可纠正扇区数 (198)", "SMART 浮窗 · HDD", "id=198 raw", "仅合并进 smart_errors_raw"),
  "smart.hdd.196": g("重映射事件数 (196)", "SMART 浮窗 · HDD", "id=196 raw", "未采集"),
  "smart.hdd.187": g("报告的不可纠正错误 (187)", "SMART 浮窗 · HDD", "id=187 raw", "仅合并进 smart_errors_raw"),
  "smart.hdd.199": g("接口 CRC 错误 (199)", "SMART 浮窗 · HDD", "id=199 raw", "未采集"),
  "smart.hdd.193": g("磁头加载 / 卸载次数 (193)", "SMART 浮窗 · HDD", "id=193 raw", "未采集"),
  "smart.hdd.22": g("氦气水平 (22)", "SMART 浮窗 · HDD", "id=22 value（仅氦气盘）", "未采集"),
  "smart.hdd.rpm": g("主轴转速", "SMART 浮窗 · HDD", "rotation_rate", "未采集"),
  "smart.hdd.01": g("读取错误率 (01)", "SMART 浮窗 · HDD", "id=1 raw / value", "未采集"),
  "smart.hdd.188": g("命令超时 (188)", "SMART 浮窗 · HDD", "id=188 raw", "未采集"),

  "smart.sata.nand_writes": g("累计 NAND 写入量", "SMART 浮窗 · SATA SSD", "厂商属性（如 233/249）", "未采集"),
  "smart.sata.spare": g("备用块余量", "SMART 浮窗 · SATA SSD", "厂商属性（如 170/232）", "未采集"),
  "smart.sata.pe_cycles": g("擦写次数", "SMART 浮窗 · SATA SSD", "厂商属性（如 173/177）", "未采集"),
  "smart.sata.uncorrectable": g("不可纠正错误", "SMART 浮窗 · SATA SSD", "id=187 / 198 raw", "仅合并进 smart_errors_raw"),
  "smart.sata.crc": g("接口 CRC 错误", "SMART 浮窗 · SATA SSD", "id=199 raw", "未采集"),
  "smart.sata.unsafe_shutdown": g("异常断电次数", "SMART 浮窗 · SATA SSD", "id=174 / 192 raw", "未采集"),

  "smart.nvme.critical_warning": g("Critical Warning 关键警告", "SMART 浮窗 · NVMe", "nvme_smart_health_information_log.critical_warning", "未采集"),
  "smart.nvme.spare": g("Available Spare 可用备用空间", "SMART 浮窗 · NVMe", "available_spare", "未采集"),
  "smart.nvme.spare_threshold": g("Available Spare Threshold", "SMART 浮窗 · NVMe", "available_spare_threshold", "未采集"),
  "smart.nvme.media_errors": g("介质与数据完整性错误", "SMART 浮窗 · NVMe", "media_errors（独立字段）", "仅作为 smart_errors_raw 聚合，不可单独映射"),
  "smart.nvme.error_log": g("错误日志条目数", "SMART 浮窗 · NVMe", "num_err_log_entries", "未采集"),
  "smart.nvme.sensors": g("各温度传感器读数", "SMART 浮窗 · NVMe", "temperature_sensors[]", "仅有单一 temp_c"),
  "smart.nvme.warn_time": g("警告温度累计时间", "SMART 浮窗 · NVMe", "warning_temp_time", "未采集"),
  "smart.nvme.crit_time": g("临界温度累计时间", "SMART 浮窗 · NVMe", "critical_comp_time", "未采集"),
  "smart.nvme.thermal": g("热管理触发次数及持续时间", "SMART 浮窗 · NVMe", "thm_temp1/2_trans_count, thm_temp1/2_total_time", "未采集"),

  // Network
  "net.public_ip": g("公网 IPv4 / IPv6", "主机详情 · 网络", "addresses.public[]", "无地址类采集；multiwan 仅含 PD 前缀"),
  "net.lan_ip": g("内网 IP 地址", "主机详情 · 网络", "interfaces[].addresses[]", "未采集"),
  "net.tailscale_ip": g("Tailscale IP 地址", "主机详情 · 网络", "tailscale.ips[]", "未采集"),
  "net.tunnel": g("隧道连接状态", "主机详情 · 网络", "tunnels[]: {name, state, peer, last_handshake}", "未采集"),

  // Services
  "svc.ports": g("服务监听端口", "主机详情 · 服务与部署", "units[].listen_ports[]", "systemd 单元数据不含监听端口"),

  // Roles
  "gateway.routes": g("路由状态", "角色 · Gateway", "routes[]: default / 策略路由摘要", "未采集"),
  "gateway.tunnels": g("隧道状态", "角色 · Gateway", "tunnels[]", "未采集"),
  "compute.vms": g("虚拟机运行状态", "角色 · Compute", "vms[]: {name, state, vcpu, mem}", "未采集（仅有 Nix 构建任务）"),
  "proxy.upstream_latency": g("上游节点延迟", "角色 · Proxy", "upstreams[]: {name, rtt_ms, loss_pct}", "未采集"),

  // History
  "history.online": g("主机在线状态历史", "主机详情 · 概况", "时序 agent.up / 外部探测记录", "无在线/离线历史；当前时间线仅反映采集数据覆盖"),
};

export function gapInfo(id) {
  return GAPS[id] || null;
}
