"""总场次上限按场地数分档：1 片 30 / 2 片 60 / 3 片 100。

同一套上限同时管四处：创建/编辑校验（`_check_total_matches`）、写入时的对齐
（`_align_total_matches`）、可选档位列表（`_valid_match_options`）、开赛与追加比赛
（`engine_api`，都用 `scheduler.max_total_matches`）。这里把纯函数锁住，防止改一处
忘一处出现「界面能选、提交被拒」或者反过来。
"""
import pytest
from fastapi import HTTPException

from app.api.tournaments import (
    _align_total_matches,
    _check_total_matches,
    _valid_match_options,
)
from app.engine.scheduler import (
    MAX_TOTAL_MATCHES,
    TOTAL_MATCHES_CAP_BY_COURTS,
    max_total_matches,
)


def _courts(count):
    """造 count 个场地对象（只关心数量）。"""
    return [object() for _ in range(count)]


def test_cap_by_court_count():
    assert TOTAL_MATCHES_CAP_BY_COURTS == {1: 30, 2: 60, 3: 100}
    assert MAX_TOTAL_MATCHES == 100
    assert max_total_matches(None) == 30
    assert max_total_matches(0) == 30      # 没填场地号 / 老数据按 1 片算
    assert max_total_matches(1) == 30
    assert max_total_matches(2) == 60
    assert max_total_matches(3) == 100
    assert max_total_matches(4) == 100     # 超上限也不抛（创建时已被 MAX_COURTS 拦）


def test_check_total_matches_allows_up_to_the_cap():
    _check_total_matches(None, _courts(1))   # None = 开赛时自动算，不拦
    _check_total_matches(30, _courts(1))
    _check_total_matches(60, _courts(2))
    _check_total_matches(100, _courts(3))


@pytest.mark.parametrize("total,courts,cap", [(31, 1, 30), (61, 2, 60), (101, 3, 100)])
def test_check_total_matches_rejects_over_the_cap(total, courts, cap):
    with pytest.raises(HTTPException) as exc:
        _check_total_matches(total, _courts(courts))
    assert exc.value.status_code == 400
    assert str(cap) in exc.value.detail


def test_align_total_matches_respects_the_court_cap():
    # 2 片场地 12 人：36 场（最优档）以前被 30 截掉，现在保留
    assert _align_total_matches(12, 36, courts=2) == 36
    assert _align_total_matches(12, 60, courts=2) == 60
    # 1 片场地超过 30 的值会被压回该场地下的最大合法档
    assert _align_total_matches(8, 60, courts=1) == 30
    # 人数对齐的口径不变
    assert _align_total_matches(12, 14, courts=2) == 15


def test_match_options_are_capped_by_court_count():
    one = _valid_match_options(12, 1)
    two = _valid_match_options(12, 2)
    assert max(o["total"] for o in one["options"]) == 30
    assert max(o["total"] for o in two["options"]) == 60
    assert 36 in [o["total"] for o in two["options"]]
    for opt in two["options"]:
        assert (4 * opt["total"]) % 12 == 0
        assert opt["per_person"] == (4 * opt["total"]) // 12


def test_cap_unlocks_previously_unreachable_options():
    # 17 人步长 17：1 片只有 17 场；2 片才有 17 / 34 / 51
    assert [o["total"] for o in _valid_match_options(17, 1)["options"]] == [17]
    assert [o["total"] for o in _valid_match_options(17, 2)["options"]] == [17, 34, 51]
    # 3 片 16 人（步长 4）：能拿到 100
    assert max(o["total"] for o in _valid_match_options(16, 3)["options"]) == 100
