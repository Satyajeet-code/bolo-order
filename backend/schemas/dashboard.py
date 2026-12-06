"""
Dashboard Schemas

What the owner's dashboard shows: the day's numbers, how fast the agent answers, and the latest tool calls. Only
counts, money, milliseconds, tool names and order numbers: never what was said.
"""

from datetime import datetime

from pydantic import BaseModel


class DashboardTiles(BaseModel):
    """
    The day's numbers. "Today" is the distributor's day (Asia/Kolkata), from midnight.

    posted_today            orders sent to Tally today (an order cancelled later still counts: it was posted)
    needed_approval_today   of those, the ones the owner had to approve (the rest went through on their own)
    cancelled_today         orders cancelled today
    held_now                orders waiting for the owner's decision right now
    value_today             total of the orders posted today that are not cancelled, to the paisa
    """

    posted_today: int
    needed_approval_today: int
    cancelled_today: int
    held_now: int
    value_today: float


class Speed(BaseModel):
    """
    How long something took, in milliseconds, over the last 24 hours. p50 is the median, p95 is the slow end (95 of
    100 were faster). Both are None when there is nothing to measure.
    """

    count: int
    p50_ms: int | None
    p95_ms: int | None


class AnswerSpeed(BaseModel):
    """
    How fast the agent started to answer, from the end of the salesman's speech to the first agent audio. Measured on
    the server, so it is an estimate. Turns where more of his transcript arrived after the agent had started are left
    out of the speeds (their number would be too low) and counted in turns_late. Turns in which the agent called tools
    first include the tools' time, so they are a separate speed. Turns under 100 ms are left out too and counted in
    turns_unmeasurable: the end-of-speech signal reached us together with the first sound, so no waiting time can be
    told.
    """

    without_tools: Speed
    with_tools: Speed
    turns_total: int
    turns_late: int
    turns_unmeasurable: int


class ToolSpeed(BaseModel):
    """
    How fast the tools answered. request_approval is left out: it waits for the owner. tool_errors counts answers that
    said "error" (a refused order is one: the tool did its job); it is not a count of failures.
    """

    speed: Speed
    tool_calls: int
    tool_errors: int


class TraceRow(BaseModel):
    """One tool call of the live trace."""

    created_at: datetime
    tool: str
    status: str
    error_message: str | None
    duration_ms: int
    order_number: str | None


class Dashboard(BaseModel):
    """Everything the dashboard shows, in one answer."""

    tiles: DashboardTiles
    answer_speed: AnswerSpeed
    tool_speed: ToolSpeed
    trace: list[TraceRow]
