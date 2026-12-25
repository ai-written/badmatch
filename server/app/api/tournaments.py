from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from collections.abc import Iterable
from datetime import date as date_cls, datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload, aliased
from sqlalchemy import select, func, delete, or_
from app.core.database import get_db
from app.core.security import require_user, _auth_user_loads
from app.core.audit import audit, get_client_ip
from app.models.user import User
from app.models.round import Match, MatchStatus, Notification
from app.models.tournament import (
    Tournament, TournamentStatus, Registration, PlayerStats, Court, TimeSlot,
    TournamentSettlement,
)
from app.core.settlement import DEFAULT_COURT_PRICE_CENTS, DEFAULT_BALL_PRICE_CENTS
from app.api.settlement import settlement_out
from app.core.websocket import manager
from app.core.mailer import send_tournament_invite
from app.engine.scheduler import (
    fairness_step, nearest_valid_total, PLAYERS_PER_COURT, courts_allowed,
    mixed_doubles_counts_ok, max_total_matches,
)

# 一个赛事最多支持几片场地同时开打（排程引擎里 2 片场地是全枚举最优解，
# 3 片走轮内贪心；再多就需要重做分组算法，先卡在 3）
MAX_COURTS = 3
from app.core.config import get_settings
from app.schemas.tournament import (
    TournamentCreate, TournamentUpdate, TournamentBrief, TournamentListOut, TournamentDetail,
    RegistrationOut, CourtOut, TimeSlotOut, CancellationOut, CourtCreate,
)

router = APIRouter(prefix="/api/tournaments", tags=["tournaments"])

_brief_loads_cache: tuple | None = None


def _brief_loads() -> tuple:
    """「只要赛事本身」的加载选项。

    Tournament 上的关联都是 lazy="selectin"，默认会把 registrations / courts /
    rounds / matches / player_stats 全部查回来（matches 下还有二级 selectin：
    round_pairings、pairing_a/b、time_slots），而这些接口只用赛事自身的字段，
    报名数和场地由各自的批量查询给出。
    实测 3 个赛事的列表：不做处理会执行 14 条 SQL（其中 10 条在拉整张
    matches / round_pairings / player_stats / time_slots 表），加上后降到 4 条。

    注意必须在调用时构建，不能写成模块级常量：noload() 会立即触发
    mapper 配置，而 import 阶段各模型尚未全部注册（User 的关系里引用了
    Match），会直接抛 InvalidRequestError 让整个模块导入失败。
    """
    global _brief_loads_cache
    if _brief_loads_cache is None:
        _brief_loads_cache = (
            noload(Tournament.registrations),
            noload(Tournament.courts),
            noload(Tournament.rounds),
            noload(Tournament.matches),
            noload(Tournament.player_stats),
        )
    return _brief_loads_cache


# 访问策略：本站是邀请制的封闭群，赛事列表/详情/报名名单/战绩/比分/积分榜
# 这些读取接口全部要求登录（没有任何匿名的赛事读取接口）。
# 前端路由守卫只是把人引到登录页，真正的边界在这里——直接调接口的人绕不过去。
@router.get("", response_model=TournamentListOut)
async def list_tournaments(
    status: str | None = None,
    skip: int = 0,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
):
    skip = max(0, skip)
    limit = max(1, min(limit, 100))
    # 列表只需要赛事本身的字段（报名数与首场地由下面两条批量查询给出）。
    # 关联的懒加载配置见 _brief_loads() 的注释。
    query = select(Tournament).options(*_brief_loads())
    if status:
        query = query.where(Tournament.status == status)
    total = (await db.execute(
        select(func.count()).select_from(query.subquery())
    )).scalar() or 0
    # id 兜底排序：上下场是同一事务创建、created_at 完全相同，
    # 只按 created_at 排序时并列行的顺序会随物理位置漂移（与 matches 同一个坑）
    result = await db.execute(
        query.order_by(Tournament.created_at.desc(), Tournament.id.desc())
        .offset(skip).limit(limit)
    )
    tournaments = result.scalars().all()
    if not tournaments:
        return TournamentListOut(items=[], total=total, has_more=False)

    tournament_ids = [t.id for t in tournaments]
    # 批量报名数（1 次查询替代 N 次）
    cnt_result = await db.execute(
        select(Registration.tournament_id, func.count(Registration.id))
        .where(
            Registration.tournament_id.in_(tournament_ids),
            Registration.is_active == True,
        )
        .group_by(Registration.tournament_id)
    )
    count_map = dict(cnt_result.all())

    # 批量场地名：一次查所有场地，按 sort_order 拼成"1号场、2号场"（1 次查询替代 N 次）。
    # 只要场地名，不需要时间段。
    # 多场地赛事的列表卡片上要能看出"这局是两片场地同时开"，只显示第一个会让人以为
    # 只开了一片（场上同时在打几场完全不一样）。
    court_result = await db.execute(
        select(Court)
        .where(Court.tournament_id.in_(tournament_ids))
        .options(noload(Court.time_slots))
        .order_by(Court.tournament_id, Court.sort_order)
    )
    court_names_map: dict[int, list[str]] = {}
    for c in court_result.scalars().all():
        if c.name:
            court_names_map.setdefault(c.tournament_id, []).append(c.name)

    out = []
    for t in tournaments:
        court_names = court_names_map.get(t.id) or []
        out.append(TournamentBrief(
            id=t.id,
            title=t.title,
            location=t.location,
            start_date=t.start_date,
            end_date=t.end_date,
            max_participants=t.max_participants,
            status=t.status.value,
            total_matches=t.total_matches,
            points_to_win=t.points_to_win,
            registration_open_at=t.registration_open_at,
            schedule_mode=t.schedule_mode or "balanced",
            registered_count=count_map.get(t.id, 0),
            court_name="、".join(court_names) or None,
            created_at=t.created_at.isoformat() if t.created_at else "",
        ))
    return TournamentListOut(
        items=out,
        total=total,
        has_more=skip + len(tournaments) < total,
    )


@router.post("", response_model=TournamentDetail)
async def create_tournament(
    data: TournamentCreate,
    background_tasks: BackgroundTasks,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    t = await _create_tournament(data, user, db, background_tasks)
    # 响应在事务内构造：构造失败就整体回滚（与原先一致），不会留下"创建成功但返回 500"、
    # 让客户端重试后建出两条赛事的中间态。
    detail = await _tournament_detail(t, db)
    # 先提交再写审计（同 auth.update_profile）：审计用独立会话立即提交，
    # 写在提交前的话，业务事务一回滚就会留下一条"赛事已创建"的假日志。
    await db.commit()
    await audit(
        user=user, action="tournament_create",
        target_type="tournament", target_id=t.id,
        detail={"title": t.title, "max_participants": t.max_participants, "total_matches": t.total_matches},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return detail


@router.post("/batch")
async def create_tournaments_batch(
    data: list[TournamentCreate],
    background_tasks: BackgroundTasks,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    tournament_ids = []
    email_tasks = []
    for item in data:
        t = await _create_tournament(item, user, db, background_tasks, email_tasks=email_tasks)
        tournament_ids.append(t.id)
    sent_emails = set()
    for task in email_tasks:
        if task[0] in sent_emails:
            continue
        sent_emails.add(task[0])
        background_tasks.add_task(send_tournament_invite, *task)
    # 先提交再写审计（同上）
    await db.commit()
    await audit(
        user=user, action="tournament_create_batch",
        target_type="tournament", target_id=tournament_ids[0] if tournament_ids else None,
        detail={"count": len(tournament_ids), "ids": tournament_ids},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "tournament_ids": tournament_ids}


def _check_capacity(max_participants: int, registered: int = 0) -> None:
    """人数上下限校验（创建与修改共用）。

    `registered` 是**当前已报名人数**：编辑时下调上限不能低于它 —— 报名行是既成事实
    （is_active=True 的那些人确实报名了），把上限改到人数之下只会得到「9/8 人」这种
    自相矛盾的状态，而且这些人没有地方可去。
    """
    if max_participants < 4:
        raise HTTPException(status_code=400, detail="最大人数至少为 4")
    if max_participants < registered:
        raise HTTPException(
            status_code=400,
            detail=f"最大人数不能小于当前已报名人数（{registered} 人）",
        )


def _resolve_schedule_mode(mode: str | None, courts) -> str:
    """排赛模式落库值：只有**多场地**才有"边打边排"可言。

    默认是 balanced（完整赛程）—— 每人场次严格相等、重复更少、开赛即可看到全部赛程；
    想要"场地不空等"可以在创建/编辑时显式选 court_first（边打边排）。
    1 片场地时一律回落成 balanced：那里本来就是一条队列，"边打边排"没有任何好处，
    却会让界面看不到赛程。改成 1 片场地时也会自动回落，避免存下用不上的模式。
    """
    if (mode or "balanced") == "court_first" and len(courts or []) >= 2:
        return "court_first"
    return "balanced"


def _check_courts(courts, max_participants: int) -> None:
    """场地数与人数必须匹配：每片场地至少 `PLAYERS_PER_COURT` 人。

    为什么：多片场地意味着同一时刻要多开几场，一场双打 4 人上场，还要留 1 人在场下
    当裁判（`assign_referees` 只从场下人员里挑）。人不够就会出现「开得起来但没人执裁判」
    ——9 个人 2 片场地就是 8 人上场、只剩 1 个场下，两场里必有一场没人吹。

    在**报名阶段**（创建/编辑）就拦住：这时还能改，报错里直接给出下一步。
    开赛那一刻还有一道同样的校验（`engine_api.start_tournament`），因为实际报名人数
    要到那时才知道；赛事进行中因退赛掉到线下的，走的是"自动少开一片场地"的降级路径。
    """
    count = len(courts or [])
    if count > MAX_COURTS:
        raise HTTPException(status_code=400, detail=f"最多支持 {MAX_COURTS} 片场地")
    if not courts_allowed(max_participants, count):
        raise HTTPException(
            status_code=400,
            detail=f"{count} 片场地至少需要 {PLAYERS_PER_COURT * count} 人"
                   f"（每片场地 {PLAYERS_PER_COURT} 人：4 人上场 + 至少 1 人场下当裁判）",
        )


def _check_total_matches(total_matches: int | None, courts) -> None:
    """总场次上限按**场地数**分档：1 片 30 / 2 片 60 / 3 片 100。

    场地越多、一轮能同时开的场次越多，能打的总场次上限也越高；1 片场地沿用
    原来的 30 场。未选总场次（None = 开赛时自动算）不拦。

    创建/编辑、开赛、追加比赛、可选档位列表都走 `scheduler.max_total_matches`
    同一个来源 —— 否则会出现「界面能选、提交被拒」。
    """
    if total_matches is None:
        return
    count = len(courts or [])
    cap = max_total_matches(count)
    if total_matches > cap:
        raise HTTPException(
            status_code=400,
            detail=f"{max(1, count)} 片场地的总场次上限为 {cap} 场",
        )


def _resolve_registration_open_at(data: TournamentCreate) -> datetime | None:
    """定时开放报名：启用时必须选择未来时间；未启用则一律立即开放。

    创建与修改共用：编辑时把开关关掉就等于「现在就能报名」（写 NULL）。
    """
    registration_open_at = data.registration_open_at
    if registration_open_at is not None and registration_open_at.tzinfo is not None:
        # 统一转为本地 naive 时间，避免与 datetime.now()/TIMESTAMP 列比较或写入报错
        registration_open_at = registration_open_at.astimezone().replace(tzinfo=None)
    if data.enable_scheduled_registration:
        if registration_open_at is None:
            raise HTTPException(status_code=400, detail="启用定时报名必须选择开放时间")
        if registration_open_at <= datetime.now():
            raise HTTPException(status_code=400, detail="报名开放时间必须晚于当前时间")
        return registration_open_at
    return None


def _align_total_matches(max_participants: int, total_matches: int | None,
                         courts: int = 1) -> int | None:
    """把总场次对齐到「与人数相容」的合法值（None 原样返回 = 开赛时自动算）。

    「每人场次相同」要求 4M 能被人数整除。前端只从合法档位里选，正常不会送不合法值；
    但「改完人数立刻保存」时，blur 触发的档位重算是异步的，提交会带上前一个档位
    （典型：8 人 14 场 → 人数改成 12，提交上去还是 14）。不合法值一旦入库，开赛时
    只能临时换档，用户就会看到「共 14 场」变成别的数字。与其等开赛才对，不如在写入
    这一刻就对齐 —— 规则与前端 blur 时重算完全一致：**取离原值最近的合法档**
    （`scheduler.nearest_valid_total`，并列取大）。

    `courts` 是登记的场地数：合法档同时受它对应的上限约束（1 片 30 / 2 片 60 /
    3 片 100）。老数据 / 直接调接口送来超上限的值也会被压到该场地的最大合法档。
    """
    if total_matches is None:
        return None
    return nearest_valid_total(max_participants, total_matches,
                               max_total=max_total_matches(courts))


async def _create_tournament(
    data: TournamentCreate,
    user: User,
    db: AsyncSession,
    background_tasks: BackgroundTasks,
    email_tasks: list | None = None,
) -> Tournament:
    _check_capacity(data.max_participants)
    _check_courts(data.courts, data.max_participants)
    _check_total_matches(data.total_matches, data.courts)
    registration_open_at = _resolve_registration_open_at(data)

    preselected = list(dict.fromkeys(data.preselect_player_ids))
    if preselected:
        if user.role not in ("admin", "superadmin"):
            raise HTTPException(status_code=403, detail="只有管理员可以预选参赛人员")
        if len(preselected) > data.max_participants:
            raise HTTPException(status_code=400, detail="预选人数超过最大人数")
        users_result = await db.execute(
            select(User).where(User.id.in_(preselected)).options(*_auth_user_loads())
        )
        found_users = users_result.scalars().all()
        found_ids = {u.id for u in found_users}
        missing = [uid for uid in preselected if uid not in found_ids]
        if missing:
            raise HTTPException(status_code=400, detail="部分预选用户不存在")
        users_map = {u.id: u for u in found_users}
        # 已禁用的账号不再作为默认参赛人员：静默过滤掉。
        # 选择列表（/auth/admin/selectable-users）已经不显示他们，这里兜住
        # 「旧页面缓存 / 直接调接口」的情况；若全部被过滤，就等于没预选。
        preselected = [uid for uid in preselected if users_map[uid].is_active]

    t = Tournament(
        creator_id=user.id,
        title=data.title,
        description=data.description,
        location=data.location,
        start_date=data.start_date,
        end_date=data.end_date,
        max_participants=data.max_participants,
        total_matches=_align_total_matches(data.max_participants, data.total_matches,
                                           len(data.courts)),
        # 计划值（退赛重排的基准）与 total_matches 同源同值；之后重排只改 total_matches
        plan_total_matches=_align_total_matches(data.max_participants, data.total_matches,
                                                len(data.courts)),
        points_to_win=data.points_to_win,
        registration_open_at=registration_open_at,
        # 排赛模式：1 片场地时自动回落成 balanced（见 _resolve_schedule_mode）
        schedule_mode=_resolve_schedule_mode(data.schedule_mode, data.courts),
        # 费用单价（分）：缺省用默认值（场地 ¥40/片/2小时、球 ¥5/个）
        court_price_cents=(
            data.court_price_cents if data.court_price_cents is not None
            else DEFAULT_COURT_PRICE_CENTS
        ),
        ball_price_cents=(
            data.ball_price_cents if data.ball_price_cents is not None
            else DEFAULT_BALL_PRICE_CENTS
        ),
    )
    db.add(t)
    await db.flush()

    for c_data in data.courts:
        court = Court(tournament_id=t.id, name=c_data.name, sort_order=c_data.sort_order)
        db.add(court)
        await db.flush()
        for ts_data in c_data.time_slots:
            db.add(TimeSlot(court_id=court.id, start_time=ts_data.start_time, end_time=ts_data.end_time))

    from app.models.round import Notification

    settings = get_settings()
    start_text = data.start_date.strftime("%Y-%m-%d %H:%M")
    # 邮件里带上场地号（与赛事详情页「场地号X」同一来源：赛事的第一个/全部场地名）。
    # 场地号是创建者随手填的自由文本，可能为空 —— 空就不显示那一行，交给 mailer 判断。
    court_text = "、".join(c.name for c in data.courts if c.name) or None
    for uid in preselected:
        db.add(Registration(tournament_id=t.id, user_id=uid, is_active=True))
        db.add(Notification(
            user_id=uid,
            tournament_id=t.id,
            type="tournament_invited",
            message=f"您已被预选加入赛事「{data.title}」",
        ))
        target_user = users_map.get(uid)
        if target_user and target_user.email:
            invite_url = f"{settings.FRONTEND_URL}/tournament/{t.id}"
            task_args = (
                target_user.email,
                user.username,
                data.title,
                start_text,
                data.location,
                invite_url,
                court_text,
            )
            if email_tasks is None:
                background_tasks.add_task(send_tournament_invite, *task_args)
            else:
                email_tasks.append(task_args)

    await db.flush()
    return t


def default_title_for(d: date_cls, existing: Iterable[str] = ()) -> str:
    """默认赛事名称：`10月16日养生局`（跟着创建页选中的日期走）。

    老格式是「十月第N次养生局」：按月累计计数，同一天排两场时反而看不出是哪天，
    跨月/跨年后序号还会继续涨。改为直接写日期。

    同一天排不止一场是常事（上午场 + 下午场、临时再加一场），默认名撞车时加序号，
    否则列表里两行一模一样、报名海报也分不清是哪一场。只影响「默认建议」这一层：
    用户在表单里改过名字就不会被覆盖（前端只在没动过时回填）。
    """
    base = f"{d.month}月{d.day}日养生局"
    used = set(existing)
    if base not in used:
        return base
    n = 2
    while f"{base}（{n}）" in used:
        n += 1
    return f"{base}（{n}）"


@router.get("/default-title")
async def default_title(
    date: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
):
    d = date_cls.today()
    if date:
        try:
            d = date_cls.fromisoformat(date)
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式不正确") from None

    # 候选名要同时卡住「日期」和「名字前缀」，光看名字会跨年串味：
    # 「10月16日养生局」里没有年份，去年那场同名赛事会被算成"已占用"，
    # 于是今年 10/16 的默认名直接变成（2）、明年（3）——正是老格式那个越涨越大的毛病。
    # 标题里的日期就是表单里选的开始日期（start_date），所以用它来限定同一天。
    base = f"{d.month}月{d.day}日养生局"
    result = await db.execute(
        select(Tournament.title).where(
            Tournament.title.like(f"{base}%"),
            func.date(Tournament.start_date) == d,
        )
    )
    return {"title": default_title_for(d, result.scalars().all())}


@router.get("/{tournament_id}", response_model=TournamentDetail)
async def get_tournament(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
):
    result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads())
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    return await _tournament_detail(t, db, user)


def assert_can_delete(t: Tournament, user: User) -> None:
    """删除赛事的权限判定（抽成纯函数，便于不起库就单测）。

    - 创建者、管理员、超级管理员都可以删
    - 但默认**只有报名中（open）的赛事**能删：已开赛/已结束的赛事连同全部轮次、
      比赛、战绩都会被级联删掉，误删代价太大（与「赛事结束 = 完全只读」一致）
    - **超级管理员是例外**：可以删除任意状态的赛事 —— 建错的局、脏数据总得有人能
      收尾，这是唯一能跨状态删的角色（前端 `canDelete` 与这里保持同一套规则）
    """
    if t.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有创建者可以删除")
    if t.status != TournamentStatus.OPEN and user.role != "superadmin":
        raise HTTPException(status_code=400, detail="只能删除报名中的赛事（超级管理员可删除任意状态的赛事）")


@router.delete("/{tournament_id}")
async def delete_tournament(
    tournament_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads())
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    assert_can_delete(t, user)

    # delete related courts and time slots
    # delete match supports, matches, pairings, rounds
    # （Match / MatchStatus 现在在文件顶部导入，这里只补其余几个）
    from app.models.round import Round, RoundPairing, MatchSupport, Notification
    matches = await db.execute(select(Match.id).where(Match.tournament_id == tournament_id))
    for (mid,) in matches.all():
        await db.execute(delete(MatchSupport).where(MatchSupport.match_id == mid))
    rounds = await db.execute(select(Round.id).where(Round.tournament_id == tournament_id))
    for (rid,) in rounds.all():
        await db.execute(delete(Match).where(Match.round_id == rid))
        await db.execute(delete(RoundPairing).where(RoundPairing.round_id == rid))
        await db.execute(delete(Round).where(Round.id == rid))
    # delete player stats and notifications
    await db.execute(delete(PlayerStats).where(PlayerStats.tournament_id == tournament_id))
    await db.execute(delete(Notification).where(Notification.tournament_id == tournament_id))
    # 费用结算快照（有外键指向 tournaments，不先删会挡住删除）
    await db.execute(delete(TournamentSettlement).where(
        TournamentSettlement.tournament_id == tournament_id
    ))
    from app.models.tournament import Court, TimeSlot
    courts = await db.execute(select(Court).where(Court.tournament_id == tournament_id))
    for court in courts.scalars().all():
        await db.execute(delete(TimeSlot).where(TimeSlot.court_id == court.id))
        await db.delete(court)
    # delete registrations  
    await db.execute(delete(Registration).where(Registration.tournament_id == tournament_id))

    # 快照在 delete **之前**取（同 auth.delete_user）：删完再读列属性虽然现在也能用，
    # 但只要哪天给这个 select 加了 load_only/defer 就会变成"对已删除对象取属性"
    deleted_id, deleted_title, deleted_status = t.id, t.title, t.status.value
    await db.delete(t)
    await db.flush()
    # 先提交再写审计（同上）
    await db.commit()
    await audit(
        user=user, action="tournament_delete",
        target_type="tournament", target_id=deleted_id,
        detail={"title": deleted_title, "status": deleted_status},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True}


def assert_can_edit(t: Tournament, user: User) -> None:
    """修改赛事的权限与状态判定（抽成纯函数，便于不起库就单测）。

    - 角色与删除一致：创建者、管理员、超级管理员
    - 但**状态只限报名中（open）**，超级管理员也不例外 —— 这是与删除唯一的不同：
      已开赛的赛事赛程已经排好，已结束的赛事比分与战绩都已产生，此时改名称/人数/时间
      没有任何意义，能改的只有赛程本身（走「重排赛程 / 追加比赛」）。超管真要改，
      删掉重建即可；留一个「赛中也能改人数」的口子，只会让人误以为赛程会跟着变
      （实际不会：赛程是开赛那一刻按当时的人数排好的）。
    """
    if t.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有创建者可以修改赛事")
    if t.status != TournamentStatus.OPEN:
        raise HTTPException(status_code=400, detail="只能修改报名中的赛事")


async def _replace_courts(
    tournament_id: int, courts: list[CourtCreate], db: AsyncSession
) -> None:
    """整体替换赛事的场地与时间段（编辑赛事用）。

    只在**报名中**调用：此时还没排赛程，matches 表里没有这场赛事的行、也就没有
    court_id / time_slot_id 引用，删掉重建不会留下悬挂外键（调用方还会再防一层）。
    """
    old_courts = await db.execute(select(Court).where(Court.tournament_id == tournament_id))
    for old in old_courts.scalars().all():
        await db.execute(delete(TimeSlot).where(TimeSlot.court_id == old.id))
        await db.delete(old)
    await db.flush()
    for c_data in courts:
        court = Court(tournament_id=tournament_id, name=c_data.name, sort_order=c_data.sort_order)
        db.add(court)
        await db.flush()
        for ts_data in c_data.time_slots:
            db.add(TimeSlot(court_id=court.id, start_time=ts_data.start_time, end_time=ts_data.end_time))
    await db.flush()


@router.put("/{tournament_id}", response_model=TournamentDetail)
async def update_tournament(
    tournament_id: int,
    data: TournamentUpdate,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """修改**报名中**的赛事（已开赛 / 已结束一律只读，见 `assert_can_edit`）。

    字段与创建完全一致（前端复用同一个表单页），只多两条约束：
    - 最大人数不能小于**当前已报名人数**（`_check_capacity`）；
    - 场地号/时间段整体替换（`_replace_courts`）。

    `preselect_player_ids` 在编辑路径上**刻意忽略**：预选名单只在创建时生效
    （那时人还没报名，预选等于替他们报名并发邀请邮件）。编辑页也不提供这个入口，
    静默忽略比直接 400 更稳妥 —— 万一有客户端把整个创建表单原样 PUT 回来，
    不该因为一个用不到的字段被拒绝。
    """
    # 行锁与 register / cancel_register / start 是同一把：报名流程是「先锁赛事行、
    # 再数人数、再插报名」，这里也锁着数，才不会出现「第 6 人正在报名 vs 同时把上限
    # 改成 5」这种交叉提交（两边各自读到的都是旧数据，最终落成 6/5）。
    result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads()).with_for_update()
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    assert_can_edit(t, user)

    cnt_result = await db.execute(
        select(func.count(Registration.id)).where(
            Registration.tournament_id == tournament_id, Registration.is_active == True
        )
    )
    registered = cnt_result.scalar() or 0
    _check_capacity(data.max_participants, registered)
    _check_courts(data.courts, data.max_participants)
    _check_total_matches(data.total_matches, data.courts)

    registration_open_at = _resolve_registration_open_at(data)

    # 防御：报名中理论上不可能已有比赛（赛程是开赛那一刻才排的）。但真遇到脏数据时，
    # 下面删场地会被 matches.court_id 的外键挡住打成 500；明确拒绝比 500 好排查。
    match_cnt = (await db.execute(
        select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
    )).scalar() or 0
    if match_cnt:
        raise HTTPException(status_code=400, detail="该赛事已有赛程，无法修改")

    # 改之前的快照：审计里只记「真变了」的字段，否则每次保存都是十几行噪音，
    # 事后根本看不出这次到底动了什么
    before = {
        "title": t.title,
        "description": t.description,
        "location": t.location,
        "start_date": t.start_date,
        "end_date": t.end_date,
        "max_participants": t.max_participants,
        "total_matches": t.total_matches,
        "points_to_win": t.points_to_win,
        "registration_open_at": t.registration_open_at,
        "court_price_cents": t.court_price_cents,
        "ball_price_cents": t.ball_price_cents,
    }

    t.title = data.title
    t.description = data.description
    t.location = data.location
    t.start_date = data.start_date
    t.end_date = data.end_date
    t.max_participants = data.max_participants
    t.total_matches = _align_total_matches(data.max_participants, data.total_matches,
                                           len(data.courts))
    # 报名阶段的编辑就是改计划：计划总场次跟着走（进行中的赛事不允许改，见上面的守卫）
    t.plan_total_matches = _align_total_matches(data.max_participants, data.total_matches,
                                                len(data.courts))
    t.points_to_win = data.points_to_win
    t.registration_open_at = registration_open_at
    # 排赛模式：报名中可改，开赛后锁定（上面 assert_can_edit 只允许 open 状态）
    t.schedule_mode = _resolve_schedule_mode(data.schedule_mode, data.courts)
    # 费用单价：传了就改，没传（None）保持原值 —— 老客户端 PUT 整个表单不会把单价冲回默认
    if data.court_price_cents is not None:
        t.court_price_cents = data.court_price_cents
    if data.ball_price_cents is not None:
        t.ball_price_cents = data.ball_price_cents
    await _replace_courts(t.id, data.courts, db)

    def _jsonable(v):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v

    after = {k: getattr(t, k) for k in before}
    changes = {
        k: [_jsonable(before[k]), _jsonable(after[k])]
        for k in before
        if before[k] != after[k]
    }

    # 响应在事务内构造（同创建）：序列化失败就整体回滚，不会出现「改成功但返回 500」
    detail = await _tournament_detail(t, db, user)
    # 先提交再广播再审计：审计遇到请求取消会向上抛，写在广播前会让别人的界面停在旧数据
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "tournament_updated"})
    await audit(
        user=user, action="tournament_update",
        target_type="tournament", target_id=t.id,
        detail={"title": t.title, "registered": registered, "changes": changes},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return detail


@router.post("/{tournament_id}/register")
async def register(
    tournament_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads()).with_for_update()
    )
    t = result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if t.status != TournamentStatus.OPEN:
        raise HTTPException(status_code=400, detail="报名已截止")
    if t.registration_open_at and datetime.now() < t.registration_open_at:
        raise HTTPException(status_code=400, detail="报名尚未开始")

    exist = await db.execute(
        select(Registration).where(
            Registration.tournament_id == tournament_id,
            Registration.user_id == user.id,
        )
    )
    reg = exist.scalar_one_or_none()
    if reg and reg.is_active:
        raise HTTPException(status_code=400, detail="已报名")

    # 容量校验必须放在「重新激活」之前：
    # 原先重新激活分支直接 return，容量检查永远走不到，
    # 于是「报名 → 取消 → 别人报满 → 自己再报名」就能突破人数上限。
    cnt_result = await db.execute(
        select(func.count(Registration.id)).where(
            Registration.tournament_id == tournament_id, Registration.is_active == True
        )
    )
    cnt = cnt_result.scalar() or 0
    if cnt >= t.max_participants:
        raise HTTPException(status_code=400, detail="报名人数已满")

    if reg:
        # 曾取消过的记录重新激活，不新增行（有 (tournament_id, user_id) 唯一约束）
        reg.is_active = True
        # 又回来了就不算「取消记录」，清掉取消时间（否则记录页会留着一条已失效的取消）
        reg.cancelled_at = None
        # 「谁取消的」一并清掉：不然下次万一被别人代取消，这里会先留下上一次的操作者痕迹
        reg.cancelled_by_id = None
        # created_at 当作「这一次报名的时间」：重新报名要刷新，否则名单里会显示几天前
        # 的旧时间、排序也停在第一次报名的位置，与「按报名时间排」的语义相反
        reg.created_at = func.now()
    else:
        db.add(Registration(tournament_id=tournament_id, user_id=user.id))

    # 先提交再广播再审计：审计对请求取消是向上抛的，写在广播前会让广播被跳过；
    # 写在提交前则业务回滚时会留下"已报名"的假日志
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "registration_updated"})
    await audit(user=user, action="registration", target_type="tournament", target_id=t.id, ip=get_client_ip(request))
    return {"ok": True}


async def _deactivate_registration(db: AsyncSession, t: Tournament, target_user_id: int,
                                   by_id: int) -> Registration:
    """把某人的报名标记为失效（不删行、记取消时间与操作者）。没报名/已失效 → 400。

    `by_id` = 实际操作者：本人取消时就是他自己；房主/管理员代操作时是那个人 ——
    「取消/退赛记录」据此显示"由房主 X 代取消"。
    """
    result = await db.execute(
        select(Registration).where(
            Registration.tournament_id == t.id,
            Registration.user_id == target_user_id,
        )
    )
    reg = result.scalar_one_or_none()
    if not reg or not reg.is_active:
        raise HTTPException(status_code=400, detail="未报名")
    reg.is_active = False
    # 时间交给数据库生成（now()），与 created_at 的 server_default=func.now() 同一时区口径
    reg.cancelled_at = func.now()
    reg.cancelled_by_id = by_id
    return reg


@router.post("/{tournament_id}/cancel-register")
async def cancel_register(
    tournament_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    t_result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads()).with_for_update()
    )
    t = t_result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    # 只有报名中的赛事能取消报名。开赛后应走 withdraw（它会同时失效 PlayerStats），
    # 否则会出现「Registration 已失效但 PlayerStats 仍有效」的矛盾状态：
    # 该选手还在打，报名人数与报名列表却少了他。
    if t.status != TournamentStatus.OPEN:
        raise HTTPException(status_code=400, detail="报名已截止，无法取消报名")
    await _deactivate_registration(db, t, user.id, by_id=user.id)
    # 先提交再广播再审计（同上）
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "registration_updated"})
    await audit(user=user, action="cancel_registration", target_type="tournament", target_id=t.id,
                detail={"target_user_id": user.id, "by": "self"},
                ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
    return {"ok": True, "message": "已取消报名"}


@router.post("/{tournament_id}/cancel-registration/{user_id}")
async def cancel_registration_for_other(
    tournament_id: int,
    user_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """房主 / 管理员 / 超管把**别人**从报名名单里移出（等价于他自己点「取消报名」）。

    为什么需要：报名期"有人说来不了"很常见，而他本人未必会在手机上点取消 ——
    房主原先没有任何办法把人移出名单：名额被占着、后面的球友报不进来，只能催他本人，
    或者动用「禁用账号」那种重手段（还不立即生效，要等到开赛那一刻才自动取消报名）。

    边界与 cancel-register 完全一致，只多了一层"代人操作"的权限判断：
    - 仅**报名中**可用；开赛后必须走 withdraw（它会同时失效 PlayerStats），
      否则会出现「报名已失效、人却还在打」的名单错位；
    - 只标记失效、不删行，记 cancelled_at，在「取消/退赛记录」里查得到（审计记了谁代的）；
    - **不能代取消房主自己**：房主要走的话自己点「取消报名」；被别人从名单里移掉
      只会让页面上的「房主」徽标凭空消失，赛事看起来没人管；
    - 权限与"编辑赛事"同一口径：赛事创建者、管理员、超级管理员。
    """
    t_result = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(*_brief_loads()).with_for_update()
    )
    t = t_result.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if t.status != TournamentStatus.OPEN:
        raise HTTPException(status_code=400, detail="报名已截止，开赛后请用「退赛」")
    is_self = user_id == user.id
    is_host = t.creator_id == user.id
    is_admin = user.role in ("admin", "superadmin")
    if not (is_self or is_host or is_admin):
        raise HTTPException(status_code=403, detail="只有房主、管理员或超级管理员可以移出报名者")
    if t.creator_id == user_id and not is_self:
        raise HTTPException(status_code=400, detail="不能把房主移出报名名单，房主请自行取消报名")

    await _deactivate_registration(db, t, user_id, by_id=user.id)

    if not is_self:
        # 被移出的人得知道发生了什么（他可能正在路上/刚跟人说好要来）
        db.add(Notification(
            user_id=user_id,
            tournament_id=t.id,
            type="registration_removed",
            message=f"你已被{'房主' if is_host else '管理员'}移出「{t.title}」的报名名单。",
        ))

    # 先提交再广播再审计（同 cancel_register）
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "registration_updated"})
    await audit(user=user, action="cancel_registration", target_type="tournament", target_id=t.id,
                detail={"target_user_id": user_id,
                        "by": "self" if is_self else ("host" if is_host else "admin")},
                ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
    return {"ok": True, "message": "已移出报名名单" if not is_self else "已取消报名"}


@router.get("/{tournament_id}/registrations", response_model=list[RegistrationOut])
async def list_registrations(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
):
    from app.models.user import User as UserModel
    result = await db.execute(
        select(Registration, UserModel.username, UserModel.avatar, UserModel.is_active)
        .join(UserModel, Registration.user_id == UserModel.id)
        .where(Registration.tournament_id == tournament_id, Registration.is_active == True)
        # 按报名时间排序：不写 ORDER BY 时返回顺序由执行计划决定，而这两张表都很小、
        # PG 常走 hash join，输出顺序跟插入顺序和报名时间都不一致；前端又是直接渲染
        # 这个数组，于是「已报名」名单看起来是乱的。
        # id 作为同一次批量报名的次序兜底（同一事务里 now() 取值相同）。
        .order_by(Registration.created_at, Registration.id)
    )
    rows = result.all()
    return [
        RegistrationOut(
            id=row[0].id,
            user_id=row[0].user_id,
            username=row[1],
            avatar=row[2],
            created_at=row[0].created_at.isoformat() if row[0].created_at else "",
            # 账号是否已禁用：转让房主等"选择某人"的场景要把他排除掉
            user_is_active=row[3],
        )
        for row in rows
    ]


@router.get("/{tournament_id}/cancellations", response_model=list[CancellationOut])
async def list_cancellations(
    tournament_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_user),
):
    """谁取消过报名 / 谁开赛后退出。

    两条路径都会把 Registration.is_active 置 False（报名阶段取消 + 赛中退赛），
    所以这里用「有没有失效的 PlayerStats」区分：有 = 赛中退赛（开赛后才会建
    PlayerStats），没有 = 报名阶段取消（含 cancelled_at 为空的老数据）。
    可见性与报名名单一致（登录用户都能看）——名单本身对登录用户就是公开的，
    单独给取消记录加限制反而会造成「看得见名单、看不见谁退出」的怪状态。
    """
    from app.models.user import User as UserModel
    from app.models.tournament import PlayerStats as PlayerStatsModel
    # 与 /rounds 一致：赛事不存在给 404，否则前端会把「赛事已删除」显示成「暂无记录」
    exists = await db.execute(
        select(Tournament.id, Tournament.creator_id).where(Tournament.id == tournament_id)
    )
    found = exists.first()
    if found is None:
        raise HTTPException(status_code=404, detail="赛事不存在")
    creator_id = found[1]
    # 取消/退赛的"操作者"：本人自取消时就是他自己；房主/管理员代操作时是那个人
    # （registrations.cancelled_by_id，与审计里的 by 同一份语义）。
    Operator = aliased(UserModel)
    result = await db.execute(
        select(
            Registration, UserModel.username, UserModel.avatar, PlayerStatsModel.is_active,
            Operator.username, Operator.role,
        )
        .join(UserModel, Registration.user_id == UserModel.id)
        .outerjoin(Operator, Registration.cancelled_by_id == Operator.id)
        .outerjoin(
            PlayerStatsModel,
            (PlayerStatsModel.tournament_id == Registration.tournament_id)
            & (PlayerStatsModel.user_id == Registration.user_id),
        )
        .where(Registration.tournament_id == tournament_id, Registration.is_active == False)
        # 老数据的 cancelled_at 为 NULL，排到最后但不要丢掉
        .order_by(Registration.cancelled_at.desc().nulls_last(), Registration.id.desc())
    )
    rows = result.all()

    def _by_role(by_id, by_role, target_user_id) -> str | None:
        """代操作的语义（与审计 detail.by 一致）：self / host / admin / other。
        老数据没有这一列 → None（前端不显示代言，按本人处理）。"""
        if by_id is None:
            return None
        if by_id == target_user_id:
            return "self"
        if by_id == creator_id:
            return "host"
        if by_role in ("admin", "superadmin"):
            return "admin"
        return "other"

    return [
        CancellationOut(
            user_id=row[0].user_id,
            username=row[1],
            avatar=row[2],
            cancelled_at=row[0].cancelled_at.isoformat() if row[0].cancelled_at else None,
            kind="withdraw" if row[3] is False else "cancel",
            cancelled_by_id=row[0].cancelled_by_id,
            cancelled_by_username=row[4],
            cancelled_by=_by_role(row[0].cancelled_by_id, row[5], row[0].user_id),
        )
        for row in rows
    ]


async def _tournament_detail(t: Tournament, db: AsyncSession, user: User | None = None) -> TournamentDetail:
    cnt_result = await db.execute(
        select(func.count(Registration.id)).where(
            Registration.tournament_id == t.id, Registration.is_active == True
        )
    )
    registered_count = cnt_result.scalar() or 0

    # 报名者的性别分布：详情页据此决定点「开始比赛」时**要不要弹混双选择框**。
    # 口径与开赛时一致（有效报名 + 账号未被禁用 —— 开赛那一刻会把被禁用的报名自动取消），
    # 判定交给排程器的 mixed_doubles_counts_ok，免得前端/后端各数一套。
    gender_rows = await db.execute(
        select(User.gender)
        .join(Registration, Registration.user_id == User.id)
        .where(
            Registration.tournament_id == t.id,
            Registration.is_active == True,
            User.is_active == True,
        )
    )
    genders = [g for (g,) in gender_rows.all()]
    male_count = sum(1 for g in genders if g == "M")
    female_count = sum(1 for g in genders if g == "F")
    mixed_available = mixed_doubles_counts_ok(male_count, female_count, len(genders))

    cancelled_result = await db.execute(
        select(func.count(Registration.id)).where(
            Registration.tournament_id == t.id, Registration.is_active == False
        )
    )
    cancelled_count = cancelled_result.scalar() or 0

    # 还没裁判的场次数（未打完 + 没有在任裁判）：详情页据此决定要不要显示「一次性分配裁判」。
    # 与 /auto-assign-referees 判「这场需不需要裁判」的条件完全一致
    # （无 referee_id，或已卸任 referee_released_at 非空）。
    pending_referee_result = await db.execute(
        select(func.count(Match.id)).where(
            Match.tournament_id == t.id,
            Match.status != MatchStatus.FINISHED,
            or_(Match.referee_id.is_(None), Match.referee_released_at.is_not(None)),
        )
    )
    pending_referee_count = pending_referee_result.scalar() or 0

    # 已经开打的场次数（在打 + 已打完）：详情页据此决定要不要显示「重排赛程」。
    # 重排会把"未打完"的场次整批删掉重排，一旦有人在打/打过，这么做就是毁掉进行中的
    # 比分与历史，所以只允许在**一场都没开打**时用（接口那边也会再拦一次，这里的字段
    # 只负责别给出一个点了必被拒的按钮）。
    started_match_result = await db.execute(
        select(func.count(Match.id)).where(
            Match.tournament_id == t.id,
            Match.status != MatchStatus.PENDING,
        )
    )
    started_match_count = started_match_result.scalar() or 0

    courts_result = await db.execute(
        select(Court).where(Court.tournament_id == t.id).order_by(Court.sort_order)
    )
    courts = courts_result.scalars().all()
    court_outs = []
    if courts:
        court_ids = [c.id for c in courts]
        # 批量查所有场地的时间段（1 次查询替代 N 次）
        ts_result = await db.execute(
            select(TimeSlot)
            .where(TimeSlot.court_id.in_(court_ids))
            .order_by(TimeSlot.court_id, TimeSlot.start_time)
        )
        slots_by_court: dict[int, list[TimeSlot]] = {}
        for s in ts_result.scalars().all():
            slots_by_court.setdefault(s.court_id, []).append(s)
        for c in courts:
            slots = slots_by_court.get(c.id, [])
            court_outs.append(CourtOut(
                id=c.id, name=c.name, sort_order=c.sort_order,
                time_slots=[TimeSlotOut(id=s.id, start_time=s.start_time, end_time=s.end_time) for s in slots],
            ))

    is_registered = False
    if user:
        reg = await db.execute(
            select(Registration).where(
                Registration.tournament_id == t.id,
                Registration.user_id == user.id,
                Registration.is_active == True,
            )
        )
        is_registered = reg.scalar_one_or_none() is not None

    # 开赛名单人数（player_stats 全部行，含赛中退赛）：结算「N 人平摊」的口径
    roster_count = (await db.execute(
        select(func.count(PlayerStats.id)).where(PlayerStats.tournament_id == t.id)
    )).scalar() or 0
    # 费用结算快照（结束后填写；未填为 None）
    settlement_row = (await db.execute(
        select(TournamentSettlement).where(TournamentSettlement.tournament_id == t.id)
    )).scalar_one_or_none()

    # 「在场」= 未退赛 + 账号未禁用（与裁判候选人池 _active_player_ids 同一口径）。
    # 报名中还没有 PlayerStats，此时有效报名就等于在场，不必多查一次库；
    # 开赛后必须以 PlayerStats 为准：退赛只把 PlayerStats 置失效的场景（历史数据）
    # 不该给他放出「分配裁判」的入口。
    is_on_site = is_registered
    if user and t.status != TournamentStatus.OPEN:
        on_site = await db.execute(
            select(PlayerStats.id)
            .join(User, User.id == PlayerStats.user_id)
            .where(
                PlayerStats.tournament_id == t.id,
                PlayerStats.user_id == user.id,
                PlayerStats.is_active == True,
                User.is_active == True,
            )
            .limit(1)
        )
        is_on_site = on_site.scalar_one_or_none() is not None

    return TournamentDetail(
        id=t.id,
        creator_id=t.creator_id,
        title=t.title,
        description=t.description,
        location=t.location,
        start_date=t.start_date,
        end_date=t.end_date,
        max_participants=t.max_participants,
        status=t.status.value,
            total_matches=t.total_matches,
            points_to_win=t.points_to_win,
        court_price_cents=t.court_price_cents,
        ball_price_cents=t.ball_price_cents,
        settlement=settlement_out(settlement_row) if settlement_row else None,
        roster_count=roster_count,
        registration_open_at=t.registration_open_at,
        schedule_mode=t.schedule_mode or "balanced",
        # 库里存的是开赛时选定的"意图"，这里返回的是**当下还成立才为真**的有效值：
        # 赛中可能出现"名单性别变了、标记还没来得及降级"的窗口（管理员禁用某人的账号、
        # 选手自己把性别清空 —— 这两条都不经过 withdraw_player）。显示口径取"标记 且
        # 现在还成立"，免得详情页标着混双、实际对阵已经退回普通双打。库里的标记会在
        # 下一次追加比赛 / 重排 / 退赛时被正式改写（见 engine_api）。
        mixed_doubles=bool(t.mixed_doubles) and mixed_available,
        male_count=male_count,
        female_count=female_count,
        mixed_doubles_available=mixed_available,
        server_now=datetime.now(),
        courts=court_outs,
        registered_count=registered_count,
        cancelled_count=cancelled_count,
        pending_referee_count=pending_referee_count,
        started_match_count=started_match_count,
        is_registered=is_registered,
        is_on_site=is_on_site,
        created_at=t.created_at.isoformat() if t.created_at else "",
    )


def _valid_match_options(num_players: int, courts: int = 1) -> dict:
    """给定人数（与场地数）下的合法总场次档位（纯函数，便于单测）。

    上限按场地数分档（`scheduler.max_total_matches`：1 片 30 / 2 片 60 /
    3 片 100）。步长仍由「每人场次相同」决定（`N/gcd(4,N)`），所以大人数下
    档位本身是稀疏的（典型：17 人步长 17 → 17、34、51…）。
    """
    if num_players < 4:
        return {"options": [], "per_person": 0}
    # 步长与开赛/追加比赛的判据同一个来源（N/gcd(4,N)）
    step = fairness_step(num_players)
    start = step
    while start < 6:
        start += step
    cap = max_total_matches(courts)
    options = []
    m = start
    while m <= cap:
        per = (4 * m) // num_players
        options.append({"total": m, "per_person": per})
        m += step
    return {"options": options, "per_person": (4 * start) // num_players}


@router.get("/match-options/{num_players}")
async def match_options(num_players: int, courts: int = 1,
                        user: User = Depends(require_user)):
    """Return valid match counts for given number of players.

    `courts` = 赛事登记的场地数（前端按当前场地行数传；缺省 1，兼容老客户端）：
    总场次上限按场地数分档（1 片 30 / 2 片 60 / 3 片 100）。
    """
    return _valid_match_options(num_players, courts)
