"""赛事费用结算的计算口径（纯函数，不碰库，便于单测）。

口径（与用户确认过）：
- **场地费**：每片场地按「每 2 小时单价」计。时间段总时长不是 2 小时时按 时长/2 折算
  （如 19:00~22:00 共 180 分钟 = 1.5 倍单价）；没登记时间段的老赛事按 2 小时（120 分钟）。
  片数默认取赛事登记的场地数，结算时房主可改（订了 3 片只用了 2 片）。
- **球费**：使用球数 × 每球单价。
- **额外费用**：手动填写的项目（如「额外球费」8 元），按项列明金额，计入总额一起平摊。
- **参与人**：开赛名单（`player_stats` 的全部行，**含赛中退赛**）。房主不参赛（不在名单里）
  就不摊；报名期取消报名的人没有名单行，也不算。
- **取整**：金额以**分**为单位的整数计算，人均四舍五入到分。除不尽时尾差计入房主那份
  （房主应付 = 总额 − 其他人 × 人均）；房主不在名单时各人就是人均，差额（≤ 人数−1 分）
  由房主自己消化 —— 他是收款交费的人。
"""
from decimal import Decimal, ROUND_HALF_UP

DEFAULT_COURT_PRICE_CENTS = 8000  # ¥80 / 片 / 2 小时
DEFAULT_BALL_PRICE_CENTS = 500    # ¥5 / 个
DEFAULT_SLOT_MINUTES = 120        # 2 小时


def round_half_up_div(num: int, den: int) -> int:
    """非负整数四舍五入除法（0.5 进位）。

    用 Decimal 而不是 `(2*num + den) // (2*den)`：后者在 num*2 很大时虽然 Python
    不会溢出，但换成别的语言容易踩坑，这里直接写清楚意图。
    """
    if den <= 0:
        raise ValueError("den must be positive")
    return int((Decimal(num) / Decimal(den)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calc_court_fee_cents(court_count: int, court_price_cents: int, slot_minutes: int) -> int:
    """场地费 = 片数 × 每片费用；每片费用 = 每 2 小时单价 × (时长分钟 / 120)，到分取整。"""
    if court_count <= 0 or court_price_cents <= 0:
        return 0
    minutes = max(0, int(slot_minutes or DEFAULT_SLOT_MINUTES))
    per_court = round_half_up_div(court_price_cents * minutes, 120)
    return per_court * int(court_count)


def calc_settlement(
    *,
    court_count: int,
    court_price_cents: int,
    slot_minutes: int,
    ball_count: int,
    ball_price_cents: int,
    participant_ids: list[int],
    creator_id: int | None,
    extra_fees: list[dict] | None = None,
) -> dict:
    """算一场赛事的费用，返回各字段（全部整数分）。

    `participant_ids` 是开赛名单（含赛中退赛），顺序按 player_stats.id。
    返回的 `amounts` 是 {user_id: 应付分}；`host_amount_cents` 仅当房主在名单里时非空。
    `extra_fees` 是手动添加的额外费用明细（name / amount_cents），金额同样以分计。
    """
    ids = list(participant_ids)
    n = len(ids)
    if n == 0:
        raise ValueError("没有参赛名单，无法计算费用")
    court_fee = calc_court_fee_cents(court_count, court_price_cents, slot_minutes)
    ball_fee = max(0, int(ball_count)) * max(0, int(ball_price_cents))
    extras: list[dict] = []
    for f in extra_fees or []:
        name = str(f.get("name") or "").strip()
        cents = max(0, int(f.get("amount_cents") or 0))
        # 名称为空或金额为 0 的行不参与计算（前端也会过滤，这里再兜一层）
        if not name or cents <= 0:
            continue
        extras.append({"name": name, "amount_cents": cents})
    extra_fee = sum(f["amount_cents"] for f in extras)
    total = court_fee + ball_fee + extra_fee
    per = round_half_up_div(total, n)
    amounts = {uid: per for uid in ids}
    host_amount = None
    if creator_id is not None and creator_id in amounts:
        # 尾差归房主：他应付 总额 − 其他人 × 人均，保证所有人加起来正好等于总额
        host_amount = total - per * (n - 1)
        if host_amount < 0:
            # 极端边界（总额极小、人均不足 1 分时，四舍五入后的 per × (n-1) 会超过总额，
            # 房主那份算出负数）—— 退到向下取整，保证没人应付负数、加起来仍等于总额
            per = total // n
            amounts = {uid: per for uid in ids}
            host_amount = total - per * (n - 1)
        amounts[creator_id] = host_amount
    return {
        "court_fee_cents": court_fee,
        "ball_fee_cents": ball_fee,
        "extra_fees": extras,
        "extra_fee_cents": extra_fee,
        "total_cents": total,
        "per_person_cents": per,
        "host_amount_cents": host_amount,
        "participant_count": n,
        "amounts": amounts,
    }


def fmt_cents(cents: int) -> str:
    """金额格式化：分 → `¥12.34`（用于站内消息文案）。"""
    sign = "-" if cents < 0 else ""
    a = abs(int(cents))
    return f"{sign}¥{a // 100}.{a % 100:02d}"
