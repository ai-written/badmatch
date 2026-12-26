"""
引擎触发 API: 开始赛事、退赛重排、追加比赛、重排赛程
"""
import logging
import random
from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete
from sqlalchemy.orm import lazyload, aliased
from app.core.database import get_db
from app.core.security import require_user
from app.api.settlement import apply_settlement, settlement_broadcast
from app.schemas.settlement import EndTournamentIn
from app.core.audit import audit, get_client_ip
from app.core.websocket import manager
from app.core.jit_schedule import jit_fill, player_genders
from app.models.user import User
from app.models.tournament import Tournament, TournamentStatus, Registration, PlayerStats, Court
from app.models.round import Round, RoundStatus, RoundPairing, Match, MatchStatus, Notification
from app.models.round import MatchSupport
from pydantic import BaseModel
from app.engine.scheduler import (
    generate_schedule, generate_round_schedule, compute_match_count, compute_rounds,
    shuffle_sides, fairness_step, nearest_valid_total, floor_valid_total,
    matches_per_round, use_round_engine, PLAYERS_PER_COURT, courts_allowed,
    mixed_doubles_available, max_total_matches, plan_balanced_court_assignments,
    _pair_key, _match_key,
)

logger = logging.getLogger(__name__)

# 跨赛事避重：新排赛程时把「本赛事已排的」+「**最近几场赛事**的」搭档/对手/对局统计
# 一起当历史喂给排程器，让本周尽量不出现上周打过的「同 4 人 + 同分组」对局。
#
# 为什么只承诺"避开相同的对局/搭档"，不承诺"搭档完全不重复"：8 人 14 场时每人打 7 场、
# 正好要跟其余 7 人各搭档一次，而搭档组合总共只有 C(8,2)=28 种 —— 一周就用满全部搭档
# 位，跨周必然重复。这是组合数学的限制，不是算法能绕开的（9 人以上搭档池才有多余空间）。
#
# 取 3 场（不是 1 场）：只看上一场会让配对在两份赛程之间来回摆（上周 A 组、这周 B 组、
# 下周又回到 A 组）；往前看 3 场能把重复推得更远。历史只影响打分、不改变每人目标场次，
# 所以「每人场次相等」不受影响（有单测）。
RECENT_EVENT_HISTORY = 3


class StartRequest(BaseModel):
    total_matches: int | None = None
    # 混双模式（可选）：每场搭档必须一男一女、对手也一男一女。
    # 只有「男女人数相等 + 每人都设置了性别」才允许传 true，否则 400（见 start_tournament）。
    # 不传 = 普通双打，与改动前完全一致。
    mixed_doubles: bool | None = None

router = APIRouter(prefix="/api/tournaments/{tournament_id}", tags=["engine"])


@router.post("/start")
async def start_tournament(
    tournament_id: int,
    request: Request,
    body: StartRequest | None = None,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    # 行级锁：并发退赛时串行化读取-修改-写入，避免房主转让被后提交的事务覆盖丢失
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        # 只要赛事自己的列：整行会把 5 个 selectin 集合（报名/场地/轮次/比赛/战绩）一起拉回来，
        # 而这些写路径（开赛/加赛/重排/退赛/结束）全都不看它们
        .options(lazyload('*')).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if tournament.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有赛事创建者、管理员或超级管理员可以开始比赛")
    if tournament.status != TournamentStatus.OPEN:
        raise HTTPException(status_code=400, detail="赛事不是报名中状态")

    # 被禁用的报名者不进赛程，并且顺带把他们的报名置为取消（保留行、记取消时间），
    # 否则会出现「名单里显示 8 人、赛程里只有 7 人」，而开赛后又没有 PlayerStats
    # 可供「退赛」清理 —— 那条报名会永久卡在名单里。
    # 取消记录在「取消/退赛记录」里能查到，开赛审计里也记了条数。
    disabled_regs = await db.execute(
        select(Registration)
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.tournament_id == tournament_id,
            Registration.is_active == True,
            User.is_active == False,
        )
    )
    disabled_cancelled = 0
    for r in disabled_regs.scalars().all():
        r.is_active = False
        r.cancelled_at = func.now()
        # 开赛时被自动取消的报名：操作者是点「开始比赛」的人（记录里就这么显示）
        r.cancelled_by_id = user.id
        disabled_cancelled += 1

    regs = await db.execute(
        select(Registration)
        .join(User, User.id == Registration.user_id)
        .where(
            Registration.tournament_id == tournament_id,
            Registration.is_active == True,
            # 被禁用的账号登录不进来，排进赛程就是给全场安排一场打不了的比赛
            User.is_active == True,
        )
        # 固定顺序（报名先后的稳定序）：这个列表马上会被**随机洗一次**再喂给排程算法，
        # 但仍然必须先有一份确定的顺序 —— 否则不写 ORDER BY 时顺序由执行计划决定，
        # 同一个 shuffle_seed 也复现不出同一份赛程（洗牌本身是"洗这份确定的名单"）。
        .order_by(Registration.created_at, Registration.id)
    )
    registrations = regs.scalars().all()
    player_ids = [r.user_id for r in registrations]

    if len(player_ids) < 4:
        raise HTTPException(status_code=400, detail="至少需要 4 人参赛")

    # 混双（可选，开赛这一刻由房主决定）：每场搭档必须一男一女、对手也一男一女。
    # 只有「男女人数相等、且每名选手都设置了性别」才允许开启 —— 前端的「开始比赛」
    # 也按同一个结论（TournamentDetail.mixed_doubles_available）决定要不要弹那个选择框；
    # 这里再判一次是接口自己的责任（前端校验只是体验层）。
    # 条件不满足就**直接拒绝**而不是悄悄降级：用户明确点了"开启混双"，静默按普通双打
    # 开赛会让人以为开成了，打完才发现搭档不对。
    mixed_doubles = bool(body and body.mixed_doubles)
    genders: dict[int, str | None] = {}
    if mixed_doubles:
        genders = await player_genders(db, player_ids)
        if not mixed_doubles_available(genders):
            men = sum(1 for g in genders.values() if g == "M")
            women = sum(1 for g in genders.values() if g == "F")
            unset = len(player_ids) - men - women
            detail = (f"开启混双需要男女报名人数相等，且每名选手都已设置性别："
                      f"当前 {men} 男 {women} 女")
            if unset:
                detail += f"，另有 {unset} 人未设置性别"
            raise HTTPException(status_code=400, detail=detail + "。")
    tournament.mixed_doubles = mixed_doubles

    # 场地数校验（与创建/编辑时那条同源）：多场地赛事每片场地至少 5 人
    # （4 人上场 + 至少 1 人场下执裁）。这里是报名截止、真正开赛的那一刻，
    # 报错必须给出可执行的下一步 —— 此时赛事还是「报名中」，场地数可以回去改。
    # 赛事**进行中**因退赛掉到线下时不在这里拦：那条路径会自动少开一片场地
    # （见 scheduler.court_count_effective），退赛不能被一条校验挡住。
    courts_count, _ = await _courts_and_roster(db, tournament_id,
                                              roster_size=len(player_ids))
    if not courts_allowed(len(player_ids), courts_count):
        raise HTTPException(
            status_code=400,
            detail=f"{courts_count} 片场地至少需要 {PLAYERS_PER_COURT * courts_count} 人，"
                   f"当前报名 {len(player_ids)} 人。请减少场地数或再邀请几个人后再开赛。",
        )

    # 开赛时把名单顺序**真随机**打散一次。两层目的各管一件事：
    # - 跨赛事避重（_new_match_history）负责"别跟最近几场撞同样的对局"；
    # - 这次洗牌负责"别总是报名最早的那 4 个人打第一场、每场的分组结构也别老一样"：
    #   算法本身是确定性的（同一份名单顺序 → 同一份赛程），不洗牌的话同一群体每周
    #   同样顺序报名就会拿到一模一样的第一场。
    #
    # 用种子而不是直接 random.shuffle：出问题时按审计里的 shuffle_seed 能复现同一份
    # **对阵与分组**（算法内部的重试本来就是固定种子，所以"顺序 + 历史 + 场次数"定了，
    # 谁跟谁打、怎么分组就定了；只有落库前那次左右翻边是另一层随机，不受这个种子控制）。
    # 洗过的顺序会跟着 PlayerStats 一起落库，本赛事后续的追加比赛 / 退赛重排都按它算，
    # 所以**同一赛事内仍然可复现**，只有"每次开赛"才是随机的。
    shuffle_seed = random.randrange(1, 2 ** 31)
    random.Random(shuffle_seed).shuffle(player_ids)

    # 总场次：显式传入的值先校验；库里的存量值也必须复检。
    # 库里可能是「创建时按旧人数钉下的场次」，报名人数变化后就不整除了，
    # 直接拿去排程会抛异常（未捕获 → 500 → 赛事永远开不起来），
    # 这里与 withdraw 的重排逻辑保持一致：不整除就按当前人数重算。
    # 上限按**场地数**分档（1 片 30 / 2 片 60 / 3 片 100），与创建/编辑/追加同一个来源。
    total_cap = max_total_matches(courts_count)
    if body and body.total_matches is not None:
        requested = body.total_matches
        if requested < 1 or requested > total_cap or (4 * requested) % len(player_ids) != 0:
            raise HTTPException(
                status_code=400,
                detail=(f"总场次需在 1-{total_cap} 之间且保证每名选手场次相同"
                        f"（当前 {max(1, courts_count)} 片场地）"),
            )
        tournament.total_matches = requested
        M = requested
    elif tournament.total_matches:
        # 存量值与当前人数不整除（报名人数变了、上限被改过、或库里的老数据）：
        # 取**离它最近**的合法档，而不是最小档 —— 用最小值会把「8 人 14 场」在
        # 人数变动后直接砍成 3 场（每人只打一场），用户看到的就是「场次没了」
        M = nearest_valid_total(len(player_ids), tournament.total_matches,
                                max_total=total_cap)
    else:
        # 从未设过总场次（直接调接口建的赛事）：按当前人数取最小可行场次
        M = compute_match_count(len(player_ids))

    # 跨赛事避重：把最近几场赛事的搭档/对手/对局统计喂给排程器（本赛事此时还没排过赛程，
    # 所以只会是别的赛事的）。同一群体每周固定打球时，这一步让"上周那场 4 人、同样分组"
    # 不会原样再来一次。
    partner_history, opponent_history, match_history = await _new_match_history(db, tournament_id)

    # 排程理论上对「4M 能被 N 整除」的组合都可行（scheduler 内部已用换序重试消除贪心死路），
    # 但仍保留一层兜底：万一某个档位排不出来，退到可行的最小场次，保证赛事总能开起来，
    # 而不是 500 回滚后卡在 open。顺序很重要：必须先试请求值，否则会把用户选的场次无故改小。
    #
    # 每一档再套一层"历史级别"（_try_schedule）：先带跨赛事历史试、不行才不带历史重试**同一档**。
    # 注意历史现在已经退出贪心打分（只在候选挑选时用，见 scheduler.generate_schedule），
    # 所以这一层在 N ≤ 48 时基本不会再触发 —— 贪心的**可行性**与历史无关，两个级别要么都成、
    # 要么都失败。留着它是为了 N > 48 那一档（那里历史仍参与贪心，可能真的会因此走死路），
    # 以及万一将来把历史重新放回打分。审计里的 history_level 因此通常就是 0。
    #
    # 多场地赛事（≥2 片场地、≥9 人）走**轮级构造**：每轮的 8 个人互不重复，
    # "同一个人同时站两片场地"在构造上就不可能出现（见 scheduler 模块说明）。
    # 开赛这一刻 PlayerStats 还没建（要等轮次写完），所以名单人数得显式传进去。
    use_rounds, per_round = await _round_engine_plan(
        db, tournament_id, len(player_ids), roster_size=len(player_ids))

    # 「边打边排」模式（court_first）：**不排完整赛程**，只生成"当前这一批"
    # （= 场地数那么多场）。之后每打完一场由 update_score 补一场（见 core/jit_schedule）。
    # 代价（产品上已确认）：看不到完整赛程、搭档重复多一些、每人场次允许差 1 场。
    if tournament.schedule_mode == "court_first" and use_rounds:
        tournament.total_matches = M
        tournament.plan_total_matches = M
        for pid in player_ids:
            db.add(PlayerStats(tournament_id=tournament_id, user_id=pid))
        await db.flush()
        created = await jit_fill(db, tournament)
        tournament.status = TournamentStatus.ONGOING
        await db.commit()
        await manager.broadcast(tournament_id, {"type": "tournament_started"})
        await audit(
            user=user, action="tournament_start",
            target_type="tournament", target_id=tournament.id,
            detail={"players": len(player_ids), "matches": M, "rounds": len(created),
                    "schedule_mode": "court_first", "first_batch": len(created),
                    "mixed_doubles": mixed_doubles,
                    "disabled_registrations_cancelled": disabled_cancelled,
                    "shuffle_seed": shuffle_seed},
            ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
        )
        return {"ok": True, "rounds": len(created), "matches": len(created),
                "total_matches": M, "schedule_mode": "court_first",
                "mixed_doubles": mixed_doubles}

    # 走到这里说明走的是「完整赛程」那条路（1 片场地 / 人数不足 9 等）。
    # 库里若还记着 court_first，就改回 balanced —— 否则界面会显示"打完一场自动排下一场"，
    # 而实际上一整份赛程早就排好了（页面上还会看到全部场次），自相矛盾。
    if tournament.schedule_mode == "court_first":
        tournament.schedule_mode = "balanced"

    schedule = None
    adjusted_M = M
    history_level = None
    candidate_Ms = [M]
    next_M = compute_match_count(len(player_ids))
    while next_M <= max(M, 30):
        if next_M != M:
            candidate_Ms.append(next_M)
        next_M += len(player_ids)          # 只试整除的组合（与改动前一模一样）
    for cand_M in candidate_Ms:
        schedule, history_level = _try_schedule(
            player_ids, cand_M,
            ((partner_history, opponent_history, match_history), ({}, {}, {})),
            per_round=per_round if use_rounds else None,
            mixed_doubles=mixed_doubles, genders=genders,
        )
        if schedule is not None:
            adjusted_M = cand_M
            break
    if schedule is None:
        raise HTTPException(
            status_code=400,
            detail="当前人数无法排出赛程，请调整报名人数后重试",
        )
    if adjusted_M != M:
        # 排程在个别组合下排不出请求的场次，会退到可行的档位
        M = adjusted_M
    # 一律写回**实际使用**的场次：存量值对当前人数不整除时，上面已经把它就近换档了，
    # 不写回的话详情页会一直显示旧数字（「共 14 场」而实际排了 15 场）
    # 计划值同时钉下来：退赛重排只按它算"还能排多少场"，重排结果不再改写它
    tournament.total_matches = M
    tournament.plan_total_matches = M

    # 每轮场数由场地数决定（见 _round_engine_plan）：单场地/8 人及以下仍是 2 场/轮。
    # 左右随机：排程本身是确定性的（见 scheduler），并列时总是让名单靠前的人进 A 队，
    # 不翻边的话名单第一人会在自己每一场里都站左边。翻边只改 A/B 队归属，不动对阵。
    schedule = shuffle_sides(schedule)
    rounds_data = compute_rounds(schedule, per_round)
    court_ids = await _court_ids(db, tournament_id)
    if len(court_ids) >= 2:
        rounds_data = plan_balanced_court_assignments(rounds_data, court_ids)

    for round_idx, round_matches in enumerate(rounds_data, start=1):
        r = Round(tournament_id=tournament_id, round_number=round_idx)
        db.add(r)
        await db.flush()

        for court_idx, match_data in enumerate(round_matches):
            (pa_id, pb_id), (pc_id, pd_id), _plan_court, slot_id = match_data
            # 计划场地：轮内第 i 场预填第 i 片场地；开打那一刻还会按"此刻空着的"重分配
            # 并写库（见 matches._assign_start_court）
            court_id = court_ids[court_idx] if court_idx < len(court_ids) else None

            pairing_a = RoundPairing(round_id=r.id, player_a_id=pa_id, player_b_id=pb_id)
            pairing_b = RoundPairing(round_id=r.id, player_a_id=pc_id, player_b_id=pd_id)
            db.add(pairing_a)
            db.add(pairing_b)
            await db.flush()

            m = Match(
                tournament_id=tournament_id,
                round_id=r.id,
                pairing_a_id=pairing_a.id,
                pairing_b_id=pairing_b.id,
                court_id=court_id,
                time_slot_id=slot_id,
            )
            db.add(m)

    for pid in player_ids:
        stat = PlayerStats(tournament_id=tournament_id, user_id=pid)
        db.add(stat)

    tournament.status = TournamentStatus.ONGOING
    # 先提交再广播：订阅者收到 tournament_started 后会立刻拉赛程，
    # 未提交的话可能读到还没生成的轮次（表现为「已开始但赛程是空的」）；
    # 审计随后（见 auth.update_profile 的说明：避免业务回滚留下假日志，
    # 也避免 audit 遇到请求取消时把这次广播连带跳过）
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "tournament_started"})
    await audit(
        user=user, action="tournament_start",
        target_type="tournament", target_id=tournament.id,
        detail={"players": len(player_ids), "matches": M, "rounds": len(rounds_data),
                # 被禁用而自动取消的报名数：事后能解释"报名 8 人怎么只排了 7 人"
                "disabled_registrations_cancelled": disabled_cancelled,
                # 开赛时打散名单用的种子：有它才能按同一份输入复现这份赛程
                "shuffle_seed": shuffle_seed,
                # 是不是混双开局（每场一男一女搭档）
                "mixed_doubles": mixed_doubles,
                # 用上了哪一级避重历史（0 = 带跨赛事历史，1 = 退到不带历史）
                "history_level": history_level},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return {"ok": True, "rounds": len(rounds_data), "matches": M, "total_matches": M,
            "mixed_doubles": mixed_doubles}


class AddMatchesBody(BaseModel):
    matches: int


async def _active_player_ids(db: AsyncSession, tournament_id: int) -> list[int]:
    """在场选手 id（按 PlayerStats.id，即**开赛时打散后的名单顺序**）。

    顺序必须固定：这个列表会直接喂给排程算法，顺序不同排出来的对阵也不同
    （与 withdraw 重排用的是同一个口径）。开赛时会把名单真随机洗一次再落库
    （见 start_tournament 的 shuffle_seed），所以这里拿到的是那次洗牌的顺序，
    不再是报名顺序 —— 这也正是"别总是报名最早的人打第一场"的实现方式。

    「在场」= PlayerStats.is_active 且**账号未被禁用**：禁用不改 PlayerStats
    （那是"退赛"的语义、也刻意保留数据），但被禁用的人登录不进来，
    把他排进新比赛等于凭空制造一场没人能打的比赛。
    """
    rows = await db.execute(
        select(PlayerStats.user_id)
        .join(User, User.id == PlayerStats.user_id)
        .where(
            PlayerStats.tournament_id == tournament_id,
            PlayerStats.is_active == True,
            User.is_active == True,
        )
        .order_by(PlayerStats.id)
    )
    return [uid for (uid,) in rows.all()]


async def _load_history(db: AsyncSession, tournament_ids):
    """给定赛事的搭档/对手/对局统计，交给排程器做重复惩罚。

    取**全部轮次**而不只是打过的：追加比赛时，还没开打的比赛也已经排在那里了，
    跟它排成一模一样同样是"重复"。
    """
    ids = [tid for tid in tournament_ids if tid is not None]
    if not ids:
        return Counter(), Counter(), Counter()

    partner_history: Counter = Counter()
    opponent_history: Counter = Counter()
    match_history: Counter = Counter()

    pairing_rows = await db.execute(
        select(RoundPairing)
        .join(Round, Round.id == RoundPairing.round_id)
        .where(Round.tournament_id.in_(ids))
    )
    pairings: dict[int, RoundPairing] = {}
    for p in pairing_rows.scalars().all():
        key = _pair_key(p.player_a_id, p.player_b_id)
        # 库里搭档键的方向不保证（见 scheduler 的说明），两个方向各记一次
        partner_history[key] += 1
        partner_history[key[::-1]] += 1
        pairings[p.id] = p

    match_rows = await db.execute(
        select(Match).where(Match.tournament_id.in_(ids))
    )
    for m in match_rows.scalars().all():
        pa, pb = pairings.get(m.pairing_a_id), pairings.get(m.pairing_b_id)
        if not pa or not pb:
            continue
        t1 = _pair_key(pa.player_a_id, pa.player_b_id)
        t2 = _pair_key(pb.player_a_id, pb.player_b_id)
        match_history[_match_key(t1, t2)] += 1
        for u in t1:
            for v in t2:
                opponent_history[_pair_key(u, v)] += 1

    return partner_history, opponent_history, match_history


async def _recent_tournament_ids(db: AsyncSession, tournament_id: int) -> list[int]:
    """本赛事之前创建的最近几场赛事 id（新的在前）。

    只取 id 更小的：赛事按 id 递增创建，所以"下周的赛事"（提前建好、id 更大）不会
    反过来影响"本周的赛事"。还没排过赛程的赛事查不到配对，带进来也无害。
    """
    rows = await db.execute(
        select(Tournament.id)
        .where(Tournament.id < tournament_id)
        .order_by(Tournament.id.desc())
        .limit(RECENT_EVENT_HISTORY)
    )
    return [tid for (tid,) in rows.all()]


async def _new_match_history(db: AsyncSession, tournament_id: int):
    """新排比赛（开赛 / 追加）要避开的重复：**本赛事已排的 + 最近几场赛事的**。"""
    recent = await _recent_tournament_ids(db, tournament_id)
    return await _load_history(db, [tournament_id, *recent])


async def _courts_and_roster(db: AsyncSession, tournament_id: int,
                             roster_size: int | None = None) -> tuple[int, int]:
    """(赛事登记的场地数, 开赛时人数)。分流判定的两个输入，抽出来给两处调用方共用。"""
    courts = (await db.execute(
        select(func.count(Court.id)).where(Court.tournament_id == tournament_id)
    )).scalar() or 0
    if roster_size is None:
        roster_size = (await db.execute(
            select(func.count(PlayerStats.id)).where(PlayerStats.tournament_id == tournament_id)
        )).scalar() or 0
    return courts, roster_size


async def _court_ids(db: AsyncSession, tournament_id: int) -> list[int]:
    """赛事的场地 id，按 sort_order 排序（第 i 片 = 轮内第 i 场用的那片）。

    落库时给每场比赛**预填**计划场地；真正开打那一刻还会按"此刻空着的"重分配
    （见 `matches._assign_start_court`），所以这里只是"先给个说法、好分组显示"。
    只取 id 一列：取整行 Court 会把 time_slots（selectin）一起拉回来。
    """
    rows = await db.execute(
        select(Court.id)
        .where(Court.tournament_id == tournament_id)
        .order_by(Court.sort_order, Court.id)
    )
    return [cid for (cid,) in rows.all()]


async def _court_usage_counts(db: AsyncSession, tournament_id: int,
                              court_ids: list[int]) -> dict[int, list[int]]:
    """已有比赛里每个选手在各片场地的出场次数（给计划场地均衡用）。"""
    if len(court_ids) < 2:
        return {}
    idx = {cid: i for i, cid in enumerate(court_ids)}
    pa = aliased(RoundPairing)
    pb = aliased(RoundPairing)
    rows = await db.execute(
        select(Match.court_id, pa.player_a_id, pa.player_b_id,
               pb.player_a_id, pb.player_b_id)
        .join(pa, pa.id == Match.pairing_a_id)
        .join(pb, pb.id == Match.pairing_b_id)
        .where(Match.tournament_id == tournament_id)
    )
    counts: dict[int, list[int]] = {}
    for cid, a, b, c, d in rows.all():
        i = idx.get(cid)
        if i is None:
            continue
        for p in (a, b, c, d):
            counts.setdefault(p, [0] * len(court_ids))[i] += 1
    return counts


async def is_multi_court_tournament(db: AsyncSession, tournament_id: int) -> bool:
    """这个赛事是不是「多场地同时开打」（≥2 片场地、且 ≥9 人开赛）。

    给"只关心分流结论、不关心每轮几场"的地方用，比如认领裁判时的分身校验
    （8 人单场地的老路径不校验：那里轮内几场本来就是先后打的）。
    """
    courts, roster = await _courts_and_roster(db, tournament_id)
    return use_round_engine(roster, courts)


async def _round_engine_plan(db: AsyncSession, tournament_id: int,
                             num_players: int,
                             roster_size: int | None = None) -> tuple[bool, int]:
    """这个赛事现在该用哪套排程、每轮开几场。返回 (是否轮级构造, 每轮场数)。

    **分流只看场地数**（`courts` 表的行数；0 行 = 没填场地号，按 1 片算）：
      · 场地数 = 1，或开赛时人数 ≤ 8  → 老引擎（逐场贪心），每轮固定 2 场，行为与改动前一致
      · 场地数 ≥ 2 且开赛时人数 ≥ 9  → 轮级构造，每轮 `min(场地数, 人数//4, 人数//5)` 场

    「开赛时人数」默认取 `PlayerStats` 的行数：开赛那一刻给每名选手建一行，退赛只把
    `is_active` 置 False、**不删行**，所以整个赛事期间恒定。用它而不是当前在场人数，
    是为了让引擎选择在赛事中途（有人退赛）也不会变 —— 否则同一份赛程会出现两套口径。

    例外是**开赛那一刻**：PlayerStats 还没落库（要等轮次写完才建），所以那时必须由调用方
    把名单人数显式传进来（`roster_size`），否则数到 0 会一律退回老引擎。

    每轮场数则故意用**当前**在场人数算：退赛后可能不够"每片场地 5 人"，
    这时自动少开一片场地（见 scheduler.court_count_effective），而不是排出没人执裁的场次。
    """
    courts, roster = await _courts_and_roster(db, tournament_id, roster_size)
    if not use_round_engine(roster, courts):
        return False, 2
    return True, matches_per_round(num_players, courts)


def _try_schedule(players, matches, history_variants, per_round=None,
                  mixed_doubles=False, genders=None):
    """按「历史逐级放宽」的顺序试排一份赛程，返回 (schedule, level)；全失败返回 (None, None)。

    - `history_variants`：从最完整的避重到最弱的顺序，例如
      开赛 = (跨赛事历史, 不带历史)；追加 = (跨赛事+本赛事, 只本赛事)；
      重排 = (旧赛程+最近几场, 只最近几场, 不带历史)。
    - `level` 就是用上的那一级的下标（写进审计，便于事后解释这份赛程的避重口径）。
    - `per_round`：传了就按**轮级构造**排（多场地赛事），返回值仍是扁平列表、顺序即轮顺序；
      不传就是老的逐场贪心（单场地/8 人及以下，行为完全不变）。
    - `mixed_doubles` + `genders`：混双（每场一男一女搭档）。注意它**不随历史级别放宽** ——
      混双是硬约束（排不出就是排不出），不是"避重强度"。

    注意这两级在 N ≤ 48 时**基本等价**：历史已经退出贪心打分、只影响候选挑选
    （见 scheduler.generate_schedule），所以贪心的可行性与历史无关 —— 第一级排不出来时
    第二级同样排不出来。留着第二级是为了 N > 48（那一档历史仍参与贪心）以及将来万一
    把历史放回打分；因此审计里的 `history_level` 通常就是 0。
    """
    # 混双参数**只在开启时才传**：不给 generate_schedule / generate_round_schedule 添
    # 两个永远为默认值的实参，调用形态与改动前逐字一致（单测里有直接替换这两个函数的桩，
    # 多传一个恒为 False 的关键字会让那些桩签名对不上）。
    opts = {"mixed_doubles": True, "genders": genders} if mixed_doubles else {}
    for level, hist in enumerate(history_variants):
        try:
            if per_round:
                return generate_round_schedule(players, matches, per_round, *hist,
                                               **opts), level
            return generate_schedule(players, matches, *hist, **opts), level
        except ValueError:
            continue
    return None, None


@router.get("/extra-match-options")
async def extra_match_options(
    tournament_id: int,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """「追加比赛」的可选项。

    约束是"每人新增场次相同"：追加数只能是 fairness_step(N) 的倍数。
    可选项由服务端算、前端只负责展示，免得「界面能选、提交却被接口拒」。
    """
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id).options(lazyload('*'))
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404, detail="赛事不存在")

    players = await _active_player_ids(db, tournament_id)
    n = len(players)
    # 「现有场次」按库里真实的 matches 行数算，不用 tournaments.total_matches：
    # 那个字段在退赛重排后不写回（重排只删未开打的轮次、已结束的保留），
    # 拿它当前值会让弹层显示、上限和审计里的数字都偏小
    current = (await db.execute(
        select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
    )).scalar() or 0
    courts_count = (await db.execute(
        select(func.count(Court.id)).where(Court.tournament_id == tournament_id)
    )).scalar() or 0
    total_cap = max_total_matches(courts_count)
    if tournament.status != TournamentStatus.ONGOING or n < 4:
        return {"players": n, "step": 0, "current_total": current,
                "remaining": 0, "max_total": total_cap, "options": []}

    step = fairness_step(n)
    options = []
    added = step
    # 最多给 10 个档位：8 人时 step=2，够选到 +20 场，再多也没人点
    while current + added <= total_cap and len(options) < 10:
        total = current + added
        options.append({
            "added": added,
            "per_person_added": (4 * added) // n,
            "total": total,
            # 每人总场次：已有的场次本身是均分的（开赛/重排都按同一约束生成）
            "per_person_total": (4 * total) // n,
        })
        added += step

    return {
        "players": n,
        "step": step,
        "current_total": current,
        "remaining": max(0, total_cap - current),
        "max_total": total_cap,
        "options": options,
    }


@router.post("/add-matches")
async def add_matches(
    tournament_id: int,
    request: Request,
    body: AddMatchesBody,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """进行中的赛事再追加几场（开场次排少了、还有时间）。

    只追加、不动已有比赛：新比赛接在最后一个轮次之后，没开打的旧轮次原样保留。
    """
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        # 只要赛事自己的列：整行会把 5 个 selectin 集合（报名/场地/轮次/比赛/战绩）一起拉回来，
        # 而这些写路径（开赛/加赛/重排/退赛/结束）全都不看它们
        .options(lazyload('*')).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if tournament.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有赛事创建者、管理员或超级管理员可以追加比赛")
    if tournament.status != TournamentStatus.ONGOING:
        raise HTTPException(status_code=400, detail="只有进行中的赛事可以追加比赛")

    players = await _active_player_ids(db, tournament_id)
    n = len(players)
    if n < 4:
        raise HTTPException(status_code=400, detail="在场选手不足 4 人，无法再排比赛")

    if body.matches < 1:
        raise HTTPException(status_code=400, detail="追加场次至少 1 场")
    step = fairness_step(n)
    if body.matches % step != 0:
        raise HTTPException(
            status_code=400,
            detail=f"当前 {n} 人在场，追加场次必须是 {step} 的倍数，否则每人场次会不一样",
        )
    # 「现有场次」= 库里真实的 matches 行数（不是 tournaments.total_matches）：
    # 退赛重排只删未开打的轮次、保留已结束的，且从不写回该字段；拿它当"现有场次"
    # 会让上限判断与界面/审计里的数字都偏小（实际可超出 100 场）
    current = (await db.execute(
        select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
    )).scalar() or 0
    courts_count = (await db.execute(
        select(func.count(Court.id)).where(Court.tournament_id == tournament_id)
    )).scalar() or 0
    total_cap = max_total_matches(courts_count)
    if current + body.matches > total_cap:
        raise HTTPException(
            status_code=400,
            detail=(f"{max(1, courts_count)} 片场地的总场次上限 {total_cap} 场"
                    f"（现有 {current} 场）"),
        )

    # 混双（每场一男一女搭档）**在分流之前**复核一次，两条分支共用同一个结论：
    # 名单的性别分布可能在开赛之后变了 —— 典型是「有人退赛」（withdraw_player 已经降级过）
    # 或「管理员禁用了某个账号 / 选手自己把性别清空」（这两条都不经过 withdraw_player）。
    # 一旦男女不再相等就降级回普通双打，并把标记**写回库**：否则详情页还挂着「混双」，
    # 后面的对阵却已经不是混双了。宁可按普通双打排，也不写进一场凑不出 2 男 2 女的比赛。
    mixed_doubles = bool(tournament.mixed_doubles)
    add_genders: dict[int, str | None] = {}
    if mixed_doubles:
        add_genders = await player_genders(db, players)
        mixed_doubles = mixed_doubles_available(add_genders)
        tournament.mixed_doubles = mixed_doubles

    # 「边打边排」模式：没有"要不要重排"的问题 —— 只是把**计划场次**调大，
    # 之后每打完一场，补排（core/jit_schedule.jit_fill）会按新配额自然多排几场。
    if tournament.schedule_mode == "court_first":
        plan = tournament.plan_total_matches or tournament.total_matches or current
        new_plan = plan + body.matches
        if new_plan > total_cap:
            raise HTTPException(
                status_code=400,
                detail=(f"{max(1, courts_count)} 片场地的总场次上限 {total_cap} 场"
                        f"（计划 {plan} 场）"),
            )
        tournament.total_matches = new_plan
        tournament.plan_total_matches = new_plan
        created = await jit_fill(db, tournament)
        await db.commit()
        await manager.broadcast(tournament_id, {"type": "schedule_updated"})
        await audit(
            user=user, action="tournament_add_matches",
            target_type="tournament", target_id=tournament_id,
            detail={"added": body.matches, "requested": body.matches,
                    "total_matches": new_plan, "players": n,
                    "rounds": len(created), "schedule_mode": "court_first",
                    "mixed_doubles": mixed_doubles},
            ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
        )
        return {
            "ok": True,
            "added": body.matches,
            "requested": body.matches,
            "total_matches": new_plan,
            "rounds": len(created),
            "per_person_added": (4 * body.matches) // n,
            "schedule_mode": "court_first",
            "mixed_doubles": mixed_doubles,
        }

    partner_history, opponent_history, match_history = await _new_match_history(db, tournament_id)
    # 只避"本赛事已排的重复"这一级历史（= 加上跨赛事避重之前的行为）：带着跨赛事历史
    # 个别组合会走死路，这一级是每一档的兜底，绝不能等到"所有档位都失败"才用 ——
    # 那会把用户请求的档位悄悄翻倍（实测 5 人局：请求 +5 变成 +10）
    own_partner, own_opponent, own_match = await _load_history(db, [tournament_id])

    # 贪心排程在个别组合下会走入死路（开赛那边也有同样的兜底）：先按用户请求的档位试，
    # 每一档都「带跨赛事历史 → 只带本赛事历史」各试一次，都排不出来才按步长往上加。
    # 顺序很重要：先退历史、再改档位 —— 否则会把用户选的追加数悄悄改大。
    schedule = None
    history_level = None
    added = body.matches
    # 多场地赛事（≥2 片场地、≥9 人）追加的比赛同样走轮级构造，每轮的 8 人互不重复
    use_rounds, per_round = await _round_engine_plan(db, tournament_id, n)
    while current + added <= total_cap:
        schedule, history_level = _try_schedule(
            players, added,
            ((partner_history, opponent_history, match_history),
             (own_partner, own_opponent, own_match)),
            per_round=per_round if use_rounds else None,
            mixed_doubles=mixed_doubles, genders=add_genders,
        )
        if schedule is not None:
            break
        added += step
    if schedule is None:
        raise HTTPException(status_code=400, detail="当前人数排不出更多场次，请减少追加场次后重试")

    last_num_row = await db.execute(
        select(func.max(Round.round_number)).where(Round.tournament_id == tournament_id)
    )
    last_num = last_num_row.scalar() or 0

    rounds_data = compute_rounds(shuffle_sides(schedule), per_round)
    court_ids = await _court_ids(db, tournament_id)
    if len(court_ids) >= 2:
        prior_counts = await _court_usage_counts(db, tournament_id, court_ids)
        rounds_data = plan_balanced_court_assignments(
            rounds_data, court_ids, prior_counts)
    for round_idx, round_matches in enumerate(rounds_data, start=1):
        r = Round(tournament_id=tournament_id, round_number=last_num + round_idx)
        db.add(r)
        await db.flush()

        for court_idx, match_data in enumerate(round_matches):
            (pa_id, pb_id), (pc_id, pd_id), _plan_court, slot_id = match_data
            # 计划场地：轮内第 i 场预填第 i 片场地；开打那一刻还会按"此刻空着的"重分配
            # 并写库（见 matches._assign_start_court）
            court_id = court_ids[court_idx] if court_idx < len(court_ids) else None
            pairing_a = RoundPairing(round_id=r.id, player_a_id=pa_id, player_b_id=pb_id)
            pairing_b = RoundPairing(round_id=r.id, player_a_id=pc_id, player_b_id=pd_id)
            db.add(pairing_a)
            db.add(pairing_b)
            await db.flush()
            db.add(Match(
                tournament_id=tournament_id,
                round_id=r.id,
                pairing_a_id=pairing_a.id,
                pairing_b_id=pairing_b.id,
                court_id=court_id,
                time_slot_id=slot_id,
            ))

    total = current + added
    tournament.total_matches = total
    # 追加比赛就是"把计划改大"：计划值跟着走，退赛重排的额度才能算对
    tournament.plan_total_matches = total
    # 先提交再广播再审计（全仓统一）：订阅者收到 schedule_updated 后回查赛程，
    # 未提交的话读到的是追加前的旧赛程，这一次实时更新就被吞掉
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "schedule_updated"})
    await audit(
        user=user, action="tournament_add_matches",
        target_type="tournament", target_id=tournament_id,
        detail={"added": added, "requested": body.matches, "total_matches": total,
                "players": n, "rounds": len(rounds_data),
                "mixed_doubles": mixed_doubles,
                # 用上了哪一级避重历史（0 = 跨赛事+本赛事，1 = 只本赛事）
                "history_level": history_level},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return {
        "ok": True,
        "added": added,
        "requested": body.matches,
        "total_matches": total,
        "rounds": len(rounds_data),
        "per_person_added": (4 * added) // n,
        "mixed_doubles": mixed_doubles,
    }


class WithdrawBody(BaseModel):
    new_creator_id: int | None = None


@router.post("/reschedule")
async def reschedule_schedule(
    tournament_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """重排赛程（赛事创建者 / 管理员 / 超管），且**只在一场都没开打时**允许。

    用途：这份赛程不合适（比如跟上周撞得太多、或分组看着别扭）时换一份。
    一旦有比赛在打或已打完就不能重排 —— 这个入口会把**当前这份**赛程整批删掉重排，
    那等于毁掉正在进行/已经产生的比分与历史（所以界面上的按钮就叫「重排赛程」，
    不叫"重排未打完的场次"：打到一半的场次是不能重排的）。详情页也会据此不显示按钮，
    但按钮的显隐是体验层，真正的边界在这里。

    与「退赛重排」是同一套机制，只有两点不同：

    1. 人不减（名单仍是当前在场选手），所以它不需要退赛那套房主转让逻辑；
    2. **故意引入随机**（洗牌名单顺序）。开赛/追加/退赛重排必须可复现，而"重排"这个
       动作本身就是"再给我换一份"：算法是确定性的，沿用同一份输入会排出完全一样的结果，
       点了就像没反应（这正是这个按钮最容易踩的坑）。

    避重历史照旧：这份旧赛程（玩家已经看过那些对局）+ 最近 3 场赛事（见
    RECENT_EVENT_HISTORY）都算"用过的"，新的一份尽量避开它们。

    通知：**在场全员 + 房主**各收一条 `schedule_rescheduled` 站内消息（原对阵与
    场次编号已作废，请重新查看赛程）；其中被卸任的裁判在同一条消息里追加「请重新
    认领」。没报名/已退赛/被禁用的账号不在通知范围内，操作者自己也不发。
    """
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        # 只要赛事自己的列：整行会把 5 个 selectin 集合（报名/场地/轮次/比赛/战绩）一起拉回来，
        # 而这些写路径（开赛/加赛/重排/退赛/结束）全都不看它们
        .options(lazyload('*')).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404, detail="赛事不存在")
    if tournament.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有赛事创建者、管理员或超级管理员可以重排赛程")
    if tournament.status != TournamentStatus.ONGOING:
        raise HTTPException(status_code=400, detail="只有进行中的赛事可以重排赛程")

    # 一场都不能开打：在打的（有人正在记分）和已打完的（历史/比分）都必须原样留着。
    # 行锁已经拿到（FOR UPDATE 与比赛级接口的 FOR SHARE 互斥），所以这里判过之后
    # 不会再有比赛在本次重排期间被打完。
    started = (await db.execute(
        select(func.count(Match.id)).where(
            Match.tournament_id == tournament_id,
            Match.status != MatchStatus.PENDING,
        )
    )).scalar() or 0
    if started > 0:
        raise HTTPException(
            status_code=400,
            detail=f"已经有 {started} 场开打了，不能再重排赛程（重排只用于开赛前调整）",
        )

    # 先把「当前这份赛程」的重复统计记下来（含马上要删掉的未打场次）：它们是玩家已经
    # 看到过的安排，新的一份要避开，否则重排后看起来"没变化"。再并上最近几场赛事的。
    partner_history, opponent_history, match_history = await _load_history(db, [tournament_id])
    recent_partner, recent_opponent, recent_match = await _load_history(
        db, await _recent_tournament_ids(db, tournament_id))
    partner_history.update(recent_partner)
    opponent_history.update(recent_opponent)
    match_history.update(recent_match)

    players = await _active_player_ids(db, tournament_id)
    n = len(players)
    if n < 4:
        raise HTTPException(status_code=400, detail="在场选手不足 4 人，无法重排赛程")

    # 混双赛事重排后仍是混双（人没变，条件不会变）；万一数据不一致就退回普通双打
    # （并写回库，见 add_matches 里同样的处理），绝不排出"搭档不是一男一女"的场次。
    mixed_doubles = bool(tournament.mixed_doubles)
    genders: dict[int, str | None] = {}
    if mixed_doubles:
        genders = await player_genders(db, players)
        mixed_doubles = mixed_doubles_available(genders)
        tournament.mixed_doubles = mixed_doubles

    # 至此可以断定：库里这个赛事的比赛**全都是 PENDING**（一场没开打），所以下面把
    # **所有轮次**整批删掉重排 —— 注意不能只删 `Round.status == PENDING` 的轮次：
    # `POST /rounds/{id}/start-round` 会把轮次标成 ONGOING 而比赛仍是 PENDING，
    # 只按轮次状态过滤会漏掉它，结果就是"旧的一份 + 新的一份"叠加（每人多打一场、
    # 场次数与返回的 replaced_matches 也对不上）。这里按"比赛一场没开打"整批换。
    all_rounds = await db.execute(
        select(Round).where(Round.tournament_id == tournament_id)
    )
    released_referees: set[int] = set()
    replaced_rounds = 0
    replaced_matches = 0
    for r in all_rounds.scalars().all():
        ms = await db.execute(select(Match).where(Match.round_id == r.id, Match.referee_id.is_not(None)))
        for m in ms.scalars().all():
            # 只通知在任裁判：已卸任者（referee_id 保留作历史）不需要重新认领
            if m.has_active_referee:
                released_referees.add(m.referee_id)
        match_ids = await db.execute(select(Match.id).where(Match.round_id == r.id))
        for (mid,) in match_ids.all():
            await db.execute(delete(MatchSupport).where(MatchSupport.match_id == mid))
            replaced_matches += 1
        await db.execute(delete(Match).where(Match.round_id == r.id))
        await db.execute(delete(RoundPairing).where(RoundPairing.round_id == r.id))
        await db.execute(delete(Round).where(Round.id == r.id))
        replaced_rounds += 1

    courts_count, _ = await _courts_and_roster(db, tournament_id)
    total_cap = max_total_matches(courts_count)
    if tournament.total_matches:
        # 与开赛同一口径：不整除时取**离原值最近**的合法档，别缩到最小档；
        # 同时受场地数分档上限约束（1 片 30 / 2 片 60 / 3 片 100）
        M = nearest_valid_total(n, tournament.total_matches, max_total=total_cap)
    else:
        M = compute_match_count(n)

    # 见 docstring：显式重排洗牌，保证"再点一次会换一份"。同样记种子进审计，
    # 与开赛那次洗牌一个口径：能复现"谁跟谁打、怎么分组"（左右两边另算）。
    reschedule_shuffle_seed = random.randrange(1, 2 ** 31)
    random.Random(reschedule_shuffle_seed).shuffle(players)

    # 多场地赛事（≥2 片场地、≥9 人）按轮级构造重排：每轮 8 人互不重复
    use_rounds, per_round = await _round_engine_plan(db, tournament_id, n)

    # 贪心在个别组合下会走死路（与开赛/追加同一层兜底）：逐级放宽历史 ——
    # ① 避开"这份旧赛程 + 最近几场" → ② 只避开最近几场 → ③ 不带历史。
    # 历史只影响打分、不改变每人场次，所以任何一级排出来都比给用户一个 400 好；
    # 名单顺序已经洗过牌，即使退到 ③ 也基本不会排出和刚才一样的一份。
    schedule, history_level = _try_schedule(
        players, M,
        ((partner_history, opponent_history, match_history),
         (recent_partner, recent_opponent, recent_match),
         ({}, {}, {})),
        per_round=(per_round if use_rounds else None),
        mixed_doubles=mixed_doubles, genders=genders,
    )
    if schedule is None:
        raise HTTPException(status_code=400, detail="当前人数排不出赛程，请调整人数后重试")

    schedule = shuffle_sides(schedule)          # 与开赛/追加同口径，抹掉"名单靠前者总在左队"
    rounds_data = compute_rounds(schedule, per_round)
    court_ids = await _court_ids(db, tournament_id)
    if len(court_ids) >= 2:
        rounds_data = plan_balanced_court_assignments(rounds_data, court_ids)

    # 新轮次接在最大轮号之后。正常情况下待删的轮次就是全部（一场没开打），
    # 所以 last_num 会是 0、新赛程从第 1 轮开始；照查不误是为了将来规则宽松时不用改这里。
    last_num = (await db.execute(
        select(Round.round_number)
        .where(Round.tournament_id == tournament_id)
        .order_by(Round.round_number.desc())
        .limit(1)
    )).scalar() or 0

    for round_idx, round_matches in enumerate(rounds_data, start=1):
        r = Round(tournament_id=tournament_id, round_number=last_num + round_idx,
                  is_regenerated=True)
        db.add(r)
        await db.flush()

        for court_idx, match_data in enumerate(round_matches):
            (pa_id, pb_id), (pc_id, pd_id), _plan_court, slot_id = match_data
            # 计划场地：轮内第 i 场预填第 i 片场地；开打那一刻还会按"此刻空着的"重分配
            # 并写库（见 matches._assign_start_court）
            court_id = court_ids[court_idx] if court_idx < len(court_ids) else None

            pairing_a = RoundPairing(round_id=r.id, player_a_id=pa_id, player_b_id=pb_id)
            pairing_b = RoundPairing(round_id=r.id, player_a_id=pc_id, player_b_id=pd_id)
            db.add(pairing_a)
            db.add(pairing_b)
            await db.flush()

            db.add(Match(
                tournament_id=tournament_id,
                round_id=r.id,
                pairing_a_id=pairing_a.id,
                pairing_b_id=pairing_b.id,
                court_id=court_id,
                time_slot_id=slot_id,
            ))

    # 站内消息：**在场全员**都要知道（以前只通知被卸任的裁判，其他人只能靠"下次打开
    # 赛程页才发现对阵全变了"，记住了旧场次编号的人会直接误场）。每人一条、按人合并
    # （不按场次发：一次重排是整份赛程，逐场发会把人刷屏）。
    #
    # 文案里点名"谁排的"用**角色词**而不是用户名：与 registration_removed 等既有文案
    # 同一口径（房主/管理员），成员要的是"该找谁问"，不是某个 username 的字面。
    actor_label = "房主" if tournament.creator_id == user.id else "管理员"
    notice_head = (f"赛事「{tournament.title}」的赛程已被{actor_label}重排，"
                   "原对阵与场次编号已作废")
    notice = notice_head + "，请重新查看赛程。"
    # 被卸任的裁判必须把"请重新认领"并进**同一条**消息：拆成两条 = 同一个人为同一个
    # 事件收到两条通知。而裁判池就来自 _active_player_ids（见 referee.auto_assign_referees），
    # 所以他本来就已经在收件人里。
    referee_notice = notice_head + "；您之前认领的裁判场次也已取消，请重新认领。"

    # 收件人 = 在场名单 ∪ 房主 ∪ 被卸任的裁判 − 操作者自己：
    #   · 在场名单（PlayerStats.is_active 且账号未禁用）——没报名/已退赛/被禁用的账号
    #     根本不在里面，天然不会收到；
    #   · 房主：建房者不会自动报名（见 tournaments._create_tournament），"管理员帮某人
    #     建房、房主自己不参赛"时他不在名单里，却最该知道赛程被换了（退赛重排给房主
    #     发提醒也是这个口径）。他若已被禁用就跳过：`_transfer_ownership_from` 找不到
    #     可用候选人时会把房主留在原处，那种账号登录不进来，发了也永远看不到；
    #   · 被卸任的裁判：正常情况下必然已在名单里，这里再并一次纯属兜底 —— 万一哪天
    #     裁判池不再来自在场名单（数据不一致/规则变了），"请重新认领"也不能静默漏掉；
    #   · 减掉操作者自己：自己点的不必通知自己（与其他通知的 is_self 口径一致）。
    recipients: set[int] = set(players) | released_referees
    if (tournament.creator_id not in recipients
            and tournament.creator_id != user.id
            and (await db.execute(
                select(User.is_active).where(User.id == tournament.creator_id)
            )).scalar()):
        recipients.add(tournament.creator_id)
    recipients.discard(user.id)

    # 每次重排各发一条：**不做"覆盖上一条未读"的合并**。试过那样省消息，但会丢信息 ——
    # 第一次被卸任的裁判收到的是「…请重新认领」，第二次重排时新赛程还没有裁判
    # （released_referees 变空），那条带"请重新认领"的未读会被这条普通文案顶掉。
    # 连续快速重排时多几条同样的消息，比让成员漏掉"要重新认领"更划算。
    db.add_all([
        Notification(
            user_id=uid,
            tournament_id=tournament_id,
            # 与裁判那类 schedule_changed 分开：这条是"赛程换了"，不是"你的裁判没了"，
            # 混在一个 type 里以后想分别统计/分别设开关就只能靠 message 文本匹配。
            type="schedule_rescheduled",
            message=referee_notice if uid in released_referees else notice,
        )
        for uid in sorted(recipients)
    ])

    # 写回真实总场次（正常情况下就等于 M：一场都没开打，全部场次都是这次排出来的）。
    # 仍然按库里的真实行数写，是为了万一将来放开"允许重排已开打的赛事"时这里不用改。
    tournament.total_matches = (await db.execute(
        select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
    )).scalar() or M

    # 先提交再广播再审计（全仓统一）：订阅者收到 schedule_updated 后会立刻拉赛程，
    # 未提交的话读到的还是重排前的旧轮次；审计随后
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "schedule_updated"})
    await audit(
        user=user, action="tournament_reschedule",
        target_type="tournament", target_id=tournament_id,
        detail={"players": n, "matches": M, "replaced_matches": replaced_matches,
                "replaced_rounds": replaced_rounds,
                "released_referees": len(released_referees),
                # 收到「赛程已重排」站内消息的人数（在场全员 + 房主 − 操作者）
                "notified": len(recipients),
                "total_matches": tournament.total_matches,
                # 混双赛事重排后仍然是混双（人没变）
                "mixed_doubles": mixed_doubles,
                # 用上了哪一级避重历史（0 = 旧赛程+最近几场，1 = 只最近几场，2 = 不带）
                "history_level": history_level,
                # 这次重排打散名单用的种子：与开赛一样，可按它复现"谁跟谁打、怎么分组"
                "shuffle_seed": reschedule_shuffle_seed},
        ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
    )
    return {
        "ok": True,
        "players": n,
        "matches": M,
        "replaced_matches": replaced_matches,
        "replaced_rounds": replaced_rounds,
        "released_referees": len(released_referees),
        "total_matches": tournament.total_matches,
        "mixed_doubles": mixed_doubles,
    }


@router.post("/withdraw/{player_id}")
async def withdraw_player(
    tournament_id: int,
    player_id: int,
    request: Request,
    body: WithdrawBody = WithdrawBody(),
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        # 只要赛事自己的列：整行会把 5 个 selectin 集合（报名/场地/轮次/比赛/战绩）一起拉回来，
        # 而这些写路径（开赛/加赛/重排/退赛/结束）全都不看它们
        .options(lazyload('*')).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404)
    is_self = player_id == user.id
    # 房主可以代别人退赛；管理员/超管同样可以（与「编辑/重排/结束赛事」同一套权限口径）——
    # 组织者临时不在、或者现场就他一个人有手机时，别让整场赛事卡住。
    is_host = tournament.creator_id == user.id
    is_admin = user.role in ("admin", "superadmin")
    if not (is_self or is_host or is_admin):
        raise HTTPException(status_code=403, detail="无权操作")
    withdrew_by = "self" if is_self else ("host" if is_host else "admin")

    # self-withdraw before tournament starts: just cancel registration
    if is_self and tournament.status == TournamentStatus.OPEN:
        reg = await db.execute(
            select(Registration).where(
                Registration.tournament_id == tournament_id,
                Registration.user_id == user.id,
                Registration.is_active == True,
            )
        )
        r = reg.scalar_one_or_none()
        if not r:
            raise HTTPException(status_code=400, detail="未报名")
        r.is_active = False
        # 与 cancel-register 同一口径：取消/退赛都要记时间，否则「取消报名记录」里
        # 这条只能显示「时间未知」，和「老数据缺列」的兜底语义混淆
        r.cancelled_at = func.now()
        r.cancelled_by_id = user.id
        # 先提交再广播再审计（见 auth.update_profile 的说明）
        await db.commit()
        await manager.broadcast(tournament_id, {"type": "registration_updated"})
        await audit(user=user, action="tournament_withdraw", target_type="tournament", target_id=tournament.id,
                    detail={"player_id": player_id, "self": True, "phase": "open", "by": "self"},
                    ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
        return {"ok": True, "message": "已取消报名"}

    if tournament.status != TournamentStatus.ONGOING:
        raise HTTPException(status_code=400, detail="赛事未在进行中")

    stat = await db.execute(
        select(PlayerStats).where(
            PlayerStats.tournament_id == tournament_id,
            PlayerStats.user_id == player_id,
        )
    )
    ps = stat.scalar_one_or_none()
    if not ps:
        raise HTTPException(status_code=400, detail="选手不存在")

    # 退赛同时取消报名记录，保证报名列表/报名人数不再显示该选手。
    # 放在最前兜底：旧版本退赛只失效 PlayerStats、漏掉了 Registration，
    # 已退赛选手再次点击退出时也能清理残留的报名记录。
    reg = await db.execute(
        select(Registration).where(
            Registration.tournament_id == tournament_id,
            Registration.user_id == player_id,
            Registration.is_active == True,
        )
    )
    reg_record = reg.scalar_one_or_none()
    if reg_record:
        reg_record.is_active = False
        # 同上：开赛后退出也要记时间（取消报名记录接口按「有没有失效的 PlayerStats」
        # 区分它是「报名阶段取消」还是「赛中退赛」）
        reg_record.cancelled_at = func.now()
        # 操作者（本人 / 房主代 / 管理员代）——「取消/退赛记录」据此显示代言
        reg_record.cancelled_by_id = user.id

    if not ps.is_active:
        # 已退赛（如旧版本残留状态）：若本人仍是房主，先把房主转给剩余活跃选手，
        # 避免赛事处于"无房主"状态
        if tournament.creator_id == player_id:
            remaining_players = await db.execute(
                select(PlayerStats.user_id)
                .join(User, User.id == PlayerStats.user_id)
                .where(
                    PlayerStats.tournament_id == tournament_id,
                    PlayerStats.is_active == True,
                    PlayerStats.user_id != player_id,
                    User.is_active == True,   # 不把房主传给已禁用的账号
                ).limit(1)
            )
            first = remaining_players.scalar_one_or_none()
            if first:
                tournament.creator_id = first
        # 先提交再广播再审计（与本函数其它分支、以及全仓其它接口统一）：
        # 这条分支也在改状态（房主转移 + 报名记录失效），原先一条审计都不写 ——
        # 事后查「谁把房主转走了」只能看到一片空白。
        # 审计必须在广播之后：audit 遇到请求取消会向上抛，写在广播前会让这次广播被跳过。
        await db.commit()
        await manager.broadcast(tournament_id, {"type": "registration_updated"})
        await audit(user=user, action="tournament_withdraw", target_type="tournament", target_id=tournament.id,
                    detail={"player_id": player_id, "self": is_self, "phase": "already_withdrawn",
                            "creator_id": tournament.creator_id},
                    ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
        return {"ok": True, "message": "选手已退赛"}

    ps.is_active = False

    if not is_self:
        # 被人移出的人得知道发生了什么：否则他打开详情页只看到「报名」按钮，
        # 会以为是自己没报上或者被系统吞了
        db.add(Notification(
            user_id=player_id,
            tournament_id=tournament_id,
            type="registration_removed",
            message=f"你已被{'房主' if is_host else '管理员'}移出「{tournament.title}」的比赛。",
        ))

    # handle creator transfer
    if tournament.creator_id == player_id and body.new_creator_id:
        # 新房主必须是本赛事「当前在场」的选手，且不能是自己。
        # 原先只校验「该用户存在」，于是可以传任意用户 id（已退赛的、
        # 从没报名的、甚至自己），把房主转给一个不在场的人 ——
        # 前端虽然限制了候选范围，但那是客户端校验，接口必须自己兜住。
        if body.new_creator_id == player_id:
            raise HTTPException(status_code=400, detail="不能把房主转让给自己")
        ok_new = await db.execute(
            select(PlayerStats)
            .join(User, User.id == PlayerStats.user_id)
            .where(
                PlayerStats.tournament_id == tournament_id,
                PlayerStats.user_id == body.new_creator_id,
                PlayerStats.is_active == True,
                # 被禁用的账号登录不进来，不能当房主（否则赛事没人能推进流程）
                User.is_active == True,
            )
        )
        if ok_new.scalar_one_or_none() is None:
            raise HTTPException(status_code=400, detail="新房主必须是本赛事在场选手")
        tournament.creator_id = body.new_creator_id
    elif tournament.creator_id == player_id:
        remaining_players = await db.execute(
            select(PlayerStats.user_id)
            .join(User, User.id == PlayerStats.user_id)
            .where(
                PlayerStats.tournament_id == tournament_id,
                PlayerStats.is_active == True,
                PlayerStats.user_id != player_id,
                User.is_active == True,   # 同上：不把房主传给已禁用的账号
            ).limit(1)
        )
        first = remaining_players.scalar_one_or_none()
        if first:
            tournament.creator_id = first

    # 哪些轮次「已经开打了」= 该轮里**有任何一场不是 PENDING**（在打或已打完）。
    #
    # 必须按**比赛状态**判断，不能按 Round.status：全仓没有任何地方把轮次标成 FINISHED
    # （只有 start-round 会标 ONGOING），按轮次状态判断会把"已打完的轮次"当成没开打、
    # 整批删掉 —— 历史比分被抹掉而 PlayerStats 还留着分（对阵表和积分榜对不上，"第N场"
    # 也从 1 重来）。真实踩过，所以这里改成按比赛判：开打过的轮次冻结保留，
    # 一场没打的轮次才删掉重排。
    started_round_ids = {
        rid for (rid,) in (await db.execute(
            select(Match.round_id).where(
                Match.tournament_id == tournament_id,
                Match.status != MatchStatus.PENDING,
            ).distinct()
        )).all()
    }

    # 该赛事的比赛与配对各读一次：既要统计「冻结区有多少场」（决定这次还能补排多少场），
    # 也要找出「冻结轮次里含退赛者、还没打完」的悬空场次（要提醒房主），
    # 按轮次一条条查会多跑三四条 SQL。
    all_matches = (await db.execute(
        select(Match).where(Match.tournament_id == tournament_id).order_by(Match.id)
    )).scalars().all()
    matches_by_round: dict[int, list[Match]] = {}
    for m in all_matches:
        matches_by_round.setdefault(m.round_id, []).append(m)
    pairing_players = {
        p.id: (p.player_a_id, p.player_b_id)
        for p in (await db.execute(
            select(RoundPairing).join(Round, Round.id == RoundPairing.round_id)
            .where(Round.tournament_id == tournament_id)
        )).scalars().all()
    }

    all_rounds = await db.execute(
        select(Round).where(Round.tournament_id == tournament_id)
    )
    affected_referees = set()
    frozen_match_count = 0
    for r in all_rounds.scalars().all():
        if r.id in started_round_ids:
            r.is_frozen = True              # 开打过的轮次：编号与比赛原样保留
            frozen_match_count += len(matches_by_round.get(r.id, []))
            continue
        # 一场没打的轮次：整批删掉，稍后重排（先收被取消场次的在任裁判，好发通知）
        for m in matches_by_round.get(r.id, []):
            # 只通知在任裁判：已卸任者（referee_id 保留作历史）不需要重新认领
            if m.has_active_referee:
                affected_referees.add(m.referee_id)
            await db.execute(delete(MatchSupport).where(MatchSupport.match_id == m.id))
        await db.execute(delete(Match).where(Match.round_id == r.id))
        await db.execute(delete(RoundPairing).where(RoundPairing.round_id == r.id))
        await db.execute(delete(Round).where(Round.id == r.id))

    # 冻结轮次里「含退赛者、还没打完」的场次：整轮已经开打，不能为了一个人把这一轮删掉
    # （那会连带丢掉同轮已经产生的比分）。这些场次只能由房主现场处理（换人上 / 提前结束），
    # 所以下面给他发一条提醒，并把场次数写进审计和接口返回。
    stranded_matches = [
        m for rid in started_round_ids for m in matches_by_round.get(rid, [])
        if m.status != MatchStatus.FINISHED
        and player_id in (*pairing_players.get(m.pairing_a_id, ()),
                          *pairing_players.get(m.pairing_b_id, ()))
    ]

    # 本赛事已打完（冻结）轮次的搭档统计：重排出来的未开打轮次当然不能跟它们撞
    frozen_partner: dict = {}
    frozen_rounds = await db.execute(
        select(Round).where(Round.tournament_id == tournament_id, Round.is_frozen == True)
    )
    for r in frozen_rounds.scalars().all():
        pairings = await db.execute(select(RoundPairing).where(RoundPairing.round_id == r.id))
        for p in pairings.scalars().all():
            key = (p.player_a_id, p.player_b_id)
            frozen_partner[key] = frozen_partner.get(key, 0) + 1

    remaining = []
    stats = await db.execute(
        select(PlayerStats)
        .join(User, User.id == PlayerStats.user_id)
        .where(
            PlayerStats.tournament_id == tournament_id,
            PlayerStats.is_active == True,
            # 被禁用的账号不进重排：重排本来就是为了"人变了，重新排"，
            # 把登录不进来的人排进新的未开打轮次，等于制造打不了的比赛
            User.is_active == True,
        )
        # 与 start_tournament 同一口径：remaining 会直接喂给排程算法，
        # 顺序不同重排出来的对阵也不同。PlayerStats 没有 created_at，
        # 用 id 即等于「开赛时洗过牌、落库下来的名单顺序」（那批行就是按那个顺序建的）。
        .order_by(PlayerStats.id)
    )
    for s in stats.scalars().all():
        remaining.append(s.user_id)

    remaining_count = len(remaining)

    # ---- 混双赛事里有人退赛：男女不再相等，混双就打不成了 ----
    # 退赛**绝不能被这条拦住**（人已经退出去了，回滚成 400 只会让人退不掉），所以这里是
    # "自动降级回普通双打"，而不是报错：新的未开打轮次按普通双打排，已经在打/打完的
    # 混双场次原样保留（它们本来就成立，只是成镜花水月不再追加新的混双场）。
    # 先判"性别分布"，再判人数（<4 人会自动结束赛事，那条路径也不需要这个标记）。
    mixed_doubles_disabled = False
    mixed_doubles = bool(tournament.mixed_doubles)
    withdraw_genders: dict[int, str | None] = {}
    if mixed_doubles:
        withdraw_genders = await player_genders(db, remaining)
        if not mixed_doubles_available(withdraw_genders):
            tournament.mixed_doubles = False
            mixed_doubles = False
            mixed_doubles_disabled = True

    if remaining_count < 4:
        # 剩余人数不足 4 人，无法继续 2v2 比赛，自动结束赛事。
        # 未开打的轮次在上面已经删掉了（人不够，谁也打不了），所以这里**必须**把
        # total_matches 写回真实场次数 —— 否则详情页「共 N 场」会和对阵表对不上：
        # 实测 5 人 10 场连退两人，库里只剩 2 场，详情页却还写着「共 12 场」。
        tournament.status = TournamentStatus.FINISHED
        tournament.total_matches = (await db.execute(
            select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
        )).scalar() or 0
        # 先提交再广播：订阅者收到 tournament_finished 后会回查赛事状态，
        # 未提交的话读到的还是「进行中」
        await db.commit()
        await manager.broadcast(tournament_id, {"type": "tournament_finished"})
        # 审计放在提交**和广播之后**：写在提交前，业务事务一旦回滚就会留下
        # 「赛事已结束」的假日志；写在广播前，手机端提交后立刻切页导致的请求取消
        # 会让广播被直接跳过（audit 对取消是向上抛，见 core/audit.py）。
        # 两条都记：一条「谁退的赛」，一条「结束赛事」。
        await audit(user=user, action="tournament_withdraw", target_type="tournament", target_id=tournament.id,
                    detail={"player_id": player_id, "remaining": remaining_count,
                            "auto_finished": True, "reason": "players_below_4", "by": withdrew_by},
                    ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
        await audit(user=user, action="tournament_end", target_type="tournament", target_id=tournament.id,
                    detail={"auto": True, "reason": "players_below_4"},
                    ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
        return {"ok": True, "message": "剩余选手不足 4 人，赛事已自动结束"}

    # ---- 这次该补排多少场：计划总场次 − 冻结区已占用的场次 ----
    # 两个都不能省：
    #   · 基准用 plan_total_matches（创建/编辑/开赛/追加时写入，退赛重排只会把它往下调），
    #     不能用 total_matches —— 它会被重排写回「真实场次数」，于是每退一次都在上一次
    #     的基础上再叠一份（实测 8 人 14 场连退两人：14 → 20 → 27 场）；
    #   · 必须减掉冻结场次 —— 不然等于把一整份新赛程叠在已经打完的部分上
    #     （8 人 14 场打完 12 场后退一人 → 26 场、每人 14 场）。
    # 剩余额度不到一个「每人一档」的步长时就不补排（floor_valid_total 允许返回 0），
    # 赛事自然收尾；取「不超过额度」的档而不是就近，保证总场次**不会超过计划**。
    plan_total = tournament.plan_total_matches or tournament.total_matches
    if plan_total:
        budget = max(0, plan_total - frozen_match_count)
        # 同时受场地数分档上限约束（老数据 1 片场地计划 60 场时，退赛补排
        # 也不该再超回 30 以上）
        courts_count, _ = await _courts_and_roster(db, tournament_id)
        new_M = floor_valid_total(remaining_count, budget,
                                  max_total=max_total_matches(courts_count))
    else:
        # 从未设过计划场次（直接调接口建的赛事）：按剩余人数取最小可行档
        new_M = compute_match_count(remaining_count)

    # 跨赛事避重：重排出来的、一场没打的轮次也不该跟最近几场赛事撞车（见 RECENT_EVENT_HISTORY）。
    # 历史只影响打分、不改变每人目标场次；万一带着它排不出来，就退回「只带本赛事已冻结轮次」
    # 的那一级。**再排不出来也不能让退赛失败**（人已经退出去了，回滚成 400 只会让人退不掉）：
    # 退化成「这次不补排」，写进审计并提醒房主手动处理。
    new_rounds_data: list = []
    reschedule_history_level = None
    if tournament.schedule_mode == "court_first":
        # 「边打边排」模式：本来就只有一两场待打，退赛不需要重排赛程 ——
        # 删掉含退赛者的待打场次（上面已经删了）之后，按新人数直接补排即可。
        await jit_fill(db, tournament)
    elif new_M > 0:
        # 多场地赛事按轮级构造补排（与开赛/追加同口径）；退赛后人数可能不够开满场地，
        # 每轮场数会自动降级（见 scheduler.court_count_effective）
        use_rounds, per_round = await _round_engine_plan(db, tournament_id, remaining_count)
        recent_partner, recent_opponent, recent_match = await _load_history(
            db, await _recent_tournament_ids(db, tournament_id))
        partner_history: Counter = Counter(frozen_partner)
        partner_history.update(recent_partner)
        new_schedule, reschedule_history_level = _try_schedule(
            remaining, new_M,
            ((partner_history, recent_opponent, recent_match), (frozen_partner, {}, {})),
            per_round=(per_round if use_rounds else None),
            mixed_doubles=mixed_doubles, genders=withdraw_genders,
        )
        if new_schedule is None:
            logger.warning(
                "withdraw: 赛事 %s 剩 %d 人排不出 %d 场，本次不补排（退赛照常生效）",
                tournament_id, remaining_count, new_M,
            )
            new_M = 0
        else:
            # 与开赛/追加同口径：落库前随机翻边。重排出来的对阵同样带着「名单靠前者总在左队」
            # 的确定性偏置（remaining 是按 PlayerStats.id 排的名单），不翻边会把偏置带进新赛程
            new_rounds_data = compute_rounds(shuffle_sides(new_schedule), per_round)
            court_ids = await _court_ids(db, tournament_id)

    if new_rounds_data:
        if len(court_ids) >= 2:
            prior_counts = await _court_usage_counts(db, tournament_id, court_ids)
            new_rounds_data = plan_balanced_court_assignments(
                new_rounds_data, court_ids, prior_counts)
        last_num = (await db.execute(
            select(func.max(Round.round_number)).where(Round.tournament_id == tournament_id)
        )).scalar() or 0

        for round_idx, round_matches in enumerate(new_rounds_data, start=1):
            r = Round(
                tournament_id=tournament_id,
                round_number=last_num + round_idx,
                is_regenerated=True,
            )
            db.add(r)
            await db.flush()

            for court_idx, match_data in enumerate(round_matches):
                (pa_id, pb_id), (pc_id, pd_id), _plan_court, slot_id = match_data
                # 计划场地：轮内第 i 场预填第 i 片场地；开打那一刻还会按"此刻空着的"重分配
                court_id = court_ids[court_idx] if court_idx < len(court_ids) else None
                pairing_a = RoundPairing(round_id=r.id, player_a_id=pa_id, player_b_id=pb_id)
                pairing_b = RoundPairing(round_id=r.id, player_a_id=pc_id, player_b_id=pd_id)
                db.add(pairing_a)
                db.add(pairing_b)
                await db.flush()
                db.add(Match(
                    tournament_id=tournament_id,
                    round_id=r.id,
                    pairing_a_id=pairing_a.id,
                    pairing_b_id=pairing_b.id,
                    court_id=court_id,
                    time_slot_id=slot_id,
                ))

    if affected_referees:
        # 没补排新场次时别说「请重新认领」—— 已经没有可认领的场次了
        ref_msg = ("赛事赛程已调整，您之前认领的裁判场次已取消，请重新认领。"
                   if new_rounds_data
                   else "赛事赛程已调整，您之前认领的裁判场次已取消。")
        for ref_id in affected_referees:
            db.add(Notification(
                user_id=ref_id,
                tournament_id=tournament_id,
                type="schedule_changed",
                message=ref_msg,
            ))

    # 冻结轮次里还有「含退赛者、没打完」的场次：自动重排管不到（那一轮已经开打），
    # 只能房主现场处理。不提醒的话，房主只会看到名单少了一个人、对阵表上却还有他的比赛。
    if stranded_matches and tournament.creator_id != player_id:
        name_row = await db.execute(select(User.username).where(User.id == player_id))
        withdrawn_name = name_row.scalar_one_or_none() or "有选手"
        db.add(Notification(
            user_id=tournament.creator_id,
            tournament_id=tournament_id,
            type="schedule_changed",
            message=(f"{withdrawn_name} 已退赛，还有 {len(stranded_matches)} 场没打完的比赛"
                     "包含他（所在轮次已经开打，不能自动重排）。请现场处理：换人上场或提前结束赛事。"),
        ))

    # 混双因为这个人退出而不再成立（男女不再相等）：房主必须知道赛制被换了 ——
    # 否则他会一直以为后面还是混双，看到普通双打的对阵会以为排错了。
    if mixed_doubles_disabled and tournament.creator_id != player_id:
        db.add(Notification(
            user_id=tournament.creator_id,
            tournament_id=tournament_id,
            type="schedule_changed",
            message=("选手退出后男女人数不再相等，混双模式已自动切换为普通双打"
                     "（还没开打的场次已按普通双打重排）。"),
        ))

    # 把真实总场次写回 tournaments.total_matches（详情页「共 N 场」用它）：
    # 重排只删「未开打」的轮次、已结束的比赛保留着，所以它既不等于 new_M，也不等于计划值。
    # 例外是「边打边排」模式：那边库里永远只有"当前这一批"场次（其余还没排），
    # 写成真实行数会让详情页显示"共 2 场"，所以保持计划值不变。
    if tournament.schedule_mode != "court_first":
        tournament.total_matches = (await db.execute(
            select(func.count(Match.id)).where(Match.tournament_id == tournament_id)
        )).scalar() or new_M
        # 计划上限跟着**当前真实场次**走（只会往下、不会往上，见上面 budget 的算法）。
        # 不这么做的话档位会随人数整除约束来回跳：8 人 14 场打完 2 场退一人 → 9 场，
        # 再退一人时 6 人又能排满 12 场 → 又跳回 14 场（实测过），看起来像"人越退场次越多"。
        tournament.plan_total_matches = tournament.total_matches

    # 收尾：这次操作之后一场没打完的都不剩了（典型：剩余额度用尽、不再补排），
    # 赛事必须结束，否则会永远停在「进行中」。口径与记分路径的自动收尾一致。
    pending_left = (await db.execute(
        select(func.count(Match.id)).where(
            Match.tournament_id == tournament_id,
            Match.status != MatchStatus.FINISHED,
        )
    )).scalar() or 0
    auto_finished = False
    if pending_left == 0 and tournament.status != TournamentStatus.FINISHED:
        tournament.status = TournamentStatus.FINISHED
        auto_finished = True

    # 先提交再广播再审计：这里重排了赛程、通知了原裁判，订阅者收到后若立刻拉赛程，
    # 未提交的话会读到重排前的旧轮次；审计随后（见 auth.update_profile 的说明）
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "registration_updated"})
    if auto_finished:
        await manager.broadcast(tournament_id, {"type": "tournament_finished"})

    new_matches_count = sum(len(r) for r in new_rounds_data)
    await audit(user=user, action="tournament_withdraw", target_type="tournament", target_id=tournament.id,
                detail={"player_id": player_id, "remaining": remaining_count,
                        "new_creator_id": tournament.creator_id,
                        "plan_total_matches": plan_total,
                        "frozen_matches": frozen_match_count,
                        "new_matches": new_matches_count,
                        "stranded_matches": len(stranded_matches),
                        "auto_finished": auto_finished,
                        # 混双是否因这次退赛被降级（男女不再相等）
                        "mixed_doubles_disabled": mixed_doubles_disabled,
                        "by": withdrew_by,
                        # 用上了哪一级避重历史（0 = 冻结轮次+最近几场，1 = 只冻结轮次）
                        "history_level": reschedule_history_level},
                ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
    if auto_finished:
        await audit(user=user, action="tournament_end", target_type="tournament", target_id=tournament.id,
                    detail={"auto": True, "reason": "all_matches_finished"},
                    ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))

    if stranded_matches:
        message = (f"选手已退出；还有 {len(stranded_matches)} 场未打完的比赛包含他"
                   "（所在轮次已开打，无法自动重排），已提醒房主处理")
    elif auto_finished:
        message = "选手已退出，比赛已全部打完，赛事自动结束"
    elif not new_matches_count:
        message = "选手已退出（剩余额度已排满，不再补排新场次）"
    elif mixed_doubles_disabled:
        message = "选手已退出；男女人数不再相等，混双已自动切换为普通双打"
    else:
        message = "选手已退出"
    return {
        "ok": True,
        "message": message,
        "remaining": remaining_count,
        "new_matches": new_matches_count,
        "frozen_matches": frozen_match_count,
        "stranded_matches": len(stranded_matches),
        "auto_finished": auto_finished,
        "mixed_doubles_disabled": mixed_doubles_disabled,
    }



@router.post("/end-tournament")
async def end_tournament(
    tournament_id: int,
    request: Request,
    data: "EndTournamentIn | None" = None,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    # 行锁：与「比赛全部打完自动收尾」串行化。否则两条路径可能都读到 ongoing 各自收尾，
    # 结果是两条 tournament_end 审计（一条 title、一条 auto）+ 两次广播。
    # 同时也与正在记分的请求（它们持赛事的 FOR SHARE 锁）互斥，保证不会改到一半就被结束。
    t = await db.execute(
        select(Tournament).where(Tournament.id == tournament_id)
        # 只要赛事自己的列：整行会把 5 个 selectin 集合（报名/场地/轮次/比赛/战绩）一起拉回来，
        # 而这些写路径（开赛/加赛/重排/退赛/结束）全都不看它们
        .options(lazyload('*')).with_for_update()
    )
    tournament = t.scalar_one_or_none()
    if not tournament:
        raise HTTPException(status_code=404)
    # 提前结束赛事：创建者、管理员或超级管理员（兜底：房主临时不在也能收尾）
    if tournament.creator_id != user.id and user.role not in ("admin", "superadmin"):
        raise HTTPException(status_code=403, detail="只有赛事创建者、管理员或超级管理员可以结束赛事")
    if tournament.status != TournamentStatus.ONGOING:
        raise HTTPException(status_code=400, detail="只能结束进行中的赛事")
    tournament.status = TournamentStatus.FINISHED
    # 结束确认弹窗里顺手填了球数 → 同一个事务里把费用也结算掉（与 status 一起提交）；
    # 没填（或自动收尾路径）则留空，结束后在详情页「费用结算」卡片里补填
    settlement = None
    settlement_updated = False
    if data is not None and data.ball_count is not None:
        settlement, settlement_updated = await apply_settlement(
            db, tournament, ball_count=data.ball_count, court_count=data.court_count,
        )
        if settlement.created_by_id is None:
            settlement.created_by_id = user.id
    # 先提交再广播，避免订阅者回查时赛事状态还是「进行中」
    await db.commit()
    await manager.broadcast(tournament_id, {"type": "tournament_finished"})
    if settlement is not None:
        await manager.broadcast(tournament_id, settlement_broadcast(settlement, settlement_updated))
    # 审计放最后（提交 + 广播之后）：写在提交前，提交失败会留下「赛事已结束」的假日志；
    # 写在广播前，手机端提交后立刻切页导致的请求取消会让广播被跳过。
    await audit(user=user, action="tournament_end", target_type="tournament", target_id=tournament.id,
                detail={"title": tournament.title}, ip=get_client_ip(request), user_agent=request.headers.get("user-agent"))
    if settlement is not None:
        await audit(
            user=user, action="tournament_settlement", target_type="tournament", target_id=tournament.id,
            detail={
                "updated": settlement_updated,
                "court_count": settlement.court_count,
                "court_price_cents": settlement.court_price_cents,
                "ball_count": settlement.ball_count,
                "ball_price_cents": settlement.ball_price_cents,
                "extra_fee_cents": sum(
                    max(0, int(f.get("amount_cents") or 0))
                    for f in (settlement.extra_fees or [])
                ),
                "total_cents": settlement.total_cents,
                "per_person_cents": settlement.per_person_cents,
                "participant_count": settlement.participant_count,
                "via": "end_tournament",
            },
            ip=get_client_ip(request), user_agent=request.headers.get("user-agent"),
        )
    return {"ok": True, "settled": settlement is not None}
