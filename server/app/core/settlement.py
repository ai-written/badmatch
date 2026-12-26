"""赛事费用结算的计算口径（纯函数，不碰库，便于单测）。

口径（与用户确认过）：
- **场地费**：每片场地按「每小时单价」计，乘以赛事时长（小时）：片数 × 每小时单价 × 时长。
  时长不是整小时时按分钟折算（如 90 分钟 = 1.5 小时），每片先折算到分再乘片数；
  没登记时间段的老赛事按 2 小时（120 分钟）。
  片数默认取赛事登记的场地数，结算时房主可改（订了 3 片只用了 2 片）。
- **球费**：使用球数 × 每球单价。
- **额外费用**：手动填写的项目（如「额外球费」8 元），按项列明金额，计入总额一起平摊。
- **参与人**：开赛名单（`player_stats` 的全部行，**含赛中退赛**）。房主不参赛（不在名单里）
  就不摊；报名期取消报名的人没有名单行，也不算。
- **取整**：金额以**分**为单位的整数计算，人均**向下取整**到分（如 14.28666 → 14.28），
  所有人（含房主）都付同一个金额。除不尽的零头不摊，合计可能比总额少几分钱（< 人数 分），
  页面与分享图用「约等于」表示。
"""
from decimal import Decimal, ROUND_HALF_UP

DEFAULT_COURT_PRICE_CENTS = 4000  # ¥40 / 片 / 小时
DEFAULT_BALL_PRICE_CENTS = 500    # ¥5 / 个
DEFAULT_SLOT_MINUTES = 120        # 2 小时
COURT_PRICE_UNIT_MINUTES = 60     # 场地单价按每小时计


def round_half_up_div(num: int, den: int) -> int:
    """非负整数四舍五入除法（0.5 进位）。

    用 Decimal 而不是 `(2*num + den) // (2*den)`：后者在 num*2 很大时虽然 Python
    不会溢出，但换成别的语言容易踩坑，这里直接写清楚意图。
    """
    if den <= 0:
        raise ValueError("den must be positive")
    return int((Decimal(num) / Decimal(den)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def calc_court_fee_cents(court_count: int, court_price_cents: int, slot_minutes: int) -> int:
    """场地费 = 片数 × 每片费用；每片费用 = 每小时单价 × (时长分钟 / 60)，到分取整。"""
    if court_count <= 0 or court_price_cents <= 0:
        return 0
    minutes = max(0, int(slot_minutes or DEFAULT_SLOT_MINUTES))
    per_court = round_half_up_div(court_price_cents * minutes, COURT_PRICE_UNIT_MINUTES)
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
    # 人均向下取整到分：所有人同价，合计可能比总额少几分钱（不再把尾差塞给房主）
    per = total // n
    amounts = {uid: per for uid in ids}
    host_amount = None
    if creator_id is not None and creator_id in amounts:
        host_amount = per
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
