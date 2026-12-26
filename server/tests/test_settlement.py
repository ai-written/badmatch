"""费用结算计算的单元测试（纯函数，不需要库/起服务）。

口径（用户确认）：
- 场地费：每片场地按「每小时单价」计，按赛事时长自动乘；片数可改
- 球费：球数 × 每球单价
- 参与人 = 开赛名单（player_stats 全部行，含赛中退赛）；房主不参赛不摊；报名期取消不算
- 人均向下取整到分，所有人（含房主）付同一个金额；合计可能比总额少几分钱
"""
import pytest

from app.core.settlement import (
    DEFAULT_BALL_PRICE_CENTS,
    DEFAULT_COURT_PRICE_CENTS,
    calc_court_fee_cents,
    calc_settlement,
    fmt_cents,
    round_half_up_div,
)


def test_defaults_match_product_spec():
    assert DEFAULT_COURT_PRICE_CENTS == 4000  # ¥40 / 片 / 小时
    assert DEFAULT_BALL_PRICE_CENTS == 500    # ¥5 / 个


def test_extra_fee_input_validation():
    from pydantic import ValidationError

    from app.schemas.settlement import SettlementIn

    ok = SettlementIn(ball_count=4, extra_fees=[{"name": " 额外球费 ", "amount_cents": 800}])
    assert ok.extra_fees[0].name == "额外球费"
    assert ok.extra_fees[0].amount_cents == 800

    with pytest.raises(ValidationError):
        SettlementIn(ball_count=4, extra_fees=[{"name": "   ", "amount_cents": 800}])
    with pytest.raises(ValidationError):
        SettlementIn(ball_count=4, extra_fees=[{"name": "额外球费", "amount_cents": -1}])
    with pytest.raises(ValidationError):
        SettlementIn(
            ball_count=4,
            extra_fees=[{"name": f"费用{i}", "amount_cents": 100} for i in range(21)],
        )


def test_basic_settlement_two_courts_two_hours_ten_balls():
    # 2 片 × ¥40/小时 × 2 小时 + 10 个 × ¥5 = ¥210，8 人 → 人均 ¥26.25
    calc = calc_settlement(
        court_count=2, court_price_cents=4000, slot_minutes=120,
        ball_count=10, ball_price_cents=500,
        participant_ids=[1, 2, 3, 4, 5, 6, 7, 8], creator_id=1,
    )
    assert calc["court_fee_cents"] == 16000
    assert calc["ball_fee_cents"] == 5000
    assert calc["total_cents"] == 21000
    assert calc["per_person_cents"] == 2625
    assert calc["host_amount_cents"] == 2625
    assert sum(calc["amounts"].values()) == 21000


def test_extra_fees_are_added_to_total_and_shared():
    # 1 片 ¥40/小时 × 2 小时 + 4 个球 × ¥5 + 额外球费 ¥8 + 水费 ¥12 = ¥120，4 人 → 人均 ¥30
    calc = calc_settlement(
        court_count=1, court_price_cents=4000, slot_minutes=120,
        ball_count=4, ball_price_cents=500,
        extra_fees=[
            {"name": "额外球费", "amount_cents": 800},
            {"name": "水费", "amount_cents": 1200},
            {"name": "  ", "amount_cents": 999},   # 名称为空的行忽略
            {"name": "零元项", "amount_cents": 0},  # 0 元行忽略
        ],
        participant_ids=[1, 2, 3, 4], creator_id=1,
    )
    assert calc["court_fee_cents"] == 8000
    assert calc["ball_fee_cents"] == 2000
    assert calc["extra_fee_cents"] == 2000
    assert calc["extra_fees"] == [
        {"name": "额外球费", "amount_cents": 800},
        {"name": "水费", "amount_cents": 1200},
    ]
    assert calc["total_cents"] == 12000
    assert calc["per_person_cents"] == 3000
    assert calc["host_amount_cents"] == 3000
    assert sum(calc["amounts"].values()) == 12000


def test_no_extra_fees_keeps_existing_result():
    calc = calc_settlement(
        court_count=1, court_price_cents=4000, slot_minutes=120,
        ball_count=0, ball_price_cents=500,
        participant_ids=[1, 2], creator_id=1,
    )
    assert calc["extra_fees"] == []
    assert calc["extra_fee_cents"] == 0
    assert calc["total_cents"] == 8000
    assert calc["per_person_cents"] == 4000


def test_court_fee_prorates_by_duration():
    # ¥40/小时：19:00~22:00 共 3 小时 → ¥120/片；2 片 ¥240
    assert calc_court_fee_cents(1, 4000, 180) == 12000
    assert calc_court_fee_cents(2, 4000, 180) == 24000
    assert calc_court_fee_cents(1, 4000, 120) == 8000
    # 90 分钟 = 1.5 小时：¥40 × 1.5 = ¥60
    assert calc_court_fee_cents(1, 4000, 90) == 6000
    # 折算到分四舍五入：¥33.33/小时 × 1.5 小时 = ¥49.995 → ¥50.00
    assert calc_court_fee_cents(1, 3333, 90) == 5000
    assert calc_court_fee_cents(0, 4000, 120) == 0


def test_rounding_floors_per_person_and_all_pay_same():
    # 总额 ¥100，3 人：人均 33.333… → 向下取整 ¥33.33，三个人都付 ¥33.33
    calc = calc_settlement(
        court_count=1, court_price_cents=5000, slot_minutes=120,
        ball_count=0, ball_price_cents=500,
        participant_ids=[10, 11, 12], creator_id=10,
    )
    assert calc["total_cents"] == 10000
    assert calc["per_person_cents"] == 3333
    assert calc["host_amount_cents"] == 3333
    assert calc["amounts"] == {10: 3333, 11: 3333, 12: 3333}
    assert sum(calc["amounts"].values()) == 9999
    assert calc["total_cents"] - sum(calc["amounts"].values()) == 1


def test_floor_example_100_yuan_split_by_7():
    # ¥100 ÷ 7 = ¥14.2857… → 每人约 ¥14.28，7 人合计 ¥99.96
    calc = calc_settlement(
        court_count=1, court_price_cents=5000, slot_minutes=120,
        ball_count=0, ball_price_cents=500,
        participant_ids=list(range(1, 8)), creator_id=1,
    )
    assert calc["per_person_cents"] == 1428
    assert calc["host_amount_cents"] == 1428
    assert set(calc["amounts"].values()) == {1428}
    assert sum(calc["amounts"].values()) == 9996


def test_host_not_participating_pays_nothing():
    # 房主 99 不在名单里：各人都是向下取整后的人均；零头不摊
    calc = calc_settlement(
        court_count=1, court_price_cents=5000, slot_minutes=120,
        ball_count=0, ball_price_cents=500,
        participant_ids=[1, 2, 3], creator_id=99,
    )
    assert calc["host_amount_cents"] is None
    assert calc["amounts"] == {1: 3333, 2: 3333, 3: 3333}
    assert 99 not in calc["amounts"]
    assert sum(calc["amounts"].values()) == 9999


def test_withdrawn_players_still_count():
    # 参与人名单就是开赛名单（含赛中退赛）—— 退赛者照样在 ids 里、照样摊一份
    calc = calc_settlement(
        court_count=1, court_price_cents=2000, slot_minutes=120,
        ball_count=4, ball_price_cents=500,   # ¥20/小时 × 2 小时 + ¥20 球费 = ¥60
        participant_ids=[1, 2, 3, 4, 5, 6], creator_id=1,
    )
    assert calc["participant_count"] == 6
    assert calc["per_person_cents"] == 1000
    assert len(calc["amounts"]) == 6


def test_zero_balls_is_allowed():
    calc = calc_settlement(
        court_count=1, court_price_cents=2000, slot_minutes=120,
        ball_count=0, ball_price_cents=500,
        participant_ids=[1, 2, 3, 4], creator_id=1,
    )
    assert calc["ball_fee_cents"] == 0
    assert calc["total_cents"] == 4000
    assert calc["per_person_cents"] == 1000


def test_no_participants_raises():
    with pytest.raises(ValueError):
        calc_settlement(
            court_count=1, court_price_cents=4000, slot_minutes=120,
            ball_count=4, ball_price_cents=500,
            participant_ids=[], creator_id=1,
        )


def test_round_half_up_and_formatting():
    assert round_half_up_div(1, 2) == 1
    assert round_half_up_div(5, 2) == 3
    assert round_half_up_div(10000, 3) == 3333
    assert fmt_cents(13000) == "¥130.00"
    assert fmt_cents(3334) == "¥33.34"
    assert fmt_cents(5) == "¥0.05"
    assert fmt_cents(0) == "¥0.00"


def test_tiny_total_floors_to_zero_for_everyone():
    # 总额 3 分、5 人：人均向下取整为 0 分，所有人都付 0 分；零头 3 分不摊
    calc = calc_settlement(
        court_count=1, court_price_cents=3, slot_minutes=60,
        ball_count=0, ball_price_cents=500,
        participant_ids=[1, 2, 3, 4, 5], creator_id=1,
    )
    assert calc["total_cents"] == 3
    assert calc["per_person_cents"] == 0
    assert calc["host_amount_cents"] == 0
    assert calc["amounts"] == {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}
    assert sum(calc["amounts"].values()) == 0
