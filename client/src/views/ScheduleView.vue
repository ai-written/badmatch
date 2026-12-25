<template>
  <div class="schedule-page vh-page">
    <div class="schedule-scroll">
    <van-pull-refresh v-model="refreshing" @refresh="onRefresh" class="pull-fill">
      <AppHero :height="132">
        <div class="ui-hero-nav">
          <button class="back" @click="goBack">‹ 返回</button>
          <span class="title">对阵表</span>
          <span class="acts">
            <span class="nav-link" @click="$router.push(`/tournament/${route.params.id}/rankings`)">积分榜</span>
          </span>
        </div>
      </AppHero>
      <div class="pull-inner">
    <div v-if="rounds.length === 0 && loadFailed" class="empty-block">
      <div class="load-failed">
        <van-icon name="warning-o" size="22" />
        <span>赛程加载失败</span>
        <span class="load-failed-sub">赛事可能已被删除，或网络异常</span>
        <van-button size="small" round plain type="primary" @click="onRefresh">重试</van-button>
      </div>
    </div>
    <div v-else-if="rounds.length === 0" class="empty-block">
      <van-empty description="暂无赛程" />
    </div>

    <template v-else>
      <!-- 按人筛选：只看某些人（可多选）/ 排除一个或多个人（可多选，可叠加）。条件会记住（见下方 FILTER_KEY）
           「分配裁判」并进这一行：原先单独占一条 bar，顶部太空。
           注意本行**不能加 margin-top** —— e2e 基线断言「滚动内容首元素距容器顶 12px」
           （见 tests/e2e/run.mjs 的 baseline） -->
      <div class="filter-bar">
        <div class="filter-chip" :class="{ on: filterActive }" @click="openFilter">
          <van-icon name="filter-o" size="14" />
          <span class="filter-text">{{ filterSummary }}</span>
          <van-icon name="arrow-down" size="10" />
        </div>
        <span v-if="myPlayerId != null" class="filter-mini"
              :class="{ on: onlyMeActive }" @click="toggleOnlyMe">只看我</span>
        <span v-if="filterActive" class="filter-mini clear" @click="clearFilter">清除</span>
        <!-- 有场次缺裁判时才出现（赛事进行中 + 我是本赛事在场选手）；数字 = 待分配的场次数。
             没活干时整块不显示：后端只填空缺、不会重新分配，留着点了也没反应。
             点开后用「第 N 场」说明要分哪几场（与列表里的编号一致） -->
        <span v-if="canAutoAssign" class="filter-mini assign assign-todo"
              :class="{ busy: assigning }"
              :title="`第 ${fmtMatchNo(pendingMatchNo)} 场还没裁判`" @click="doAutoAssign">
          分配裁判 {{ pendingMatchNo.length }}
        </span>
      </div>

      <!-- 多场地赛事：两片场地各是一条队列，切 Tab 只看一条（Tab 上标着这条队打到第几场） -->
      <div v-if="courtTabs.length > 1" class="court-tabs">
        <span class="court-tab" :class="{ on: courtTab === '' }" @click="selectCourtTab('')">全部</span>
        <span
          v-for="c in courtTabs"
          :key="c"
          class="court-tab"
          :class="{ on: courtTab === c }"
          @click="selectCourtTab(c)"
        >
          {{ c }}<em class="court-tab-sub">{{ courtProgressMap[c] }}</em>
        </span>
      </div>

      <!-- 赛事已提前结束：所有比赛只读 -->
      <div v-if="tournamentEnded" class="readonly-banner">
        <van-icon name="lock" />
        <span>赛事已结束，赛程与比分已锁定</span>
      </div>
      <!-- 「边打边排」模式：没有完整赛程，打完一场才排下一场 —— 得在页面上说清楚，
           否则用户会以为"赛程怎么只有两场" -->
      <div v-if="isCourtFirst" class="court-banner jit-banner">
        <van-icon name="clock-o" />
        <span>边打边排模式：打完一场自动排下一场，场地不空等（因此看不到完整赛程）</span>
      </div>
      <!-- 多场地赛事：某一场得先等谁打完（顶部只留这一条提示） -->
      <div v-if="nextUpHint" class="court-banner skip-banner">
        <van-icon name="exchange" />
        <span>{{ nextUpHint }}</span>
      </div>
      <!-- 默认折叠较早的已完成比赛，只留最近 1 场；点击展开查看全部 -->
      <div v-if="hasHiddenFinished" class="hidden-toggle" @click="showAllFinished = !showAllFinished">
        <van-icon :name="showAllFinished ? 'arrow-up' : 'arrow-down'" />
        <span v-if="showAllFinished">收起较早的已完成比赛</span>
        <span v-else>已隐藏 {{ hiddenFinishedCount }} 场已完成比赛</span>
      </div>

      <van-empty v-if="visibleRounds.length === 0 && filterActive" description="没有符合筛选条件的比赛">
        <van-button size="small" round plain type="primary" @click="clearFilter">清除筛选</van-button>
      </van-empty>
      <van-empty v-else-if="visibleRounds.length === 0" description="已完成比赛已全部收起" />

      <template v-for="r in displayRounds" :key="r.id">
        <div class="round-section">
          <div
            v-for="m in r.matches"
            :key="m.id"
            :ref="(el: any) => { if (m.id === targetMatchId) targetCard = el as HTMLElement }"
            class="match-card"
            :class="{ my: isMyMatch(m), target: m.id === highlightMatchId }"
            @click="goScore(m)"
          >
          <div class="match-row">
            <div class="match-side" :class="{ win: m.winner_pairing_id === m.pairing_a.id }">
              <div class="player-block" :class="{ win: m.winner_pairing_id === m.pairing_a.id }">
                <div class="avatar-badge">
                  <van-image lazy-load round width="36" height="36" :src="m.pairing_a.player_a.avatar || defaultAvatar" />
                  <span v-if="m.pairing_a.player_a.id === auth.user?.id" class="me-badge">我</span>
                  <span class="badge-icon" v-if="m.status === 'finished' && m.winner_pairing_id === m.pairing_a.id">🏆</span>
                </div>
                <span class="player-name">{{ m.pairing_a.player_a.username }}</span>
              </div>
              <div class="player-block" :class="{ win: m.winner_pairing_id === m.pairing_a.id }">
                <div class="avatar-badge">
                  <van-image lazy-load round width="36" height="36" :src="m.pairing_a.player_b.avatar || defaultAvatar" />
                  <span v-if="m.pairing_a.player_b.id === auth.user?.id" class="me-badge">我</span>
                  <span class="badge-icon" v-if="m.status === 'finished' && m.winner_pairing_id === m.pairing_a.id">🏆</span>
                </div>
                <span class="player-name">{{ m.pairing_a.player_b.username }}</span>
              </div>
            </div>

            <div class="match-mid">
              <div class="mid-main">
                <template v-if="m.status === 'finished'">
                  <span class="score-num" :class="{ red: m.score_a > m.score_b }">{{ m.score_a }}</span>
                  <span class="score-div">:</span>
                  <span class="score-num" :class="{ red: m.score_b > m.score_a }">{{ m.score_b }}</span>
                </template>
                <template v-else-if="m.score_a != null || m.score_b != null">
                  <span class="score-num">{{ m.score_a }}</span>
                  <span class="score-div">:</span>
                  <span class="score-num">{{ m.score_b }}</span>
                </template>
                <span v-else class="vs-badge">VS</span>
              </div>
              <!-- 场次编号放在 VS/比分的正下方（e2e 按 .match-card .match-num 取编号，class 不能改） -->
              <span class="match-num">第{{ m.globalIdx }}场</span>
              <!-- 多场地赛事：这场在几号场。单独一个 span（不并进 .match-num 的文本里，
                   否则 e2e 断言的编号文本会变成"第3场1号场"）。
                   后面直接接「该上场 / 等谁」——**在列表上就能看出能不能打**，
                   不用点进记分页试一次才知道。 -->
              <span
                v-if="courtLabelOf(m)"
                class="match-court"
                :class="{ 'is-next': isNextUp(m), 'is-wait': !!blockedText(m) }"
              >
                {{ courtLabelOf(m) }}<template v-if="isNextUp(m)"> · 该上场</template><template v-else-if="blockedText(m)"> · 等{{ blockedText(m) }}</template>
              </span>
            </div>

            <div class="match-side" :class="{ win: m.winner_pairing_id === m.pairing_b.id }">
              <div class="player-block" :class="{ win: m.winner_pairing_id === m.pairing_b.id }">
                <div class="avatar-badge">
                  <van-image lazy-load round width="36" height="36" :src="m.pairing_b.player_a.avatar || defaultAvatar" />
                  <span v-if="m.pairing_b.player_a.id === auth.user?.id" class="me-badge">我</span>
                  <span class="badge-icon" v-if="m.status === 'finished' && m.winner_pairing_id === m.pairing_b.id">🏆</span>
                </div>
                <span class="player-name">{{ m.pairing_b.player_a.username }}</span>
              </div>
              <div class="player-block" :class="{ win: m.winner_pairing_id === m.pairing_b.id }">
                <div class="avatar-badge">
                  <van-image lazy-load round width="36" height="36" :src="m.pairing_b.player_b.avatar || defaultAvatar" />
                  <span v-if="m.pairing_b.player_b.id === auth.user?.id" class="me-badge">我</span>
                  <span class="badge-icon" v-if="m.status === 'finished' && m.winner_pairing_id === m.pairing_b.id">🏆</span>
                </div>
                <span class="player-name">{{ m.pairing_b.player_b.username }}</span>
              </div>
            </div>

            <div class="match-info">
              <span v-if="m.status === 'finished' && m.duration_seconds != null" class="match-dur">{{ fmtDuration(m.duration_seconds) }}</span>
              <!-- 名字最多 4 个字（多了截断加省略号，见 shortRefereeName）：右列只有 ~60px，
                   再长就会折行并把「（已卸任）」挤没。已卸任标记单独一个 nowrap 的 span，
                   这样非折不可时是从名字后面断开，而不是从名字中间劈开。
                   e2e 是按 .match-card 里的 .foot-ref 取文本的，class 不能动 -->
              <span v-if="m.referee" class="foot-ref has"><span class="foot-ref-name">裁 {{ shortRefereeName(m.referee.username) }}</span><span v-if="!m.active_referee" class="foot-ref-state">（已卸任）</span></span>
              <van-button v-if="m.can_referee" size="mini" type="primary" round @click.stop="claimReferee(m)">裁判</van-button>
            </div>
          </div>
        </div>
      </div>
      </template>
    </template>
      </div>
    </van-pull-refresh>
    </div>

    <!-- 筛选面板：面板里改动的是草稿，点「确定」才生效（避免边点边变、误触后回不去） -->
    <van-popup v-model:show="showFilter" position="bottom" round class="vh-sheet vh-60">
      <div class="filter-panel-head">
        <span class="filter-panel-title">筛选比赛</span>
        <van-icon name="cross" size="18" @click="showFilter = false" />
      </div>
      <div class="vh-sheet-body filter-panel-body">
        <div class="filter-label">只看某人的比赛（可多选）</div>
        <!-- 多选匹配方式：默认「或」（任意一人），可切成「且」（必须同场）或
             「搭档」（正好 2 人，看这两人是不是同一队）。
             刻意不用 .pick-row 这个类名：e2e 是按 .pick-row 的下标定位选手行的（0=只看、1=排除） -->
        <div class="mode-row">
          <span class="pick" :class="{ on: draftMode === 'any' }" @click="draftMode = 'any'">或（任意一人）</span>
          <span class="pick" :class="{ on: draftMode === 'all' }" @click="draftMode = 'all'">且（必须同场）</span>
          <span class="pick" :class="{ on: draftMode === 'partner' }" @click="draftMode = 'partner'">搭档（同一队）</span>
        </div>
        <div class="pick-row">
          <span class="pick" :class="{ on: draftOnlyIds.length === 0 }" @click="clearDraftOnly()">全部</span>
          <span v-for="p in playerOptions" :key="p.id" class="pick"
                :class="{ on: draftOnlyIds.includes(p.id) }" @click="toggleDraftOnly(p.id)">{{ p.username }}</span>
        </div>
        <div v-if="draftMode === 'all' && draftOnlyIds.length > 4" class="filter-hint warn">
          「且」要求所选的人出现在同一场里，而 2v2 一场只有 4 人 —— 现在选了 {{ draftOnlyIds.length }} 人，
          筛不出任何比赛。
        </div>
        <div v-if="draftMode === 'partner' && draftOnlyIds.length > 0 && draftOnlyIds.length !== 2" class="filter-hint warn">
          「搭档」看的是「这两个人是不是同一队」，要正好选 2 个人（现在选了 {{ draftOnlyIds.length }} 个）。
          2v2 一队只有 2 人，选 1 个或 3 个以上都筛不出比赛。
        </div>

        <div class="filter-label">排除（可多选）</div>
        <div class="pick-row">
          <span v-for="p in playerOptions" :key="p.id" class="pick"
                :class="{ on: draftExclude.includes(p.id), muted: draftOnlyIds.includes(p.id) }"
                @click="toggleDraftExclude(p.id)">{{ p.username }}</span>
        </div>
        <div class="filter-hint">
          「或」= 选中的人里任意一位参加的比赛（默认）；「且」= 这些人必须出现在同一场里（2v2 一场只有 4 人）；
          「搭档」= 正好选 2 个人，只看他们「同一队」的比赛（同场但互为对手的场次不算，这是它和「且」的区别）。
          排除是并集：排除谁，谁参加的比赛就都不显示。两者可叠加：
          例如「只看张三、李四」并「排除王五」= 张三或李四参加、且王五不参加的比赛。
        </div>
      </div>
      <div class="filter-actions">
        <van-button round plain block @click="resetDraft">重置</van-button>
        <van-button round type="primary" block @click="applyFilter">确定</van-button>
      </div>
    </van-popup>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import api from '@/api/client'
import { useWebSocket } from '@/composables/useWebSocket'
import { useResumeRefresh } from '@/composables/useResumeRefresh'
import { useGoBack } from '@/composables/useGoBack'
import { useCostNotify } from '@/composables/useCostNotify'
import AppHero from '@/components/AppHero.vue'
import {
  withGlobalIndex, hiddenFinishedIds, renderRounds, filterRounds, playersInRounds,
  normalizeFilter, isFilterActive, focusMatchId, focusScrollTop,
  pruneFilter, isOnlyMeFilter, nextOnlyMeFilter, filterRoundsByCourt, courtProgress,
  hoistNextUp,
  emptyFilter, shortRefereeName, type ScheduleFilter, type OnlyMode,
} from '@/utils/schedule'
import { showToast, showConfirmDialog } from 'vant'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const { goBack } = useGoBack()
const refreshing = ref(false)
const rounds = ref<any[]>([])
// 加载失败（赛事不存在/网络异常）与「暂无赛程」必须区分开
const loadFailed = ref(false)
// 已成功加载过赛程的**赛事 id**（不是布尔）：护栏按赛事记，这样将来即使同组件被
// 复用到另一个赛事（路由未重建组件），也不会拿"新赛事的名单"去剪"旧赛事的条件"
const roundsLoadedFor = ref<number | null>(null)
const defaultAvatar = 'https://img.yzcdn.cn/vant/cat.jpeg'
// 赛事详情（只用于判断「我是不是本赛事在场选手」= is_registered，见 fetchDetail）
const detail = ref<any>(null)

function isMyMatch(m: any) {
  if (!auth.user) return false
  const uid = auth.user.id
  return [m.pairing_a?.player_a?.id, m.pairing_a?.player_b?.id, m.pairing_b?.player_a?.id, m.pairing_b?.player_b?.id].includes(uid)
}

function fmtDuration(sec: number) {
  if (sec < 60) return `${sec}秒`
  return `${Math.round(sec / 60)}分钟`
}

async function fetchRounds(skipLoading = false) {
  try {
    const res = await api.get(`/tournaments/${route.params.id}/rounds`, { skipLoading } as any)
    rounds.value = res.data
    loadFailed.value = false
    // 记下"这个赛事的赛程已成功加载过"，剪枝护栏用（见 roundsLoadedFor 的说明）
    roundsLoadedFor.value = tid
    // 多场地赛事还要知道"现在该上哪几场"（跳场判定 + 本批轮空）—— 见 fetchNextUp
    fetchNextUp()
  } catch (e) {
    // 赛事不存在（后端现在返回 404）或网络异常：
    // 不能让它显示成「暂无赛程」——那是「赛事还没有比赛」的意思，两回事
    if (rounds.value.length === 0) loadFailed.value = true
    throw e
  }
}

/**
 * 「现在该上哪几场」：服务端算好的跳场判定。
 *
 * 多场地赛事里两片场地各打各的，最早那场如果有人在邻场还没打完就跳过它先打后面的。
 * 只有 `courts >= 2`（真的多场地同时开打）才会用到下面的提示条 —— 单场地赛事
 * 这份数据是 `courts: 1`，界面与以前完全一样。
 * 失败静默：这是锦上添花的提示，不能因为它让整页报错。
 */
async function fetchNextUp() {
  if (nextUpOff) return
  try {
    const res = await api.get(`/tournaments/${route.params.id}/next-up`, { skipLoading: true } as any)
    nextUp.value = res.data
    // 单场地赛事（courts < 2）用不上跳场与轮空提示：问一次就够了，之后不再打这个接口，
    // 免得每次实时刷新都多一次请求
    if ((res.data?.courts || 0) < 2) nextUpOff = true
  } catch {
    nextUp.value = null
  }
}

function goScore(m: any) {
  if (!auth.token) {
    sessionStorage.setItem('loginRedirect', `/tournament/${route.params.id}/schedule`)
    router.push('/profile')
    return
  }
  router.push(`/tournament/${route.params.id}/score/${m.id}?num=${m.globalIdx}`)
}

async function claimReferee(m: any) {
  // 本场已有在任裁判时先确认：认领会**顶替**对方（用于裁判临时有事要转让，
  // 或原裁判手机没电了借别人的手机代认领）。后端允许顶替，这里只做提醒。
  const cur = m.active_referee
  if (cur && cur.id !== auth.user?.id) {
    try {
      await showConfirmDialog({
        title: '顶替本场裁判',
        message: `本场裁判是「${cur.username}」。确认后改由你执裁，对方将失去记分权限（会收到站内消息）。`,
        confirmButtonText: '顶替',
        cancelButtonText: '取消',
      })
    } catch {
      return // 取消
    }
  }
  await api.post(`/tournaments/${route.params.id}/matches/${m.id}/claim-referee`)
  showToast('认领成功')
  // 认领后立即进入该场记分页，省掉用户再点一次
  router.push(`/tournament/${route.params.id}/score/${m.id}?num=${m.globalIdx}`)
}

const tid = Number(route.params.id)
const { lastMessage } = useWebSocket(tid)
// 收到「费用已结算 / 已更新」广播时给参与人弹顶部通知（非参与人不弹）
useCostNotify(tid, lastMessage)
// 后台静默刷新：实时广播触发，不弹全局「加载中...」。
// referee_claimed / referee_released 同样要跟：认领、卸任、以及「被顶替」都会改变
// 卡片上的「裁 X」与「裁判」按钮状态，不接的话别人认领完你这边还是旧样子。
watch(lastMessage, (msg) => {
  const t = msg?.type
  // registration_updated：有人退赛会**重排赛程**（未开打的轮次被删、重新生成），
  //   不重拉的话列表与筛选条件都停在旧快照上（「已不在赛程里的人」也剪不掉）；
  // tournament_finished：比赛全部打完自动结束时后端只发这一个事件，
  //   少了它就看不到「赛事已结束」的只读横幅。
  // schedule_updated：赛中追加了比赛，新排出来的轮次要立刻出现。
  // referees_assigned：一次分了很多场裁判（详情页的「一次性分配」只发这一条汇总事件），
  //   收到就重拉一次赛程，卡片上的「裁 X」和「分配裁判 N」一起更新。
  if (t === 'match_updated' || t === 'referee_claimed' || t === 'referee_released'
      || t === 'referees_assigned'
      || t === 'registration_updated' || t === 'schedule_updated'
      || t === 'tournament_finished') {
    fetchRounds(true).catch(() => {})
  }
})
// 锁屏/后台返回时补一次刷新（冻结期间 WebSocket 可能已断，不再收得到广播）
useResumeRefresh(async () => { await fetchRounds(true) })

/** 详情只用来判断「我是不是本赛事在场选手」（真正的权限在后端）。
 *  刻意不让它的失败影响赛程：拿不到就保持 null，isParticipant 退化为按赛程推断。 */
async function fetchDetail() {
  try {
    const res = await api.get(`/tournaments/${route.params.id}`, { skipLoading: true } as any)
    detail.value = res.data
  } catch {
    /* 忽略：见上面的说明 */
  }
}

async function onRefresh() {
  try {
    await fetchRounds(true)
    await fetchDetail()
  } catch {
    // 失败态已由 fetchRounds 置位；拦截器也已提示
  } finally {
    refreshing.value = false
  }
}
// --- 隐藏较早的已完成比赛 ---
// 默认只保留最后 1 场已完成的比赛，其余折叠；点击提示条可全部展开。
// 具体规则与编号逻辑见 utils/schedule.ts（纯函数，便于单测）。
const showAllFinished = ref(false)

// 赛事是否已结束（提前结束也算）。必须与「折叠」用同一套判断：
// 否则手动提前结束时会出现「顶部说已锁定、列表却还在折叠」的自相矛盾
const tournamentEnded = computed(() =>
  rounds.value.some((r: any) => (r.matches || []).some((m: any) => m.tournament_status === 'finished'))
)

// --- 自动分配裁判（当前要打的那一批）---
// 范围 = 最早一个「还有比赛没打完」的轮次，与后端 /auto-assign-referees 同一套判断
// （那边才是权威，这里只用来决定按钮显不显示、提示哪几场）。
// 文案一律说**第几场**：界面上只有对阵表的「第 N 场」编号，没有「第 N 轮」这个概念
// （轮次只是后端分组，列表里并不显示），说「第 N 轮」用户对不上号。
// **只在真有场次缺裁判时出现**（赛事进行中 + 我是本赛事在场选手 + 当前这一批还有缺口）：
// 没活干时后端也不会重新分配，留一个点了没反应的按钮只会让人困惑；
// 当前这批打完后自动轮到下一批，有缺口时它自己就回来。
const assigning = ref(false)
// ── 多场地赛事（两片场地同时开打）专用的两块提示 ───────────────────────────
// next-up 是服务端算的"现在该上哪几场"：最早那场有人在邻场没打完就跳过它。
// 只有服务端说 courts >= 2 时才认为这局是多场地，界面与单场地赛事完全一样。
const nextUp = ref<any | null>(null)
// 单场地赛事第一次就关掉这个接口（见 fetchNextUp）：别让每次实时刷新都多一次请求
let nextUpOff = false
const isMultiCourt = computed(() => (nextUp.value?.courts || 0) >= 2)
/** 「边打边排」模式：没有完整赛程，打完一场自动排下一场（见后端 core/jit_schedule） */
/**
 * 「边打边排」模式：没有完整赛程，打完一场自动排下一场（见后端 core/jit_schedule）。
 * 除了看字段，还要确认**确实是多场地** —— 单场地永远按完整赛程跑（服务端也会回落），
 * 只信字段的话，历史数据被误标时会在单场地赛事上挂出这条提示（踩过）。
 */
const isCourtFirst = computed(() =>
  detail.value?.schedule_mode === 'court_first' && (detail.value?.courts?.length || 0) >= 2
)
/** 跳场提示：某一场被跳过了 / 或者两片场地都在打（都说明"现在该打哪一场"） */
const nextUpHint = computed(() => {
  if (!isMultiCourt.value) return ''
  const skipped = nextUp.value?.skipped || []
  const playing = (nextUp.value?.playing || []).map((p: any) => `第${p.match_number}场`)
  const canPlay = (nextUp.value?.next || []).map((n: any) => `第${n.match_number}场`)
  if (skipped.length) {
    const s = skipped[0]
    const waiting = s.waiting || []
    const who = waiting.map((w: any) => w.username).filter(Boolean).join('、') || '有人'
    const theirNo = waiting[0]?.match_number
    const head = `第${s.match_number}场要等 ${who} 打完${theirNo ? `第${theirNo}场` : '另一场'}`
    return canPlay.length ? `${head}，可先打 ${canPlay.join('、')}` : `${head}，先等一等`
  }
  // 没有可跳的，且所有场地都在打：说清"为什么下面还没轮到"
  const courts = nextUp.value?.courts || 0
  if (!canPlay.length && playing.length >= courts && courts >= 2) {
    return `${courts} 片场地都在打（${playing.join('、')}），等任一场结束后自动轮到下一场`
  }
  return ''
})
/** 「现在就该上」的场次 id（服务端算的，见 /next-up）：列表上标「该上场」 */
const nextUpIds = computed<Set<number>>(
  () => new Set<number>((nextUp.value?.next || []).map((n: any) => Number(n.match_id)))
)
/** 被跳过的场次 → 在等谁（只在"轮到它但被卡住"时才出现在这个窗口里） */
const skippedWaiters = computed(() => {
  const map = new Map<number, string>()
  for (const s of (nextUp.value?.skipped || [])) {
    const names = (s.waiting || []).map((w: any) => w?.username).filter(Boolean)
    map.set(s.match_id, names.join('、'))
  }
  return map
})
function isNextUp(m: any): boolean {
  return isMultiCourt.value && nextUpIds.value.has(m.id)
}
/**
 * 卡片上「这场在哪片场地」要显示什么（空字符串 = 不显示）。
 *
 * 只显示给**多场地**赛事：单场地赛事里这条信息恒为同一片场地，每一场都挂一个
 * "21号"除了吵没有信息量，而且一旦数据里有个别场次解析不到场地名，就会变成
 * "隔一场才有一个 21 号"，看着像 bug（线上真被问过）。
 *
 * 多场地赛事里如果某一场的 court_id 解析不出名字（场地被删过、或场地名是空的），
 * 显示「场地待定」—— 至少能看出"这场还没定场地"，而不是一片空白。
 */
const courtRowCount = computed(() => (detail.value?.courts || []).length)
function courtLabelOf(m: any): string {
  if (courtRowCount.value < 2) return ''
  return m.court_label || '场地待定'
}

/** 列表上只标「当前窗口」里被卡住的那一两场 —— 给全部 pending 都标橙会吵得看不清 */
function blockedText(m: any): string {
  if (!isMultiCourt.value) return ''
  return skippedWaiters.value.get(m.id) || ''
}
// 用带 globalIdx 的编号副本：号码必须与列表里显示的「第 N 场」完全一致。
// 「当前这一批」以**服务端**的 is_current 为准（正在进行中的场次所在轮次 + 最早一个
// 还有未打完场次的轮次）：开启跳场后"最早未完成的轮次"不再是唯一答案，各端自己算
// 会和服务端派裁判的口径分叉（按钮给第 7 场派、裁判跑去了第 8 场）。
// 老服务端没有这个字段时退回原来的算法，行为不变。
const currentRounds = computed(() => {
  const list = numberedRounds.value || []
  const flagged = list.filter((r: any) => r.is_current)
  if (flagged.length) return flagged
  const first = list.find((r: any) => (r.matches || []).some((m: any) => m.status !== 'finished'))
  return first ? [first] : []
})
/** 当前这一批里还没打完的场次编号（可能跨两个轮次：跳场之后这是正常形态） */
const liveMatchNo = computed(() =>
  currentRounds.value
    .flatMap((r: any) => r.matches || [])
    .filter((m: any) => m.status !== 'finished').map((m: any) => m.globalIdx)
)
/** 其中「还没有在任裁判」的场次编号 */
const pendingMatchNo = computed(() =>
  currentRounds.value
    .flatMap((r: any) => r.matches || [])
    .filter((m: any) => m.status !== 'finished' && !m.active_referee).map((m: any) => m.globalIdx)
)
/** [3,4] → 「3、4」；太多时省略成「3、4、5 等 6」 */
function fmtMatchNo(nums: number[]) {
  if (!nums.length) return ''
  return nums.slice(0, 3).join('、') + (nums.length > 3 ? ` 等 ${nums.length}` : '')
}
// 拿不到详情时退化为「我出现在赛程里」：宁愿少显示，也不要给外人一个点了必 403 的按钮
const isParticipant = computed(() => {
  if (detail.value) return !!detail.value.is_registered
  return rounds.value.some((r: any) => (r.matches || []).some((m: any) =>
    [m.pairing_a?.player_a?.id, m.pairing_a?.player_b?.id,
     m.pairing_b?.player_a?.id, m.pairing_b?.player_b?.id].includes(auth.user?.id)))
})
// 只有**进行中**的赛事才显示：报名中还没赛程、已结束整场只读（后端也会拒）。
// 优先用详情接口的状态（权威），详情拿不到时退化为「赛程里没有『赛事已结束』的标记」
const isOngoing = computed(() =>
  detail.value ? detail.value.status === 'ongoing' : !tournamentEnded.value
)
// 只有在**真的有场次要分配**时才显示这个按钮：没活干时它点了也不会重新分配
// （后端只填空缺、从不覆盖已有裁判），留一个点了没反应的按钮只会让人困惑。
// 当前这一批打完后会自动轮到下一批，有缺口时按钮自己就回来了。
const canAutoAssign = computed(() =>
  !!auth.token && isParticipant.value && isOngoing.value && pendingMatchNo.value.length > 0
)
async function doAutoAssign() {
  if (assigning.value) return
  const n = pendingMatchNo.value.length
  if (!n) {
    // 本端数据恰好被别的端补齐了（广播还没到）：别弹一个点了也没用的确认框
    showToast(`第 ${fmtMatchNo(liveMatchNo.value)} 场已有裁判，无需再次分配`)
    return
  }
  try {
    await showConfirmDialog({
      title: '自动分配裁判',
      message: `给第 ${fmtMatchNo(pendingMatchNo.value)} 场分配场下人员？会优先分给执裁次数最少的人`
        + '（并列随机），被分配到的人会收到站内消息。',
      confirmButtonText: '分配',
      cancelButtonText: '取消',
    })
  } catch {
    return // 取消
  }
  assigning.value = true
  try {
    const res = await api.post(`/tournaments/${route.params.id}/auto-assign-referees`, { scope: 'current' })
    const assigned = res.data?.assigned?.length ?? 0
    const skipped = res.data?.skipped?.length ?? 0
    const nums = (res.data?.assigned || []).map((a: any) => a.match_number).filter((x: any) => !!x)
    const label = nums.length ? `第 ${fmtMatchNo(nums)} 场` : `${assigned} 场`
    if (assigned === 0) showToast(res.data?.message || '没有需要分配的场次')
    else if (skipped > 0) showToast(`已分配${label}；${skipped} 场没有可用的场下人员`)
    else showToast(`已分配${label}的裁判`)
    await fetchRounds(true)
  } catch {
    // 失败提示由 axios 拦截器统一弹；这里只负责别让按钮一直转
  } finally {
    assigning.value = false
  }
}

// --- 按人筛选：只看某些人（可多选）/ 排除一个或多个人（可多选） ---
// 条件按赛事记住（同一台手机上回到这个赛事时还在），因此状态串存在 localStorage 里。
// 升级前的单选格式由 normalizeFilter 兼容读取（见 utils/schedule.ts）。
const FILTER_KEY = `schedule-filter:${route.params.id}`
function loadFilter(): ScheduleFilter {
  let parsed: unknown = null
  try {
    const raw = localStorage.getItem(FILTER_KEY)
    if (!raw) return emptyFilter()
    parsed = JSON.parse(raw)
  } catch {
    // 只有「读/解析失败」才当作坏键清掉：被外部写坏或更早版本的残留，
    // 不清掉的话每次打开都要再失败一次。
    // 注意 emptyFilter() 不能换成共享常量：那样 excludePlayerIds 数组会被各方共用。
    try { localStorage.removeItem(FILTER_KEY) } catch { /* 隐私模式下删不掉，只影响「记住筛选」 */ }
    return emptyFilter()
  }
  const f = normalizeFilter(parsed)
  // 旧格式迁移的回写**单独 try**：写不进去（Safari 无痕、配额满）只影响「记住筛选」，
  // 绝不能把刚刚已经读出来的合法条件一起丢掉 —— 那会让用户的条件静默消失。
  // 这里只做规范化、**不按赛程剪枝**：此刻 rounds 还没加载、playerOptions 是空的，
  // 剪枝会把用户存的条件整个清空（剪枝交给 playerOptions 的 watch）。
  try {
    if (JSON.stringify(f) !== JSON.stringify(parsed)) {
      if (isFilterActive(f)) localStorage.setItem(FILTER_KEY, JSON.stringify(f))
      else localStorage.removeItem(FILTER_KEY)
    }
  } catch { /* 写不进去不影响本次读取到的条件 */ }
  return f
}
const activeFilter = ref<ScheduleFilter>(loadFilter())
const filterActive = computed(() => isFilterActive(activeFilter.value))
// 候选项取自**全量**赛程：若取自筛选结果，选中「只看张三」后其他人就从列表里消失了，
// 再也切不回去。
const playerOptions = computed(() => playersInRounds(rounds.value))
const myPlayerId = computed(() => {
  const uid = auth.user?.id
  return uid != null && playerOptions.value.some((p) => p.id === uid) ? uid : null
})
// 「只看我」是否正处于生效状态（判定逻辑在 utils/schedule.ts，有单测）：
// 条件正好是「只看我一个人」才算生效 —— 不能只看「我在不在选中集合里」。
const onlyMeActive = computed(() => isOnlyMeFilter(activeFilter.value, myPlayerId.value))
// 赛中退赛会重排赛程（见 server 的 withdraw），被选中的那个人从此不再出现在任何一场比赛里：
// 他既不可能被筛出来，面板里也没有可点的 chip，条件会永远卡在集合里（摘要显示成 `#123`）。
// 因此赛程加载出来后就把这类 id 剪掉。两道护栏：
//   1. 只在这个赛事的赛程**成功加载过**之后才剪 —— 拉取失败时 rounds 也是空的，
//      这时剪会把用户存的条件当成"人已不在赛程"而清空；
//   2. 赛程里一个人都没有时不剪 —— 没有可比对的名单，而且此时筛选栏根本不渲染，
//      条件留着无害、等赛程回来还能自动生效（宁可暂时残留，也不要静默删掉用户的条件）。
// 剪枝规则本身在 utils/schedule.ts（有单测），这里只负责"什么时候剪"。
function pruneMissingIds(f: ScheduleFilter): ScheduleFilter {
  if (roundsLoadedFor.value !== tid || playerOptions.value.length === 0) return f
  return pruneFilter(f, playerOptions.value.map((p) => p.id))
}
// playerOptions 每次赛程刷新都会重新计算（含 WebSocket 广播触发的静默刷新），
// 因此这一个 watch 同时覆盖「刚进页面加载完」和「比赛进行中有人退赛」两种情况。
watch(playerOptions, () => {
  const before = activeFilter.value
  const next = pruneMissingIds(before)
  if (next === before) return   // 没变化（含"没加载好/零场次"）就什么都不做
  activeFilter.value = next
  persistFilter()
  // 剪枝是破坏性的（会覆盖 localStorage），不能静默：告诉用户条件被收窄了。
  // 「搭档」被剪到不是 2 个人时会降级成「或」（见 pruneFilter），这件事更要说清楚，
  // 否则用户只会发现"我筛的搭档怎么变成别人的场次了"
  const kept = next.onlyPlayerIds.length + next.excludePlayerIds.length
  const modeNote = before.onlyMode === 'partner' && next.onlyMode !== 'partner'
    ? '；「搭档」需要正好 2 人，已改回「或」' : ''
  showToast((kept > 0
    ? `已移除不在赛程中的筛选条件（还剩 ${kept} 人）`
    : '筛选条件里的人已不在赛程，已自动清除') + modeNote)
  // 面板正开着时，草稿也要跟着剪：否则草稿里留着一个面板上没有 chip 的 id，
  // 会让「全部」chip 也不高亮，看起来"什么都没选"（点确定虽然会自愈，但视觉上自相矛盾）
  const ids = new Set(playerOptions.value.map((p) => p.id))
  draftOnlyIds.value = draftOnlyIds.value.filter((id) => ids.has(id))
  draftExclude.value = draftExclude.value.filter((id) => ids.has(id))
})
function nameOf(id: number) {
  return playerOptions.value.find((p) => p.id === id)?.username || `#${id}`
}
/** 按面板（赛程里首次出场）的顺序排列 id。
 *  条件里存的是点选顺序，直接用会让摘要里的名字忽前忽后、与面板里的排列对不上；
 *  这只影响筛选栏那行文字，不涉及比赛列表的顺序（那份由赛程决定，见 filterRounds）。 */
function sortByPanelOrder(ids: number[]): number[] {
  const order = new Map(playerOptions.value.map((p, i) => [p.id, i]))
  return [...ids].sort((a, b) =>
    (order.get(a) ?? Number.MAX_SAFE_INTEGER) - (order.get(b) ?? Number.MAX_SAFE_INTEGER))
}
const filterSummary = computed(() => {
  const f = activeFilter.value
  if (!filterActive.value) return '全部比赛'
  const only = sortByPanelOrder(f.onlyPlayerIds)
  if (only.length === 0) return `已排除 ${f.excludePlayerIds.length} 人`
  // 2 人以内全列；3 人以上只列第一个 + 总数：筛选栏固定一行，长名单会被省略号截断，
  // 截断之后连「一共选了几个人」都看不出来（见 .filter-text 的 ellipsis）
  const onlyText = only.length <= 2
    ? only.map(nameOf).join('、')
    : `${nameOf(only[0])} 等 ${only.length} 人`
  // 「且」模式用「同场」开头、「搭档」用「搭档」开头：一眼能看出这次筛的是
  // "必须一起打"还是"必须是队友"，而不是"任一人"
  const prefix = f.onlyMode === 'all' ? '同场' : f.onlyMode === 'partner' ? '搭档' : '只看'
  // 「搭档」要正好 2 个人才有结果：人数不对时把原因写在摘要里 —— 比如选中的一方
  // 退赛后条件被剪成一个 id，列表空着，不打开面板就看不出为什么
  const need2 = f.onlyMode === 'partner' && only.length !== 2 ? '（需选 2 人）' : ''
  if (f.excludePlayerIds.length === 0) return `${prefix} ${onlyText}${need2}`
  return `${prefix} ${onlyText}${need2} · 排除 ${f.excludePlayerIds.length} 人`
})

const showFilter = ref(false)
const draftOnlyIds = ref<number[]>([...activeFilter.value.onlyPlayerIds])
const draftExclude = ref<number[]>([...activeFilter.value.excludePlayerIds])
const draftMode = ref<OnlyMode>(activeFilter.value.onlyMode)
function openFilter() {
  draftOnlyIds.value = [...activeFilter.value.onlyPlayerIds]
  draftExclude.value = [...activeFilter.value.excludePlayerIds]
  draftMode.value = activeFilter.value.onlyMode
  showFilter.value = true
}
// 「只看」多选：点一下选中/取消。选中时自动从排除里去掉 —— 同一人既「只看」又「排除」
// 结果必然为空（自相矛盾），面板里不该让用户凑出这种条件
function toggleDraftOnly(id: number) {
  const selected = draftOnlyIds.value.includes(id)
  draftOnlyIds.value = selected
    ? draftOnlyIds.value.filter((x) => x !== id)
    : [...draftOnlyIds.value, id]
  if (!selected) draftExclude.value = draftExclude.value.filter((x) => x !== id)
}
function clearDraftOnly() {
  draftOnlyIds.value = []
}
function toggleDraftExclude(id: number) {
  // 已在「只看」里的人不能被排除（两者叠加的结果必然为空）：
  // 光把 chip 置灰、点了没反应会让人以为界面卡了，这里明确说一句。
  if (draftOnlyIds.value.includes(id)) {
    showToast(`「${nameOf(id)}」已在「只看」里，不能再排除`)
    return
  }
  draftExclude.value = draftExclude.value.includes(id)
    ? draftExclude.value.filter((x) => x !== id)
    : [...draftExclude.value, id]
}
function resetDraft() {
  draftOnlyIds.value = []
  draftExclude.value = []
  draftMode.value = 'any'
}
function persistFilter() {
  try {
    // 没有条件就把键删掉，别在 localStorage 里留一个空壳条目（按赛事累积会越来越多）
    if (!isFilterActive(activeFilter.value)) {
      localStorage.removeItem(FILTER_KEY)
      return
    }
    localStorage.setItem(FILTER_KEY, JSON.stringify(activeFilter.value))
  } catch {
    // 隐私模式/被禁用时写不进去：只影响「记住筛选」，不该让页面报错
  }
}
function applyFilter() {
  // 再过一次剪枝：面板打开期间可能正好有人退赛（草稿里还留着他的 chip），
  // 不剪的话刚点「确定」就会把一个已不在赛程里的 id 写回条件
  activeFilter.value = pruneMissingIds(
    normalizeFilter({
      onlyPlayerIds: draftOnlyIds.value,
      excludePlayerIds: draftExclude.value,
      onlyMode: draftMode.value,
    }),
  )
  persistFilter()
  showFilter.value = false
}
function clearFilter() {
  activeFilter.value = emptyFilter()
  resetDraft()
  persistFilter()
}
function toggleOnlyMe() {
  const uid = myPlayerId.value
  if (uid == null) return
  // 「只看我」是**一键收敛**，不是往多选集合里加自己：不管当前选了多少人、排除了谁，
  // 点它都变成「只看我一个人」。排除必须一起清掉 —— 否则被别人挡住的、我自己参加的比赛
  // 仍然看不到，与按钮的字面意思不符。
  // 已经正好是「只看我一个人」时再点一下 = 取消筛选，回到全部比赛（保留开关键手感）。
  // 状态迁移是纯函数（utils/schedule.ts 的 nextOnlyMeFilter），有单测。
  activeFilter.value = nextOnlyMeFilter(activeFilter.value, uid)
  persistFilter()
}

// 处理顺序（不能颠倒）：
//   1. 先在**全量**赛程上编号 —— 筛选不改变「第N场」，同一场在不同筛选下编号一致
//   2. 再按人裁剪 —— 折叠规则只针对筛完剩下的比赛（只看某人时也能折叠他的旧战绩）
//   3. 最后折叠 + 丢掉空轮次
const numberedRounds = computed(() => withGlobalIndex(rounds.value))
// 多场地赛事：两片场地各自是一条独立队列，可以只挑一片看（见场地 Tab）。
// '' = 全部。**先按人裁、再按场地裁**：两件事互不干扰，且都不动「第N场」编号。
const filteredRounds = computed(() => {
  const byPeople = filterRounds(numberedRounds.value, activeFilter.value)
  // 只裁不重排：折叠/隐藏要按**原顺序**算（"最后一场已完成的保持展开"依赖它），
  // "该上场提前"放到 displayRounds 里做，见下面。
  return filterRoundsByCourt(byPeople, courtTab.value)
})
const hiddenIds = computed(() => hiddenFinishedIds(filteredRounds.value, showAllFinished.value, tournamentEnded.value))
const hiddenFinishedCount = computed(() => hiddenIds.value.size)
// ---- 多场地：场地 Tab（'' = 全部）----
// 两片场地是两条独立队列，混在一个列表里看不出现场"这条队排到哪了"。
// Tab 上直接标出该场地现在打到第几场（courtProgress），切过去就是那条队的顺序。
const courtTab = ref('')
const courtTabs = computed(() => {
  if (!isMultiCourt.value) return [] as string[]
  const names: string[] = []
  for (const r of numberedRounds.value || []) {
    for (const m of r.matches || []) {
      if (m.court_label && !names.includes(m.court_label)) names.push(m.court_label)
    }
  }
  return names
})
const courtProgressMap = computed(() => courtProgress(numberedRounds.value || []))
function selectCourtTab(name: string) {
  courtTab.value = name
}
const hasHiddenFinished = computed(() => hiddenFinishedCount.value > 0 || showAllFinished.value)
const visibleRounds = computed(() => renderRounds(filteredRounds.value, hiddenIds.value))
/**
 * 真正渲染的列表：多场地赛事把「现在就能上场」的那几场提到**待打段的最前面**
 * （不越过已完成/进行中的场次），避免每次下滑很久才找到该上的那场。
 * 单独一层而不是塞进 filteredRounds：折叠/隐藏要先按原顺序算完，再重排展示顺序。
 */
const displayRounds = computed(() => {
  const vis = visibleRounds.value
  if (!isMultiCourt.value || !nextUpIds.value.size) return vis
  const flat = vis.flatMap((r: any) => r.matches || [])
  return [{ id: -1, round_number: 0, matches: hoistNextUp(flat, nextUpIds.value) }]
})

// --- 进入页面时自动定位到当前该关注的比赛 ---
// 优先「进行中」的第一场；没有进行中的则取「待打」的第一场；
// 全部已结束（都折叠了）则不动。仅对本次进入页面生效，之后实时刷新不再抢占滚动位置。
// 落点在**筛选后**的比赛里取：只看某人时，别把视口滚到他根本不参加的场次上。
// 多场地赛事另有一条优先：直接定位到「该上场」的那一场（列表里它已经被提前，顺着看到即可）。
const initialScrollDone = ref(false)
const targetMatchId = computed<number | null>(() => {
  if (isMultiCourt.value) {
    const firstNext = (nextUp.value?.next || [])[0]
    if (firstNext) return Number(firstNext.match_id)
  }
  return focusMatchId(filteredRounds.value)
})
const targetCard = ref<HTMLElement | null>(null)
// 高亮不能跟着 initialScrollDone 一起消失：批处理会在首次绘制前就把它移除，等于从未显示。
// 因此单独用一个 id 记录「本次落点」，并在若干帧后由定时器清除，让高亮真正可见一段时间。
const highlightMatchId = ref<number | null>(null)
let highlightTimer: ReturnType<typeof setTimeout> | null = null
const HIGHLIGHT_MS = 2500

watch(
  [targetMatchId, visibleRounds],
  async () => {
    if (initialScrollDone.value || targetMatchId.value == null) return
    await nextTick()
    const el = targetCard.value
    // 目标比赛可能仍被折叠（例如还没打完却排在已完成的之后），此时不滚动
    if (!el) return
    initialScrollDone.value = true
    highlightMatchId.value = targetMatchId.value
    // 目标比赛落在可视区偏上约 1/3 处：上方保留一点上文（前面打到哪），
    // 下方留出更多空间展示后续比赛，比纯居中更实用。
    // 注意：不能先 scrollIntoView 再读坐标 —— scrollIntoView 的滚动不是立即可见的，
    // 随后读到的是滚动前的值，会造成二次滚动、落点偏低。这里一次算准。
    const scroller = el.closest('.schedule-scroll') as HTMLElement | null
    if (scroller) {
      // 用 rect 差值换算，而不是 el.offsetTop：
      // Vant 的 .van-pull-refresh__track 自带 position:relative，它才是真正的
      // offsetParent，所以 offsetTop 的基准与 scroller.scrollTop 的原点并不一致
      // （会差 .schedule-scroll 的 padding-top）。rect 差值不受此影响。
      const offsetInScroller =
        el.getBoundingClientRect().top - scroller.getBoundingClientRect().top
        - scroller.clientTop + scroller.scrollTop
      const top = focusScrollTop(offsetInScroller, scroller.clientHeight)
      // 显式 instant：behavior:'auto' 表示「沿用 CSS scroll-behavior」，
      // 若将来有全局 smooth 就不精确了
      scroller.scrollTo({ top, behavior: 'instant' as ScrollBehavior })
    } else {
      // 兜底：容器结构变化时退化为居中
      el.scrollIntoView({ block: 'center' })
    }
    if (highlightTimer) clearTimeout(highlightTimer)
    highlightTimer = setTimeout(() => {
      highlightMatchId.value = null
      highlightTimer = null
    }, HIGHLIGHT_MS)
  },
  { flush: 'post' },
)

onUnmounted(() => {
  if (highlightTimer) clearTimeout(highlightTimer)
})

onMounted(() => {
  fetchRounds().catch(() => {})
  // 「自动分配裁判」要知道我是不是本赛事在场选手（详情接口的 is_registered）
  fetchDetail()
  // 直接打开/刷新本页时 store 里还没有 user（fetchMe 由我的/详情/记分/积分榜各页自己调，
  // 本页原先漏了），而「我」角标、卡片 .my 高亮、以及筛选栏的「只看我」都依赖它 ——
  // 表现为分享出去的赛程链接打开后看不到自己的比赛。
  auth.fetchMe(true).catch(() => {})
})
</script>

<style scoped>
.schedule-page { display: flex; flex-direction: column; background: #f4f9ff; }
/* position: relative 让本容器成为卡片的 offsetParent，
   这样卡片的 offsetTop 才稳定等于「相对列表内容顶部」的偏移（自动定位依赖它） */
/* 这 12px 是 main.css 里 .van-pull-refresh 那套「padding + 负 margin」的落点：
   刷新容器的盒子会整体上移，滚动容器得留出同样的空间，否则上移的那截会被滚动容器
   自己裁掉。12px 同时覆盖了首条高亮上方所需的 11px（描边 2px + 光晕 14-3）。 */
.schedule-scroll { flex: 1; overflow-y: auto; position: relative; }
.pull-fill { min-height: 100%; }
/* 顶部余量由 main.css 的 .van-pull-refresh（裁剪框）+ 上面那个滚动容器的 padding 负责，
   内容本身不动 —— 详见 main.css 里的说明 */
.pull-inner { padding-bottom: 60px;  }

/* ---- 浮层：头图压上来（全站统一，详见 assets/ui.css） ---- */
.pull-inner {
  position: relative; margin-top: -28px; border-radius: 28px 28px 0 0;
  background: #f4f9ff; padding-top: 16px;
}
.pull-inner::before {
  content: ""; position: absolute; left: 0; right: 0; top: 0; height: 14px;
  margin-top: -14px; pointer-events: none;
  background: linear-gradient(to top, rgba(9, 52, 110, .10), rgba(9, 52, 110, 0));
}
.empty-block { padding-top: 80px; }
.load-failed {
  display: flex; flex-direction: column; align-items: center; gap: 6px;
  color: #969799; font-size: 14px; text-align: center;
}
.load-failed-sub { font-size: 12px; color: #c8c9cc; margin-bottom: 8px; }
.round-section { margin: 0 12px; }

/* 导航栏右侧的积分榜入口 */
.nav-link { font-size: 14px; color: #1989fa; }

/* --- 自动分配裁判 --- */
/* 并入筛选行（原先是顶部单独一条 bar，太占空间）：沿用 .filter-mini 的胶囊样式。
   只在**有场次缺裁判**时出现；没活干时整块隐藏（后端只填空缺、不会重新分配）。
   刻意**不复用 .on**：e2e 用 document.querySelectorAll('.filter-mini.on').length
   判断「只看我」是否生效（断言恰好 1 / 0），这里加 .on 会把它数进去。 */
.filter-mini.assign { white-space: nowrap; }
.filter-mini.assign.assign-todo { background: #e8f3ff; color: #1989fa; font-weight: 500; }
.filter-mini.assign.busy { opacity: .5; pointer-events: none; }

/* --- 按人筛选 --- */
/* 筛选栏是滚动内容的第一块：顶部留白仍由 .schedule-scroll 的 padding-top 负责，
   这里不能再加 margin-top，否则整页首元素位置会变（e2e 有像素基线） */
.filter-bar { display: flex; align-items: center; gap: 8px; margin: 0 12px 12px; }
.filter-chip {
  flex: 1; min-width: 0;
  display: flex; align-items: center; gap: 5px;
  padding: 8px 12px; border-radius: 10px;
  background: #fff; color: #646566; font-size: 13px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, .04);
}
.filter-chip.on { color: #1989fa; font-weight: 500; }
.filter-chip:active { background: #f7f8fa; }
/* min-width:0 + 省略号：排除了多个长名字时不能把这一行撑破 */
.filter-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.filter-mini {
  flex-shrink: 0; padding: 8px 12px; border-radius: 10px;
  background: #fff; color: #646566; font-size: 12px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, .04);
}
.filter-mini.on { background: #e8f3ff; color: #1989fa; font-weight: 500; }
.filter-mini.clear { color: #969799; }
.filter-mini:active { opacity: .7; }

.filter-panel-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 14px 16px 6px; flex-shrink: 0;
}
.filter-panel-title { font-size: 16px; font-weight: 600; color: #323233; }
.filter-panel-body { padding: 0 16px; }
.filter-label { margin: 14px 0 8px; font-size: 13px; color: #969799; }
.filter-label:first-child { margin-top: 6px; }
.pick-row { display: flex; flex-wrap: wrap; gap: 8px; }
.pick {
  max-width: 132px; padding: 6px 12px; border-radius: 16px;
  background: #f5f6f8; color: #646566; font-size: 13px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.pick.on { background: #1989fa; color: #fff; }
/* 已选为「只看」的人：排除它没有意义，置灰且点不动 */
.pick.muted { opacity: .35; }
.filter-hint { margin: 16px 0 4px; font-size: 12px; color: #c8c9cc; line-height: 1.5; }
/* 「且（同场）」选超过 4 人时不可能有结果，用暖色明确提示，而不是让用户对着空列表猜 */
.filter-hint.warn { margin: 8px 0 4px; color: #ee0a24; }
/* 匹配方式那一行紧跟在标题下，和选手 chip 行稍作区分。
   故意不叫 .pick-row：e2e 用 .pick-row 的下标记位选手行 */
.mode-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
.filter-actions {
  display: flex; gap: 10px; flex-shrink: 0;
  padding: 12px 16px calc(16px + env(safe-area-inset-bottom));
}

/* 赛事已结束的只读提示 */
.readonly-banner {
  display: flex; align-items: center; justify-content: center; gap: 6px;
  margin: 0 12px 12px; padding: 10px 12px;
  font-size: 13px; color: #8a6d3b;
  background: #fdf6e3; border: 1px solid #f5e2b8; border-radius: 10px;
}

/* 多场地赛事的场地 Tab：两片场地各一条队列，"全部"看总览 */
.court-tabs {
  display: flex; gap: 8px; align-items: center;
  padding: 0 12px 8px; flex-wrap: wrap;
}
.court-tab {
  display: inline-flex; align-items: baseline; gap: 4px;
  padding: 5px 10px; border-radius: 14px;
  font-size: 13px; color: #5b6b7f;
  background: #f2f5f9; border: 1px solid #e3eaf3;
}
.court-tab.on {
  color: #fff; background: #4a7ab0; border-color: #4a7ab0;
}
.court-tab-sub { font-style: normal; font-size: 10px; opacity: 0.75; }

/* 多场地赛事的顶部提示（只留"某场要先等谁打完"这一条）。
   服务端说 courts>=2 时才出现，所以单场地赛事不会多出任何东西。 */
.court-banner {
  display: flex; align-items: center; justify-content: center; gap: 6px;
  margin: 0 12px 12px; padding: 8px 12px;
  font-size: 12.5px; line-height: 1.5; text-align: center;
  border-radius: 10px;
}
.skip-banner { color: #8a5a2b; background: #fdf3e6; border: 1px solid #f6dfc2; }
.jit-banner { color: #2f6f8f; background: #eaf5fb; border: 1px solid #cfe8f4; }

/* 折叠提示条：不明显抢戏，但可点击区域要够大（移动端） */
.hidden-toggle {
  display: flex; align-items: center; justify-content: center; gap: 4px;
  margin: 0 12px 12px; padding: 9px 12px;
  font-size: 12px; color: #969799;
  background: #fff; border-radius: 10px;
  box-shadow: 0 2px 8px rgba(0, 0, 0, .04);
}
.hidden-toggle:active { background: #f7f8fa; }


.match-card {
  background: #fff; border-radius: 18px; padding: 12px 14px; margin-bottom: 10px;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07); position: relative;
  /* transition 必须在基类上：若只写在 .target 上，类移除后新的计算值里
     已经没有 transition，高亮会瞬间复位而不是淡出 */
  transition: box-shadow .5s ease-out;
 }

/* 首次进入时高亮落点比赛：明显描边保持 2.5s，移除后由基类的 transition 平滑淡出。
   必须排在 :active 之后：两者特异性相同，靠顺序决定优先级。 */
.match-card:active { box-shadow: 0 4px 12px rgba(0,0,0,.08); }

.match-card.target {
  box-shadow: 0 0 0 2px rgba(25, 137, 250, .6), 0 3px 14px rgba(25, 137, 250, .28);
}

.me-badge {
  position: absolute; top: -2px; left: -2px;
  font-size: 8px; color: #fff; background: #1989fa;
  padding: 0 3px; border-radius: 6px; line-height: 14px;
  z-index: 1;
}

.match-row { display: flex; align-items: center; }
.match-side { flex: 1; display: flex; justify-content: center; gap: 8px; }
.player-block { display: flex; flex-direction: column; align-items: center; gap: 3px; }
.player-block.win .player-name { color: #07c160; font-weight: 600; }
.player-name { font-size: 12px; color: #333; max-width: 52px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; text-align: center; }

.match-mid {
  width: 64px; text-align: center; flex-shrink: 0;
  display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 1px;
}
/* 比分/VS 是同一行：不能直接挂在 .match-mid 上，否则列布局会把 11 / : / 5 拆成三行 */
.mid-main { display: flex; align-items: center; justify-content: center; }
.score-num { font-size: 20px; font-weight: 800; color: #222; font-variant-numeric: tabular-nums; }
.score-num.red { color: #e74c3c; }
.score-div { font-size: 16px; color: #ccc; margin: 0 2px; }

.match-info {
  /* 52 → 60：装得下「裁 」+ 4 个汉字（约 58px）。再宽就要从两侧选手名里抢，
     而两侧各只有 ~107px（两个 48px 的 4 字名 + 8px 间距） */
  width: 60px; flex-shrink: 0; margin-left: 2px;
  display: flex; flex-direction: column; align-items: center; gap: 3px;
}
.match-num { font-size: 10px; color: #aaa; }
/* 多场地赛事："第 N 场"下面那行场地号 —— 比编号稍微显眼一点（场上的人先看这个） */
.match-court {
  display: block; margin-top: 1px;
  font-size: 10px; font-weight: 600; color: #4a7ab0;
  white-space: nowrap;
}
/* is-next = 现在就该上（绿）；is-wait = 有人在别场没打完（橙，后面直接写等谁） */
.match-court.is-next { color: #2f9e5e; }
.match-court.is-wait { color: #d4821f; }
.match-dur { font-size: 10px; color: #bbb; }
.match-info .van-button { font-size: 10px; height: 22px; padding: 0 6px; }

.avatar-badge { position: relative; display: inline-block; }
/* 同 TournamentDetail：消除 inline-block 头像下方那 4px 基线间隙
   （角标锚在上边、不受影响，收益是头像与下方名字之间不再多一段空隙） */
.avatar-badge :deep(.van-image) { display: block; }
.badge-icon {
  position: absolute; top: -4px; right: -4px;
  font-size: 14px; line-height: 1;
  filter: drop-shadow(0 1px 2px rgba(0,0,0,.3));
}

.vs-badge { display: inline-block; padding: 3px 10px; border-radius: 10px; font-size: 12px; font-weight: 700; color: #999; background: #f5f5f5; }

.score-foot { margin-top: 6px; display: flex; flex-direction: column; align-items: center; gap: 4px; }
.score-foot .van-button { margin-top: 2px; }
/* 裁判行（右列内）：名字已按 4 个字截断（shortRefereeName），这里只保证
   ① 名字那一节不换行、放不下就省略号；② 「（已卸任）」整块不拆开 */
.foot-ref { max-width: 100%; font-size: 11px; line-height: 1.3; text-align: center; }
.foot-ref-name { display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; }
.foot-ref-state { white-space: nowrap; }
.foot-ref.has { color: #07c160; font-weight: 500; }
</style>
