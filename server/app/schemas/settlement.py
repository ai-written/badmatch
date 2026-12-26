from pydantic import BaseModel, Field, field_validator


class ExtraFeeIn(BaseModel):
    """一笔手动添加的额外费用（如「额外球费」8 元）。"""

    name: str = Field(min_length=1, max_length=30)
    amount_cents: int = Field(ge=0, le=10_000_000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("额外费用名称不能为空")
        return v


class SettlementIn(BaseModel):
    """填写 / 修改费用结算。

    单价以**分**提交（前端从元换算），缺省则沿用赛事创建时填的单价。
    `court_count` 缺省 = 赛事登记的场地数。
    """

    ball_count: int = Field(ge=0, le=9999)
    court_count: int | None = Field(default=None, ge=1, le=10)
    court_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)
    ball_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)
    # 额外费用明细（最多 20 项）；不传等于没有额外费用
    extra_fees: list[ExtraFeeIn] = Field(default_factory=list, max_length=20)


class EndTournamentIn(BaseModel):
    """提前结束赛事时可顺手填费用：只带球数（片数/单价沿用赛事设置）。"""

    ball_count: int | None = Field(default=None, ge=0, le=9999)
    court_count: int | None = Field(default=None, ge=1, le=10)


class SettlementParticipantOut(BaseModel):
    user_id: int
    username: str
    amount_cents: int


class SettlementExtraFeeOut(BaseModel):
    name: str
    amount_cents: int


class SettlementOut(BaseModel):
    court_count: int
    court_price_cents: int
    slot_minutes: int
    ball_count: int
    ball_price_cents: int
    court_fee_cents: int
    ball_fee_cents: int
    extra_fees: list[SettlementExtraFeeOut] = Field(default_factory=list)
    extra_fee_cents: int = 0
    total_cents: int
    per_person_cents: int
    host_amount_cents: int | None = None
    participant_count: int
    participants: list[SettlementParticipantOut]
    created_at: str
    updated_at: str
