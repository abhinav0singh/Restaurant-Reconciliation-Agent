export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

export type Exception = {
  category: string;
  impact: string;
  recommended_action: string;
  order_id: string | null;
  settlement_id: string | null;
  order_amount: number | null;
  settled_amount: number | null;
  amount_at_risk: number;
  timing_only: boolean;
  detail: string;
  timestamp: string;
};

export type Metrics = {
  records_processed: number;
  orders: number;
  settlements: number;
  rows_rejected: number;
  eligible_orders: number;
  matched_orders: number;
  match_rate: number;
  unmatched_orders: number;
  not_expected_to_settle: number;
  cash_expected: number;
  digital_expected: number;
  settled_received: number;
  amount_at_risk: number;
  amount_delayed: number;
  exception_count: number;
  exceptions_by_category: Record<string, number>;
  value_by_category: Record<string, number>;
  tier_counts: Record<string, number>;
  ambiguity: {
    llm_calls: number;
    mode: string;
    cases?: number;
    calibration?: { fitted_lags: number[]; residual_std_minutes: Record<string, number> };
  };
  elapsed_seconds: number;
  records_per_second: number | null;
};

export type Summary = {
  orders_count: number;
  voided_count: number;
  total_sales: number;
  average_ticket: number;
  by_payment_mode: Record<string, number>;
  by_order_type: Record<string, number>;
  orders_by_type: Record<string, number>;
  top_items: { name: string; qty: number; approx_value: number }[];
};

export type RunResult = {
  run_id: string;
  metrics: Metrics;
  summary: Summary;
  exceptions: Exception[];
  clean_count: number;
  rejected_rows: { line: number; reason: string }[];
};

/* The CSRF token is returned at sign-in and echoed on every state-changing
   request. It lives in memory only: a token readable from storage by any
   script on the page would defeat the purpose of having one. */
let csrfToken: string | null = null;
export const setCsrf = (t: string | null) => { csrfToken = t; };
export const getCsrf = () => csrfToken;

function authHeaders(extra: Record<string, string> = {}) {
  return csrfToken ? { ...extra, "x-csrf-token": csrfToken } : extra;
}

export type Account = {
  email: string;
  restaurant_name: string;
  created_at?: string;
  last_login_at?: string | null;
  active_sessions?: number;
  csrf_token?: string;
};

export type RunSummaryRow = {
  run_id: string;
  created_at: string;
  label: string;
  match_rate: number;
  amount_at_risk: number;
  exception_count: number;
};

async function unwrap(res: Response) {
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : msg;
    } catch {
      /* keep the status message */
    }
    throw new Error(msg);
  }
  return res.json();
}

/* ---------------------------------------------------------------- */
/* accounts                                                          */
/* ---------------------------------------------------------------- */
export async function signup(
  email: string,
  password: string,
  restaurantName: string
): Promise<Account> {
  const d = await unwrap(
    await fetch(`${API_BASE}/api/auth/signup`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password, restaurant_name: restaurantName }),
    })
  );
  setCsrf(d.csrf_token ?? null);
  return d;
}

export async function login(email: string, password: string): Promise<Account> {
  const d = await unwrap(
    await fetch(`${API_BASE}/api/auth/login`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    })
  );
  setCsrf(d.csrf_token ?? null);
  return d;
}

export async function logout(): Promise<void> {
  await fetch(`${API_BASE}/api/auth/logout`, {
    method: "POST",
    credentials: "include",
    headers: authHeaders(),
  });
  setCsrf(null);
}

/** Resolves the session from the cookie. Returns null when signed out. */
export async function me(): Promise<Account | null> {
  const res = await fetch(`${API_BASE}/api/auth/me`, { credentials: "include" });
  if (res.status === 401) {
    setCsrf(null);
    return null;
  }
  const d = await unwrap(res);
  setCsrf(d.csrf_token ?? null);
  return d;
}

export async function changePassword(currentPassword: string, newPassword: string) {
  return unwrap(
    await fetch(`${API_BASE}/api/auth/password`, {
      method: "POST",
      credentials: "include",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    })
  );
}

/* ---------------------------------------------------------------- */
/* runs                                                              */
/* ---------------------------------------------------------------- */
export async function reconcile(
  orders: File,
  settlements: File,
  label = ""
): Promise<RunResult> {
  const form = new FormData();
  form.append("orders", orders);
  form.append("settlements", settlements);
  const qs = label ? `?label=${encodeURIComponent(label)}` : "";
  return unwrap(
    await fetch(`${API_BASE}/api/reconcile${qs}`, {
      method: "POST",
      credentials: "include",
      headers: authHeaders(),
      body: form,
    })
  );
}

export async function listRuns(): Promise<RunSummaryRow[]> {
  const d = await unwrap(await fetch(`${API_BASE}/api/runs`, { credentials: "include" }));
  return d.runs;
}

export async function loadRun(runId: string): Promise<RunResult> {
  return unwrap(
    await fetch(`${API_BASE}/api/runs/${runId}/full`, { credentials: "include" })
  );
}

export async function deleteRun(runId: string) {
  return unwrap(
    await fetch(`${API_BASE}/api/runs/${runId}`, {
      method: "DELETE",
      credentials: "include",
      headers: authHeaders(),
    })
  );
}

/** Public: generated data, no account needed. */
export async function loadSample(): Promise<RunResult> {
  return unwrap(await fetch(`${API_BASE}/api/sample`));
}

export async function fetchAudit(runId: string, orderId: string) {
  return unwrap(
    await fetch(`${API_BASE}/api/runs/${runId}/audit/${orderId}`, { credentials: "include" })
  );
}

export async function ask(runId: string, question: string) {
  return unwrap(
    await fetch(`${API_BASE}/api/runs/${runId}/ask`, {
      method: "POST",
      credentials: "include",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ question }),
    })
  );
}

export const rupees = (n: number) =>
  "₹" + n.toLocaleString("en-IN", { maximumFractionDigits: 0 });

export const rupeesExact = (n: number) =>
  "₹" + n.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
