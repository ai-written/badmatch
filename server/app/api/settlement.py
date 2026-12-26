"""赛事费用结算接口。

- `POST /api/tournaments/{id}/settlement`：结束后填写 / 修改费用（房主、管理员、超管）。
- 结算数据也随赛事详情（`GET /api/tournaments/{id}` 的 `settlement` 字段）返回，
  前端不用多打一次请求；`apply_settlement` 同时被「提前结束赛事」接口复用
  （结束确认弹窗里顺手填球数时，结束与结算在同一个事务里完成）。

顺序约束与全仓一致：**先 commit，再广播，最后写审计**（审计失败会抛异常，
写在广播前会让手机端提交后立刻切页的请求取消把广播一起跳过）。
"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.core.audit import audit, get_client_ip
from app.core.database import get_db
from app.core.security import require_user
from app.core.settlement import calc_settlement, fmt_cents, DEFAULT_SLOT_MINUTES
from app.core.websocket import manager
from app.models.round import Notification
from app.models.tournament import (
    Court, PlayerStats, TimeSlot, Tournament, TournamentSettlement, TournamentStatus,
)
from app.models.user import User
from app.schemas.settlement import SettlementIn, SettlementOut

router = APIRouter(prefix="/api/tournaments/{tournament_id}", tags=["settlement"])


async def slot_minutes_for(db: AsyncSession, tournament_id: int) -> int:
    """一片场地的时间段总分钟数（多片场地取最大值；没登记时间段的老赛事按 2 小时）。

    创建页里所有场地共用同一个时间段（一片一条），这里按场地分组求和，
    兼容「一片场地拆成多段（19:00~20:00 + 20:00~21:00）」的写法。
    """
    rows = await db.execute(
        select(TimeSlot)
        .join(Court, Court.id == TimeSlot.court_id)
        .where(Court.tournament_id == tournament_id)
    )
    per_court: dict[int, int] = {}
    for s in rows.scalars().all():
        start = s.start_time.hour * 60 + s.start_time.minute
        end = s.end_time.hour * 60 + s.end_time.minute
        per_court[s.court_id] = per_court.get(s.court_id, 0) + max(0, end - start)
    if not per_court:
        return DEFAULT_SLOT_MINUTES
    return max(per_court.values()) or DEFAULT_SLOT_MINUTES


async def roster_for(db: AsyncSession, tournament_id: int) -> list[tuple[int, str]]:
    """开赛名单 = player_stats 全部行（含赛中退赛 is_active=False），按入列顺序。

    房主不参赛就没有这一行，自然不摊；报名期取消报名的人从来没进过名单，也不算。
    """
    rows = await db.execute(
        select(PlayerStats.user_id, User.username)
        .join(User, User.id == PlayerStats.user_id)
        .where(PlayerStats.tournament_id == tournament_id)
        .order_by(PlayerStats.id)
    )
    return [(uid, username or f"用户{uid}") for uid, username in rows.all()]


async def apply_settlement(
    db: AsyncSession,
    tournament: Tournament,
    *,
    ball_count: int,
    court_count: int | None = None,
    court_price_cents: int | None = None,
    ball_price_cents: int | None = None,
    extra_fees: list[dict] | None = None,
) -> tuple[TournamentSettlement, bool]:
    """计算并写入（或更新）结算快照 + 给每个参与人写站内消息。

    只 add/flush，不 commit（调用方决定事务边界：提前结束时要和 status 一起提交）。
    返回 (结算对象, 是否是「更新」而不是首次填写)。
    """
    if court_price_cents is None:
        court_price_cents = tournament.court_price_cents
    if ball_price_cents is None:
        ball_price_cents = tournament.ball_price_cents
    if court_count is None:
        court_count = (await db.execute(
            select(func.count(Court.id)).where(Court.tournament_id == tournament.id)
        )).scalar() or 1

    slot_minutes = await slot_minutes_for(db, tournament.id)
    roster = await roster_for(db, tournament.id)
    if not roster:
        raise HTTPException(status_code=400, detail="该赛事没有参赛名单，无法计算费用")
    ids = [uid for uid, _ in roster]
    calc = calc_settlement(
        court_count=court_count,
        court_price_cents=court_price_cents,
        slot_minutes=slot_minutes,
        ball_count=ball_count,
        ball_price_cents=ball_price_cents,
        participant_ids=ids,
        creator_id=tournament.creator_id,
        extra_fees=extra_fees,
    )
    participants = [
        {"user_id": uid, "username": username, "amount_cents": calc["amounts"][uid]}
        for uid, username in roster
    ]

    existing = (await db.execute(
        select(TournamentSettlement).where(
            TournamentSettlement.tournament_id == tournament.id
        )
    )).scalar_one_or_none()
    updated = existing is not None
    now = datetime.now()
    s = existing or TournamentSettlement(tournament_id=tournament.id, created_at=now)
    s.court_count = court_count
    s.court_price_cents = court_price_cents
    s.slot_minutes = slot_minutes
    s.ball_count = ball_count
    s.ball_price_cents = ball_price_cents
    s.extra_fees = calc["extra_fees"]
    s.court_fee_cents = calc["court_fee_cents"]
    s.ball_fee_cents = calc["ball_fee_cents"]
    s.total_cents = calc["total_cents"]
    s.per_person_cents = calc["per_person_cents"]
    s.host_amount_cents = calc["host_amount_cents"]
    s.participant_count = calc["participant_count"]
    s.participants = participants
    s.updated_at = now
    if not updated:
        db.add(s)

    # 站内消息：每个参与人一条，写清他自己应付多少（房主那份可能差几分钱）
    prefix = "【费用已更新】" if updated else ""
    extra_text = (
        f" + 额外 {fmt_cents(calc['extra_fee_cents'])}"
        if calc["extra_fee_cents"] else ""
    )
    base = (
        f"{prefix}赛事「{tournament.title}」费用已结算："
        f"总费用 {fmt_cents(calc['total_cents'])}"
        f"（场地 {fmt_cents(calc['court_fee_cents'])} + 球 {fmt_cents(calc['ball_fee_cents'])}{extra_text}），"
        f"{calc['participant_count']} 人平摊，"
    )
    for p in participants:
        db.add(Notification(
            user_id=p["user_id"],
            tournament_id=tournament.id,
            type="cost_settled",
            message=f"{base}你应付 {fmt_cents(p['amount_cents'])}。",
        ))
    await db.flush()
    return s, updated


def settlement_out(s: TournamentSettlement) -> SettlementOut:
    extras = s.extra_fees or []
    extra_fee_cents = sum(max(0, int(f.get("amount_cents") or 0)) for f in extras)
    return SettlementOut(
        court_count=s.court_count,
        court_price_cents=s.court_price_cents,
        slot_minutes=s.slot_minutes,
        ball_count=s.ball_count,
        ball_price_cents=s.ball_price_cents,
        court_fee_cents=s.court_fee_cents,
        ball_fee_cents=s.ball_fee_cents,
        extra_fees=extras,
        extra_fee_cents=extra_fee_cents,
        total_cents=s.total_cents,
        per_person_cents=s.per_person_cents,
        host_amount_cents=s.host_amount_cents,
        participant_count=s.participant_count,
        participants=s.participants or [],
        created_at=s.created_at.isoformat() if s.created_at else "",
        updated_at=s.updated_at.isoformat() if s.updated_at else "",
    )


def settlement_broadcast(s: TournamentSettlement, updated: bool) -> dict:
    return {
        "type": "cost_settled",
        "total_cents": s.total_cents,
        "extra_fee_cents": sum(max(0, int(f.get("amount_cents") or 0)) for f in (s.extra_fees or [])),
        "per_person_cents": s.per_person_cents,
        "participant_count": s.participant_count,
        "updated": updated,
    }


@router.post("/settlement", response_model=SettlementOut)
async def upsert_settlement(
    tournament_id: int,
    data: SettlementIn,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    # 行锁与 end_tournament / 记分路径同序（先锁赛事行），避免与结束赛事并发写出两份结算
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        .options(lazyload("*")).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if tournament.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有赛事创建者、管理员或超级管理员可以填写费用")
    if tournament.status != TournamentStatus.FINISHED:
        raise HTTPException(status_code=400, detail="赛事结束后才能填写费用")

    s, updated = await apply_settlement(
        db, tournament,
        ball_count=data.ball_count,
        court_count=data.court_count,
        court_price_cents=data.court_price_cents,
        ball_price_cents=data.ball_price_cents,
        extra_fees=[f.model_dump() for f in data.extra_fees],
    )
    if not updated or s.created_by_id is None:
        s.created_by_id = user.id
    out = settlement_out(s)
    # 先提交再广播（订阅者收到后会回查赛事详情，事务没提交会读到旧的 null）
    await db.commit()
    await manager.broadcast(tournament_id, settlement_broadcast(s, updated))
    await audit(
        user=user, action="tournament_settlement", target_type="tournament",
        target_id=tournament.id,
        detail={
            "updated": updated,
            "court_count": s.court_count,
            "court_price_cents": s.court_price_cents,
            "ball_count": s.ball_count,
            "ball_price_cents": s.ball_price_cents,
            "extra_fees": s.extra_fees or [],
            "extra_fee_cents": sum(max(0, int(f.get("amount_cents") or 0)) for f in (s.extra_fees or [])),
            "total_cents": s.total_cents,
            "per_person_cents": s.per_person_cents,
            "participant_count": s.participant_count,
        },
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return out
