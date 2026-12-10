export interface StartListPrintableEntry {
  position: number;
  bibNumber: number | null;
  participantName: string;
  groupLabel: string;
  categoryName: string | null;
}

const escapeHtml = (value: unknown): string => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

export function buildStartListPrintDocument(
  eventName: string,
  eventDate: string | null,
  location: string | null,
  numberLabel: string,
  entries: readonly StartListPrintableEntry[],
): string {
  const body = entries.map((entry) => `<tr><td>${escapeHtml(entry.position)}</td><td>${escapeHtml(entry.bibNumber ?? "—")}</td><td>${escapeHtml(entry.participantName)}</td><td>${escapeHtml(entry.groupLabel)}</td><td>${escapeHtml(entry.categoryName ?? "General admission")}</td></tr>`).join("");
  return `<!doctype html><html><head><meta charset="utf-8"><title>${escapeHtml(eventName)} · start list</title><style>body{font-family:Arial,sans-serif;color:#172033;padding:28px}header{border-bottom:3px solid #f37928;padding-bottom:16px}h1{margin:0 0 6px;font-size:24px}h2{margin:0 0 6px;font-size:14px;letter-spacing:.12em;text-transform:uppercase;color:#f37928}p{color:#5d6678;margin:4px 0}.meta{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-top:18px}.meta strong{display:block;color:#172033;font-size:13px;margin-top:3px}table{border-collapse:collapse;width:100%;margin-top:24px}th,td{border:1px solid #d8dce5;padding:9px;text-align:left}th{background:#f3f5f8}.footer{border-top:1px solid #d8dce5;color:#7a8495;font-size:11px;margin-top:28px;padding-top:10px;text-align:center}@media print{body{padding:0}.footer{position:fixed;bottom:0;left:0;right:0}}</style></head><body><header><h2>SportPass India · Start list</h2><h1>${escapeHtml(eventName)}</h1><p>Published start order · ${entries.length} participants</p><div class="meta"><div>Event date<strong>${escapeHtml(eventDate || "Not provided")}</strong></div><div>Location<strong>${escapeHtml(location || "Not provided")}</strong></div><div>Identifier<strong>${escapeHtml(numberLabel)}</strong></div></div></header><table><thead><tr><th>Position</th><th>${escapeHtml(numberLabel)}</th><th>Participant</th><th>Group</th><th>Category</th></tr></thead><tbody>${body}</tbody></table><div class="footer">SportPass India · Published start list</div><script>window.onload=()=>window.print();</script></body></html>`;
}
