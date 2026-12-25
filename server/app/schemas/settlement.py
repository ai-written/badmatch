from pydantic import BaseModel, Field


class SettlementIn(BaseModel):
    """填写 / 修改费用结算。

    单价以**分**提交（前端从元换算），缺省则沿用赛事创建时填的单价。
    `court_count` 缺省 = 赛事登记的场地数。
    """

    ball_count: int = Field(ge=0, le=9999)
    court_count: int | None = Field(default=None, ge=1, le=10)
    court_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)
    ball_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)


class EndTournamentIn(BaseModel):
    """提前结束赛事时可顺手填费用：只带球数（片数/单价沿用赛事设置）。"""

    ball_count: int | None = Field(default=None, ge=0, le=9999)
    court_count: int | None = Field(default=None, ge=1, le=10)


class SettlementParticipantOut(BaseModel):
    user_id: int
    username: str
    amount_cents: int


class SettlementOut(BaseModel):
    court_count: int
    court_price_cents: int
    slot_minutes: int
    ball_count: int
    ball_price_cents: int
    court_fee_cents: int
    ball_fee_cents: int
    total_cents: int
    per_person_cents: int
    host_amount_cents: int | None = None
    participant_count: int
    participants: list[SettlementParticipantOut]
    created_at: str
    updated_at: str
