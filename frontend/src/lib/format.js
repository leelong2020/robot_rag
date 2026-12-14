export function formatBytes(size = 0) {
  const value = Number(size) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) {
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }
  return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function formatDuration(ms) {
  const value = Number(ms);
  if (!Number.isFinite(value) || value < 0) return "—";
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(2)} s`;
}

export function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

export const STATUS_LABELS = {
  verified: "已验证",
  draft: "草稿",
  unmarked: "未标记",
  deprecated: "已废弃",
};

export function statusLabel(status) {
  return STATUS_LABELS[status] || status || "未标记";
}

export function statusClass(status) {
  return `badge-${status || "unmarked"}`;
}

export function pageLabel(start, end) {
  if (!Number.isInteger(start)) return "";
  if (Number.isInteger(end) && end > start) return `第 ${start}–${end} 页`;
  return `第 ${start} 页`;
}

export function sourceLocation(item) {
  const parts = [];
  if (item.start_line) parts.push(`L${item.start_line}–${item.end_line}`);
  if (item.page_label) parts.push(item.page_label);
  return parts.join(" · ");
}

export function clampTopK(value) {
  const parsed = Number.parseInt(value, 10);
  if (!Number.isFinite(parsed)) return 5;
  return Math.min(20, Math.max(1, parsed));
}
