<template>
  <div class="page-container vh-page-scroll">
    <AppHero :height="120">
      <div class="ui-hero-nav">
        <button class="back" @click="goBack">‹ 取消</button>
        <span class="title">{{ isEdit ? '编辑赛事' : '创建赛事' }}</span>
        <span class="acts" />
      </div>
    </AppHero>

    <div class="ui-sheet ui-sheet--flush">

    <van-form @submit="onSubmit" class="create-form">
      <van-cell-group inset>
        <van-field v-model="form.title" label="赛事名称" placeholder="请输入赛事名称" required :rules="[{ required: true, message: '请输入赛事名称' }]" />
        <van-field v-model="form.location" label="地点" placeholder="比赛地点" />
        <!-- 场地号：一行 = 一片场地。**行数就是同一时刻开几场**（2 行 = 两片场地同时开打）。
             每片场地至少 5 人（4 人上场 + 至少 1 人场下当裁判），人数不够时不给加行。
             多行时没填名字的行提交时自动补默认场地号（1号场 / 2号场）；只有一行且没填
             才是老的单场地赛事（不建场地行）。 -->
        <van-field
          v-for="(c, i) in form.courts"
          :key="i"
          v-model="form.courts[i]"
          :label="form.courts.length > 1 ? `场地号 ${i + 1}` : '场地号'"
          :placeholder="i === 0 ? '如 A1、1号场' : `如 A${i + 1}、${i + 1}号场`"
          @blur="() => fetchOptions({ preserveTotal: true })"
        >
          <template v-if="form.courts.length > 1" #button>
            <span class="court-del" @click="removeCourt(i)">删除</span>
          </template>
        </van-field>
        <!-- 加行做成一行轻量文字链：原先塞在 van-cell 里的实心按钮在表单里像一块凸出来的砖。
             这里**不放说明文案**（"多一片场地 = 同时多开一场"那类），表单已经够长了；
             人数不够时链接直接不出现，提交时另有 toast 拦（见 onSubmit）。 -->
        <div v-if="canAddCourt" class="add-court-row">
          <button type="button" class="add-court-link" @click="addCourt">
            <van-icon name="plus" /> 添加场地
          </button>
        </div>
        <!-- 排赛模式：只有多场地才有意义（1 片场地时服务端会强制按"完整赛程"处理） -->
        <template v-if="filledCourtCount >= 2">
          <van-field label="排赛模式">
            <template #input>
              <div class="mode-chips">
                <span
                  class="mode-chip" :class="{ on: form.schedule_mode === 'balanced' }"
                  @click="form.schedule_mode = 'balanced'"
                >完整赛程</span>
                <span
                  class="mode-chip" :class="{ on: form.schedule_mode === 'court_first' }"
                  @click="form.schedule_mode = 'court_first'"
                >边打边排</span>
              </div>
            </template>
          </van-field>
        </template>
        <van-field v-model="form.description" label="备注" type="textarea" rows="2" autosize placeholder="可选，显示在赛事详情页" />

        <!-- 日期 -->
        <van-field :model-value="dateDisplay" readonly clickable label="日期" placeholder="请选择日期" required :rules="[{ required: true, message: '请选择日期' }]" @click="showCalendar = true" />

        <!-- 时间段 -->
        <van-field :model-value="timeDisplay" readonly clickable label="时间段" placeholder="请选择时间段" required :rules="[{ required: true, message: '请选择时间段' }]" @click="showTimePicker = true" />

        <!-- 定时开放报名 -->
        <van-field name="scheduledReg" label="定时开放报名">
          <template #input>
            <van-switch v-model="form.enable_scheduled_registration" size="20" />
          </template>
        </van-field>

        <!-- 报名开放时间 -->
        <van-field
          v-if="form.enable_scheduled_registration"
          :model-value="openTimeDisplay"
          readonly clickable
          label="报名开放时间"
          placeholder="请选择开放报名时间"
          @click="showOpenCalendar = true"
        />

        <!-- 上下场 = 一次建两条赛事（上半场 + 下半场）。编辑一条已有赛事时没有这个语义 -->
        <van-field v-if="!isEdit" name="halfCourt" label="上下场">
          <template #input>
            <van-switch v-model="halfCourt" size="20" />
          </template>
        </van-field>

        <van-field v-model.number="form.max_participants" label="最大人数" type="digit" :placeholder="maxParticipantsPlaceholder" required :rules="[{ required: true, message: '请输入最大人数' }]" @blur="() => fetchOptions({ preserveTotal: isEdit })" />
        <van-field v-model.number="form.points_to_win" label="计分制" type="digit" placeholder="11" />
        <!-- 费用单价：创建/编辑时填写，开赛后锁定；结束时按「使用球数」结算（见详情页费用结算卡片） -->
        <van-field v-model="form.court_price" label="场地费" type="number" placeholder="40">
          <template #extra><span class="unit-hint">元 / 片 / 2小时</span></template>
        </van-field>
        <van-field v-model="form.ball_price" label="球费" type="number" placeholder="5">
          <template #extra><span class="unit-hint">元 / 个</span></template>
        </van-field>

        <van-field
          v-if="matchOptions.length > 0"
          :model-value="form.total_matches ? `${form.total_matches} 场 (每人${selectedPerPerson}场)` : '自动'"
          readonly clickable label="总场次" placeholder="自动（推荐14场）"
          @click="showMatchPicker = true"
        />

        <van-field
          v-if="canPreselect && !isEdit"
          :model-value="preselectedIds.length ? `${preselectedIds.length} 人已选` : '未选择'"
          readonly clickable label="默认参赛人员"
          placeholder="可选，创建后自动报名"
          @click="openUserPicker"
        />
      </van-cell-group>

      <div style="margin: 16px;">
        <van-button round block type="primary" native-type="submit" :loading="submitting">{{ isEdit ? '保存修改' : '创建赛事' }}</van-button>
      </div>
    </van-form>

    <!-- 日历选择 -->
    <van-calendar v-model:show="showCalendar" :min-date="minDate" :default-date="selectedDate" @confirm="onCalendarConfirm" />

    <!-- 报名开放时间：日期 -->
    <van-calendar v-model:show="showOpenCalendar" :min-date="minDate" :default-date="openDate" @confirm="onOpenDateConfirm" />

    <!-- 时间段选择 -->
    <van-popup v-model:show="showTimePicker" position="bottom" round class="vh-sheet vh-55">
      <div class="picker-toolbar">
        <span @click="showTimePicker = false">取消</span>
        <span class="picker-title">选择时间段</span>
        <span @click="onTimeConfirm" style="color:#1989fa">确定</span>
      </div>
      <div class="time-picker-body vh-sheet-body">
        <div class="time-block">
          <div class="time-label">开始</div>
          <div class="time-pickers">
            <van-picker :columns="hourColumns" v-model="startHourIdx" :show-toolbar="false" />
            <span class="time-colon">:</span>
            <van-picker :columns="minuteColumns" v-model="startMinuteIdx" :show-toolbar="false" />
          </div>
        </div>
        <div class="time-block">
          <div class="time-label">结束</div>
          <div class="time-pickers">
            <van-picker :columns="hourColumns" v-model="endHourIdx" :show-toolbar="false" />
            <span class="time-colon">:</span>
            <van-picker :columns="minuteColumns" v-model="endMinuteIdx" :show-toolbar="false" />
          </div>
        </div>
      </div>
    </van-popup>

    <!-- 报名开放时间：时间 -->
    <van-popup v-model:show="showOpenTimePicker" position="bottom" round class="vh-sheet vh-45">
      <div class="picker-toolbar">
        <span @click="showOpenTimePicker = false">取消</span>
        <span class="picker-title">选择开放时间</span>
        <span @click="onOpenTimeConfirm" style="color:#1989fa">确定</span>
      </div>
      <div class="time-picker-body vh-sheet-body">
        <div class="time-block">
          <div class="time-pickers">
            <van-picker :columns="hourColumns" v-model="openHourIdx" :show-toolbar="false" />
            <span class="time-colon">:</span>
            <van-picker :columns="minuteColumns" v-model="openMinuteIdx" :show-toolbar="false" />
          </div>
        </div>
      </div>
    </van-popup>

    <!-- 场次选择 -->
    <van-popup v-model:show="showMatchPicker" position="bottom" round class="vh-sheet vh-40">
      <div class="picker-toolbar">
        <span @click="showMatchPicker = false">取消</span>
        <span class="picker-title">选择总场次</span>
      </div>
      <!-- 弹层外壳固定，只有这一层滚动（.vh-sheet-body），避免父子双滚动把末行裁掉 -->
      <div class="vh-sheet-body">
      <!-- 多场地赛事（两片场地同时开打）的档位提示：
           档位越大、能用的搭档组合越多，重复就越少。实测 12 人 2 片场地时，
           36 场能把"重复搭档"压到理论下限（66 对里 6 次），33 场则要多 6 次。
           只做提示，不改用户选的数字。 -->
      <div v-if="multiCourtTierHint" class="court-hint-cell">
        <span class="court-hint">{{ multiCourtTierHint }}</span>
      </div>
      <van-cell-group inset style="margin-top:10px">
        <van-cell title="自动" :label="closestMatch ? `${closestMatch.total} 场 · 每人 ${closestMatch.per_person} 场` : ''" @click="selectMatch(null)" :class="{ active: form.total_matches === closestMatch?.total }" />
        <van-cell
          v-for="opt in matchOptions" :key="opt.total"
          :title="`${opt.total} 场`" :label="`每人 ${opt.per_person} 场`"
          @click="selectMatch(opt.total)" :class="{ active: form.total_matches === opt.total }"
        />
      </van-cell-group>
      </div>
    </van-popup>

    <!-- 默认参赛人员选择 -->
    <van-popup v-model:show="showUserPicker" position="bottom" round class="vh-sheet vh-60">
      <div class="picker-toolbar">
        <span @click="showUserPicker = false">取消</span>
        <span class="picker-title">选择默认参赛人员</span>
        <span @click="showUserPicker = false" style="color:#1989fa">完成</span>
      </div>
      <div class="user-picker-body vh-sheet-body">
        <van-cell
          v-for="u in selectableUsers"
          :key="u.id"
          clickable
          :title="u.username"
          :label="userRoleLabel(u.role)"
          @click="toggleUser(u.id)"
        >
          <template #right-icon>
            <van-checkbox :model-value="preselectedIds.includes(u.id)" @click.stop="toggleUser(u.id)" />
          </template>
        </van-cell>
        <van-empty v-if="selectableUsers.length === 0" description="暂无用户" />
      </div>
    </van-popup>
    </div>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import api from '@/api/client'
import { useGoBack } from '@/composables/useGoBack'
import AppHero from '@/components/AppHero.vue'
import { showToast } from 'vant'
import {
  DEFAULT_COURT_PRICE_CENTS, DEFAULT_BALL_PRICE_CENTS, yuanToCents,
} from '@/utils/settlement'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const { goBack } = useGoBack()
const submitting = ref(false)
const halfCourt = ref(false)

/**
 * 一页两用：`/create` 是创建，`/tournament/:id/edit` 是编辑。
 *
 * 刻意复用同一个页面而不是复制一份：两边的字段、校验、日历/时间选择器、默认名规则
 * 必须完全一致，否则「创建时能填的东西编辑时填不了」这类偏差迟早出现。
 * 差异只有三处（都在下面按 isEdit 分出）：初始数据来源、提交的接口、以及
 * 「上下场」「默认参赛人员」这两个只对创建有意义的入口。
 */
const isEdit = computed(() => route.name === 'edit' && Number(route.params.id) > 0)
const editId = computed(() => Number(route.params.id) || 0)
// 编辑时原样保留的服务端场地列表（表单只能表达第一个，见 buildCourts）
const originalCourts = ref<any[]>([])
// 编辑时最大人数的下限 = 当前已报名人数（后端会再拦一次，这里只是别让人白填一遍）
const registeredCount = ref(0)
const maxParticipantsPlaceholder = computed(() =>
  isEdit.value ? `至少 ${registeredCount.value}` : '8'
)

// 默认地点：本群固定在这个馆打球，省得每场都手输（仍可改）
const DEFAULT_LOCATION = '奥体中心'

const form = reactive({
  title: '',
  description: '',
  location: DEFAULT_LOCATION,
  // 场地：一行一片。**行数 = 同一时刻开几场**（2 行 = 两片场地同时开打，
  // 排程会按"轮级构造"排：每轮上 8 人、剩下的人轮空/执裁）。
  courts: [''] as string[],
  // 排赛模式：balanced 完整赛程 / court_first 边打边排（仅多场地时可选）
  // 默认「完整赛程」：每人场次严格相等、重复更少、能看到全部赛程
  schedule_mode: 'balanced' as 'balanced' | 'court_first',
  start_date: '',
  end_date: '',
  max_participants: 8,
  points_to_win: 11,
  // 费用单价（元）：场地每片每 2 小时、球每个。默认 40 / 5，提交时换算成分
  court_price: '40',
  ball_price: '5',
  total_matches: null as number | null,
  enable_scheduled_registration: false,
  registration_open_at: '',
})

// --- 场地 ---
// 与后端 scheduler.PLAYERS_PER_COURT / tournaments.MAX_COURTS 同一个口径：
// 每片场地至少 5 人（4 人上场 + 至少 1 人场下执裁），最多 3 片。
const MIN_PLAYERS_PER_COURT = 5
const MAX_COURTS = 3
/**
 * 实际按几片场地算（决定总场次上限与开赛校验）：
 *  - ≥2 行：**每一行都算一片** —— 界面就是「一行 = 一片场地」，用户点了「添加场地」
 *    就该按多场地算上限；没填名字的行提交时自动补默认场地号（见 buildCourts）。
 *    （原先只数填了名字的行：点完「添加场地」没填名字时仍按 1 片算、上限 30，
 *    看着像「多场地还是只能选到 30 场」。）
 *  - 只有一行：填了名字才 1 片；没填 = 老的单场地赛事（不建 Court 行、界面不显示场地标签）。
 */
const filledCourtCount = computed(() => {
  if (form.courts.length >= 2) return form.courts.length
  return (form.courts[0] || '').trim() ? 1 : 0
})
const canAddCourt = computed(() => {
  const next = form.courts.length + 1
  if (next > MAX_COURTS) return false
  // 人数不够就先别加：加了也会被后端拒绝，不如让人先把人数调上去
  return (Number(form.max_participants) || 0) >= MIN_PLAYERS_PER_COURT * next
})
/**
 * 多场地赛事的档位建议（只提示，不改用户选的数字）。
 *
 * 依据：搭档组合总共只有 C(N,2) 种，一场消耗 2 个搭档位，所以总场次越多、
 * 重复越少。取「至少让每对搭档平均碰上 1 次」的档位（2M ≥ C(N,2)），
 * 优先落在这个范围内的 6 的倍数档 —— 实测 12 人 2 片场地时 36 场能把
 * 重复搭档压到理论下限（66 对里 6 次），而 33 场要多 6 次。
 */
const multiCourtTierHint = computed(() => {
  if (filledCourtCount.value < 2 || !matchOptions.value.length) return ''
  const n = Number(form.max_participants) || 0
  if (n < 4) return ''
  const need = Math.ceil(n * (n - 1) / 4)          // 2M ≥ C(n,2)
  const inRange = matchOptions.value.filter((o: any) => o.total >= need)
  const pick = inRange.find((o: any) => o.total % 6 === 0) || inRange[0]
  if (!pick) return ''
  return `${filledCourtCount.value} 片场地：总场次越多，重复搭档/重复对手越少。${n} 人建议至少 ${pick.total} 场（每人 ${pick.per_person} 场）。`
})
function addCourt() {
  if (!canAddCourt.value) return
  form.courts.push('')
  // 行数 = 场地数：加了场地就要按新的场地数重拉档位（上限 1 片 30 / 2 片 60 / 3 片 100），
  // 否则档位还停在上一次（1 片）的 30 场
  fetchOptions({ preserveTotal: true })
}
function removeCourt(i: number) {
  if (form.courts.length <= 1) return
  form.courts.splice(i, 1)
  // 场地数变了 → 总场次上限跟着变（1 片 30 / 2 片 60 / 3 片 100），档位要重算。
  // 原选值仍合法就保留（preserveTotal），否则按原逻辑就近落到推荐档。
  fetchOptions({ preserveTotal: true })
}

// --- 日期 ---
function getDefaultDate(): Date {
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const d = today.getDay()
  if (d === 5) return today
  if (d === 6 || d === 0) return today
  const friday = new Date(today)
  friday.setDate(today.getDate() + (5 - d))
  return friday
}

const showCalendar = ref(false)
const selectedDate = ref(getDefaultDate())
const minDate = new Date(); minDate.setHours(0, 0, 0, 0)

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
const dateDisplay = computed(() => {
  const d = selectedDate.value
  const m = d.getMonth() + 1
  const day = d.getDate()
  return `${m}月${day}日 ${WEEKDAYS[d.getDay()]}`
})

async function onCalendarConfirm(date: Date) {
  selectedDate.value = date
  showCalendar.value = false
  syncDateTime()
  await fetchDefaultTitle()
}

// --- 时间段 ---
const showTimePicker = ref(false)
const hourColumns = Array.from({ length: 24 }, (_, i) => ({ text: String(i).padStart(2, '0'), value: i }))
const minuteColumns = Array.from({ length: 12 }, (_, i) => ({ text: String(i * 5).padStart(2, '0'), value: i * 5 }))

// Vant Picker 的 v-model 绑定的是选中项的值（不是索引），
// 这里直接以值为准；分钟列值为 0/5/10...，绝不能当数组下标用
const startHourIdx = ref([19])
const startMinuteIdx = ref([0])
const endHourIdx = ref([21])
const endMinuteIdx = ref([0])

const startHour = computed(() => Number(startHourIdx.value[0]) || 0)
const startMinute = computed(() => Number(startMinuteIdx.value[0]) || 0)
const endHour = computed(() => Number(endHourIdx.value[0]) || 0)
const endMinute = computed(() => Number(endMinuteIdx.value[0]) || 0)

const timeDisplay = computed(() => {
  const s = `${String(startHour.value).padStart(2, '0')}:${String(startMinute.value).padStart(2, '0')}`
  const e = `${String(endHour.value).padStart(2, '0')}:${String(endMinute.value).padStart(2, '0')}`
  return `${s} ~ ${e}`
})

function onTimeConfirm() {
  const sh = startHour.value; const sm = startMinute.value
  const eh = endHour.value; const em = endMinute.value
  if (sh > eh || (sh === eh && sm >= em)) {
    showToast('结束时间必须晚于开始时间')
    return
  }
  showTimePicker.value = false
  syncDateTime()
}

function syncDateTime() {
  const d = selectedDate.value
  const iso = (h: number, m: number) => {
    const y = d.getFullYear()
    const mo = String(d.getMonth() + 1).padStart(2, '0')
    const day = String(d.getDate()).padStart(2, '0')
    return `${y}-${mo}-${day}T${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:00`
  }
  form.start_date = iso(startHour.value, startMinute.value)
  form.end_date = iso(endHour.value, endMinute.value)
}

// --- 定时开放报名 ---
const showOpenCalendar = ref(false)
const showOpenTimePicker = ref(false)
function nextFullHour(): [number, number] {
  const d = new Date()
  d.setMinutes(0, 0, 0)
  d.setHours(d.getHours() + 1)
  return [d.getHours(), d.getMinutes()]
}
const [openDefaultH, openDefaultM] = nextFullHour()
const openDate = ref<Date>(new Date())
const openHourIdx = ref([openDefaultH])
const openMinuteIdx = ref([openDefaultM])
const openHour = computed(() => Number(openHourIdx.value[0]) || 0)
const openMinute = computed(() => Number(openMinuteIdx.value[0]) || 0)
const openTimeDisplay = computed(() => {
  const d = openDate.value
  const m = d.getMonth() + 1
  const day = d.getDate()
  return `${m}月${day}日 ${WEEKDAYS[d.getDay()]} ${String(openHour.value).padStart(2, '0')}:${String(openMinute.value).padStart(2, '0')}`
})
function syncOpenTime() {
  const d = openDate.value
  const y = d.getFullYear()
  const mo = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  form.registration_open_at = `${y}-${mo}-${day}T${String(openHour.value).padStart(2, '0')}:${String(openMinute.value).padStart(2, '0')}:00`
}
function onOpenDateConfirm(date: Date) {
  openDate.value = date
  showOpenCalendar.value = false
  showOpenTimePicker.value = true
}
function onOpenTimeConfirm() {
  showOpenTimePicker.value = false
  syncOpenTime()
}

const defaultTitle = ref('')
// 连改两次日期会有两个并发请求：只有最后一次的结果能落地。否则先发的后到，
// 而守卫比较的 defaultTitle 已被先到的响应改写，标题会被改回上一个日期
let titleSeq = 0

async function fetchDefaultTitle() {
  // 编辑时不改名字：赛事名可能早就在群里传开了（海报、接龙都写着它），
  // 改日期就顺手改名等于把名字悄悄换掉
  if (isEdit.value) return
  const d = selectedDate.value
  const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  const seq = ++titleSeq
  try {
    const res = await api.get('/tournaments/default-title', { params: { date: iso } })
    if (seq !== titleSeq) return
    const title = res.data.title
    if (!form.title || form.title === defaultTitle.value) form.title = title
    defaultTitle.value = title
  } catch {}
}

// 初始化
syncDateTime()
syncOpenTime()

// --- 场次 ---
const showMatchPicker = ref(false)
const matchOptions = ref<{ total: number; per_person: number }[]>([])
const showUserPicker = ref(false)
const selectableUsers = ref<any[]>([])
const preselectedIds = ref<number[]>([])
let selectableUsersLoaded = false

const canPreselect = computed(() =>
  !!auth.user && (auth.user.role === 'admin' || auth.user.role === 'superadmin')
)

function userRoleLabel(role: string) {
  return role === 'superadmin' ? '超级管理员' : role === 'admin' ? '管理员' : '普通用户'
}

function toggleUser(id: number) {
  const idx = preselectedIds.value.indexOf(id)
  if (idx >= 0) preselectedIds.value.splice(idx, 1)
  else preselectedIds.value.push(id)
}

async function fetchSelectableUsers() {
  if (!canPreselect.value) return false
  if (selectableUsersLoaded) return true
  try {
    const res = await api.get('/auth/admin/selectable-users', { skipLoading: true } as any)
    selectableUsers.value = res.data
    selectableUsersLoaded = true
    return true
  } catch {
    return false
  }
}

async function openUserPicker() {
  if (await fetchSelectableUsers()) {
    showUserPicker.value = true
  }
}

const closestMatch = computed(() => {
  if (matchOptions.value.length === 0) return null
  let best = matchOptions.value[0]
  for (const opt of matchOptions.value) {
    if (Math.abs(opt.total - 14) < Math.abs(best.total - 14)) best = opt
  }
  return best
})
const minPerPerson = computed(() => matchOptions.value[0]?.per_person || 0)
const selectedPerPerson = computed(() => {
  const total = form.total_matches ?? closestMatch.value?.total
  if (!total) return 0
  const opt = matchOptions.value.find(o => o.total === total)
  return opt?.per_person || 0
})

async function fetchOptions(opts: { preserveTotal?: boolean } = {}) {
  const n = form.max_participants
  if (n < 4) return
  try {
    // 场地数一并传：上限按场地数分档（1 片 30 / 2 片 60 / 3 片 100）。
    // 与 filledCourtCount 同口径：≥2 行时每一行都算一片（空名字提交时会补默认场地号）；
    // 单行且没填 = 单场地，这里最少按 1 片传。
    const courts = Math.max(1, filledCourtCount.value)
    const res = await api.get(`/tournaments/match-options/${n}?courts=${courts}`)
    matchOptions.value = res.data.options || []
    // 编辑：原有总场次仍然可选时保留它。否则只是改个名字/地点，总场次就会被
    // 悄悄改成「离 14 最近」的那一档 —— 用户没动它却变了
    if (opts.preserveTotal && form.total_matches != null
        && matchOptions.value.some(o => o.total === form.total_matches)) {
      return
    }
    if (matchOptions.value.length > 0) {
      // 原值超过当前场地的上限（老数据：1 片场地却存了 60 场；或删掉一片场地后
      // 60 > 30）：压到该场地下的最大合法档。不能走下面的「离 14 最近」——
      // 那会让存量 60 场的老赛事一打开编辑页就变成 15 场，什么都没改却缩水了。
      const maxOpt = Math.max(...matchOptions.value.map((o: any) => o.total))
      if (opts.preserveTotal && form.total_matches != null && form.total_matches > maxOpt) {
        form.total_matches = maxOpt
        return
      }
      const best = matchOptions.value.reduce((a, b) =>
        Math.abs(a.total - 14) < Math.abs(b.total - 14) ? a : b
      )
      form.total_matches = best.total
    } else {
      form.total_matches = null
    }
  } catch {}
}

function selectMatch(val: number | null) {
  form.total_matches = val ?? closestMatch.value?.total ?? null
  showMatchPicker.value = false
}

function clean(val: any) { return val === '' || val == null ? null : val }

/**
 * 场地/时间段。
 *
 * 表单里一行场地 = 后端的一个 Court 行，**行数就是同一时刻开几场**：
 * 1 行 = 传统的一片场地；2 行 = 两片场地同时双打（排程按轮级构造排，
 * 每轮上 8 人、其他人轮空，裁判只从场下的人里挑）。
 * 时间段：表单只有一个时间段，所有场地写同一段。
 *
 * 编辑时 sort_order 沿用原来那一行（后端 `_replace_courts` 是整体删了重建，
 * 顺序靠 sort_order 保住；比赛从不引用 court_id，所以删重建是安全的）。
 */
function buildCourts(start: string, end: string) {
  // 只有一行且没填名字 = 老的单场地赛事（不建 Court 行，界面不显示场地标签）
  if (form.courts.length <= 1 && !(form.courts[0] || '').trim()) return []
  // 多行时空名字的行补默认场地号：行数 = 场地数 要与实际提交的 Court 行一致，
  // 否则「选了 2 片场地的 60 场」提交上去只有 1 片（还被后端 400 拦）
  const names = form.courts.map((c, i) => (c || '').trim() || `${i + 1}号场`)
  const slot = [{ start_time: start.slice(11), end_time: end.slice(11) }]
  return names.map((name, i) => ({
    name,
    sort_order: originalCourts.value[i]?.sort_order ?? i,
    time_slots: slot,
  }))
}

function buildPayload(title: string, start: string, end: string) {
  return {
    title,
    description: clean(form.description),
    location: clean(form.location),
    start_date: start,
    end_date: end,
    max_participants: Number(form.max_participants) || 0,
    total_matches: form.total_matches,
    points_to_win: Number(form.points_to_win) || 11,
    // 费用单价：元 → 分（空值回落默认 ¥40 / ¥5）
    court_price_cents: yuanToCents(form.court_price, DEFAULT_COURT_PRICE_CENTS),
    ball_price_cents: yuanToCents(form.ball_price, DEFAULT_BALL_PRICE_CENTS),
    enable_scheduled_registration: form.enable_scheduled_registration,
    registration_open_at: form.enable_scheduled_registration ? form.registration_open_at : null,
    // 预选名单只在创建时生效（编辑路径上后端会忽略它），编辑页也不提供这个入口
    preselect_player_ids: isEdit.value ? [] : preselectedIds.value,
    courts: buildCourts(start, end),
    // 只有多场地才谈得上模式；1 片场地一律 balanced（与后端同口径）
    schedule_mode: filledCourtCount.value >= 2 ? form.schedule_mode : 'balanced',
  }
}

async function onSubmit() {
  submitting.value = true
  try {
    // 场地数校验（与后端 tournaments._check_courts 同一个口径）：
    // 每片场地至少 5 人 —— 4 人上场、至少 1 人场下当裁判，人不够就会"开得起来没人吹"。
    // 后端也会拦一次，这里先拦是为了不让用户白等一个来回。
    const courtsFilled = filledCourtCount.value
    if (courtsFilled > MAX_COURTS) {
      showToast(`最多支持 ${MAX_COURTS} 片场地`)
      return
    }
    if (courtsFilled >= 2 && Number(form.max_participants) < MIN_PLAYERS_PER_COURT * courtsFilled) {
      showToast(`${courtsFilled} 片场地至少需要 ${MIN_PLAYERS_PER_COURT * courtsFilled} 人`)
      return
    }
    // 提交前先把场次档位按当前人数对齐（编辑与创建都要）：
    // 最大人数那一栏的档位重算挂在 @blur 上、是异步的 ——「改完人数立刻点保存」时
    // 它还没回来，buildPayload 就会把**上一个档位**一起送上去（典型：8 人 14 场，
    // 人数改成 12 后仍提交 14，而 14 场在 12 人下不可能均分，开赛时会被临时换档）。
    // 这里 await 一次，保证送到服务端的就是合法值；后端也会再对齐一次兜底。
    await fetchOptions({ preserveTotal: true })
    // 定时开放报名：所选时间已经过去了 → 按「立即开放」提交。
    // 后端对「开关开着 + 时间在过去」会回 400「报名开放时间必须晚于当前时间」；
    // 编辑页开着不动、到点之后再保存（哪怕只是改个名字）就会撞上这个 400，非常费解。
    // 语义上「定的时刻已经过了」就等于「现在就开放」，所以这里就地纠正并明确告知。
    if (form.enable_scheduled_registration && form.registration_open_at
        && new Date(form.registration_open_at).getTime() <= Date.now()) {
      form.enable_scheduled_registration = false
      showToast('所选开放时间已过，改为立即开放报名')
    }
    if (isEdit.value) {
      // 前端先拦一次「最大人数 < 已报名人数」：后端也会返回同样的 400，
      // 但等一个来回才发现填错了，不如立刻说
      if (Number(form.max_participants) < registeredCount.value) {
        showToast(`最大人数不能小于已报名人数（${registeredCount.value} 人）`)
        return
      }
      await api.put(`/tournaments/${editId.value}`, buildPayload(form.title, form.start_date, form.end_date))
      showToast('已保存')
      router.replace(`/tournament/${editId.value}`)
      return
    }
    if (halfCourt.value) {
      const sh = startHour.value * 60 + startMinute.value
      const eh = endHour.value * 60 + endMinute.value
      const mid = sh + Math.floor((eh - sh) / 2)
      const mh = Math.floor(mid / 60)
      const mm = mid % 60
      const midTime = `${String(mh).padStart(2, '0')}:${String(mm).padStart(2, '0')}:00`
      const d = selectedDate.value
      const y = d.getFullYear()
      const mo = String(d.getMonth() + 1).padStart(2, '0')
      const day = String(d.getDate()).padStart(2, '0')
      const dp = `${y}-${mo}-${day}T`
      const st = `${String(startHour.value).padStart(2, '0')}:${String(startMinute.value).padStart(2, '0')}:00`
      const et = `${String(endHour.value).padStart(2, '0')}:${String(endMinute.value).padStart(2, '0')}:00`
      const upper = buildPayload(form.title + '（上半场）', dp + st, dp + midTime)
      const lower = buildPayload(form.title + '（下半场）', dp + midTime, dp + et)
      await api.post('/tournaments/batch', [upper, lower])
      showToast('上下场赛事已创建')
    } else {
      await api.post('/tournaments', buildPayload(form.title, form.start_date, form.end_date))
      showToast('创建成功')
    }
    router.replace('/')
  } catch {} finally { submitting.value = false }
}

// 编辑：把赛事详情填回表单。后端返回的是**本地 naive 时间**（如 2026-10-23T19:00:00），
// new Date() 解析无 offset 的 ISO 串就是本地时间，与创建时提交的口径一致。
function snapMinute(m: number) {
  // 分钟列表是 5 分钟一档；历史数据万一不是整数档，就近取整（避免选择器没有该项）
  return Math.min(55, Math.max(0, Math.round(m / 5) * 5))
}

async function initEdit() {
  const res = await api.get(`/tournaments/${editId.value}`)
  const t = res.data
  registeredCount.value = Number(t.registered_count) || 0
  originalCourts.value = t.courts || []
  form.title = t.title || ''
  form.description = t.description || ''
  form.location = t.location || ''
  // 场地：每行一片。老赛事只有 0~1 片，读出来就是 0~1 行（空则给一个空行可填）
  const names = (t.courts || []).map((c: any) => c.name || '')
  form.courts = names.length ? names : ['']
  form.schedule_mode = (t.schedule_mode === 'court_first' ? 'court_first' : 'balanced')
  form.max_participants = t.max_participants
  form.points_to_win = t.points_to_win || 11
  form.total_matches = t.total_matches ?? null
  // 费用单价：库里存分，表单填元（老数据缺省 4000 / 500，与后端默认一致）
  form.court_price = String((t.court_price_cents ?? DEFAULT_COURT_PRICE_CENTS) / 100)
  form.ball_price = String((t.ball_price_cents ?? DEFAULT_BALL_PRICE_CENTS) / 100)

  const s = new Date(t.start_date)
  const e = new Date(t.end_date)
  selectedDate.value = new Date(s.getFullYear(), s.getMonth(), s.getDate())
  startHourIdx.value = [s.getHours()]
  startMinuteIdx.value = [snapMinute(s.getMinutes())]
  endHourIdx.value = [e.getHours()]
  endMinuteIdx.value = [snapMinute(e.getMinutes())]
  syncDateTime()

  // 定时开放报名：只有「还没到开放时间」才算开着。已经开放过的（时间在过去，或本来
  // 就是立即开放）显示为关闭 —— 提交时开关为关 → 写 NULL = 现在就开放，语义不变
  const openAt = t.registration_open_at ? new Date(t.registration_open_at) : null
  form.enable_scheduled_registration = !!openAt && openAt.getTime() > Date.now()
  if (openAt && form.enable_scheduled_registration) {
    openDate.value = new Date(openAt.getFullYear(), openAt.getMonth(), openAt.getDate())
    openHourIdx.value = [openAt.getHours()]
    openMinuteIdx.value = [snapMinute(openAt.getMinutes())]
    syncOpenTime()
  }
}

onMounted(async () => {
  try {
    if (isEdit.value) {
      // 先拿到赛事（人数上下限、原有总场次），再按人数拉场次档位
      await initEdit()
      await Promise.all([auth.fetchMe(), fetchOptions({ preserveTotal: true })])
    } else {
      await Promise.all([auth.fetchMe(), fetchOptions(), fetchDefaultTitle()])
    }
  } catch {
    // 拦截器已弹过提示；编辑页拉不到详情时表单是空的，用户返回即可
  }
})
</script>

<style scoped>
.create-form { margin-top: 12px; }
.picker-toolbar { display: flex; align-items: center; justify-content: space-between; padding: 12px 16px; font-size: 15px; }
.picker-title { font-weight: 600; }
.van-cell.active { background: #e8f4ff; }

.time-picker-body { display: flex; padding: 16px 0; }
.time-block { flex: 1; }
.time-label { text-align: center; font-size: 14px; color: #666; margin-bottom: 8px; }
.time-pickers { display: flex; align-items: center; justify-content: center; }
.time-pickers .van-picker { flex: 1; }
.time-colon { font-size: 20px; font-weight: 700; color: #333; margin: 0 4px; }
/* 人员的滚动交给 .vh-sheet-body（main.css）。原先这里用 max-height: calc(60vh - 44px)
   限制高度，而父弹层用的是百分比高度：两者在「ICB 高度 ≠ vh」的浏览器里必然错位，
   会撑破弹层并触发父层滚动，导致末行被裁且滚不到。 */

/* 场地行：加行/删除都做成轻量文字链（塞实心按钮在表单里像一块凸出来的砖） */
.court-del {
  padding: 2px 0 2px 8px; cursor: pointer;
  font-size: 13px; color: #e5602c;
}
.add-court-row {
  display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px;
  padding: 2px 16px 10px;
}
.add-court-link {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 0; border: 0; background: none; cursor: pointer;
  font-size: 13px; color: #1989fa;
}
.court-hint-cell { padding: 4px 16px 8px; }
.court-hint { font-size: 12px; line-height: 1.5; color: #78849a; }
/* 排赛模式的二选一（轻量 chip，与场地 Tab 同一套观感） */
.mode-chips { display: flex; gap: 8px; }
.mode-chip {
  padding: 4px 12px; border-radius: 14px; cursor: pointer;
  font-size: 13px; color: #5b6b7f; background: #f2f5f9; border: 1px solid #e3eaf3;
}
.mode-chip.on { color: #fff; background: #4a7ab0; border-color: #4a7ab0; }
/* 费用单价输入框右侧的单位说明 */
.unit-hint { font-size: 12px; color: #9aa4b2; }


/* 根元素复用了 main.css 的 .page-container（灰底），这里改成与浮层同色，
   否则浮层下面会露出一条灰带 */
.page-container { background: #f4f9ff; }
</style>
