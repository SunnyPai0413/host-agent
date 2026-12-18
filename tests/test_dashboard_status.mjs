import assert from "node:assert/strict";

import { adaptHostModel, adaptInfo, adaptServices } from "../dashboard/js/core/adapt.js";
import { deploymentStatusInfo, evaluateHost } from "../dashboard/js/core/status.js";

// Shared deployment status labels and severities.
const expected = {
  rollback_failed: ["error", "crit", "回滚失败", "crit"],
  deploying: ["in_progress", "info", "部署中", "info"],
  rolled_back: ["warn", "warn", "已回滚", "warn"],
  target_blocked: ["warn", "warn", "当前目标被阻止", "warn"],
  committed: ["ok", "ok", "部署成功", "ok"],
  unknown: ["unknown", "neutral", "状态未知", ""],
};
for (const [reason, [status, level, label, pillLevel]] of Object.entries(expected)) {
  const info = deploymentStatusInfo({ status, status_reason: reason });
  assert.equal(info.status, status, reason);
  assert.equal(info.level, level, reason);
  assert.equal(info.label, label, reason);
  assert.equal(info.pillLevel, pillLevel, reason);
}

// Legacy agents without status_reason use generic status wording.
assert.equal(deploymentStatusInfo({ status: "warn" }).label, "部署需关注");
assert.equal(deploymentStatusInfo({ status: "error" }).label, "部署异常");
assert.equal(deploymentStatusInfo({ status: "ok" }).label, "部署成功");
assert.equal(deploymentStatusInfo({ status: "in_progress" }).label, "部署中");
assert.equal(deploymentStatusInfo({}).label, "状态未知");

const summary = (overrides = {}) => ({
  hostname: "node-01",
  profiles: ["common"],
  deployment_status: "warn",
  deployment_status_reason: "target_blocked",
  deployment_generation: 12,
  deployment_commit: "a".repeat(40),
  deployment_target_commit: "b".repeat(40),
  deployment_target_blocked: true,
  ...overrides,
});
const node = { hostname: "node-01" };
const fetchResult = (s) => ({ ok: true, summary: s, fetchedAt: 1000, latencyMs: 10 });

let model = adaptHostModel(node, fetchResult(summary()), null, null);
assert.equal(model.deployStatusReason, "target_blocked");
assert.equal(model.deployTargetCommit, "b".repeat(40));
assert.equal(model.deployTargetBlocked, true);
let verdict = evaluateHost(model);
assert.ok(verdict.issues.some((i) => i.key === "deploy" && i.level === "warn" && i.text === "当前目标被阻止"));
assert.equal(verdict.level, "warn");

for (const [reason, level, label] of [
  ["rolled_back", "warn", "已回滚"],
  ["rollback_failed", "crit", "回滚失败"],
]) {
  model = adaptHostModel(node, fetchResult(summary({
    deployment_status: reason === "rollback_failed" ? "error" : "warn",
    deployment_status_reason: reason,
    deployment_target_blocked: false,
  })), null, null);
  verdict = evaluateHost(model);
  assert.ok(verdict.issues.some((i) => i.key === "deploy" && i.level === level && i.text === label), reason);
  assert.equal(verdict.level, level);
}

// Legacy summary with only status still uses generic wording.
model = adaptHostModel(node, fetchResult(summary({
  deployment_status: "warn",
  deployment_status_reason: undefined,
  deployment_target_commit: undefined,
  deployment_target_blocked: undefined,
})), null, null);
verdict = evaluateHost(model);
assert.ok(verdict.issues.some((i) => i.key === "deploy" && i.text === "部署需关注"));
assert.equal(model.deployTargetCommit, null);
assert.equal(model.deployTargetBlocked, null);

// Committed/deploying/unknown never raise abnormal deployment issues.
for (const [status, reason] of [
  ["ok", "committed"],
  ["in_progress", "deploying"],
  ["unknown", "unknown"],
]) {
  model = adaptHostModel(node, fetchResult(summary({
    deployment_status: status,
    deployment_status_reason: reason,
    deployment_target_blocked: false,
  })), null, null);
  verdict = evaluateHost(model);
  assert.ok(!verdict.issues.some((i) => i.key === "deploy"), reason);
}

const detail = adaptInfo(model, {
  deployment: {
    status: "warn",
    status_reason: "rolled_back",
    target_commit: "c".repeat(40),
    target_blocked: false,
    commit: "d".repeat(40),
  },
}, null);
assert.equal(detail.deployStatusReason, "rolled_back");
assert.equal(detail.deployTargetCommit, "c".repeat(40));
assert.equal(detail.deployTargetBlocked, false);

const svc = adaptServices({
  systemd: { available: true, units: [] },
  deployment: {
    status: "warn",
    status_reason: "target_blocked",
    target_commit: "e".repeat(40),
    target_blocked: true,
    git_ref_commit: "f".repeat(40),
    last_successful_commit: "f".repeat(40),
    blocked_count: 19,
  },
}, null);
assert.equal(svc.deployment.statusLabel, "当前目标被阻止");
assert.equal(svc.deployment.statusReason, "target_blocked");
assert.equal(svc.deployment.targetCommit, "e".repeat(40));
assert.equal(svc.deployment.targetBlocked, true);
assert.equal(svc.deployment.gitRefCommit, "f".repeat(40));
assert.equal(svc.deployment.blockedCount, 19);

// Legacy agent missing new fields stays neutral/generic.
const legacySvc = adaptServices({
  systemd: { available: true, units: [] },
  deployment: { status: "warn", blocked_count: 3 },
}, null);
assert.equal(legacySvc.deployment.statusLabel, "部署需关注");
assert.equal(legacySvc.deployment.statusReason, null);
assert.equal(legacySvc.deployment.targetCommit, null);
assert.equal(legacySvc.deployment.targetBlocked, null);
assert.equal(legacySvc.deployment.blockedCount, 3);

console.log("dashboard status regression tests passed");
