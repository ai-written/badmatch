from datetime import datetime, time
from sqlalchemy import (
    String, Integer, Boolean, Text, DateTime, Time, UniqueConstraint,
    ForeignKey, func, Enum as SAEnum, JSON,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
import enum

from app.core.database import Base


class TournamentStatus(str, enum.Enum):
    OPEN = "open"          # 报名中
    ONGOING = "ongoing"    # 进行中
    FINISHED = "finished"  # 已结束


class Tournament(Base):
    __tablename__ = "tournaments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(128))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    location: Mapped[str | None] = mapped_column(String(256), nullable=True)
    start_date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    total_matches: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)  # 总场次，null=自动计算
    # **计划**总场次上限：用户当初选的量（创建/编辑/开赛/追加比赛时写入）。
    # 与 total_matches 分开存的原因是两者语义不同：
    #   total_matches       = **库里当前真实的场次数**（重排后会写回真实值，详情页"共 N 场"用它）
    #   plan_total_matches  = 这场赛事总共还打算打多少场（算"这次还能补排多少场"的基准）
    # 退赛重排只会把它**往下调**（跟着当前真实场次走，永不往上）：人越退越少，场次不该反弹。
    # 曾经拿 total_matches 当基准又不扣冻结场次：退一次就给剩下的人重排一整份，
    # 写回的膨胀值又成为下次退赛的基准 —— 8 人 14 场连退两人实测变成 20 → 27 场。
    plan_total_matches: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    points_to_win: Mapped[int] = mapped_column(Integer, default=11)
    # 排赛模式（多场地赛事才有意义）：
    #   'balanced'    = 完整赛程：开赛时一次性排好全部赛程（每人场次严格相等、搭档/对手
    #                   尽量不重复），执行时按「4 人空闲 + 有空场地」开打，必要时跳过等着的场次；
    #   'court_first' = 边打边排：开赛不排赛程，**打完一场就现场排下一场**，场地不空等；
    #                   代价是看不到完整赛程、搭档重复会多一些、每人场次允许差 1 场。
    # 默认 balanced（完整赛程）：每人场次严格相等、重复更少、开赛即可看到完整赛程。
    # 报名中可改，开赛后锁定（两套执行逻辑不能混在一份赛程里）。
    schedule_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="balanced", server_default="balanced"
    )
    # 混双模式：每场搭档必须一男一女、对手也一男一女（见 engine/scheduler 的混双一节）。
    # 只在**开赛那一刻**由房主决定（前端「开始比赛」弹窗，条件不满足就不弹）：
    #   · 只有男女人数相等、且每名选手都设置了性别才允许开启（mixed_doubles_available）；
    #   · 开赛后锁定。中途有人退赛导致男女不再相等时自动降级回普通双打
    #     （见 engine_api.withdraw_player）——退赛不能被这条挡住，也不能排出非法对阵。
    # 老数据一律 false（启动迁移按这个默认值回填）。
    mixed_doubles: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    end_date: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    max_participants: Mapped[int] = mapped_column(Integer, nullable=False)
    # 费用单价（单位：**分**，避免浮点误差）：创建/编辑时填写，开赛后锁定。
    #   court_price_cents = 每片场地每 1 小时的单价（默认 ¥40）
    #   ball_price_cents  = 每个球的单价（默认 ¥5）
    # 结算时（结束后）可临时覆盖，实际用的数值另存在 tournament_settlements 快照里。
    court_price_cents: Mapped[int] = mapped_column(
        Integer, nullable=False, default=4000, server_default="4000"
    )
    ball_price_cents: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default="500"
    )
    status: Mapped[TournamentStatus] = mapped_column(
        SAEnum(TournamentStatus), default=TournamentStatus.OPEN
    )
    # 定时报名开放时间：None = 创建后立即开放报名
    registration_open_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Relations
    creator: Mapped["User"] = relationship(back_populates="created_tournaments")
    registrations: Mapped[list["Registration"]] = relationship(back_populates="tournament", lazy="selectin")
    courts: Mapped[list["Court"]] = relationship(back_populates="tournament", lazy="selectin")
    rounds: Mapped[list["Round"]] = relationship(back_populates="tournament", lazy="selectin")
    matches: Mapped[list["Match"]] = relationship(back_populates="tournament", lazy="selectin")
    player_stats: Mapped[list["PlayerStats"]] = relationship(back_populates="tournament", lazy="selectin")


class Registration(Base):
    __tablename__ = "registrations"
    __table_args__ = (
        UniqueConstraint("tournament_id", "user_id", name="uq_registrations_tournament_user"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    # 取消报名的时间：取消是「标记 is_active=False」而不是删记录，所以行还在、这里补一个时间，
    # 用于「取消报名记录」展示。重新报名时清空（又回来了就不算取消记录）。
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, default=None)
    # **谁**把它取消/移出的：本人自取消 = 自己的 id；房主/管理员代操作时记操作者。
    # 「取消/退赛记录」据此显示"由房主 X 代取消"。老数据没有这一列（迁移留 NULL），
    # 前端按"本人"处理、不显示代言。
    # ondelete=SET NULL：账号被删时这里自动置空（老库没建 FK，靠 auth.delete_user 里
    # 显式 UPDATE 兜住，两处都保留）
    cancelled_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )

    tournament: Mapped["Tournament"] = relationship(back_populates="registrations")
    # 同上：两条指向 users 的外键，必须指明这一条关系走的是"报名者"
    user: Mapped["User"] = relationship(
        back_populates="registrations", foreign_keys=[user_id]
    )


class PlayerStats(Base):
    __tablename__ = "player_stats"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # 两列都经常作为过滤条件：积分榜按 tournament_id 查、个人战绩按 user_id 查。
    # 加索引的理由与名字约定见 core/startup_migration._FK_INDEXES（老库由启动迁移补）
    tournament_id: Mapped[int] = mapped_column(
        ForeignKey("tournaments.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    matches_played: Mapped[int] = mapped_column(Integer, default=0)
    matches_won: Mapped[int] = mapped_column(Integer, default=0)
    matches_lost: Mapped[int] = mapped_column(Integer, default=0)
    points_for: Mapped[int] = mapped_column(Integer, default=0)
    points_against: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # 退赛标 False

    tournament: Mapped["Tournament"] = relationship(back_populates="player_stats")
    user: Mapped["User"] = relationship(back_populates="player_stats")


class TournamentSettlement(Base):
    """赛事费用结算快照（一赛事一行，结束后由房主/管理员填写，可改）。

    为什么单独一张表 + 存快照，而不是在 tournaments 上堆字段：
    - 参与人名单与每人应付金额在**填写那一刻**固化下来。结束后账号被禁用、改名、
      退赛标记变动，都不该让"当时说的数"变掉；
    - 重复填写（修改费用）覆盖同一行，updated_at 更新，前端据 updated 提示「已更新」。
    金额一律以**分**为单位的整数存储（不存浮点）。
    """
    __tablename__ = "tournament_settlements"
    __table_args__ = (
        UniqueConstraint("tournament_id", name="uq_tournament_settlements_tournament"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tournament_id: Mapped[int] = mapped_column(
        ForeignKey("tournaments.id"), nullable=False, index=True
    )
    # 计算参数快照（结算时可临时改，不必回写 tournaments 的单价）
    court_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # 场地单价快照：每片场地每 1 小时的价格（分）；按赛事时长自动乘
    court_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    slot_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    ball_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ball_price_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    # 额外费用明细：[{"name": "额外球费", "amount_cents": 800}, ...]
    # 用于不同价位的球、其他杂费等手动项目；金额同样以分为单位的整数存储。
    extra_fees: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # 计算结果（分）
    court_fee_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    ball_fee_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    total_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    per_person_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    # 房主在开赛名单里时他应付的金额（与其他人相同，人均向下取整）；房主不参赛时为 NULL
    host_amount_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    participant_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # 参与人快照：[{"user_id": 1, "username": "张三", "amount_cents": 3000}, ...]
    participants: Mapped[list] = mapped_column(JSON, nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class Court(Base):
    __tablename__ = "courts"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("tournaments.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(64))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    tournament: Mapped["Tournament"] = relationship(back_populates="courts")
    time_slots: Mapped[list["TimeSlot"]] = relationship(back_populates="court", lazy="selectin")


class TimeSlot(Base):
    __tablename__ = "time_slots"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    court_id: Mapped[int] = mapped_column(ForeignKey("courts.id"), nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)

    court: Mapped["Court"] = relationship(back_populates="time_slots")
