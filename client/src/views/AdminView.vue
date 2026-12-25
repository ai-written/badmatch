<template>
  <div class="admin-page vh-page">
    <AppHero :height="120">
      <div class="ui-hero-nav">
        <button class="back" @click="goBack">‹ 返回</button>
        <span class="title">管理面板</span>
        <span class="acts" />
      </div>
    </AppHero>

    <van-tabs v-model:active="adminTab" color="#1989fa" class="admin-tabs" :show-header="isSuper">
      <van-tab title="用户管理">
        <div class="admin-scroll">
          <van-pull-refresh v-model="refreshing" @refresh="onRefresh" class="pull-fill">
            <div class="pull-inner">
              <van-cell-group inset v-for="u in users" :key="u.id" class="user-group">
                <!-- 行内只留「状态」（已禁用/管理员），操作全部收进右侧动作面板：
                     之前把三四个按钮排在 value 里，窄屏必然折行、挤出格子，还盖住状态标签 -->
                <van-cell
                  :title="u.username"
                  :label="userMeta(u)"
                  center
                  :clickable="userSheetActionsFor(u).length > 0"
                  @click="openUserSheet(u)"
                >
                  <template #icon>
                    <van-image lazy-load round width="36" height="36" :src="u.avatar || defaultAvatar" class="user-avatar" />
                  </template>
                  <template #value>
                    <van-tag v-if="u.is_active === false" type="danger">已禁用</van-tag>
                    <van-tag v-else-if="u.role !== 'user'" plain type="primary">{{ roleLabel(u.role) }}</van-tag>
                  </template>
                  <template #right-icon>
                    <van-icon v-if="userSheetActionsFor(u).length > 0" name="ellipsis" class="user-more" />
                  </template>
                </van-cell>
              </van-cell-group>
            </div>
          </van-pull-refresh>
        </div>
      </van-tab>

      <van-tab v-if="isSuper" title="操作日志">
        <div class="admin-scroll audit-scroll">
          <div class="audit-filter">
            <van-field v-model="auditFilter.username" label="用户名" placeholder="模糊搜索" clearable @clear="resetAuditList">
              <template #button>
                <van-button size="small" type="primary" @click="resetAuditList">查询</van-button>
              </template>
            </van-field>
            <van-cell title="操作类型" is-link :value="auditFilter.action ? ACTION_LABELS[auditFilter.action] || auditFilter.action : '全部'" @click="showActionSheet = true" />
            <van-cell title="时间范围" is-link :value="auditFilter.dateRange || '全部'" @click="showCalendar = true" />
            <van-cell v-if="auditFilter.action || auditFilter.username || auditFilter.dateRange" title="重置筛选" is-link @click="resetAuditFilter" />
          </div>

          <div class="audit-count" v-if="auditTotal > 0">共 {{ auditTotal }} 条</div>

          <van-list v-model:loading="auditLoading" :finished="auditFinished" :error="auditError"
                    error-text="加载失败，点击重试" finished-text="没有更多了"
                    @update:error="auditError = false" @load="loadAuditLogs">
            <van-cell-group inset v-for="a in auditLogs" :key="a.id" style="margin-bottom:4px">
              <van-cell :title="`${a.username || '匿名'} · ${ACTION_LABELS[a.action] || a.action}`" :label="`${formatTime(a.created_at)}${a.ip ? '  IP:' + a.ip : ''}`" is-link @click="openAuditDetail(a)" />
            </van-cell-group>
          </van-list>
        </div>
      </van-tab>

      <van-tab v-if="isSuper" title="访问日志">
        <div class="admin-scroll audit-scroll">
          <div class="audit-filter">
            <van-field v-model="accessFilter.keyword" label="关键词" placeholder="IP/路径/用户名/方法/状态码" clearable @clear="resetAccessList">
              <template #button>
                <van-button size="small" type="primary" @click="resetAccessList">查询</van-button>
              </template>
            </van-field>
            <van-cell title="请求方法" is-link :value="accessFilter.method || '全部'" @click="showMethodSheet = true" />
            <van-cell title="排除自己" center clickable label="隐藏自己翻页/看详情产生的记录"
                      @click="onToggleExcludeSelf(!accessFilter.excludeSelf)">
              <template #right-icon>
                <!-- 点整行也能切换（20px 的开关在手机上是个很小的目标）。开关自己那一下要
                     .stop 掉，否则一次点击会「开关翻一次 + 整行再翻一次」互相抵消。
                     不用 v-model：切换后必须按固定顺序「先改值再重新查询」，靠 v-model 与
                     事件监听器的合并顺序太脆 -->
                <van-switch :model-value="accessFilter.excludeSelf" size="20" @click.stop @update:model-value="onToggleExcludeSelf" />
              </template>
            </van-cell>
            <van-cell v-if="accessFilter.keyword || accessFilter.method || accessFilter.excludeSelf" title="重置筛选" is-link @click="resetAccessFilter" />
          </div>

          <div class="audit-count" v-if="accessTotal > 0">共 {{ accessTotal }} 条（实时浏览日志{{ accessFilter.excludeSelf ? '，已排除自己' : '' }}）</div>

          <van-list v-model:loading="accessLoading" :finished="accessFinished" :error="accessError"
                    error-text="加载失败，点击重试" finished-text="没有更多了"
                    @update:error="accessError = false" @load="loadAccessLogs">
            <van-cell-group inset v-for="(a, i) in accessLogs" :key="i" style="margin-bottom:4px">
              <van-cell :title="`${a.method} ${a.path}${a.query ? '?' + a.query : ''}`" :label="`${formatTime(a.time)}  ${a.ip || '无IP'}  ${a.status}  ${a.duration_ms}ms${a.username ? '  ' + a.username : (a.user_id ? '  用户#' + a.user_id : '')}`" is-link @click="openAccessDetail(a)" />
            </van-cell-group>
          </van-list>
        </div>
      </van-tab>
    </van-tabs>

    <van-dialog v-model:show="showReset" title="重置密码" show-cancel-button @confirm="doResetPwd">
      <van-field v-model="resetPwd" type="password" placeholder="新密码（至少6位）" style="margin:10px 0" />
    </van-dialog>

    <van-action-sheet v-model:show="showActionSheet" :actions="actionOptions" cancel-text="取消" @select="onActionSelect" />
    <!-- 用户管理：一行的操作都在这个面板里（点行或右侧「…」打开） -->
    <van-action-sheet
      v-model:show="showUserSheet"
      :title="userSheetTarget ? `管理「${userSheetTarget.username}」` : ''"
      :actions="userSheetActions"
      cancel-text="取消"
      close-on-click-action
      @select="onUserSheetSelect"
    />
    <van-calendar v-model:show="showCalendar" type="range" color="#1989fa" :max-range="90" @confirm="onCalendarConfirm" />
    <van-dialog v-model:show="showAuditDetail" title="操作详情" :show-confirm-button="false">
      <div class="audit-detail">
        <p><b>时间：</b>{{ auditDetail && formatTime(auditDetail.created_at) }}</p>
        <p><b>用户：</b>{{ auditDetail && (auditDetail.username || '匿名') }}（ID:{{ auditDetail && auditDetail.user_id }}）</p>
        <p><b>操作：</b>{{ auditDetail && (ACTION_LABELS[auditDetail.action] || auditDetail.action) }}</p>
        <p v-if="auditDetail && auditDetail.target_type"><b>对象：</b>{{ auditDetail.target_type }} #{{ auditDetail.target_id }}</p>
        <p v-if="auditDetail && auditDetail.ip"><b>IP：</b>{{ auditDetail.ip }}</p>
        <div v-if="auditDetail && auditDetail.detail && Object.keys(auditDetail.detail).length">
          <b>详情：</b>
          <pre class="audit-json">{{ JSON.stringify(auditDetail.detail, null, 2) }}</pre>
        </div>
        <van-button size="small" type="primary" block style="margin-top:12px" @click="showAuditDetail = false">关闭</van-button>
      </div>
    </van-dialog>

    <van-action-sheet v-model:show="showMethodSheet" :actions="methodOptions" cancel-text="取消" @select="onMethodSelect" />
    <van-dialog v-model:show="showAccessDetail" title="访问详情" :show-confirm-button="false">
      <div class="audit-detail">
        <p v-for="[k, v] in Object.entries(accessDetail || {})" :key="k"><b>{{ k }}：</b><template v-if="k === 'time'">{{ formatTime(String(v)) }}</template><template v-else>{{ typeof v === 'object' ? JSON.stringify(v) : v }}</template></p>
        <van-button size="small" type="primary" block style="margin-top:12px" @click="showAccessDetail = false">关闭</van-button>
      </div>
    </van-dialog>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { useAuthStore } from '@/stores/auth'
import { useGoBack } from '@/composables/useGoBack'
import AppHero from '@/components/AppHero.vue'
import { useResumeRefresh } from '@/composables/useResumeRefresh'
import api from '@/api/client'
import { showToast, showConfirmDialog } from 'vant'

const auth = useAuthStore()
const { goBack } = useGoBack()
const adminTab = ref(0)
const refreshing = ref(false)
const users = ref<any[]>([])
const showReset = ref(false)
const resetPwd = ref('')
const resetUserId = ref(0)
const defaultAvatar = 'https://img.yzcdn.cn/vant/cat.jpeg'

const isSuper = computed(() => auth.user?.role === 'superadmin')

function roleLabel(role: string) {
  return role === 'superadmin' ? '超级管理员' : role === 'admin' ? '管理员' : '用户'
}

async function fetchUsers(skipLoading = false) {
  // 管理面板必须能看到已禁用的账号（否则禁用之后再也找不到、无法恢复）：
  // 超管的 /admin/users 本来就返回全部；普通 admin 用 selectable-users 时要显式带上标志，
  // 那个接口默认会过滤掉已禁用的人（给「默认参赛人员」选择用）。
  const url = isSuper.value
    ? '/auth/admin/users'
    : '/auth/admin/selectable-users?include_disabled=true'
  const res = await api.get(url, { skipLoading } as any)
  users.value = res.data
}

// 能否对该用户执行管理操作。后端规则：超管可操作任意人；普通 admin 只能操作
// 自己邀请来的**普通用户**（role==='user'）—— 少了后半个条件就会出现
// "按钮点得动、接口必 403"（删除接口也一样，所以这里一并收紧）
function canModerateUser(u: any) {
  if (u.id === auth.user?.id) return false
  if (isSuper.value) return true
  return u.invited_by === auth.user?.id && u.role === 'user'
}
// 禁用/恢复：再排除超级管理员（后端也挡，避免把管理入口锁死）
function canToggleActive(u: any) {
  return canModerateUser(u) && u.role !== 'superadmin'
}

/* ---------------- 用户操作面板 ----------------
 * 一行的操作收进动作面板，而不是并排塞在 cell 的 value 里：
 * 「设为管理员 + 禁用 + 删除 + 已禁用标签」在 393px 宽的屏幕上必然折行、挤出格子，
 * 还会把状态标签挤到看不见。现在行内只留状态，操作按"点行 → 选一项"走。
 */
const showUserSheet = ref(false)
const userSheetTarget = ref<any>(null)

/** 副标题：ID / 邀请人。
 *  只留最常用的两项：角色由右侧标签表达（普通用户不显示标签即是「用户」），
 *  性别在管理员列表里用处最小 —— 少两项副标题才能稳定保持一行。 */
function userMeta(u: any) {
  return `ID:${u.id}` + (u.invited_by_username ? ` · 邀请人：${u.invited_by_username}` : '')
}

/** 该用户当前可执行的操作；顺序即面板顺序，破坏性操作标红 */
function userSheetActionsFor(u: any): { name: string; value: string; color?: string }[] {
  if (!u) return []
  const list: { name: string; value: string; color?: string }[] = []
  // 角色调整：只有超管能改，且不能改自己/其他超管（后端同一套规则）
  if (isSuper.value && u.role !== 'superadmin' && u.id !== auth.user?.id) {
    list.push({ name: u.role === 'admin' ? '取消管理员' : '设为管理员', value: 'role' })
  }
  if (canToggleActive(u)) {
    list.push(u.is_active === false
      ? { name: '恢复账号', value: 'active' }
      : { name: '禁用账号（禁止登录）', value: 'active', color: '#ee0a24' })
  }
  if (isSuper.value && u.id !== auth.user?.id) list.push({ name: '重置密码', value: 'reset' })
  if (canModerateUser(u)) list.push({ name: '删除用户', value: 'delete', color: '#ee0a24' })
  return list
}

const userSheetActions = computed(() => userSheetActionsFor(userSheetTarget.value))

function openUserSheet(u: any) {
  // 自己那一行没有任何可执行操作：不弹空面板（行的 clickable 也已关掉）
  if (userSheetActionsFor(u).length === 0) return
  userSheetTarget.value = u
  showUserSheet.value = true
}

function onUserSheetSelect(action: { value: string }) {
  const u = userSheetTarget.value
  if (!u) return
  // close-on-click-action 会先关面板；确认框与请求交给原有的那几个函数
  if (action.value === 'role') toggleRole(u)
  else if (action.value === 'active') doToggleActive(u)
  else if (action.value === 'reset') openResetPwd(u)
  else if (action.value === 'delete') doDelete(u)
}

async function toggleRole(u: any) {
  const newRole = u.role === 'admin' ? 'user' : 'admin'
  await api.post('/auth/admin/set-role', { user_id: u.id, role: newRole })
  showToast(newRole === 'admin' ? '已设为管理员' : '已取消管理员')
  await fetchUsers()
}

/** 禁用 / 恢复账号：禁用只是让他登不进来、不再被预选/参赛，历史数据全部保留 */
async function doToggleActive(u: any) {
  const disable = u.is_active !== false
  const message = disable
    ? `禁用后「${u.username}」无法登录，也不会再被选为参赛人员；比赛记录与战绩全部保留。`
      + `他名下的赛事房主会自动转给其他选手。确定禁用？`
    : `恢复后「${u.username}」可以重新登录。确定恢复？`
  try {
    await showConfirmDialog({ title: disable ? '确认禁用' : '确认恢复', message })
  } catch { return }
  await api.post('/auth/admin/set-active', { user_id: u.id, is_active: !disable })
  showToast(disable ? '已禁用' : '已恢复')
  await fetchUsers()
}

async function doDelete(u: any) {
  try { await showConfirmDialog({ title: '确认删除', message: `确定删除用户 ${u.username}？` }) } catch { return }
  await api.delete(`/auth/admin/users/${u.id}`)
  showToast('已删除')
  await fetchUsers()
}

function openResetPwd(u: any) {
  resetUserId.value = u.id
  resetPwd.value = ''
  showReset.value = true
}

async function doResetPwd() {
  if (resetPwd.value.length < 6) { showToast('密码至少6位'); return }
  await api.post('/auth/admin/reset-password', { user_id: resetUserId.value, new_password: resetPwd.value })
  showToast('密码已重置')
}

async function onRefresh() {
  try { await fetchUsers(true) } finally { refreshing.value = false }
}

// ---- 操作日志 ----
const ACTION_LABELS: Record<string, string> = {
  register: '注册', login_success: '登录成功', login_failed: '登录失败', logout: '登出',
  change_password: '修改密码', admin_reset_password: '重置密码', admin_set_role: '设置角色',
  admin_delete_user: '删除用户', tournament_create: '创建赛事', tournament_create_batch: '批量创建赛事',
  admin_disable_user: '禁用用户', admin_enable_user: '恢复用户',
  tournament_delete: '删除赛事', tournament_start: '开始赛事', tournament_end: '结束赛事',
  tournament_settlement: '费用结算',
  tournament_update: '修改赛事',
  tournament_add_matches: '追加比赛', tournament_reschedule: '重排赛程',
  // 由运维脚本 scripts/randomize_match_sides.py 写入（存量赛事对阵左右随机翻边）
  match_sides_randomized: '重置对阵左右',
  tournament_withdraw: '退赛', registration: '报名', cancel_registration: '取消报名',
  round_start: '开始轮次', match_force_end: '结束比赛', match_score_update: '记分',
  match_force_start: '强制开打', match_swap_sides: '交换场地',
  support_vote: '投票', referee_claim: '认领裁判', referee_release: '释放裁判',
  referee_auto_assign: '自动分配裁判',
  update_profile: '修改资料', upload_avatar: '上传头像', generate_invite: '生成邀请码',
  password_reset_request: '申请重置密码', password_reset: '重置密码',
}

const actionOptions = computed(() => [
  { name: '全部', value: '' },
  ...Object.entries(ACTION_LABELS).map(([value, name]) => ({ name, value })),
])

/**
 * 按 key 追加去重。
 *
 * 两个日志列表都用 offset 分页，而日志是实时写入的：翻页期间有新记录插到
 * 开头时，后续页会整体下移，同一条记录可能被追加两次 —— 模板用 id 作 key，
 * Vue 会报重复 key 并渲染异常。
 */
function _dedupeBy<T>(existing: T[], incoming: T[], keyOf: (x: T) => string): T[] {
  const seen = new Set(existing.map(keyOf))
  return [...existing, ...incoming.filter(x => !seen.has(keyOf(x)))]
}

const auditLogs = ref<any[]>([])
const auditPage = ref(1)
const auditLoading = ref(false)
const auditFinished = ref(false)
const auditTotal = ref(0)
// 加载失败交给 van-list 的错误态（可点击重试），而不是把 finished 置为 true
const auditError = ref(false)
// 防重入标志：van-list 触发 @load 时已把 auditLoading 置为 true，
// 不能再用它做防重入判断（否则接口永不调用）
let auditRequesting = false
// 世代号：切换筛选条件时自增，用来丢弃「旧筛选的迟到响应」
let auditGen = 0
const auditFilter = reactive({ username: '', action: '', dateRange: '' })
const showActionSheet = ref(false)
const showCalendar = ref(false)
const showAuditDetail = ref(false)
const auditDetail = ref<any>(null)

function pad(n: number) { return n < 10 ? `0${n}` : String(n) }

function formatTime(iso: string) {
  if (!iso) return ''
  const d = new Date(iso)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

async function loadAuditLogs() {
  if (auditRequesting) return
  auditRequesting = true
  // 记下本次请求真正使用的页码与世代：响应回来时页码可能已被重置、
  // 筛选也可能已经变了，用「响应时的」状态去写列表会串数据
  const gen = auditGen
  const reqPage = auditPage.value
  try {
    const params: any = { page: reqPage, page_size: 20 }
    if (auditFilter.action) params.action = auditFilter.action
    const uname = auditFilter.username.trim()
    if (uname) params.username = uname
    if (auditFilter.dateRange) {
      const parts = auditFilter.dateRange.split(' ~ ')
      if (parts[0]) params.created_from = `${parts[0]} 00:00:00`
      if (parts[1]) params.created_to = `${parts[1]} 23:59:59`
    }
    const res = await api.get('/auth/admin/audit-logs', { params, skipLoading: true } as any)
    if (gen !== auditGen) return   // 筛选已变化：丢弃这次的过期响应
    const data = res.data
    // offset 分页 + 实时写入：翻页期间若有新记录插到开头，后续页会整体下移，
    // 同一 id 可能被追加两次（模板用 :key="a.id"，Vue 会报重复 key 并渲染异常）。
    // 追加时按 id 去重。
    const items = reqPage === 1 ? data.items : _dedupeBy(auditLogs.value, data.items, (x: any) => String(x.id))
    auditLogs.value = items
    auditTotal.value = data.total
    // 空页也算到底：否则 van-list 会因为内容不满屏而反复发同一页
    auditFinished.value = auditLogs.value.length >= data.total || data.items.length === 0
    auditPage.value = reqPage + 1
    auditError.value = false
  } catch {
    if (gen === auditGen) auditError.value = true
  } finally {
    if (gen === auditGen) {
      auditRequesting = false
      auditLoading.value = false
    }
  }
}

function resetAuditList() {
  // 作废在途请求，并解除重入锁：否则正在飞行的那次响应会把
  // 旧筛选的数据写回列表，而新筛选的第 1 页因为锁没释放、请求根本没发出去
  auditGen++
  auditRequesting = false
  auditLogs.value = []
  auditPage.value = 1
  auditTotal.value = 0
  auditFinished.value = false
  auditError.value = false
  loadAuditLogs()
}

function resetAuditFilter() {
  auditFilter.username = ''
  auditFilter.action = ''
  auditFilter.dateRange = ''
  resetAuditList()
}

function onActionSelect(item: any) {
  showActionSheet.value = false
  auditFilter.action = item.value || ''
  resetAuditList()
}

function onCalendarConfirm(dates: Date[]) {
  showCalendar.value = false
  if (dates && dates.length === 2 && dates[0] && dates[1]) {
    const fmt = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    auditFilter.dateRange = `${fmt(dates[0])} ~ ${fmt(dates[1])}`
  } else {
    auditFilter.dateRange = ''
  }
  resetAuditList()
}

function openAuditDetail(a: any) {
  auditDetail.value = a
  showAuditDetail.value = true
}

// ---- 访问日志 ----
const methodOptions = [
  { name: '全部', value: '' },
  { name: 'GET', value: 'GET' },
  { name: 'POST', value: 'POST' },
  { name: 'PUT', value: 'PUT' },
  { name: 'DELETE', value: 'DELETE' },
]

const accessLogs = ref<any[]>([])
const accessPage = ref(1)
const accessLoading = ref(false)
const accessFinished = ref(false)
const accessTotal = ref(0)
const accessFilter = reactive({ keyword: '', method: '', excludeSelf: false })
const showMethodSheet = ref(false)
const showAccessDetail = ref(false)
const accessDetail = ref<any>(null)
// 防重入标志（van-list 触发 @load 时已把 loading 置 true）
let accessRequesting = false
// 世代号：切换筛选条件时自增，用来丢弃「旧筛选的迟到响应」
let accessGen = 0
// 加载失败交给 van-list 的错误态（可点击重试），而不是把 finished 置为 true
const accessError = ref(false)

async function loadAccessLogs() {
  if (accessRequesting) return
  accessRequesting = true
  const gen = accessGen
  const reqPage = accessPage.value
  try {
    const params: any = { page: reqPage, page_size: 20 }
    if (accessFilter.method) params.method = accessFilter.method
    // 排除自己：管理面板自己的翻页/看详情请求也会落进访问日志，不排除就全被自己刷满
    if (accessFilter.excludeSelf) params.exclude_self = true
    const kw = accessFilter.keyword.trim()
    if (kw) params.keyword = kw
    const res = await api.get('/auth/admin/access-logs', { params, skipLoading: true } as any)
    if (gen !== accessGen) return   // 筛选已变化：丢弃过期响应
    const data = res.data
    // 访问日志没有 id 字段，用「时间+方法+路径+耗时」当自然键
    accessLogs.value = reqPage === 1
      ? data.items
      : _dedupeBy(accessLogs.value, data.items,
          (x: any) => `${x.time}|${x.method}|${x.path}|${x.duration_ms}`)
    accessTotal.value = data.total
    accessFinished.value = accessLogs.value.length >= data.total || data.items.length === 0
    accessPage.value = reqPage + 1
    accessError.value = false
  } catch {
    if (gen === accessGen) accessError.value = true
  } finally {
    if (gen === accessGen) {
      accessRequesting = false
      accessLoading.value = false
    }
  }
}

function resetAccessList() {
  // 作废在途请求并释放重入锁（同 resetAuditList）
  accessGen++
  accessRequesting = false
  accessLogs.value = []
  accessPage.value = 1
  accessTotal.value = 0
  accessFinished.value = false
  accessError.value = false
  loadAccessLogs()
}

function resetAccessFilter() {
  accessFilter.keyword = ''
  accessFilter.method = ''
  accessFilter.excludeSelf = false
  resetAccessList()
}

function onMethodSelect(item: any) {
  showMethodSheet.value = false
  accessFilter.method = item.value || ''
  resetAccessList()
}

function onToggleExcludeSelf(val: unknown) {
  accessFilter.excludeSelf = val === true
  resetAccessList()
}

function openAccessDetail(a: any) {
  accessDetail.value = a
  showAccessDetail.value = true
}

onMounted(async () => {
  await auth.fetchMe()
  await fetchUsers()
})

// 锁屏/切后台回到前台时补一次刷新：本页没有 WebSocket，
// 用户列表（角色、新增用户）在后台期间的变化不会自己出现
useResumeRefresh(() => fetchUsers(true))
</script>

<style scoped>
.admin-page { display: flex; flex-direction: column; background: #f4f9ff; }
.admin-tabs { flex: 1; display: flex; flex-direction: column; overflow: hidden; }
.admin-tabs :deep(.van-tabs__content) { flex: 1; overflow: hidden; }
.admin-tabs :deep(.van-tab__panel) { height: 100%; }
/* 12px 同样是 main.css 里 .van-pull-refresh「padding + 负 margin」的落点
   （操作日志/访问日志两个 tab 不在刷新容器里，由 .audit-scroll 覆盖成 0） */
.admin-scroll { height: 100%; overflow-y: auto; padding-top: 12px; }
.pull-fill { min-height: 100%; }
.pull-inner { padding-bottom: 60px; }
.user-avatar { margin-right: 10px; flex-shrink: 0; }
/* 每个用户一块；状态标签与「…」都靠右，行高一致，不再有折行的按钮簇 */
.user-group {
  margin: 0 12px 12px; border-radius: 18px; overflow: hidden; background: #fff;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
/* 副标题固定一行：名字很长时用省略号收尾，不要折成两行把列表撑散 */
.user-group :deep(.van-cell__label) { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
/* 「…」入口：Vant 默认只给 4px 左间距，和状态标签几乎贴在一起 —— 拉开到 12px，
   两行之间也留出视觉呼吸（标签本身在 value 列右对齐，间距加在图标侧） */
.user-more { color: #c8c9cc; font-size: 18px; margin-left: 12px; }
.audit-filter { margin-bottom: 8px; }
.audit-count { padding: 0 20px 8px; color: #98a1ad; font-size: 12px; }
.audit-scroll :deep(.van-cell-group--inset) {
  margin: 0 12px 12px; border-radius: 18px; overflow: hidden;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
.audit-scroll { padding-top: 0; }
.audit-detail { padding: 4px 16px 16px; font-size: 13px; color: #323233; }
.audit-detail p { margin: 6px 0; word-break: break-all; }
.audit-json { background: #f7f8fa; border-radius: 6px; padding: 8px; margin: 6px 0 0; font-size: 12px; overflow-x: auto; white-space: pre-wrap; word-break: break-all; }

/* 头图下面是 van-tabs，tab 内容自己滚动；给内容留出与其它页一致的边距 */
.admin-tabs { margin-top: -18px; }
.admin-tabs :deep(.van-tabs__wrap) {
  border-radius: 20px 20px 0 0; background: #f4f9ff;
  padding-top: 8px; box-shadow: none;
}
.admin-scroll { background: #f4f9ff; }
.admin-scroll .pull-inner { padding-top: 4px; }
</style>
