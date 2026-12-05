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
