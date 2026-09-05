"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import {
  RunResult, RunSummaryRow, ask, listRuns, loadRun, reconcile, rupees,
} from "@/lib/api";
import {
  DailySummary, ExceptionLedger, MoneyBar, TierLadder,
} from "@/components/Panels";
import { useSession } from "@/components/Session";

function FilePick({
  label, file, onPick,
}: { label: string; file: File | null; onPick: (f: File) => void }) {
  return (
    <label className={`file${file ? " set" : ""}`}>
      <input
        type="file"
        accept=".csv,text/csv"
        onChange={(e) => e.target.files?.[0] && onPick(e.target.files[0])}
      />
      <span>{file ? file.name : label}</span>
    </label>
  );
}

export default function Page() {
  const { account, loading, signOut } = useSession();
  const router = useRouter();

  const [history, setHistory] = useState<RunSummaryRow[]>([]);
  const [orders, setOrders] = useState<File | null>(null);
  const [settlements, setSettlements] = useState<File | null>(null);
  const [run, setRun] = useState<RunResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<string | null>(null);
  const [asking, setAsking] = useState(false);

  /* The session lives in an httpOnly cookie, so an unauthenticated visitor is
     redirected here rather than being shown an empty dashboard. */
  useEffect(() => {
    if (!loading && !account) router.replace("/login");
  }, [account, loading, router]);

  const refreshHistory = useCallback(() => {
    listRuns().then(setHistory).catch(() => setHistory([]));
  }, []);

  useEffect(() => {
    if (account) refreshHistory();
  }, [account, refreshHistory]);

  async function go(fn: () => Promise<RunResult>) {
    setBusy(true);
    setError(null);
    setAnswer(null);
    try {
      setRun(await fn());
      refreshHistory();
    } catch (e) {
      setError(e instanceof Error ? e.message : "The reconciliation could not be run.");
    } finally {
      setBusy(false);
    }
  }

  async function onAsk() {
    if (!run || !question.trim()) return;
    setAsking(true);
    setAnswer(null);
    try {
      const d = await ask(run.run_id, question.trim());
      setAnswer(d.answer);
    } catch (e) {
      setAnswer(e instanceof Error ? e.message : "That question could not be answered.");
    } finally {
      setAsking(false);
    }
  }

  if (loading)
    return <main className="wrap"><p className="center-note">Checking your session…</p></main>;
  if (!account)
    return <main className="wrap"><p className="center-note">Taking you to sign in…</p></main>;

  const m = run?.metrics;

  return (
    <main className="wrap">
      <div className="topbar">
        <span className="who">
          <strong>{account.restaurant_name || account.email}</strong>
          {account.restaurant_name ? ` · ${account.email}` : ""}
        </span>
        <span className="topbar-actions">
          <a className="btn ghost" href="/how-it-works.html">How it works</a>
          <button
            className="btn ghost"
            onClick={() => signOut().then(() => router.replace("/login"))}
          >
            Sign out
          </button>
        </span>
      </div>

      <div className="eyebrow">Nightly close · settlement reconciliation</div>

      {m ? (
        <h1>
          <span className="amount">{rupees(m.amount_at_risk)}</span> did not arrive
          <br />
          <span className="quiet">the way it was billed.</span>
        </h1>
      ) : (
        <h1>
          Two files.
          <br />
          <span className="quiet">Every rupee accounted for.</span>
        </h1>
      )}

      {m ? (
        <MoneyBar m={m} />
      ) : (
        <p className="note" style={{ maxWidth: "46ch", marginTop: "1rem" }}>
          Drop in tonight&apos;s order list and the settlement file from your gateway or
          bank. Every order comes back matched, flagged with a reason, or marked as
          never expected to settle.
        </p>
      )}

      <div className="panel">
        <div className="intake">
          <FilePick label="Order export (CSV)" file={orders} onPick={setOrders} />
          <FilePick label="Settlement export (CSV)" file={settlements} onPick={setSettlements} />
          <button
            className="btn"
            disabled={!orders || !settlements || busy}
            onClick={() =>
              orders && settlements &&
              go(() => reconcile(orders, settlements, new Date().toLocaleDateString("en-IN")))
            }
          >
            {busy ? "Reconciling…" : "Reconcile"}
          </button>
        </div>
      </div>

      {error && <div className="err">{error}</div>}

      {history.length > 0 && (
        <div className="panel">
          <div className="panel-head">
            <h2>Earlier nights</h2>
            <span className="num">{history.length} saved</span>
          </div>
          <div className="panel-body">
            <div className="history">
              {history.slice(0, 8).map((h) => (
                <button
                  key={h.run_id}
                  className={`hrow${run?.run_id === h.run_id ? " current" : ""}`}
                  onClick={() => go(() => loadRun(h.run_id))}
                >
                  <span>{h.label || h.run_id}</span>
                  <span className="when">{(h.match_rate * 100).toFixed(1)}% matched</span>
                  <span className="risk">{rupees(h.amount_at_risk)}</span>
                </button>
              ))}
            </div>
            <p className="note">
              Saved against your account only. Nothing here is visible to anyone else.
            </p>
          </div>
        </div>
      )}

      {run && m && (
        <>
          <div className="panel">
            <div className="panel-head">
              <h2>What reconciled</h2>
              <span className="num">
                {(m.match_rate * 100).toFixed(1)}% of {m.eligible_orders} orders
              </span>
            </div>
            <div className="panel-body">
              <TierLadder m={m} />
              <p className="note">
                {m.records_processed.toLocaleString("en-IN")} records in{" "}
                {m.elapsed_seconds}s. {m.not_expected_to_settle} orders were never expected
                to settle and are excluded from the match rate — cash does not pass through
                a gateway, so counting it as missing would overstate the problem.
                {m.ambiguity.calibration?.fitted_lags?.length
                  ? " Tier 4 calibrated its timing model on this batch's reference-matched pairs."
                  : ""}
                {m.rows_rejected > 0
                  ? ` ${m.rows_rejected} rows could not be read and were left out.`
                  : ""}
              </p>
            </div>
          </div>

          <div className="panel">
            <div className="panel-head">
              <h2>Needs a look</h2>
              <span className="num">
                {m.exception_count} items · {rupees(m.amount_at_risk + m.amount_delayed)}
              </span>
            </div>
            <ExceptionLedger run={run} />
          </div>

          <div className="panel">
            <div className="panel-head">
              <h2>Tonight</h2>
              <span className="num">{run.summary.orders_count} orders</span>
            </div>
            <div className="panel-body">
              <DailySummary s={run.summary} />
            </div>
          </div>

          <div className="panel">
            <div className="panel-head">
              <h2>Ask about tonight</h2>
              <span className="num">{m.ambiguity.mode}</span>
            </div>
            <div className="panel-body">
              <div className="ask-row">
                <input
                  value={question}
                  placeholder="Why is there a gap tonight?"
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && onAsk()}
                />
                <button className="btn" disabled={asking || !question.trim()} onClick={onAsk}>
                  {asking ? "Thinking…" : "Ask"}
                </button>
              </div>
              {answer && <div className="answer">{answer}</div>}
              <p className="note">
                Answers are grounded in this run only. Questions need an Anthropic API key
                on the server; the reconciliation itself does not.
              </p>
            </div>
          </div>

          <footer>
            run {run.run_id} · {m.orders} orders · {m.settlements} settlements ·{" "}
            {m.records_per_second?.toLocaleString("en-IN")} records/sec · ambiguity resolver:{" "}
            {m.ambiguity.mode}
          </footer>
        </>
      )}
    </main>
  );
}
