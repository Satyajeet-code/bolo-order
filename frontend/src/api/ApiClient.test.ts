import { describe, expect, it, vi } from "vitest";

import { ApiClient, ApiError } from "./ApiClient";

function reply(status: number, body?: unknown): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), { status });
}

function setup(response: Response | Error) {
  const fetchImpl = vi.fn(async (_input: string, _init?: RequestInit) => {
    if (response instanceof Error) {
      throw response;
    }
    return response;
  });
  return { fetchImpl, client: new ApiClient(fetchImpl, () => "request-1") };
}

describe("ApiClient", () => {
  it("sends JSON with cookies and a request id, and returns the JSON answer", async () => {
    const { fetchImpl, client } = setup(reply(200, { id: "u1", role: "admin" }));

    const user = await client.login("a@b.com", "secret-password");

    expect(user).toMatchObject({ id: "u1" });
    expect(fetchImpl).toHaveBeenCalledWith("/api/auth/login", {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-Request-ID": "request-1", "Content-Type": "application/json" },
      body: JSON.stringify({ email: "a@b.com", password: "secret-password" }),
    });
  });

  it("sends no body and no content type on a GET", async () => {
    const { fetchImpl, client } = setup(reply(200, []));

    await client.listSalesmen();

    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "GET", body: undefined });
    expect(fetchImpl.mock.calls[0][1]?.headers).toEqual({ "X-Request-ID": "request-1" });
  });

  it("turns an error answer into an ApiError with the server's sentence", async () => {
    const { client } = setup(reply(409, { detail: "This email is already registered." }));

    await expect(client.addSalesman("x@y.com")).rejects.toMatchObject({
      status: 409,
      message: "This email is already registered.",
    });
  });

  it("explains a refused form (422) in plain words and never shows the raw field errors", async () => {
    const { client } = setup(reply(422, { detail: [{ loc: ["body", "password"], msg: "too short" }] }));

    const error = await client.register("Shop", "a@b.com", "short").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toContain("password");
  });

  it("says so when the server cannot be reached", async () => {
    const { client } = setup(new TypeError("Failed to fetch"));

    await expect(client.me()).rejects.toMatchObject({ status: 0 });
  });

  it("me() is null when nobody is logged in, and still an error for any other failure", async () => {
    expect(await setup(reply(401, { detail: "Please log in." })).client.me()).toBeNull();
    await expect(setup(reply(500, {})).client.me()).rejects.toMatchObject({ status: 500 });
  });

  it("lists the orders that wait for the owner with a plain GET", async () => {
    const { fetchImpl, client } = setup(reply(200, [{ id: "a1", status: "pending", over_by: 410 }]));

    const waiting = await client.listApprovals();

    expect(waiting).toEqual([{ id: "a1", status: "pending", over_by: 410 }]);
    expect(fetchImpl.mock.calls[0][0]).toBe("/api/approvals");
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "GET", body: undefined });
  });

  it("reads the dashboard with a plain GET and no body", async () => {
    const answer = {
      tiles: { posted_today: 3, needed_approval_today: 1, cancelled_today: 0, held_now: 0, value_today: 7020 },
      answer_speed: { without_tools: { count: 0, p50_ms: null, p95_ms: null }, turns_total: 0, turns_late: 0, turns_unmeasurable: 0 },
      trace: [],
    };
    const { fetchImpl, client } = setup(reply(200, answer));

    expect(await client.getDashboard()).toEqual(answer);
    expect(fetchImpl.mock.calls[0][0]).toBe("/api/dashboard");
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "GET", body: undefined });
  });

  it("shows the server's sentence when the dashboard is not available", async () => {
    const { client } = setup(reply(503, { detail: "The dashboard is not available right now." }));

    await expect(client.getDashboard()).rejects.toMatchObject({
      status: 503,
      message: "The dashboard is not available right now.",
    });
  });

  it("sends the owner's decision as JSON to the order's own address", async () => {
    const answer = { decision: "approved", posting: "posted", order_number: "BO-1001", message: "Approved." };
    const { fetchImpl, client } = setup(reply(200, answer));

    const result = await client.decideApproval("a 1/2", "approve");

    expect(result).toEqual(answer);
    expect(fetchImpl.mock.calls[0][0]).toBe("/api/approvals/a%201%2F2/decide"); // the id can never change the path
    expect(fetchImpl.mock.calls[0][1]).toMatchObject({ method: "POST", body: JSON.stringify({ decision: "approve" }) });
  });

  it("shows the server's sentence when an approval was already decided", async () => {
    const { client } = setup(reply(409, { detail: "This approval was already decided or has expired." }));

    await expect(client.decideApproval("a1", "reject")).rejects.toMatchObject({
      status: 409,
      message: "This approval was already decided or has expired.",
    });
  });

  it("a 204 answer has no body", async () => {
    await expect(setup(reply(204)).client.logout()).resolves.toBeUndefined();
  });
});
