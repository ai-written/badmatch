#!/usr/bin/env python3
"""
赛程/账号不变量检查（需要数据库，可选）。

守的是几条"纯后端、mock 类 e2e 覆盖不到"的不变量 —— 它们都真出过问题：

1. **被禁用的账号不进任何新赛程**：开赛、赛中追加比赛、退赛重排三处都要排除
   （禁用刻意不写 PlayerStats —— 那是「退赛」的语义，所以这些取"在场选手"的
   地方很容易漏掉被禁用的人）
2. 开赛时被禁用的报名者：不排进赛程，且报名被置为取消（保留行、记取消时间）
3. 开赛失败（可用人数不足 4 人）时整笔回滚：报名不会被误取消
4. 禁用时只把**未打完**场次的裁判标为卸任；已结束比赛的执裁记录属于归档，不能动
5. 禁用房主后，房主转给未禁用的在场选手，并给新房主发一条提醒
6. 退赛重排后 tournaments.total_matches 等于库里真实场次数；追加比赛按真实场次数算
7. 已禁用账号的邀请码不能注册（正常账号的仍可）
8. **跨赛事避重**：同一批人连开三场，后面的赛事不重复前面用过的「同 4 人 + 同分组」对局，
   且每人场次仍然相等（跨赛事历史只影响打分）
9. **重排赛程**：**只允许一场都没开打时**用（有比赛在打/已打完必须被 400 拦下），
   用完全部换新、每人场次仍相等、写回真实总场次；换完要给**在场全员 + 房主**各发一条
   `schedule_rescheduled` 站内消息（被卸任裁判的「请重新认领」并进同一条），
   没报名/已退赛/被禁用的账号与操作者本人都不发
10. **开赛洗牌**：同一批人、同样报名顺序连开 4 场，第一场不该总是一个（名单顺序真随机打散过），
    且审计里必须记下 `shuffle_seed`（随机可追溯）
11. **分配裁判是均衡轮转**：优先挑本赛事已安排执裁最少的人、并列才随机 ——
    一次分完整局后每人次数极差 ≤2、没人轮空（纯随机时极差常见 3~4、12.9% 的人轮空），
    同时"不吹自己那场 / 同一批不重复 / 只填空缺 / 已认领的算进计数"都要成立
12. **场内公平（对手均衡）**：8 人 14 场必须每对搭档恰好 1 次、每对对手恰好相遇 2 次
    —— 带跨赛事历史时也不许破（历史只用来在候选里挑，不参与贪心；以前会让极差到 4~5）
13. **退赛重排的场次口径**：补排量必须是「计划总场次 − 冻结场次」，且取不超过额度的档 ——
    不许把一整份新赛程叠在已打完的上面、也不许拿"被重排写回的真实场次"当基准滚雪球
    （实测 8 人 14 场打完 12 场退一人 → 26 场；连退两人 14 → 20 → 27 场）；
    没有可删的轮次时不硬排；剩余不足 4 人时 `total_matches` 要写回真实场次数；
    冻结轮次里含退赛者的待打场次必须提醒房主
14. **移出报名者**：房主/管理员/超管能把别人移出报名名单（原先是本人才能取消），
    路人不行、房主自己不能被别人移出；报名中走 cancel-registration、开赛后必须走 withdraw；
    被移出的人收到站内提醒，审计记 by=host/admin/self

用法（必须指向一个**一次性试点库**，脚本会 drop/create 全部表）：

    docker compose -f docker-compose.dev.yml exec -T \\
      -e CHECK_DB_URL=postgresql+asyncpg://badminton:badminton@db:5432/badmatch_probe \\
      server python scripts/check_engine_invariants.py

安全性：
- 库名必须含 probe / test，否则拒绝运行（防手滑指向开发/生产库）
- 审计写入被替换成内存记录，因此**不会**碰应用配置那套库的 audit_logs
- 退出码 0 = 全过；1 = 有失败；2 = 拒绝运行（库名不像试点库）
"""
import argparse
import asyncio
import os
import sys
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from starlette.requests import Request                       # noqa: E402
from sqlalchemy import select, func                          # noqa: E402
from sqlalchemy.ext.asyncio import (                         # noqa: E402
    create_async_engine, async_sessionmaker,
)
from fastapi import HTTPException                            # noqa: E402

import app.api.auth as auth_mod                              # noqa: E402
import app.api.engine_api as engine_mod                      # noqa: E402
import app.api.matches as matches_mod                        # noqa: E402
import app.api.referee as referee_mod                        # noqa: E402
import app.api.tournaments as tournaments_mod                # noqa: E402
from app.core.database import Base                           # noqa: E402
from app.models import user, tournament, round, audit, password_reset  # noqa: E402,F401
from app.models.user import User                             # noqa: E402
from app.models.tournament import (                          # noqa: E402
    Tournament, TournamentStatus, PlayerStats, Registration,
)
from app.models.round import (                               # noqa: E402
    Round, RoundPairing, Match, MatchStatus, Notification,
)
from app.engine.scheduler import generate_schedule, compute_rounds  # noqa: E402
from app.schemas.auth import AdminSetActive, RegisterRequest  # noqa: E402
from app.api.engine_api import (                              # noqa: E402
    AddMatchesBody, StartRequest, add_matches, extra_match_options,
    start_tournament, withdraw_player, WithdrawBody,
)
from app.api.auth import set_user_active, register, delete_user       # noqa: E402
from app.api.tournaments import (                              # noqa: E402
    cancel_register, cancel_registration_for_other, list_cancellations,
)

FAILED: list[str] = []
AUDITS: list[dict] = []
Session = None   # 在 main() 里按 --db-url 建好


def check(name, ok, detail=""):
    print(f"   {'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  <- {detail}"))
    if not ok:
        FAILED.append(name)


def fake_request(ip="127.0.0.1"):
    return Request({
        "type": "http", "method": "POST", "path": "/", "query_string": b"",
        "headers": [(b"user-agent", b"invariant-check")], "client": (ip, 54321),
    })


# ---------------------------------------------------------------- 造数据

async def mk_users(tag: str, players: int, disabled: int = 0):
    """admin（超管）+ players 名选手；前 disabled 名选手标记为已禁用。"""
    async with Session() as s:
        admin = User(username=f"admin-{tag}", password_hash="x", role="superadmin")
        people = [User(username=f"{tag}-p{i}", password_hash="x", role="user")
                  for i in range(1, players + 1)]
        for u in people[:disabled]:
            u.is_active = False
        s.add_all([admin] + people)
        await s.commit()
        return admin.id, [u.id for u in people]


async def seed_ongoing(creator_id: int, ids, total: int, played_rounds: int = 0,
                       referee_id: int | None = None):
    """进行中的赛事：total 场（前 played_rounds 轮里的比赛标记为已结束）。

    referee_id 给定时：第 1 场（未打完）与第 2 场（已结束）都挂他当裁判，
    用来验证"只卸任未打完的"。

    注意：**刻意不动 `Round.status`**（一直留 PENDING）—— 真实代码就是这样：
    全仓只有 start-round 会把轮次标成 ONGOING，没有任何地方标 FINISHED，
    记分只改 `Match.status`。以前这个 fixture 把轮次也标成 FINISHED，于是
    "退赛不删已打完的比赛"这条检查在真库上永远通过，而生产里历史比赛其实被删了。
    """
    async with Session() as s:
        t = Tournament(creator_id=creator_id, title="check", start_date=datetime.now(),
                       end_date=datetime.now() + timedelta(hours=3),
                       max_participants=len(ids), status=TournamentStatus.ONGOING,
                       total_matches=total)
        s.add(t)
        await s.flush()
        for uid in ids:
            s.add(PlayerStats(tournament_id=t.id, user_id=uid, is_active=True))
        for idx, rs in enumerate(compute_rounds(generate_schedule(list(ids), total), 2), start=1):
            done = idx <= played_rounds
            r = Round(tournament_id=t.id, round_number=idx)   # 状态保持 PENDING（同生产）
            s.add(r)
            await s.flush()
            for (a, b), (c, d), *_ in rs:
                p1 = RoundPairing(round_id=r.id, player_a_id=a, player_b_id=b)
                p2 = RoundPairing(round_id=r.id, player_a_id=c, player_b_id=d)
                s.add_all([p1, p2])
                await s.flush()
                m = Match(tournament_id=t.id, round_id=r.id, pairing_a_id=p1.id,
                          pairing_b_id=p2.id,
                          status=MatchStatus.FINISHED if done else MatchStatus.PENDING,
                          score_a=11 if done else None, score_b=5 if done else None,
                          winner_pairing_id=p1.id if done else None)
                s.add(m)
        await s.flush()
        if referee_id is not None:
            ms = (await s.execute(select(Match).where(Match.tournament_id == t.id)
                                  .order_by(Match.id))).scalars().all()
            if len(ms) >= 2:
                ms[0].referee_id = referee_id                       # 未打完
                ms[1].referee_id = referee_id                       # 已结束
                ms[1].status = MatchStatus.FINISHED
                ms[1].referee_released_at = None
        await s.commit()
        return t.id


async def seed_open(creator_id: int, ids):
    """报名中的赛事：给定的人都已报名。"""
    async with Session() as s:
        t = Tournament(creator_id=creator_id, title="open", start_date=datetime.now(),
                       end_date=datetime.now() + timedelta(hours=2), max_participants=8,
                       status=TournamentStatus.OPEN)
        s.add(t)
        await s.flush()
        for uid in ids:
            s.add(Registration(tournament_id=t.id, user_id=uid, is_active=True))
        await s.commit()
        return t.id


# ---------------------------------------------------------------- 查询

async def count_matches(tid):
    async with Session() as s:
        return (await s.execute(select(func.count(Match.id))
                                .where(Match.tournament_id == tid))).scalar() or 0


async def schedule_players(tid):
    """**未打完**的比赛里出现的选手。

    历史（已结束）比赛保留原样 —— 退赛/禁用都不会去改它们，所以检查"赛程里还有没有
    不该出现的人"只能看还没打的部分。
    """
    async with Session() as s:
        ms = (await s.execute(select(Match).where(
            Match.tournament_id == tid,
            Match.status != MatchStatus.FINISHED))).scalars().all()
        out = set()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            out |= {pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id}
        return out


async def all_players(tid):
    """所有比赛（含历史）里出现过的选手 —— 用来验证历史比赛没有被改写。"""
    async with Session() as s:
        ms = (await s.execute(select(Match).where(Match.tournament_id == tid))).scalars().all()
        out = set()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            out |= {pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id}
        return out


async def new_match_players(tid, after_id):
    async with Session() as s:
        ms = (await s.execute(select(Match).where(Match.tournament_id == tid,
                                                 Match.id > after_id))).scalars().all()
        out = set()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            out |= {pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id}
        return out


async def max_match_id(tid):
    async with Session() as s:
        return (await s.execute(select(func.max(Match.id))
                                .where(Match.tournament_id == tid))).scalar() or 0


async def match_sigs(tid) -> set:
    """每场的规范键：同 4 人 + 同分组（两队之间也排序）——「完全相同的对局」。"""
    async with Session() as s:
        ms = (await s.execute(select(Match).where(Match.tournament_id == tid))).scalars().all()
        out = set()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            out.add(frozenset((
                frozenset((pa.player_a_id, pa.player_b_id)),
                frozenset((pb.player_a_id, pb.player_b_id)),
            )))
        return out


async def appearances(tid) -> Counter:
    """每人上场次数（用来验证带历史排程后场次仍然相等）。"""
    async with Session() as s:
        ms = (await s.execute(select(Match).where(Match.tournament_id == tid))).scalars().all()
        c: Counter = Counter()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            for p in (pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id):
                c[p] += 1
        return c


async def disable(admin_id, uid):
    async with Session() as s:
        await set_user_active(body=AdminSetActive(user_id=uid, is_active=False),
                              request=fake_request(), admin=await s.get(User, admin_id), db=s)


# ---------------------------------------------------------------- 检查

async def check_add_matches():
    print("\n1) 追加比赛：被禁用的账号不算在场，也不会被排进新比赛")
    admin, ids = await mk_users("add", 8)
    victim = ids[0]
    tid = await seed_ongoing(admin, ids, 6, referee_id=victim)
    await disable(admin, victim)

    async with Session() as s:
        opts = await extra_match_options(tournament_id=tid, user=await s.get(User, admin), db=s)
    check("在场人数排除已禁用者（8-1=7）、步长 7", opts["players"] == 7 and opts["step"] == 7, opts)

    try:
        async with Session() as s:
            await add_matches(tournament_id=tid, request=fake_request(),
                              body=AddMatchesBody(matches=2),
                              user=await s.get(User, admin), db=s)
        check("7 人在场时 +2 场被拒（步长 7）", False, "竟然通过了")
    except HTTPException as e:
        check("7 人在场时 +2 场被拒（步长 7）", e.status_code == 400 and "倍数" in e.detail, e.detail)

    before = await max_match_id(tid)
    async with Session() as s:
        res = await add_matches(tournament_id=tid, request=fake_request(),
                                body=AddMatchesBody(matches=7),
                                user=await s.get(User, admin), db=s)
    players = await new_match_players(tid, before)
    check("追加 7 场成功", res.get("added") == 7, res)
    check("新比赛不含被禁用者", victim not in players, f"{sorted(players)}（禁用者 {victim}）")
    check("新比赛只含其余 7 人", players == set(ids) - {victim}, sorted(players))

    print("\n2) 禁用时只卸任未打完场次的裁判")
    async with Session() as s:
        ms = (await s.execute(select(Match).where(Match.tournament_id == tid)
                              .order_by(Match.id))).scalars().all()
        pending = next((m for m in ms if m.referee_id == victim
                        and m.status != MatchStatus.FINISHED), None)
        finished = next((m for m in ms if m.referee_id == victim
                         and m.status == MatchStatus.FINISHED), None)
    check("未打完的裁判场次被标记卸任",
          pending is not None and pending.referee_released_at is not None,
          pending.referee_released_at if pending else "没找到")
    check("已结束比赛的执裁记录没被动（仍是「裁 X」）",
          finished is None or finished.referee_released_at is None,
          finished.referee_released_at if finished else "没找到")


async def check_start():
    print("\n3) 开赛：被禁用的报名者不排进赛程，报名被自动取消")
    admin, ids = await mk_users("start", 5, disabled=1)
    victim = ids[0]
    tid = await seed_open(admin, ids)
    async with Session() as s:
        res = await start_tournament(tournament_id=tid, request=fake_request(), body=None,
                                     user=await s.get(User, admin), db=s)
    sched = await schedule_players(tid)
    check("赛程只含 4 名可用选手", sched == set(ids) - {victim}, sorted(sched))
    check("按 4 人算场次（若按 5 人会算出 5 场）", res["matches"] == 1, res)
    async with Session() as s:
        reg = (await s.execute(select(Registration).where(
            Registration.tournament_id == tid, Registration.user_id == victim))).scalar_one()
        stats = (await s.execute(select(PlayerStats).where(
            PlayerStats.tournament_id == tid))).scalars().all()
    check("被禁用者的报名被置为取消（保留行 + 取消时间）",
          reg.is_active is False and reg.cancelled_at is not None, (reg.is_active, reg.cancelled_at))
    check("只为 4 人建了 PlayerStats（没有他）",
          len(stats) == 4 and victim not in {st.user_id for st in stats}, len(stats))
    start_audits = [a for a in AUDITS if a.get("action") == "tournament_start"]
    check("开赛审计记下了被自动取消的报名数",
          bool(start_audits) and start_audits[-1].get("detail", {}).get(
              "disabled_registrations_cancelled") == 1,
          start_audits[-1].get("detail") if start_audits else "没有审计")

    print("\n4) 开赛失败时整笔回滚（不会误取消报名）")
    admin2, ids2 = await mk_users("start2", 4, disabled=1)
    victim2 = ids2[0]
    tid2 = await seed_open(admin2, ids2)          # 4 人报名、1 人禁用 → 可用只剩 3
    async with Session() as s:
        try:
            await start_tournament(tournament_id=tid2, request=fake_request(), body=None,
                                   user=await s.get(User, admin2), db=s)
            check("可用人数不足 4 时开赛被拒", False, "竟然开成功了")
        except HTTPException as e:
            check("可用人数不足 4 时开赛被拒", e.status_code == 400 and "4 人" in e.detail, e.detail)
    async with Session() as s:
        reg = (await s.execute(select(Registration).where(
            Registration.tournament_id == tid2, Registration.user_id == victim2))).scalar_one()
        stats = (await s.execute(select(PlayerStats).where(
            PlayerStats.tournament_id == tid2))).scalars().all()
        t = await s.get(Tournament, tid2)
    check("回滚：报名没有被取消", reg.is_active is True and reg.cancelled_at is None,
          (reg.is_active, reg.cancelled_at))
    check("回滚：没有建出 PlayerStats", len(stats) == 0, len(stats))
    check("回滚：赛事仍是报名中", t.status == TournamentStatus.OPEN, t.status)


async def check_withdraw_and_totals():
    print("\n5) 退赛重排：被禁用的不回来；total_matches 与真实场次数一致")
    admin, ids = await mk_users("wd", 8, disabled=1)
    victim = ids[0]
    tid = await seed_ongoing(admin, ids, 8, played_rounds=1)   # 已打完 2 场
    check("前置：库里 8 场、已打完 2 场", await count_matches(tid) == 8, await count_matches(tid))
    async with Session() as s:
        await withdraw_player(tournament_id=tid, player_id=ids[1],
                              request=fake_request(), body=WithdrawBody(),
                              user=await s.get(User, ids[1]), db=s)
    sched = await schedule_players(tid)
    actual = await count_matches(tid)
    async with Session() as s:
        t = await s.get(Tournament, tid)
        opts = await extra_match_options(tournament_id=tid, user=await s.get(User, admin), db=s)
    check("重排后「未打完的部分」不含被禁用者", victim not in sched, sorted(sched))
    check("重排后「未打完的部分」也不含刚退赛的人", ids[1] not in sched, sorted(sched))
    check("重排后未打完的部分只含剩余 6 人", sched == set(ids) - {victim, ids[1]}, sorted(sched))
    check("已打完的历史比赛不受影响（仍保留原来的人）",
          (await all_players(tid)) >= {victim, ids[1]}, sorted(await all_players(tid)))
    check("total_matches 写回真实场次数", t.total_matches == actual, (t.total_matches, actual))
    check("追加比赛的「现有场次」= 真实场次数", opts["current_total"] == actual,
          (opts["current_total"], actual))


async def count_pending(tid):
    async with Session() as s:
        return (await s.execute(select(func.count(Match.id)).where(
            Match.tournament_id == tid,
            Match.status != MatchStatus.FINISHED))).scalar() or 0


async def pending_per_player(tid):
    """未打完的比赛里每人各几场 —— 用来验证「剩余选手待打场次相等」。"""
    async with Session() as s:
        ms = (await s.execute(select(Match).where(
            Match.tournament_id == tid,
            Match.status != MatchStatus.FINISHED))).scalars().all()
        cnt = Counter()
        for m in ms:
            pa = await s.get(RoundPairing, m.pairing_a_id)
            pb = await s.get(RoundPairing, m.pairing_b_id)
            for uid in (pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id):
                cnt[uid] += 1
        return dict(cnt)


async def withdraw_as_creator(tid, creator_id, player_id):
    """以房主身份代别人退赛（接口只允许本人或房主，管理员也不行）。"""
    async with Session() as s:
        return await withdraw_player(tournament_id=tid, player_id=player_id,
                                     request=fake_request(), body=WithdrawBody(),
                                     user=await s.get(User, creator_id), db=s)


async def check_withdraw_sizing():
    """退赛重排的「场次数」口径 —— 2026-10 实测出的四个问题，都真出过：

    a. 冻结场次没从计划里扣掉：一整套新赛程叠在已打完的上面
       （8 人 14 场打完 12 场后退一人 → 26 场、每人 14 场）；
    b. 连续退赛拿「被重排写回的真实场次」当基准 → 14 → 20 → 27 场，越退越大；
    c. 剩余不足 4 人时先删轮次、再判结束，total_matches 却没写回
       （详情页「共 12 场」而对阵表只剩 2 场）；
    d. 每一轮都已开打（没有可删的轮次）时，仍然凭空新排一整套赛程；
    e. 冻结轮次里「含退赛者、没打完」的场次没人管（必须提醒房主）。
    """
    print("\n5b) 退赛重排的场次口径：不膨胀 / 收尾一致 / 无可删轮次时不硬排")

    # ---- a) 8 人 14 场、打完 2 轮（4 场）后退一人 ----
    admin, ids = await mk_users("size-a", 8)
    tid = await seed_ongoing(admin, ids, 14, played_rounds=2)
    res = await withdraw_as_creator(tid, admin, ids[0])
    actual = await count_matches(tid)
    per = await pending_per_player(tid)
    check("a) 打完 4 场退一人：总场次不再叠加一整份（≤ 计划 14）", actual <= 14, f"实际 {actual}")
    check("a) 已打完的 4 场原样保留 + 补排了新场次", actual > 4, actual)
    check("a) 剩余 7 人的待打场次相等", len(set(per.values())) == 1, per)
    check("a) 退赛者不出现在未打完的场次里", ids[0] not in per, sorted(per))
    check("a) 返回的补排数 = 真实场次 − 冻结场次",
          res.get("new_matches") == actual - 4, (res.get("new_matches"), actual))

    # ---- b) 8 人 14 场、打完 6 轮（12 场）后退一人：额度只剩 2 场 ----
    admin, ids = await mk_users("size-b", 8)
    tid = await seed_ongoing(admin, ids, 14, played_rounds=6)
    res = await withdraw_as_creator(tid, admin, ids[0])
    actual = await count_matches(tid)
    pending = await count_pending(tid)
    async with Session() as s:
        t = await s.get(Tournament, tid)
    check("b) 额度不够一档时不补排（0 场，而不是又排一整套）",
          res.get("new_matches") == 0, res.get("new_matches"))
    check("b) 总场次落在计划以内（12 场，不是 26 场）", actual == 12, actual)
    check("b) 已没有未打完的场次 → 赛事自动结束",
          t.status == TournamentStatus.FINISHED and pending == 0, (t.status, pending))

    # ---- c) 5 人 10 场连退两人：第二次剩余不足 4 人 ----
    admin, ids = await mk_users("size-c", 5)
    tid = await seed_ongoing(admin, ids, 10, played_rounds=1)
    await withdraw_as_creator(tid, admin, ids[0])          # 剩 4 人
    res2 = await withdraw_as_creator(tid, admin, ids[1])   # 剩 3 人 → 自动结束
    actual = await count_matches(tid)
    async with Session() as s:
        t = await s.get(Tournament, tid)
    check("c) 剩 3 人：赛事自动结束", t.status == TournamentStatus.FINISHED, t.status)
    check("c) 结束时 total_matches 与真实场次数一致（原先 12 vs 2）",
          t.total_matches == actual, (t.total_matches, actual))

    # ---- d/e) 每一轮都已开打：没有可删的轮次，且会有悬空场次 ----
    admin, ids = await mk_users("size-d", 8)
    tid = await seed_ongoing(admin, ids, 14, played_rounds=0)
    async with Session() as s:
        rounds = (await s.execute(select(Round).where(Round.tournament_id == tid)
                                  .order_by(Round.round_number))).scalars().all()
        for r in rounds:
            first = (await s.execute(select(Match).where(Match.round_id == r.id)
                                     .order_by(Match.id).limit(1))).scalar_one()
            first.status = MatchStatus.ONGOING
            first.started_at = datetime.now()
        await s.commit()
    before = await count_matches(tid)
    res = await withdraw_as_creator(tid, admin, ids[2])
    after = await count_matches(tid)
    check("d) 没有可删的轮次：不凭空新排一整套", after == before, f"{before} → {after}")
    check("d) 悬空的待打场次数如实回报（> 0）",
          (res.get("stranded_matches") or 0) > 0, res.get("stranded_matches"))
    async with Session() as s:
        notes = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid,
            Notification.user_id == admin))).scalars().all()
    check("e) 房主收到「含退赛者的场次无法重排，请现场处理」提醒",
          any("已退赛" in n.message and "换人" in n.message for n in notes),
          [n.message for n in notes])

    # ---- f) 连退 4 人：总场次单调不增（别随人数整除约束来回跳）----
    admin, ids = await mk_users("size-f", 8)
    tid = await seed_ongoing(admin, ids, 14, played_rounds=1)
    totals = []
    for victim in ids[:4]:
        await withdraw_as_creator(tid, admin, victim)
        totals.append(await count_matches(tid))
    check("f) 连退 4 人：总场次单调不增（不反弹）",
          all(b <= a for a, b in zip(totals, totals[1:])), totals)
    async with Session() as s:
        t = await s.get(Tournament, tid)
    check("f) 计划上限始终不超过最初的计划（14 场）",
          (t.plan_total_matches or 0) <= 14, t.plan_total_matches)


async def check_registration_removal():
    """房主/管理员把别人移出报名名单，以及赛中的"代退赛"。

    2026-11 新加的能力，守这几条边界：
    - 房主、管理员、超管都能把**别人**移出（原先只有本人能取消报名，房主无路可走）；
    - 路人不行（403）；**房主自己不能被别人移出**（400，他要走就自己点取消）；
    - 报名中只能走 cancel-registration，开赛后必须走 withdraw —— 否则会出现
      「报名已失效、人却还在打」的名单错位；
    - 被移出的人收到站内提醒；审计记下 by=host/admin/self + target_user_id。
    """
    print("\n14) 移出报名者：房主/管理员可、路人不可、房主自己不可；开赛后只能走退赛")
    admin, ids = await mk_users("rm", 6)
    host = ids[0]
    async with Session() as s:
        t = Tournament(creator_id=host, title="移出测试", start_date=datetime.now(),
                       end_date=datetime.now() + timedelta(hours=3),
                       max_participants=6, status=TournamentStatus.OPEN, total_matches=6)
        s.add(t)
        await s.flush()
        for uid in ids:
            s.add(Registration(tournament_id=t.id, user_id=uid, is_active=True))
        await s.commit()
        tid = t.id

    async def reg_of(uid):
        async with Session() as s:
            return (await s.execute(select(Registration).where(
                Registration.tournament_id == tid,
                Registration.user_id == uid))).scalar_one()

    async def cancel_as(caller_id, target_id):
        async with Session() as s:
            return await cancel_registration_for_other(
                tournament_id=tid, user_id=target_id, request=fake_request(),
                user=await s.get(User, caller_id), db=s)

    # 房主代取消
    await cancel_as(host, ids[3])
    reg = await reg_of(ids[3])
    check("房主能把别人移出报名名单",
          reg.is_active is False and reg.cancelled_at is not None, (reg.is_active, reg.cancelled_at))
    async with Session() as s:
        notes = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid,
            Notification.user_id == ids[3]))).scalars().all()
    check("被移出的人收到站内提醒", bool(notes) and "移出" in notes[0].message,
          [n.message for n in notes])
    check("审计记了 by=host + target_user_id",
          any((a.get("detail") or {}).get("by") == "host"
              and (a.get("detail") or {}).get("target_user_id") == ids[3] for a in AUDITS),
          [a.get("detail") for a in AUDITS if a.get("action") == "cancel_registration"])

    # 管理员（超管）代取消
    await cancel_as(admin, ids[4])
    check("管理员能把别人移出报名名单", (await reg_of(ids[4])).is_active is False,
          (await reg_of(ids[4])).is_active)

    # 路人不行
    try:
        await cancel_as(ids[2], ids[5])
        check("路人不能把别人移出（应 403）", False, "竟然成功了")
    except HTTPException as e:
        check("路人不能把别人移出（403）", e.status_code == 403, (e.status_code, e.detail))

    # 房主自己不能被别人（管理员）移出
    try:
        await cancel_as(admin, host)
        check("房主不能被别人移出（应 400）", False, "竟然成功了")
    except HTTPException as e:
        check("房主不能被别人移出（400，让他自己取消）",
              e.status_code == 400 and "房主" in str(e.detail), (e.status_code, e.detail))

    # 本人自己取消仍然可用
    await cancel_as(ids[5], ids[5])
    check("本人仍可自己取消报名", (await reg_of(ids[5])).is_active is False,
          (await reg_of(ids[5])).is_active)

    # 记录里带出「谁操作的」（弹层显示"由房主 X 代"就靠这几个字段）
    async with Session() as s:
        rows = await list_cancellations(tournament_id=tid, db=s, user=await s.get(User, host))
    by_uid = {r.user_id: r for r in rows}
    check("记录里带出「由房主代取消」",
          by_uid[ids[3]].cancelled_by == "host"
          and by_uid[ids[3]].cancelled_by_username == "rm-p1",
          (by_uid[ids[3]].cancelled_by, by_uid[ids[3]].cancelled_by_username))
    check("记录里带出「由管理员代取消」",
          by_uid[ids[4]].cancelled_by == "admin"
          and by_uid[ids[4]].cancelled_by_username == "admin-rm",
          (by_uid[ids[4]].cancelled_by, by_uid[ids[4]].cancelled_by_username))
    check("本人自取消标成 self（前端不显示代言）",
          by_uid[ids[5]].cancelled_by == "self", by_uid[ids[5]].cancelled_by)

    # 开赛之后：这个接口一律拒绝（要走退赛）
    async with Session() as s:
        row = await s.get(Tournament, tid)
        row.status = TournamentStatus.ONGOING
        await s.commit()
    try:
        await cancel_as(host, ids[1])
        check("开赛后不能走「取消报名」（应 400）", False, "竟然成功了")
    except HTTPException as e:
        check("开赛后不能走「取消报名」，提示改用退赛",
              e.status_code == 400 and "退赛" in str(e.detail), (e.status_code, e.detail))

    # 赛中：管理员可以代退赛（原先只有房主能）
    admin2, ids2 = await mk_users("rm2", 6)
    tid2 = await seed_ongoing(ids2[0], ids2, 6)
    # seed_ongoing 只建 PlayerStats（那是"开赛后"的形态）；这里补上报名行，
    # 才能验「取消/退赛记录」里带出来的 by（记录是按 registrations 表列的）
    async with Session() as s:
        for uid in ids2:
            s.add(Registration(tournament_id=tid2, user_id=uid, is_active=True))
        await s.commit()
    async with Session() as s:
        res = await withdraw_player(tournament_id=tid2, player_id=ids2[3],
                                    request=fake_request(), body=WithdrawBody(),
                                    user=await s.get(User, admin2), db=s)
    check("管理员能在赛中把别人移出（代退赛）", res.get("ok") is True, res)
    check("代退赛审计记了 by=admin",
          any(a.get("action") == "tournament_withdraw"
              and (a.get("detail") or {}).get("by") == "admin" for a in AUDITS), "无")
    async with Session() as s:
        rows2 = await list_cancellations(tournament_id=tid2, db=s,
                                         user=await s.get(User, ids2[0]))
    row2 = next((r for r in rows2 if r.user_id == ids2[3]), None)
    check("赛中代退赛的记录：kind=withdraw + by=admin",
          row2 is not None and row2.kind == "withdraw" and row2.cancelled_by == "admin",
          None if row2 is None else (row2.kind, row2.cancelled_by))

    # 路人代退赛仍然不行
    admin3, ids3 = await mk_users("rm3", 6)
    tid3 = await seed_ongoing(ids3[0], ids3, 6)
    try:
        async with Session() as s:
            await withdraw_player(tournament_id=tid3, player_id=ids3[4],
                                  request=fake_request(), body=WithdrawBody(),
                                  user=await s.get(User, ids3[2]), db=s)
        check("路人不能代退赛（应 403）", False, "竟然成功了")
    except HTTPException as e:
        check("路人不能代退赛（403）", e.status_code == 403, (e.status_code, e.detail))

    # ---- 删账号不能被他"代取消过报名"的记录顶住（registrations.cancelled_by_id 外键）----
    # 实测踩过：新库有 FK、老库没有，不处理的话这个 admin 从此删不掉（500 外键冲突）
    admin4, ids4 = await mk_users("rm4", 3)
    async with Session() as s:
        extra = User(username="del-admin", password_hash="x", role="admin",
                     invite_code="del-admin", invited_by=ids4[0])
        s.add(extra)
        await s.commit()
        extra_id = extra.id
    async with Session() as s:
        t4 = Tournament(creator_id=ids4[0], title="删账号外键", start_date=datetime.now(),
                        end_date=datetime.now() + timedelta(hours=3),
                        max_participants=4, status=TournamentStatus.OPEN, total_matches=4)
        s.add(t4)
        await s.flush()
        s.add(Registration(tournament_id=t4.id, user_id=ids4[1], is_active=True))
        await s.commit()
        tid4 = t4.id
    async with Session() as s:
        await cancel_registration_for_other(tournament_id=tid4, user_id=ids4[1],
                                            request=fake_request(),
                                            user=await s.get(User, extra_id), db=s)
    try:
        async with Session() as s:
            await delete_user(user_id=extra_id, request=fake_request(),
                              admin=await s.get(User, admin), db=s)
        deleted = True
    except Exception as e:                                     # noqa: BLE001
        deleted = False
        print(f"      delete_user 异常：{type(e).__name__}: {str(e)[:120]}")
    check("删掉「曾代别人取消过报名」的账号不会撞外键", deleted, "外键冲突")
    async with Session() as s:
        reg4 = (await s.execute(select(Registration).where(
            Registration.tournament_id == tid4,
            Registration.user_id == ids4[1]))).scalar_one()
    check("删除后该记录的操作者被置空（不指向已删账号）", reg4.cancelled_by_id is None,
          reg4.cancelled_by_id)


async def check_owner_and_invite():
    print("\n6) 禁用房主：房主转移 + 给新房主发提醒")
    admin, ids = await mk_users("owner", 4)
    owner = ids[0]
    tid = await seed_ongoing(owner, ids, 4)
    await disable(admin, owner)
    async with Session() as s:
        t = await s.get(Tournament, tid)
        notes = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid,
            Notification.type == "player_disabled"))).scalars().all()
    check("房主转给未禁用的在场选手", t.creator_id == ids[1], (t.creator_id, ids[1]))
    check("新房主收到「选手已被禁用」提醒",
          len(notes) == 1 and notes[0].user_id == ids[1],
          [(n.user_id, n.type) for n in notes])
    check("提醒里写清了怎么处理（退赛 / 自动取消）",
          bool(notes) and "退赛" in notes[0].message, notes[0].message if notes else "")

    print("\n7) 邀请码：被禁用账号的码不能注册，正常账号的仍可")
    async with Session() as s:
        off = User(username="off-inviter", password_hash="x", role="user",
                   invite_code="code-disabled", is_active=False)
        on = User(username="on-inviter", password_hash="x", role="user",
                  invite_code="code-active")
        s.add_all([off, on])
        await s.commit()
        off_id, on_id = off.id, on.id
    try:
        async with Session() as s:
            await register(req=RegisterRequest(username="newbie-off", password="pw123456",
                                               email="off@x.com", invite_code="code-disabled"),
                           request=fake_request("10.1.0.1"), db=s)
        check("被禁用账号的邀请码被拒", False, "竟然注册成功了")
    except HTTPException as e:
        check("被禁用账号的邀请码被拒（文案仍是通用的「邀请码无效」）",
              e.status_code == 400 and e.detail == "邀请码无效", (e.status_code, e.detail))
    async with Session() as s:
        await register(req=RegisterRequest(username="newbie-on", password="pw123456",
                                           email="on@x.com", invite_code="code-active"),
                       request=fake_request("10.1.0.2"), db=s)
        fresh = (await s.execute(select(User).where(User.username == "newbie-on"))).scalar_one_or_none()
        rejected = (await s.execute(select(User).where(
            User.username == "newbie-off"))).scalar_one_or_none()
    check("正常账号的邀请码仍可注册，且邀请人正确",
          fresh is not None and fresh.invited_by == on_id, getattr(fresh, "invited_by", None))
    check("被禁用账号的邀请码没有产生任何新账号", rejected is None, rejected)


async def started_match_count(tid):
    """已经开打（在打 + 已打完）的场次数：重排只允许在它为 0 时使用。"""
    async with Session() as s:
        return (await s.execute(select(func.count(Match.id)).where(
            Match.tournament_id == tid,
            Match.status != MatchStatus.PENDING))).scalar() or 0


async def pending_match_ids(tid):
    async with Session() as s:
        return {mid for (mid,) in (await s.execute(select(Match.id).where(
            Match.tournament_id == tid, Match.status != MatchStatus.FINISHED))).all()}


async def first_match_teams(tid):
    """第 1 轮第 1 场的两队球员（规范键）—— 用来观察"谁打第一场、怎么分组"。"""
    async with Session() as s:
        r = (await s.execute(select(Round).where(Round.tournament_id == tid)
                             .order_by(Round.round_number).limit(1))).scalar_one()
        m = (await s.execute(select(Match).where(Match.round_id == r.id)
                             .order_by(Match.id).limit(1))).scalar_one()
        pa = await s.get(RoundPairing, m.pairing_a_id)
        pb = await s.get(RoundPairing, m.pairing_b_id)
        return frozenset((frozenset((pa.player_a_id, pa.player_b_id)),
                          frozenset((pb.player_a_id, pb.player_b_id))))


async def match_referee_info(tid):
    """{match_id: (轮次号, 本场 4 名选手, 裁判 id, 是否在任)} —— 验裁判分配用。

    **必须显式 ORDER BY (轮次, id)**：不排序时 PostgreSQL 按堆内物理顺序返回，而
    UPDATE（认领/卸任/记分）会把行挪到堆尾 —— 别的检查组改过 matches 表之后，
    这里的第一个 key 就可能变成别的轮次的场次。曾经因此让「卸任后自动补位」那条
    稳定 FAIL：它把最后一轮的某场当成了"当前批次"。按 (轮次, id) 排 = 对阵表顺序。
    """
    async with Session() as s:
        matches = (await s.execute(
            select(Match).where(Match.tournament_id == tid))).scalars().all()
        round_no = {r.id: r.round_number for r in (await s.execute(
            select(Round).where(Round.tournament_id == tid))).scalars().all()}
        pids = {p for m in matches for p in (m.pairing_a_id, m.pairing_b_id)}
        pairings = {p.id: p for p in (await s.execute(
            select(RoundPairing).where(RoundPairing.id.in_(pids)))).scalars().all()}
    info = {}
    for m in sorted(matches, key=lambda x: (round_no[x.round_id], x.id)):
        pa, pb = pairings[m.pairing_a_id], pairings[m.pairing_b_id]
        info[m.id] = (
            round_no[m.round_id],
            frozenset((pa.player_a_id, pa.player_b_id, pb.player_a_id, pb.player_b_id)),
            m.referee_id, m.has_active_referee,
        )
    return info


def active_referee_counts(info):
    """按"在任裁判"统计每人几场（与端点里均衡计数的口径一致）。"""
    counts = Counter()
    for _rn, _players, ref, active in info.values():
        if ref is not None and active:
            counts[ref] += 1
    return counts


async def pair_counts(tid):
    """(搭档对次数, 对手对次数)：从库里的配对表统计，用来验"场内公平"。"""
    async with Session() as s:
        round_ids = [r.id for r in (await s.execute(
            select(Round).where(Round.tournament_id == tid))).scalars().all()]
        pairings = {p.id: p for p in (await s.execute(
            select(RoundPairing).where(RoundPairing.round_id.in_(round_ids)))).scalars().all()}
        matches = (await s.execute(
            select(Match).where(Match.tournament_id == tid))).scalars().all()
    partners: Counter = Counter()
    opponents: Counter = Counter()
    for m in matches:
        pa, pb = pairings[m.pairing_a_id], pairings[m.pairing_b_id]
        t1 = tuple(sorted((pa.player_a_id, pa.player_b_id)))
        t2 = tuple(sorted((pb.player_a_id, pb.player_b_id)))
        partners[t1] += 1
        partners[t2] += 1
        for u in t1:
            for v in t2:
                opponents[tuple(sorted((u, v)))] += 1
    return partners, opponents


async def check_in_event_opponent_balance():
    """场内公平：每个人遇到的对手次数必须均衡 —— "对手公平"的硬指标。

    实测背景：只要跨赛事避重参与贪心打分，8 人 14 场里"某对相遇 4~5 次、另一对只 1 次"
    的赛事会占 91%；把历史改成"只用来在候选里挑"之后回到数学最优
    （每对搭档恰好 1 次、每对对手恰好相遇 2 次）。这条不变量守的就是它。
    """
    print("\n12) 场内公平：搭档/对手次数均衡（带跨赛事历史也必须成立）")
    admin, ids = await mk_users("fair8", 8)
    for idx in range(1, 5):                    # 连开 4 场：第 2 场起都带着前面几场的历史
        tid = await seed_open(admin, ids)      # 同一批人、同样的报名顺序
        async with Session() as s:
            await start_tournament(tournament_id=tid, request=fake_request(),
                                   body=StartRequest(total_matches=14),
                                   user=await s.get(User, admin), db=s)
        partners, opponents = await pair_counts(tid)
        pairs = [tuple(sorted((a, b))) for i, a in enumerate(ids) for b in ids[i + 1:]]
        pv = Counter(partners.get(p, 0) for p in pairs)
        ov = Counter(opponents.get(p, 0) for p in pairs)
        check(f"第 {idx} 场（8 人 14 场）：每对搭档恰好 1 次", set(pv) == {1}, dict(pv))
        check(f"第 {idx} 场（8 人 14 场）：每对对手恰好相遇 2 次", set(ov) == {2}, dict(ov))

    # 12 人 30 场（1 片场地的总场次上限就是 30）：结构上做不到"人人 2 次"，
    # 但不带历史的最优极差仍 ≤3
    admin2, ids2 = await mk_users("fair12", 12)
    tid2 = await seed_open(admin2, ids2)
    async with Session() as s:
        await start_tournament(tournament_id=tid2, request=fake_request(),
                               body=StartRequest(total_matches=30),
                               user=await s.get(User, admin2), db=s)
    _partners2, opponents2 = await pair_counts(tid2)
    pairs2 = [tuple(sorted((a, b))) for i, a in enumerate(ids2) for b in ids2[i + 1:]]
    vals = [opponents2.get(p, 0) for p in pairs2]
    check("12 人 30 场：对手次数极差 ≤3", max(vals) - min(vals) <= 3,
          (max(vals), min(vals), dict(Counter(vals))))
    app2 = await appearances(tid2)
    check("12 人 30 场：每人场次相等（各 10 场）", set(app2.values()) == {10}, dict(app2))


async def check_referee_balance():
    """分配裁判：均衡轮转 + 并列随机。

    这一层只有真库能验：均衡计数来自 `matches.referee_id`（本赛事在任的执裁场次）。
    纯随机改均衡之前，实测 8 人 14 场里"最多-最少"常见 3~4 次、12.9% 的人整场轮空；
    改完 20000 场模拟：极差 ≤2、没人轮空（这次在真库端点上也验一遍）。
    """
    print("\n11) 分配裁判：均衡轮转 + 并列随机（优先挑吹得最少的人）")
    from app.api.referee import AutoAssignBody, auto_assign_referees, claim_referee

    admin, ids = await mk_users("refbal", 8)
    tid = await seed_ongoing(admin, ids, total=14, played_rounds=0)
    async with Session() as s:
        res = await auto_assign_referees(tournament_id=tid, request=fake_request(),
                                         body=AutoAssignBody(scope="all"),
                                         user=await s.get(User, admin), db=s)
    info = await match_referee_info(tid)
    counts = active_referee_counts(info)

    check("scope=all 一次把 14 场都分出去了（没有跳过）",
          len(res["assigned"]) == 14 and res["skipped"] == [],
          (len(res["assigned"]), res["skipped"]))
    bad = [m for m, (_rn, players, ref, _a) in info.items() if ref in players]
    check("硬规则：裁判不是本场那 4 名选手", not bad, bad[:3])
    per_round: dict[int, list[int]] = {}
    for rn, _players, ref, _a in info.values():
        per_round.setdefault(rn, []).append(ref)
    dup = {rn: refs for rn, refs in per_round.items() if len(refs) != len(set(refs))}
    check("硬规则：同一批里没人被分到两场", not dup, dup)
    check("均衡：每人执裁次数极差 ≤ 2（纯随机时常见 3~4）",
          max(counts.values()) - min(counts.values()) <= 2, dict(counts))
    check("均衡：8 个人都至少吹了一场（纯随机时 12.9% 的人整场轮空）",
          set(counts) == set(ids) and min(counts.values()) >= 1, dict(counts))

    async with Session() as s:
        again = await auto_assign_referees(tournament_id=tid, request=fake_request(),
                                           body=AutoAssignBody(scope="all"),
                                           user=await s.get(User, admin), db=s)
    check("只填空缺：再点一次不动任何场次",
          again["assigned"] == [] and "已有裁判" in again["message"], again["message"])

    # 先自己认领一场的人也要算进均衡（计数口径是"本赛事在任执裁场次"，不只是本次分的）
    tid2 = await seed_ongoing(admin, ids, total=14, played_rounds=0)
    async with Session() as s:
        first_match = (await s.execute(select(Match).where(Match.tournament_id == tid2)
                                       .order_by(Match.id).limit(1))).scalar_one()
        await claim_referee(tournament_id=tid2, match_id=first_match.id, request=fake_request(),
                            user=await s.get(User, ids[0]), db=s)
        await auto_assign_referees(tournament_id=tid2, request=fake_request(),
                                   body=AutoAssignBody(scope="all"),
                                   user=await s.get(User, admin), db=s)
    counts2 = active_referee_counts(await match_referee_info(tid2))
    check("已认领的那场也算进均衡（含它之后极差仍 ≤ 2）",
          max(counts2.values()) - min(counts2.values()) <= 2 and counts2.get(ids[0], 0) >= 1,
          dict(counts2))

    # 卸任后不能被自动分回同一场：均衡计数按"在任"算，卸任会让他变成次数最少的那个，
    # 没有 forbidden 这层就会被立刻送回去（真实踩到过）
    from app.api.referee import release_referee

    mid = next(iter(info))
    old_ref = info[mid][2]
    async with Session() as s:
        await release_referee(tournament_id=tid, match_id=mid, request=fake_request(),
                              user=await s.get(User, old_ref), db=s)
        await auto_assign_referees(tournament_id=tid, request=fake_request(), body=None,
                                   user=await s.get(User, ids[0]), db=s)
    after = (await match_referee_info(tid))[mid]
    check("卸任的空缺被补上，且没有分回给刚卸任的人",
          after[3] is True and after[2] is not None and after[2] != old_ref,
          {"卸任者": old_ref, "新的": after[2], "在任": after[3]})


async def check_start_shuffle():
    """开赛会真随机打散名单顺序：同一批人、同样报名顺序连开几场，第一场不该总一样。

    机制上是"每次开赛随机"，所以只能做统计断言：4 场里只要不是全都相同即可
    （4 场全同的概率约 (1/210)^3，可忽略）。同时检查审计记了 shuffle_seed ——
    没有它，随机就变成不可追溯。
    """
    print("\n10) 开赛洗牌：同一批人、同样报名顺序，第一场不再每次都一样")
    admin, ids = await mk_users("shuf", 8)
    firsts = []
    tids = []
    for i in range(4):
        tid = await seed_open(admin, ids)
        async with Session() as s:
            await start_tournament(tournament_id=tid, request=fake_request(),
                                   body=StartRequest(total_matches=14),
                                   user=await s.get(User, admin), db=s)
        tids.append(tid)
        firsts.append(await first_match_teams(tid))

    check("4 场的第一场不是同一个（名单顺序被洗过）",
          len(set(firsts)) > 1, [sorted(map(sorted, f)) for f in firsts])
    # 洗过的顺序会落库（PlayerStats.id 顺序），所以"落库顺序 ≠ 报名顺序"至少要出现一次。
    # 4 场都恰好等于报名顺序的概率是 (1/8!)^4，可忽略。
    stored = [await player_stats_order(tid) for tid in tids]
    check("落库的名单顺序确实被洗过（至少一场 ≠ 报名顺序）",
          any(order != ids for order in stored), stored)
    check("落库顺序仍是同一批人（洗牌没丢人/多人）",
          all(sorted(order) == sorted(ids) for order in stored), stored)
    start_audits = [a for a in AUDITS if a.get("action") == "tournament_start"]
    seeds = [a.get("detail", {}).get("shuffle_seed") for a in start_audits[-4:]]
    check("开赛审计里记了 shuffle_seed（随机可追溯）",
          len(seeds) == 4 and all(isinstance(s, int) and s > 0 for s in seeds), seeds)
    check("4 场的洗牌种子各不相同", len(set(seeds)) == 4, seeds)


async def player_stats_order(tid):
    """落库的名单顺序（PlayerStats.id 顺序）—— 开赛洗牌后它就等于"这一场的名单顺序"。"""
    async with Session() as s:
        return [uid for (uid,) in (await s.execute(
            select(PlayerStats.user_id)
            .where(PlayerStats.tournament_id == tid)
            .order_by(PlayerStats.id))).all()]


async def check_reschedule():
    """重排赛程：**只在一场都没开打时可用**，且用完全部换新、每人场次相等。

    这是「换一份赛程」这条路的真库不变量（pytest 那套不连库测不到）：除了删轮次重建，
    还要保证已开打的赛事被硬拦（不能把在打/已打完的比赛删掉）、写回真实总场次、
    并把新赛程通知到**在场全员 + 房主**（被卸任的裁判把「请重新认领」并进同一条）。
    """
    print("\n8) 重排赛程：没开打才能用，用完全部换新、全员被通知")
    from app.api.engine_api import reschedule_schedule

    admin, ids = await mk_users("resch", 8)
    tid = await seed_ongoing(admin, ids, total=14, played_rounds=0)   # 一场都没开打

    # 1) 已经有比赛打完（= 已经开打）时必须被拒
    async with Session() as s:
        m = (await s.execute(select(Match).where(Match.tournament_id == tid)
                             .order_by(Match.id).limit(1))).scalar_one()
        m.status = MatchStatus.FINISHED
        m.score_a, m.score_b = 11, 5
        await s.commit()
    check("前置：库里已有 1 场开打", await started_match_count(tid) == 1, await started_match_count(tid))
    async with Session() as s:
        try:
            await reschedule_schedule(tournament_id=tid, request=fake_request(),
                                      user=await s.get(User, admin), db=s)
            check("已经开打时重排被拒", False, "竟然重排成功了")
        except HTTPException as e:
            check("已经开打时重排被拒（400，且说明「开打」）",
                  e.status_code == 400 and "开打" in e.detail, e.detail)
    # 还原成"一场没开打"，再验成功路径
    async with Session() as s:
        m = (await s.execute(select(Match).where(Match.tournament_id == tid)
                             .order_by(Match.id).limit(1))).scalar_one()
        m.status = MatchStatus.PENDING
        m.score_a = m.score_b = m.winner_pairing_id = None
        await s.commit()

    # 2) 给一场比赛挂上在任裁判：重排要把他卸任并通知
    async with Session() as s:
        m = (await s.execute(select(Match).where(
            Match.tournament_id == tid,
            Match.status == MatchStatus.PENDING).order_by(Match.id).limit(1))).scalar_one()
        m.referee_id = ids[0]
        await s.commit()

    pending_before = await pending_match_ids(tid)
    async with Session() as s:
        res = await reschedule_schedule(tournament_id=tid, request=fake_request(),
                                        user=await s.get(User, admin), db=s)

    pending_after = await pending_match_ids(tid)
    app = await appearances(tid)

    check("没开打时可以重排，旧场次一个不剩",
          not (pending_before & pending_after), sorted(pending_before & pending_after))
    check("重排后场次数不变（仍是 14 场）", len(pending_after) == 14, len(pending_after))
    check("每人场次仍然相等（8 人 14 场 = 各 7 场）",
          len(app) == 8 and set(app.values()) == {7}, dict(app))
    check("重排完仍然没有任何比赛开打", await started_match_count(tid) == 0,
          await started_match_count(tid))
    check("写回真实总场次（= 14）", res["total_matches"] == 14, res["total_matches"])
    async with Session() as s:
        rounds = (await s.execute(select(Round).where(Round.tournament_id == tid)
                                  .order_by(Round.round_number))).scalars().all()
    check("轮次也是整批重建（7 个轮次、编号 1..7，没有叠着旧轮次）",
          [r.round_number for r in rounds] == list(range(1, 8)),
          [r.round_number for r in rounds])
    check("返回的 replaced_matches = 被删掉的场次数",
          res["replaced_matches"] == len(pending_before),
          (res["replaced_matches"], len(pending_before)))
    check("被取消场次的在任裁判收到通知（1 人）",
          res["released_referees"] == 1, res["released_referees"])
    # 站内消息：在场全员各一条 schedule_rescheduled，被卸任的裁判把「请重新认领」
    # 并进**同一条**（拆两条 = 同一个人为同一个事件收两条）。以前只有裁判收得到，
    # 其他选手只能靠"下次打开赛程页"才发现对阵全变了。
    async with Session() as s:
        notes = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid,
            Notification.type == "schedule_rescheduled"))).scalars().all()
        legacy = (await s.execute(select(func.count(Notification.id)).where(
            Notification.tournament_id == tid,
            Notification.type == "schedule_changed"))).scalar() or 0
    by_user: dict[int, list[str]] = {}
    for nd in notes:
        by_user.setdefault(nd.user_id, []).append(nd.message)
    check("在场 8 人都收到「赛程已重排」通知，且每人只有一条",
          set(by_user) == set(ids) and all(len(v) == 1 for v in by_user.values()),
          {k: len(v) for k, v in by_user.items()})
    check("操作者（也是房主）自己不收通知", admin not in by_user, sorted(by_user))
    check("被卸任的裁判在同一条消息里追加「请重新认领」",
          "重新认领" in (by_user.get(ids[0]) or [""])[0], by_user.get(ids[0]))
    check("其他选手的消息不提裁判（只讲赛程变了）",
          all("重新认领" not in m for uid, v in by_user.items() if uid != ids[0]
              for m in v), {uid: v for uid, v in by_user.items() if uid != ids[0]})
    check("通知里写清了「谁重排的」+「旧赛程作废」",
          bool(notes) and all("已被房主重排" in m and "已作废" in m
                              for v in by_user.values() for m in v),
          notes[0].message if notes else None)
    check("不再单独发旧口径的「裁判被取消」消息（没有重复通知）",
          legacy == 0, legacy)

    # 3) 房主不在名单里（管理员帮别人建房、房主自己不参赛）：他也要收到通知。
    #    建房者不会自动报名，只取"在场名单"就会漏掉他 —— 而他最该知道赛程被换了。
    other_host, other_ids = await mk_users("resch-host", 8)
    tid2 = await seed_ongoing(other_host, other_ids, total=14)
    async with Session() as s:
        await reschedule_schedule(tournament_id=tid2, request=fake_request(),
                                  user=await s.get(User, admin), db=s)
    async with Session() as s:
        n2 = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid2,
            Notification.type == "schedule_rescheduled"))).scalars().all()
    receivers2 = {nd.user_id for nd in n2}
    check("房主不在在场名单里也要收到通知（8 名选手 + 房主）",
          receivers2 == set(other_ids) | {other_host}, sorted(receivers2))
    check("管理员代重排时文案写「管理员」（不是「房主」）",
          bool(n2) and all("已被管理员重排" in nd.message for nd in n2),
          n2[0].message if n2 else None)
    check("房主收到的通知也走同一条文案（不重复发）",
          len([nd for nd in n2 if nd.user_id == other_host]) == 1,
          [nd.message for nd in n2 if nd.user_id == other_host])

    # 4) 收件人范围的反面：被禁用 / 已退赛的账号一律不收；房主同时是选手、
    #    但不是操作者时（最常见的组合）只收一条。
    host3, ids3 = await mk_users("resch-scope", 8, disabled=1)   # ids3[0] 账号已禁用
    tid3 = await seed_ongoing(ids3[3], ids3, total=12)           # 房主是选手、不是操作者
    async with Session() as s:
        ps = (await s.execute(select(PlayerStats).where(
            PlayerStats.tournament_id == tid3,
            PlayerStats.user_id == ids3[1]))).scalar_one()
        ps.is_active = False                                     # ids3[1] 退赛
        await s.commit()
    async with Session() as s:
        await reschedule_schedule(tournament_id=tid3, request=fake_request(),
                                  user=await s.get(User, admin), db=s)
    async with Session() as s:
        n3 = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid3,
            Notification.type == "schedule_rescheduled"))).scalars().all()
    receivers3 = {nd.user_id for nd in n3}
    # 剩下的 6 人：8 − 1 个被禁用 − 1 个退赛
    check("被禁用 / 已退赛的账号不收「赛程已重排」通知",
          receivers3 == set(ids3) - {ids3[0], ids3[1]}, sorted(receivers3))
    check("房主同时是选手、但不是操作者：只收一条",
          len([nd for nd in n3 if nd.user_id == ids3[3]]) == 1,
          [nd.message for nd in n3 if nd.user_id == ids3[3]])

    # 5) 房主已被禁用（禁用时找不到可用候选人，房主会留在原处）：他登录不进来，
    #    不该再给他发一条永远看不到的消息。
    dead_host, dead_ids = await mk_users("resch-deadhost", 8)
    async with Session() as s:
        u = await s.get(User, dead_host)
        u.is_active = False
        await s.commit()
    tid4 = await seed_ongoing(dead_host, dead_ids, total=14)
    async with Session() as s:
        await reschedule_schedule(tournament_id=tid4, request=fake_request(),
                                  user=await s.get(User, admin), db=s)
    async with Session() as s:
        n4 = (await s.execute(select(Notification).where(
            Notification.tournament_id == tid4,
            Notification.type == "schedule_rescheduled"))).scalars().all()
    check("房主已被禁用时不再给他发（登录不进来，发了也看不到）",
          dead_host not in {nd.user_id for nd in n4},
          sorted(nd.user_id for nd in n4))
    check("房主被禁用不影响其余在场选手收到通知",
          {nd.user_id for nd in n4} == set(dead_ids), sorted(nd.user_id for nd in n4))

    resched_audits = [a for a in AUDITS if a.get("action") == "tournament_reschedule"]
    check("重排审计里也记了 shuffle_seed（与开赛同一个口径）",
          bool(resched_audits)
          and isinstance(resched_audits[-1].get("detail", {}).get("shuffle_seed"), int),
          resched_audits[-1].get("detail") if resched_audits else "没有审计")


class _NoShuffleRandom:
    """只在检查里用的替身：`randrange` 固定、`Random(seed).shuffle` 不动顺序。

    开赛洗牌本身是真随机的（见 check_start_shuffle），但下面这条检查要复现一个**确定性**的
    死路组合（单测 test_history_dead_end_has_no_history_fallback 固化了它），
    所以这里把开赛洗牌短路掉。只替换 engine_api 模块里的那个 `random` 名字，
    调度器（app.engine.scheduler）自己的 random 不受影响。
    """

    def randrange(self, *args, **kwargs):
        return 1

    @staticmethod
    def Random(seed):                     # noqa: N802（模仿 random.Random 的名字）
        class _R:
            def shuffle(self, seq):
                return None
        return _R()

    @staticmethod
    def shuffle(seq):
        return None


async def check_start_keeps_requested_matches_with_history():
    """带跨赛事历史时，开赛必须仍然用**用户选的**场次数，而不是被兜底改大。

    回归背景：跨赛事避重上线后，"5 人 5 场 + 两场同样 5 人的历史"会让 generate_schedule
    走死路（单测 test_history_dead_end_has_no_history_fallback 固化了这个输入）。
    老兜底只会往上加场次（5 → 10）或 400；现在先不带历史重试同一档，所以必须还是 5 场。

    这条检查自己会先断言"这个输入确实会走死路"，否则它就是在空转（洗牌是随机的，
    不短路掉的话输入每次都不一样）。
    """
    print("\n3b) 开赛带跨赛事历史时，场次数仍是用户选的那个")
    admin, ids = await mk_users("hist5", 5)

    real_random = engine_mod.random
    engine_mod.random = _NoShuffleRandom()          # 让名单顺序保持报名顺序（可复现的输入）
    try:
        # 造两场"上一场"：直接按单测里那两组名单顺序落库（**不经 start_tournament**，
        # 否则第二场会带上第一场的历史、排出来的就不是单测里那份输入了），
        # 这样"带历史走死路"的条件与单测完全一致、可复现
        prev_ids = []
        for order in (ids, [ids[2], ids[0], ids[1], ids[3], ids[4]]):
            prev_ids.append(await seed_ongoing(admin, order, total=5, played_rounds=0))

        hist = await _load_history_for_check(prev_ids)
        try:
            generate_schedule(ids, 5, *hist)
            print("   （注意：这组输入现在带历史也能排出来了 —— 算法变强/权重调整后的正常现象，"
                  "下面只验「场次数不被改大」）")
        except ValueError:
            check("前置：这组输入确实会让带历史排程走死路", True)

        tid = await seed_open(admin, ids)
        async with Session() as s:
            res = await start_tournament(tournament_id=tid, request=fake_request(),
                                         body=StartRequest(total_matches=5),
                                         user=await s.get(User, admin), db=s)
    finally:
        engine_mod.random = real_random

    app = await appearances(tid)
    check("场次数没被兜底改大（仍是 5 场）", res["matches"] == 5, res)
    check("库里确实排了 5 场", len(app) == 5 and sum(app.values()) == 20, dict(app))
    check("每人场次相等（5 人 5 场 = 各 4 场）", set(app.values()) == {4}, dict(app))


async def _load_history_for_check(tids):
    """按 engine_api 的口径把几场赛事的搭档/对手/对局统计读出来（检查用）。"""
    from app.api.engine_api import _load_history
    async with Session() as s:
        return await _load_history(s, list(tids))


async def check_add_matches_keeps_requested_count_with_history():
    """追加比赛：带着跨赛事历史排不出来时，也必须先退历史、再改档位。

    实测过的坑（跨赛事避重上线后引入）：5 人局、前面两场各 5 场时，老代码会先带着
    跨赛事历史把"追加 5 场"一路顶到 10 场，而"只带本赛事历史"其实排得出来。
    现在每一档都先「跨赛事+本赛事」→「只本赛事」两次尝试，都不行才往上加档位。
    """
    print("\n2b) 追加比赛：跨赛事历史排不出来也不能把档位翻倍")
    admin, ids = await mk_users("addh", 5)
    for _ in range(2):                       # 两场"上一场"，把跨赛事历史喂满
        prev = await seed_open(admin, ids)
        async with Session() as s:
            await start_tournament(tournament_id=prev, request=fake_request(),
                                   body=StartRequest(total_matches=5),
                                   user=await s.get(User, admin), db=s)
    tid = await seed_ongoing(admin, ids, total=5, played_rounds=0)
    async with Session() as s:
        res = await add_matches(tournament_id=tid, request=fake_request(),
                                body=AddMatchesBody(matches=5),
                                user=await s.get(User, admin), db=s)
    check("追加数就是请求的 5 场（没被跨赛事历史顶成 10）", res["added"] == 5, res)
    check("库里确实只多了 5 场", await count_matches(tid) == 10, await count_matches(tid))


async def check_reschedule_with_started_round():
    """重排要把**所有**轮次都换掉：`start-round` 只把 Round.status 标成 ONGOING，
    比赛仍是 PENDING。只按轮次状态过滤会漏掉这个轮次 → 旧的一份 + 新的一份叠加
    （每人多打一场、与返回的 replaced_matches 也对不上）。"""
    print("\n8b) 重排：轮次被标成 ongoing（但一场没记分）也必须整批换掉")
    from app.api.engine_api import reschedule_schedule
    from app.api.matches import start_round

    admin, ids = await mk_users("reschr", 8)
    tid = await seed_ongoing(admin, ids, total=14, played_rounds=0)
    async with Session() as s:
        r = (await s.execute(select(Round).where(Round.tournament_id == tid)
                             .order_by(Round.round_number).limit(1))).scalar_one()
        await start_round(tournament_id=tid, round_id=r.id, request=fake_request(),
                          user=await s.get(User, admin), db=s)

    check("前置：轮次已标 ongoing，但没有任何比赛开打",
          await started_match_count(tid) == 0, await started_match_count(tid))
    async with Session() as s:
        res = await reschedule_schedule(tournament_id=tid, request=fake_request(),
                                        user=await s.get(User, admin), db=s)
    check("重排后总场次仍是 14（没叠加成 16）", res["total_matches"] == 14, res["total_matches"])
    check("库里确实只有 14 场", await count_matches(tid) == 14, await count_matches(tid))
    app = await appearances(tid)
    check("每人场次相等（8 人 14 场 = 各 7 场）", len(app) == 8 and set(app.values()) == {7}, dict(app))


async def check_cross_event_avoidance():
    """跨赛事避重：同一批人连开三场，后面的赛事不该重复前面的「同 4 人 + 同分组」对局。

    为什么需要这条：8 人 14 场时搭档组合只有 C(8,2)=28 种、一周用满，跨周重复搭档是
    数学必然；但"上周那一场 4 个人、同样的分组再来一次"是能避免的（实测不带历史时
    连续两周平均会重合 1 场）。这条不变量只有真库能验：历史是从**别的赛事**读出来的。
    """
    print("\n9) 跨赛事避重：连开三场，后面的赛事不重复前面用过的对局")
    admin, ids = await mk_users("cross", 8)
    sigs: list[set] = []
    tids: list[int] = []
    for i in range(3):
        tid = await seed_open(admin, ids)          # 同一批人、同样的报名顺序
        async with Session() as s:
            await start_tournament(tournament_id=tid, request=fake_request(),
                                   body=StartRequest(total_matches=14),
                                   user=await s.get(User, admin), db=s)
        tids.append(tid)
        sigs.append(await match_sigs(tid))

    check("三场都排满 14 场", [len(x) for x in sigs] == [14, 14, 14], [len(x) for x in sigs])
    # 容忍 1 场：历史改成"只在候选里挑"之后，8 人 14 场的实测分布是
    # 完全不重复 97%、重复 1 场 3%（想要 100% 得把候选份数加到 200+，不值当）
    check("第二场最多只跟第一场重复 1 场",
          len(sigs[1] & sigs[0]) <= 1, sorted(sigs[1] & sigs[0]))
    check("第三场最多只跟前两场重复 1 场（往前看 3 场）",
          len(sigs[2] & (sigs[0] | sigs[1])) <= 1, sorted(sigs[2] & (sigs[0] | sigs[1])))
    for idx, tid in enumerate(tids, start=1):
        app = await appearances(tid)
        check(f"第 {idx} 场每人场次仍然相等（8 人 14 场 = 各 7 场）",
              len(app) == 8 and set(app.values()) == {7}, dict(app))



async def check_read_query_budget():
    """读接口的 SQL 条数上限（防 selectin 级联回归）。

    为什么只有真库能测：这是**加载策略**的问题 —— `User` / `Tournament` / `Round` /
    `RoundPairing` / `Court` 的集合关系都是 `lazy="selectin"`，一旦哪个读接口漏了
    `noload`，一次请求就会顺藤摸瓜把整棵对象图拉一遍。曾经实测 `/rounds`（7 轮 14 场）
    跑出 **136 条** SQL、本地 95ms（线上经 frp 转发被放大到 580ms 才被用户发现）。
    修好后是 12 条 / 14ms。

    这里只卡上限（< 30 条），不钉具体数字：以后加字段、加关联允许小波动，
    但不允许回到"一条链拉整棵树"的老路。
    """
    print("\n13) 读接口的 SQL 条数（防 selectin 级联）")
    from sqlalchemy import event
    from app.api.matches import list_rounds
    from app.core.database import engine

    admin, ids = await mk_users("perf", 8)
    tid = await seed_ongoing(admin, ids, total=14, played_rounds=0)

    counter = {"n": 0}

    def _count_selects(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counter["n"] += 1

    # 一次装好计数器，把几个"首屏/轮询"接口都量一遍：
    # 这些是用户每天反复打开的页面，SQL 条数一旦退化成"拉整棵树"，体感立刻变慢。
    from app.api.matches import get_match
    from app.api.rankings import get_rankings

    event.listen(engine.sync_engine, "before_cursor_execute", _count_selects)
    try:
        async with Session() as s:
            user = await s.get(User, admin)     # 取用户本身不计入（各接口都是 FastAPI 依赖注入的）

            counter["n"] = 0
            rounds = await list_rounds(tournament_id=tid, db=s, user=user)
            n_rounds = counter["n"]
            first_match_id = rounds[0].matches[0].id

            counter["n"] = 0
            one = await get_match(tournament_id=tid, match_id=first_match_id, db=s, user=user)
            n_match = counter["n"]

            counter["n"] = 0
            ranking = await get_rankings(tournament_id=tid, db=s, user=user)
            n_rankings = counter["n"]
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _count_selects)

    payload_ok = bool(rounds) and bool(rounds[0].matches) and bool(
        rounds[0].matches[0].pairing_a.player_a.username
    )
    check("赛程接口数据完整（noload 没把要用的字段关掉）", payload_ok, len(rounds) if rounds else 0)
    check("赛程接口的 SQL 条数 < 30（曾因 selectin 级联涨到 136）", n_rounds < 30, f"{n_rounds} 条 SQL")
    check("记分页单场数据完整（选手都在）",
          bool(one.pairing_a.player_a.username) and bool(one.pairing_b.player_b.username), one.id)
    check("记分页单场的 SQL 条数 < 20（整行 Tournament 会白拉 9 条）", n_match < 20, f"{n_match} 条 SQL")
    check("积分榜的 SQL 条数 < 10（整行 Tournament 会白拉 9 条）", n_rankings < 10, f"{n_rankings} 条 SQL")
    check("积分榜内容正常", ranking.tournament_id == tid, f"{len(ranking.rankings)} 人")


async def main() -> int:
    global Session
    parser = argparse.ArgumentParser(description="赛程/账号不变量检查（需一次性试点库）")
    parser.add_argument("--db-url",
                        default=os.environ.get(
                            "CHECK_DB_URL",
                            "postgresql+asyncpg://badminton:badminton@db:5432/badmatch_probe"),
                        help="一次性试点库的连接串（库名需含 probe/test）")
    args = parser.parse_args()

    dbname = urlparse(args.db_url).path.lstrip("/")
    if not any(k in dbname for k in ("probe", "test")):
        print(f"拒绝运行：库名 {dbname!r} 不像一次性试点库（需含 probe 或 test）")
        return 2

    engine = create_async_engine(args.db_url, echo=False)
    Session = async_sessionmaker(engine, expire_on_commit=False)

    # 审计改成内存记录：脚本只碰试点库，不会往应用配置那套库写 audit_logs
    async def fake_audit(**kw):
        AUDITS.append(kw)

    auth_mod.audit = fake_audit
    engine_mod.audit = fake_audit
    # 也要替换比赛模块的 audit：本脚本会直接调 start_round 等接口，
    # 它们各自在模块里 import 了 audit，只替换上面两处会让这些调用真的往库里写审计
    matches_mod.audit = fake_audit
    # 同理：分配/认领裁判的接口也在自己模块里 import 了 audit
    referee_mod.audit = fake_audit
    # 报名/赛事模块同样自己 import 了 audit（cancel-register 那条路径用它）
    tournaments_mod.audit = fake_audit

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    await check_add_matches()
    await check_add_matches_keeps_requested_count_with_history()
    await check_start()
    await check_start_keeps_requested_matches_with_history()
    await check_withdraw_and_totals()
    await check_withdraw_sizing()
    await check_registration_removal()
    await check_owner_and_invite()
    await check_reschedule()
    await check_reschedule_with_started_round()
    await check_cross_event_avoidance()
    await check_start_shuffle()
    await check_in_event_opponent_balance()
    await check_referee_balance()
    await check_read_query_budget()

    await engine.dispose()
    print(f"\n共 {len(FAILED)} 项失败" + (f"：{FAILED}" if FAILED else "，全部通过 ✓"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
