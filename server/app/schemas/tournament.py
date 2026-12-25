from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from datetime import datetime, time
from zoneinfo import ZoneInfo
from app.schemas.settlement import SettlementOut

# 站点本地时区（与 docker-compose 的 TZ/PGTZ、audit 的 _parse_audit_dt 一致）
SITE_TZ = ZoneInfo("Asia/Shanghai")


class TimeSlotCreate(BaseModel):
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def _check_range(self):
        if self.end_time <= self.start_time:
            raise ValueError("时间段结束时间必须晚于开始时间")
        return self


class TimeSlotOut(BaseModel):
    id: int
    start_time: time
    end_time: time

    class Config:
        from_attributes = True


class CourtCreate(BaseModel):
    name: str
    sort_order: int = 0
    time_slots: list[TimeSlotCreate] = []

    @field_validator("name")
    @classmethod
    def _name_must_not_be_blank(cls, v: str) -> str:
        """场地名不能是空白。

        空白场地名会留下"有场地行、但没有名字"的赛事：界面上的场地号少一片，
        而排在那片场地上的比赛解析不出名字 —— 赛程卡片上就变成"隔一场才显示
        一个场地号"，看着像 bug（线上被问过）。这里直接挡住。
        """
        v = (v or "").strip()
        if not v:
            raise ValueError("场地名不能为空")
        return v


class CourtOut(BaseModel):
    id: int
    name: str
    sort_order: int
    time_slots: list[TimeSlotOut] = []

    class Config:
        from_attributes = True


class TournamentCreate(BaseModel):
    # 长度/范围必须与 DB 列一致，否则会抛未捕获的 DataError（500）：
    # title 是 String(128)，整数列是 int32（超界会 "integer out of range"）
    title: str = Field(min_length=1, max_length=128)
    description: str | None = None
    location: str | None = None
    start_date: datetime
    end_date: datetime
    max_participants: int = Field(ge=4, le=64)
    total_matches: int | None = Field(default=None, ge=1, le=100)
    points_to_win: int = Field(default=11, ge=1, le=100)
    # 定时开放报名：启用时 registration_open_at 必填且必须晚于当前时间
    enable_scheduled_registration: bool = False
    registration_open_at: datetime | None = None
    courts: list[CourtCreate] = []
    preselect_player_ids: list[int] = []
    # 排赛模式（多场地赛事才有意义；1 片场地 / 8 人及以下时服务端一律按 balanced 处理）：
    #   balanced    完整赛程：开赛时一次性排好全部赛程（每人场次严格相等、搭档/对手尽量不重复）
    #   court_first 边打边排：开赛不排赛程，**打完一场现场排下一场**，场地不空等
    #               （代价：看不到完整赛程、搭档重复会多些、每人场次允许差 1 场）
    # 默认「完整赛程」：每人场次严格相等、重复更少、开赛即可看到完整赛程。
    # 1 片场地 / 8 人及以下时服务端会回落成 balanced（见 tournaments._resolve_schedule_mode）
    schedule_mode: Literal["balanced", "court_first"] = "balanced"
    # 费用单价（分）：场地每片每 2 小时（默认 ¥40）、球每个（默认 ¥5）。
    # 创建时缺省用默认值；编辑时 None = 保持原值（见 api/tournaments.update_tournament）。
    court_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)
    ball_price_cents: int | None = Field(default=None, ge=0, le=10_000_000)

    @field_validator("title")
    @classmethod
    def _strip_title(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("赛事名称不能为空")
        return v

    @field_validator("start_date", "end_date", "registration_open_at")
    @classmethod
    def _to_site_naive(cls, v: datetime | None) -> datetime | None:
        """把带时区的时间换算成站点本地时间并去掉 tzinfo。

        DB 列是 naive TIMESTAMP（会话时区 Asia/Shanghai），而 asyncpg 不接受
        offset-aware 的 datetime：以前接口直接把 `2026-10-20T19:00:00+08:00`
        这类输入打成 500（DataError: can't subtract offset-naive and offset-aware
        datetimes），而不是 422。这里换算掉，语义也更正确（给的是同一时刻）。
        前端提交的本来就是 naive 本地时间，行为不变。
        """
        if v is None or v.tzinfo is None:
            return v
        return v.astimezone(SITE_TZ).replace(tzinfo=None)

    @model_validator(mode="after")
    def _check_times(self):
        # 到这里 start/end 一定都是 naive 了（上面的字段校验器统一换算过）；
        # 仍保留一次防御性判断，避免将来有人绕过校验器直接构造模型
        if (self.start_date.tzinfo is None) == (self.end_date.tzinfo is None):
            if self.end_date <= self.start_date:
                raise ValueError("结束时间必须晚于开始时间")
        return self


class TournamentUpdate(TournamentCreate):
    """编辑报名中的赛事：字段与创建**完全一致**（前端复用同一个表单页）。

    刻意继承而不是另写一份：两边校验（长度/范围/时区换算/结束晚于开始）必须一字不差，
    否则「创建时能过、编辑时 422」这类偏差会在升级后才被发现。

    唯一的例外是 `preselect_player_ids`：它只在创建时生效（编辑页不提供该入口），
    接口那边显式忽略 —— 见 `api/tournaments.update_tournament` 的说明。
    """


class TournamentBrief(BaseModel):
    id: int
    title: str
    location: str | None
    start_date: datetime
    end_date: datetime
    max_participants: int
    status: str
    registered_count: int = 0
    court_name: str | None = None
    total_matches: int | None = None
    points_to_win: int = 11
    registration_open_at: datetime | None = None
    # 排赛模式：balanced 完整赛程 / court_first 边打边排
    schedule_mode: str = "balanced"
    created_at: str

    class Config:
        from_attributes = True


class TournamentListOut(BaseModel):
    """列表分页响应。原先返回裸数组且没有分页，前端上拉加载永远拿不到第二页。"""
    items: list[TournamentBrief]
    total: int
    has_more: bool


class TournamentDetail(BaseModel):
    id: int
    creator_id: int
    title: str
    description: str | None
    location: str | None
    start_date: datetime
    end_date: datetime
    max_participants: int
    status: str
    courts: list[CourtOut] = []
    registered_count: int = 0
    # 取消过报名的人数：>0 时详情页才显示「取消报名记录」入口，避免平时多一次请求
    cancelled_count: int = 0
    # 还没裁判的场次数（未打完 + 没有在任裁判）：>0 时赛事详情页才显示「一次性分配裁判」
    pending_referee_count: int = 0
    # 已经开打的场次数（在打 + 已打完）：==0（一场都没开打）时详情页才显示「重排赛程」，
    # 因为那个入口会把当前这份赛程整批删掉重排（有人在打/打过就不能这么做）
    started_match_count: int = 0
    total_matches: int | None = None
    points_to_win: int = 11
    # 费用单价（分）：创建/编辑时填写，结算弹窗据此预填（见 models/tournament.py）
    court_price_cents: int = 4000
    ball_price_cents: int = 500
    # 费用结算快照：结束后由房主/管理员填写，未填写时为 None
    settlement: SettlementOut | None = None
    # 开赛名单人数（player_stats 全部行，含赛中退赛）—— 结算弹窗里展示「N 人平摊」用
    roster_count: int = 0
    registration_open_at: datetime | None = None
    # 排赛模式：balanced 完整赛程 / court_first 边打边排（见 models/tournament.py）
    schedule_mode: str = "balanced"
    # 混双模式（每场搭档一男一女）：开赛时选定，见 models/tournament.py。
    # 这里给的是**有效值**（库里标记 且 当下男女仍相等、每人都设置了性别才为 True），
    # 因为赛中可能出现"名单变了、标记还没来得及降级"的窗口（见 api/tournaments._tournament_detail）。
    mixed_doubles: bool = False
    # 报名者的性别分布 + "现在能不能开混双"（男女人数相等、每人都设置了性别、男女各≥2）。
    # 前端据 mixed_doubles_available 决定点「开始比赛」时要不要弹那个选择框 ——
    # 判定用服务端的结论，不在前端自己数，免得两处口径不一致。
    male_count: int = 0
    female_count: int = 0
    mixed_doubles_available: bool = False
    server_now: datetime
    is_registered: bool = False
    # 「在场选手」：未退赛、且账号未被禁用（与裁判候选人池 `_active_player_ids` 同一口径）。
    # 详情页据此决定要不要给**普通选手**显示「一次性分配裁判」——
    # 房主/管理员/超管那一路由前端 canManage 判定，两者取或（后端 can_assign 同一套规则）
    is_on_site: bool = False
    created_at: str

    class Config:
        from_attributes = True


class RegistrationOut(BaseModel):
    id: int
    user_id: int
    username: str
    avatar: str
    created_at: str
    # 该账号是否可用（False = 已禁用）。前端「转让房主」等"选人"场景据此刻意排除，
    # 免得把房主交给一个登录不进来的人
    user_is_active: bool = True


class CancellationOut(BaseModel):
    """取消报名 / 赛中退赛记录（两者都是标记失效、不删行，所以查得到是谁）"""
    user_id: int
    username: str
    avatar: str
    # 老数据没有这个时间（该列是后来补的），前端按「未知时间」展示
    cancelled_at: str | None = None
    # cancel = 报名阶段取消；withdraw = 开赛后退出（该场已建过 PlayerStats）
    kind: str = "cancel"
    # 谁把它取消/移出的（与审计 detail.by 同一份语义）：
    #   self = 本人；host = 房主代取消；admin = 管理员代取消；other = 其他代操作。
    # 老数据没有记录 → cancelled_by 为 None，前端按「本人」处理、不显示代言。
    cancelled_by_id: int | None = None
    cancelled_by_username: str | None = None
    cancelled_by: str | None = None

    class Config:
        from_attributes = True
