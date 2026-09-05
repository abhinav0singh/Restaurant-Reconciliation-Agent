"use client";

import { useEffect, useState } from "react";
import {
  Exception, Metrics, RunResult, Summary, fetchAudit, rupees, rupeesExact,
} from "@/lib/api";

/* ------------------------------------------------------------------ */
/* The money bar: every rupee the night generated, in one line.        */
/* ------------------------------------------------------------------ */
export function MoneyBar({ m }: { m: Metrics }) {
  const [live, setLive] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setLive(true), 60);
    return () => clearTimeout(t);
  }, []);

  const settledClean = Math.max(
    m.settled_received - m.amount_delayed - m.amount_at_risk,
    0
  );
  const segments = [
    { key: "cash", label: "Cash, never settles", value: m.cash_expected },
    { key: "settled", label: "Settled clean", value: settledClean },
    { key: "late", label: "Arrived late", value: m.amount_delayed },
    { key: "risk", label: "At risk", value: m.amount_at_risk },
  ];
  const total = segments.reduce((s, x) => s + x.value, 0) || 1;

  return (
    <>
      <div className="moneybar" role="img"
           aria-label={segments.map((s) => `${s.label} ${rupees(s.value)}`).join(", ")}>
        {segments.map((s) => (
          <div
            key={s.key}
            className={`seg ${s.key}`}
            style={{ width: live ? `${(s.value / total) * 100}%` : 0 }}
            title={`${s.label}: ${rupeesExact(s.value)}`}
          />
        ))}
      </div>
      <div className="legend">
        {segments.map((s) => (
          <div className="legend-item" key={s.key}>
            <span className="swatch" style={{ background: `var(--${s.key})` }} />
            <span className="legend-label">{s.label}</span>
            <span className="legend-value">{rupees(s.value)}</span>
          </div>
        ))}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ */
/* Tier ladder. Numbered because it genuinely is a sequence: each rung */
/* only sees what the rung above could not decide.                     */
/* ------------------------------------------------------------------ */
const RUNGS = [
  { n: 1, key: "tier_1", label: "Matched on payment reference" },
  { n: 2, key: "tier_2", label: "Matched on exact amount" },
  { n: 3, key: "tier_3", label: "Matched by reversing the fee" },
  { n: 4, key: "tier_4", label: "Ambiguous, resolved by reasoning", ai: true },
];

export function TierLadder({ m }: { m: Metrics }) {
  const [live, setLive] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setLive(true), 120);
    return () => clearTimeout(t);
  }, []);

  const counts = RUNGS.map((r) => m.tier_counts[r.key] ?? 0);
  const max = Math.max(...counts, 1);

  return (
    <div className="ladder">
      {RUNGS.map((r, i) => (
        <div className={`rung${r.ai ? " ai" : ""}`} key={r.key}>
          <span className="n">{String(r.n).padStart(2, "0")}</span>
          <div>
            <div className="label">{r.label}</div>
            <div className="track">
              <div className="fill" style={{ width: live ? `${(counts[i] / max) * 100}%` : 0 }} />
            </div>
          </div>
          <span className="count">{counts[i]}</span>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Exception ledger                                                    */
/* ------------------------------------------------------------------ */
const TONE: Record<string, string> = {
  FAILED_BUT_MARKED_PAID: "var(--risk)",
  PARTIAL_PAYMENT: "var(--risk)",
  AMOUNT_MISMATCH: "var(--risk)",
  VOIDED_BUT_SETTLED: "var(--risk)",
  FEE_VARIANCE: "var(--late)",
  DUPLICATE_SETTLEMENT: "var(--late)",
  DELAYED_SETTLEMENT: "var(--late)",
  ORPHAN_SETTLEMENT: "var(--review)",
  AMBIGUOUS_UNRESOLVED: "var(--review)",
};

const title = (c: string) =>
  c.toLowerCase().replace(/_/g, " ").replace(/^./, (s) => s.toUpperCase());

function Row({ e, runId }: { e: Exception; runId: string }) {
  const [trail, setTrail] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function show() {
    if (trail || !e.order_id) return;
    setBusy(true);
    try {
      const d = await fetchAudit(runId, e.order_id);
      setTrail(
        d.trail
          .map((t: Record<string, unknown>) =>
            Object.entries(t).map(([k, v]) => `${k}=${v}`).join("  ")
          )
          .join("\n")
      );
    } catch (err) {
      setTrail(err instanceof Error ? err.message : "Could not load the trail.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="row">
      <div>
        <div className="ids">
          {e.order_id ?? "—"}
          {e.settlement_id ? ` · ${e.settlement_id}` : ""}
        </div>
        <div className="detail">{e.detail}</div>
      </div>
      <div className="amt">
        {rupees(e.amount_at_risk)}
        {e.timing_only ? <div className="ids">timing</div> : null}
      </div>
      <div className="action">{e.recommended_action}</div>
      {e.order_id && (
        <div style={{ gridColumn: "1 / -1" }}>
          <button className="linkish" onClick={show} disabled={busy}>
            {busy ? "loading…" : trail ? "decision trail" : "show decision trail"}
          </button>
        </div>
      )}
      {trail && <pre className="trail">{trail}</pre>}
    </div>
  );
}

export function ExceptionLedger({ run }: { run: RunResult }) {
  const [open, setOpen] = useState<string | null>(null);

  const groups = new Map<string, Exception[]>();
  for (const e of run.exceptions) {
    const g = groups.get(e.category) ?? [];
    g.push(e);
    groups.set(e.category, g);
  }
  const ordered = [...groups.entries()].sort(
    (a, b) =>
      b[1].reduce((s, x) => s + x.amount_at_risk, 0) -
      a[1].reduce((s, x) => s + x.amount_at_risk, 0)
  );

  if (!ordered.length) {
    return (
      <div className="panel-body">
        <p className="note">
          Nothing to review. Every order that was expected to settle did, at the amount
          billed and inside the usual window.
        </p>
      </div>
    );
  }

  return (
    <div>
      {ordered.map(([cat, items]) => {
        const sum = items.reduce((s, x) => s + x.amount_at_risk, 0);
        const isOpen = open === cat;
        return (
          <div className="cat" key={cat}>
            <button
              className="cat-head"
              onClick={() => setOpen(isOpen ? null : cat)}
              aria-expanded={isOpen}
            >
              <span className="dot" style={{ background: TONE[cat] ?? "var(--muted)" }} />
              <span>
                <span className="cat-name">{title(cat)}</span>
                <span className="cat-impact"> · {items[0].impact}</span>
              </span>
              <span className="num">
                {items.length} · {rupees(sum)}
              </span>
              <span className="chev">{isOpen ? "−" : "+"}</span>
            </button>
            {isOpen && (
              <div className="rows">
                {items.slice(0, 40).map((e, i) => (
                  <Row key={`${e.order_id}-${e.settlement_id}-${i}`} e={e} runId={run.run_id} />
                ))}
                {items.length > 40 && (
                  <p className="note">
                    Showing the 40 largest of {items.length}. The rest are in the API
                    response for this run.
                  </p>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Tonight's summary -- the glance the owner currently does by eye     */
/* ------------------------------------------------------------------ */
export function DailySummary({ s }: { s: Summary }) {
  return (
    <div className="cols">
      <div>
        <div className="eyebrow">Sales</div>
        <div className="stat" style={{ marginTop: "0.4rem" }}>
          <span className="big">{rupees(s.total_sales)}</span>
        </div>
        <p className="note">
          {s.orders_count} orders, {rupees(s.average_ticket)} average.
          {s.voided_count > 0 ? ` ${s.voided_count} voided.` : ""}
        </p>
      </div>

      <div>
        <div className="eyebrow">How they paid</div>
        <div style={{ marginTop: "0.5rem" }}>
          {Object.entries(s.by_payment_mode).map(([k, v]) => (
            <div className="kv" key={k}>
              <span className="k">{k}</span>
              <span className="v">{rupees(v)}</span>
            </div>
          ))}
        </div>
      </div>

      <div>
        <div className="eyebrow">Where they ate</div>
        <div style={{ marginTop: "0.5rem" }}>
          {Object.entries(s.by_order_type).map(([k, v]) => (
            <div className="kv" key={k}>
              <span className="k">
                {k.replace("_", " ")} ({s.orders_by_type[k] ?? 0})
              </span>
              <span className="v">{rupees(v)}</span>
            </div>
          ))}
        </div>
      </div>

      <div>
        <div className="eyebrow">Moving fastest</div>
        <div style={{ marginTop: "0.5rem" }}>
          {s.top_items.slice(0, 6).map((it) => (
            <div className="kv" key={it.name}>
              <span className="k">{it.name}</span>
              <span className="v">{it.qty}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
