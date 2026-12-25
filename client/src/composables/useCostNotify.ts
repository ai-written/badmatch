import { watch, type Ref } from 'vue'
import api from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { showNotify } from 'vant'
import { fmtYuan } from '@/utils/settlement'

/**
 * 收到「费用已结算 / 已更新」广播（cost_settled）时，给**参与人**弹顶部通知。
 *
 * 为什么还要再拉一次赛事详情：广播只带汇总数字（总额/人均/人数），「我应付多少」
 * 要看结算快照里的参与人名单 —— 广播里不带全量名单（人多的赛事没必要每个订阅者
 * 都推一遍）。详情接口本来就带 `settlement`，一次轻量 GET 就够。
 *
 * 非参与人（围观者、不参赛的房主/管理员）不弹：他们不需要知道谁该转多少钱，
 * 结果在详情页「费用结算」卡片里看得到。
 */
export function useCostNotify(
  tournamentId: number,
  lastMessage: Ref<any>,
  opts?: { shouldNotify?: () => boolean },
) {
  const auth = useAuthStore()
  watch(lastMessage, async (msg) => {
    if (msg?.type !== 'cost_settled') return
    // 自己刚提交的那次不弹（页面已 toast + 卡片已刷新，再弹一条是重复反馈）
    if (opts?.shouldNotify && !opts.shouldNotify()) return
    try {
      if (!auth.user) {
        try { await auth.fetchMe() } catch { /* 拿不到身份就不弹 */ }
      }
      const res = await api.get(`/tournaments/${tournamentId}`, { skipLoading: true } as any)
      const s = res.data?.settlement
      if (!s) return
      const mine = (s.participants || []).find((p: any) => p.user_id === auth.user?.id)
      if (!mine) return
      const head = msg.updated ? '费用已更新' : '费用已结算'
      showNotify({
        type: 'primary',
        message: `${head}：你应付 ${fmtYuan(mine.amount_cents)}（共 ${fmtYuan(s.total_cents)}，${s.participant_count} 人平摊）`,
        duration: 6000,
      })
    } catch {
      // 广播只是提示：拉取失败不打扰用户，详情页的卡片仍是权威展示
    }
  })
}
