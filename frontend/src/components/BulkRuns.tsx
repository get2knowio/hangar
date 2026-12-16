/* Recent bulk runs (spec 011): the durable history, counts from the per-target rows. A run
   opens in the bulk dialog, where it can be resumed, retried (failed only) or cancelled. */

import { useState } from "react";
import { useBulkRuns } from "../lib/api";
import { RUN_STATUS_LABEL, bulkCounts } from "../lib/bulk";
import { BulkRemediation } from "./BulkRemediation";

export function BulkRuns() {
  const { data } = useBulkRuns();
  const [open, setOpen] = useState<string | null>(null);
  const runs = data?.runs ?? [];
  if (runs.length === 0) return null;
  return (
    <div style={{ marginTop: 20 }}>
      <div style={{ fontSize: 11, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.05em", color: "var(--muted)", marginBottom: 6 }}>
        Recent bulk runs (experimental)
        {data && !data.bulk_writes_enabled && <span style={{ textTransform: "none" }}> · bulk writes disabled</span>}
      </div>
      <ul aria-label="Recent bulk runs" style={{ listStyle: "none", margin: 0, padding: 0 }}>
        {runs.map((r) => (
          <li key={r.id} style={{ fontSize: 12, padding: "4px 0", borderBottom: "1px solid var(--border-2)" }}>
            <button
              onClick={() => setOpen(r.id)}
              style={{ all: "unset", cursor: "pointer", display: "flex", gap: 10, width: "100%" }}
            >
              <span style={{ fontWeight: 600, width: 200 }}>{r.check_label}</span>
              <span style={{ width: 210 }}>{RUN_STATUS_LABEL[r.status]}</span>
              <span style={{ color: "var(--muted)" }}>{bulkCounts(r)}</span>
            </button>
          </li>
        ))}
      </ul>
      {open && <BulkRemediation runId={open} onClose={() => setOpen(null)} />}
    </div>
  );
}
