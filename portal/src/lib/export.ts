/** Client-side CSV and JSON export helpers with formula-injection protection. */

function csvEscape(val: unknown): string {
  if (val == null) return "";
  let s = typeof val === "object" ? JSON.stringify(val) : String(val);
  // Neutralize spreadsheet formula triggers (=, +, -, @, tab, CR)
  if (/^[=+\-@\t\r]/.test(s)) {
    s = `'${s}`;
  }
  if (/[",\n\r]/.test(s)) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

function downloadBlob(filename: string, mime: string, content: string) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function exportCsv<T>(
  filename: string,
  rows: readonly T[],
  columns: Array<{ header: string; value: (row: T) => unknown }>
) {
  const headerLine = columns.map((c) => csvEscape(c.header)).join(",");
  const bodyLines = rows.map((r) => columns.map((c) => csvEscape(c.value(r))).join(","));
  const csv = [headerLine, ...bodyLines].join("\r\n");
  downloadBlob(filename.endsWith(".csv") ? filename : `${filename}.csv`, "text/csv;charset=utf-8", csv);
}

export function exportJson(filename: string, data: unknown) {
  downloadBlob(
    filename.endsWith(".json") ? filename : `${filename}.json`,
    "application/json;charset=utf-8",
    JSON.stringify(data, null, 2)
  );
}
