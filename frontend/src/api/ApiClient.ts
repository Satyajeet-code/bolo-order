// Calls to the backend's /api routes. Login is a cookie the server sets, so every call sends cookies and the page
// never sees the session token.

export type Role = "admin" | "salesman";

export interface User {
  id: string;
  email: string;
  role: Role;
  distributor_id: string;
  distributor_name: string;
}

export interface Salesman {
  id: string;
  email: string;
  active: boolean;
  created_at: string;
}

/** A salesman that was just added: `password` is shown this once and cannot be fetched again. */
export interface CreatedSalesman extends Salesman {
  password: string;
}

export interface ApprovalLine {
  item_name: string;
  unit: string;
  packets: number;
  line_total: number;
}

/**
 * An order that needs the owner. `pending`: not decided yet. `approved`: he approved it but it is not in Tally yet, so
 * he can press Approve again. The credit numbers are the ones from when the order was held.
 */
export interface PendingApproval {
  id: string;
  status: "pending" | "approved";
  shop_name: string;
  salesman_email: string;
  order_total: number;
  credit_limit: number;
  credit_used: number;
  over_by: number;
  created_at: string;
  expires_at: string;
  lines: ApprovalLine[];
}

/** The day's numbers (the distributor's day, India). `posted_today` counts an order cancelled later too. */
export interface DashboardTiles {
  posted_today: number;
  needed_approval_today: number;
  cancelled_today: number;
  held_now: number;
  value_today: number;
}

/** How long something took over the last 24 hours, in milliseconds. `p50_ms` is the median, `p95_ms` the slow end. */
export interface Speed {
  count: number;
  p50_ms: number | null;
  p95_ms: number | null;
}

/** How fast the agent started to answer (an estimate measured on the server). Late turns are left out of the speeds. */
export interface AnswerSpeed {
  without_tools: Speed;
  with_tools: Speed;
  turns_total: number;
  turns_late: number;
  /** Turns under 100 ms: the end-of-speech signal came with the first sound, so no waiting time can be told. */
  turns_unmeasurable: number;
}

/** How fast the tools answered, without request_approval (it waits for the owner). */
export interface ToolSpeed {
  speed: Speed;
  tool_calls: number;
  tool_errors: number;
}

/** One tool call of the live trace. `error_message` is one of our short codes, never what was said. */
export interface TraceRow {
  created_at: string;
  tool: string;
  status: "success" | "error";
  error_message: string | null;
  duration_ms: number;
  order_number: string | null;
}

export interface Dashboard {
  tiles: DashboardTiles;
  answer_speed: AnswerSpeed;
  tool_speed: ToolSpeed;
  trace: TraceRow[];
}

/** An order whose state in our database and in Tally do not agree. */
export interface StateMismatch {
  number: string;
  ours: string;
  tally: string;
}

/**
 * One comparison of our orders with the Sales Orders Tally holds. Order numbers only, never a shop or a product.
 * `duplicate_commits` is the number of extra vouchers Tally holds for numbers of ours: it must be 0.
 */
export interface ReconciliationReport {
  ok: boolean;
  duplicate_commits: number;
  duplicate_numbers: string[];
  missing_in_tally: string[];
  not_in_our_db: string[];
  state_mismatches: StateMismatch[];
  stuck_posting: string[];
  tally_orders: number;
  our_orders: number;
  checked_at: string | null;
}

export interface ReconciliationStatus {
  last_run: ReconciliationReport | null;
  runs_total: number;
  runs_with_duplicates: number;
}

/** One row of the cost working: tokens of one kind x Google's price per million = dollars. */
export interface CostLine {
  label: string;
  tokens: number;
  usd_per_million: number;
  usd: number;
}

/** The cost math of the last `window_days` days (see backend/schemas/cost.py). */
export interface CostReport {
  window_days: number;
  calls: number;
  calls_with_usage: number;
  orders: number;
  total_tokens: number;
  lines: CostLine[];
  gemini_usd: number;
  gemini_inr: number;
  usd_inr: number;
  inr_per_order: number | null;
  usd_per_order: number | null;
  deck_inr_per_order_low: number;
  deck_inr_per_order_high: number;
  capture_time: { calls: number; p50_seconds: number | null; p90_seconds: number | null };
  manual: { minutes_per_order: number; inr_per_hour: number; inr_per_order: number };
  minutes_saved: number | null;
  inr_saved: number | null;
}

export type AliasKind = "shop" | "product";

/** A nickname the distributor gave to a shop or a product ("parle" for "Parle-G Carton"). `target` is Tally's name. */
export interface Alias {
  id: string;
  kind: AliasKind;
  alias: string;
  target: string;
}

export type Decision = "approve" | "reject";

/** What happened after the owner decided. `message` is a sentence that is fine to show. */
export interface DecisionResult {
  decision: "approved" | "rejected";
  posting: "posted" | "pending" | "refused" | "not_needed";
  order_number: string | null;
  message: string;
}

/** The server answered with an error. `message` is a sentence that is fine to show to the person. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

/** A readable sentence for an error body: our own `detail` text, or a short line for a field that was refused. */
function messageFrom(body: unknown, status: number): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") {
    return detail;
  }
  if (status === 422) {
    return "Please check what you typed. The email must be valid and the password at least 10 characters.";
  }
  return "Something went wrong. Please try again.";
}

export class ApiClient {
  constructor(
    private readonly fetchImpl: FetchLike = (input, init) => fetch(input, init),
    private readonly newRequestId: () => string = () => crypto.randomUUID(),
  ) {}

  /** The logged-in user, or null when nobody is logged in. */
  async me(): Promise<User | null> {
    try {
      return await this.request<User>("GET", "/api/auth/me");
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        return null;
      }
      throw error;
    }
  }

  register(distributionName: string, email: string, password: string): Promise<User> {
    return this.request<User>("POST", "/api/auth/register", {
      distribution_name: distributionName,
      email,
      password,
    });
  }

  login(email: string, password: string): Promise<User> {
    return this.request<User>("POST", "/api/auth/login", { email, password });
  }

  async logout(): Promise<void> {
    await this.request<void>("POST", "/api/auth/logout");
  }

  listSalesmen(): Promise<Salesman[]> {
    return this.request<Salesman[]>("GET", "/api/salesmen");
  }

  addSalesman(email: string): Promise<CreatedSalesman> {
    return this.request<CreatedSalesman>("POST", "/api/salesmen", { email });
  }

  /** The owner's dashboard: the day's numbers, how fast the agent answers, the live trace (admin only). */
  getDashboard(): Promise<Dashboard> {
    return this.request<Dashboard>("GET", "/api/dashboard");
  }

  /** The latest check of our orders against Tally, and how the earlier ones went (admin only). */
  getReconciliation(): Promise<ReconciliationStatus> {
    return this.request<ReconciliationStatus>("GET", "/api/reconciliation");
  }

  /** Compares our orders with Tally now (admin only). It reads every Sales Order from Tally, so it can take seconds. */
  runReconciliation(): Promise<ReconciliationReport> {
    return this.request<ReconciliationReport>("POST", "/api/reconciliation/run");
  }

  /** The cost math: Gemini tokens x price, cost per order, capture time, saving (admin only). */
  getCost(): Promise<CostReport> {
    return this.request<CostReport>("GET", "/api/cost");
  }

  /** The distribution's nicknames for shops and products (admin only). */
  listAliases(): Promise<Alias[]> {
    return this.request<Alias[]>("GET", "/api/aliases");
  }

  /** The shop or product names Tally holds right now, to pick a nickname's target from (admin only). */
  async listAliasTargets(kind: AliasKind): Promise<string[]> {
    const answer = await this.request<{ names: string[] }>("GET", `/api/aliases/targets?kind=${kind}`);
    return answer.names;
  }

  /** Gives a shop or a product that Tally holds a nickname (admin only). */
  addAlias(kind: AliasKind, alias: string, target: string): Promise<Alias> {
    return this.request<Alias>("POST", "/api/aliases", { kind, alias, target });
  }

  removeAlias(id: string): Promise<void> {
    return this.request<void>("DELETE", `/api/aliases/${encodeURIComponent(id)}`);
  }

  /** The orders that wait for the owner (admin only). */
  listApprovals(): Promise<PendingApproval[]> {
    return this.request<PendingApproval[]>("GET", "/api/approvals");
  }

  /** Approve (the server sends the order to Tally) or reject. Pressing approve again retries a send that failed. */
  decideApproval(id: string, decision: Decision): Promise<DecisionResult> {
    return this.request<DecisionResult>("POST", `/api/approvals/${encodeURIComponent(id)}/decide`, { decision });
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let response: Response;
    try {
      response = await this.fetchImpl(path, {
        method,
        credentials: "same-origin",
        headers: {
          // The backend writes this id on every log line of the request, so a problem can be followed from here.
          "X-Request-ID": this.newRequestId(),
          ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, "Cannot reach the server. Check your internet and try again.");
    }

    if (!response.ok) {
      let errorBody: unknown = null;
      try {
        errorBody = await response.json();
      } catch {
        // an error without a JSON body: the generic sentence is used
      }
      throw new ApiError(response.status, messageFrom(errorBody, response.status));
    }
    return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
  }
}

export const api = new ApiClient();
