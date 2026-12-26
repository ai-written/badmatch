/**
 * 费用结算的前端计算与格式化。
 *
 * 与后端 `server/app/core/settlement.py` 是**同一套口径**，这里只用于结算弹窗里的
 * 实时预览（让房主在提交前看到总额/人均）；权威结果始终以服务端返回的
 * `tournament.settlement` 为准，两边公式必须保持一致（有单测钉住）。
 *
 * 金额一律用「分」的整数传递与计算，不用浮点。
 */

export const DEFAULT_COURT_PRICE_CENTS = 4000  // ¥40 / 片 / 小时
export const DEFAULT_BALL_PRICE_CENTS = 500    // ¥5 / 个
export const DEFAULT_SLOT_MINUTES = 120        // 未登记时间段的老赛事按 2 小时
export const COURT_PRICE_UNIT_MINUTES = 60     // 场地单价按每小时计

/** 非负整数四舍五入除法（0.5 进位），与后端 round_half_up_div 一致 */
export function roundHalfUpDiv(num: number, den: number): number {
  if (den <= 0) return 0
  return Math.floor((num * 2 + den) / (2 * den))
}

/** 场地费（分）= 片数 × 每片费用；每片 = 每小时单价 × 时长/60，到分取整 */
export function calcCourtFeeCents(courtCount: number, courtPriceCents: number, slotMinutes: number): number {
  if (courtCount <= 0 || courtPriceCents <= 0) return 0
  const minutes = Math.max(0, Math.round(slotMinutes || DEFAULT_SLOT_MINUTES))
  return roundHalfUpDiv(courtPriceCents * minutes, COURT_PRICE_UNIT_MINUTES) * Math.floor(courtCount)
}

export interface SettlementPreviewInput {
  courtCount: number
  courtPriceCents: number
  slotMinutes: number
  ballCount: number
  ballPriceCents: number
  /** 额外费用合计（分）：手动添加的项目，比如「额外球费」8 元 */
  extraFeeCents?: number
  participantCount: number
}

export interface SettlementPreview {
  courtFeeCents: number
  ballFeeCents: number
  extraFeeCents: number
  totalCents: number
  perPersonCents: number
}

/** 预览总额与人均；人数为 0 时返回 null（后端会直接拒绝） */
export function calcSettlementPreview(o: SettlementPreviewInput): SettlementPreview | null {
  const n = Math.floor(o.participantCount || 0)
  if (n <= 0) return null
  const courtFeeCents = calcCourtFeeCents(o.courtCount, o.courtPriceCents, o.slotMinutes)
  const ballFeeCents = Math.max(0, Math.floor(o.ballCount || 0)) * Math.max(0, Math.floor(o.ballPriceCents || 0))
  const extraFeeCents = Math.max(0, Math.floor(o.extraFeeCents || 0))
  const totalCents = courtFeeCents + ballFeeCents + extraFeeCents
  // 与后端一致：人均向下取整到分，所有人同价；合计可能比总额少几分钱
  const perPersonCents = Math.floor(totalCents / n)
  return {
    courtFeeCents,
    ballFeeCents,
    extraFeeCents,
    totalCents,
    perPersonCents,
  }
}

export interface SettlementExtraFee {
  name: string
  amountCents: number
}

export interface SettlementFormulaInput {
  courtCount: number
  courtPriceCents: number
  slotMinutes: number
  ballCount: number
  ballPriceCents: number
  courtFeeCents: number
  ballFeeCents: number
  totalCents: number
  perPersonCents: number
  hostAmountCents?: number | null
  participantCount: number
  /** 手动添加的额外费用明细（名称 + 金额分） */
  extraFees?: SettlementExtraFee[]
}

export interface SettlementFormulaLine {
  label: string
  formula: string
  emphasis?: 'total' | 'per'
}

/** 时长文案：整小时显示「3 小时」，否则显示「90 分钟」 */
export function formatDurationLabel(minutes: number): string {
  const m = Math.max(0, Math.round(Number(minutes) || 0))
  return m > 0 && m % 60 === 0 ? `${m / 60} 小时` : `${m} 分钟`
}

/**
 * 生成分享图里的「计算过程」文案（纯字符串拼装，不改数值口径）。
 *
 * 金额一律使用服务端返回的结算快照字段，保证图上数字与页面/通知一致；
 * 这里只负责把「怎么算出来的」说清楚。
 */
export function buildSettlementFormula(o: SettlementFormulaInput): {
  lines: SettlementFormulaLine[]
  notes: string[]
} {
  const n = Math.max(0, Math.floor(o.participantCount || 0))
  const slotMinutes = o.slotMinutes || DEFAULT_SLOT_MINUTES
  const hourFactor = slotMinutes % 60 === 0
    ? `${slotMinutes / 60} 小时`
    : `(${slotMinutes} 分钟 ÷ 60 分钟)`
  const courtFormula = `${o.courtCount} 片 × ${fmtYuan(o.courtPriceCents)}/片/小时 × ${hourFactor} = ${fmtYuan(o.courtFeeCents)}`

  const extraFees = o.extraFees || []
  const extraTotal = extraFees.reduce((sum, f) => sum + Math.max(0, Math.floor(f.amountCents || 0)), 0)
  const totalFormula = extraTotal > 0
    ? `${fmtYuan(o.courtFeeCents)} + ${fmtYuan(o.ballFeeCents)} + ${fmtYuan(extraTotal)} = ${fmtYuan(o.totalCents)}`
    : `${fmtYuan(o.courtFeeCents)} + ${fmtYuan(o.ballFeeCents)} = ${fmtYuan(o.totalCents)}`
  const remainder = o.totalCents - o.perPersonCents * n
  const perSymbol = remainder === 0 ? '=' : '≈'

  const lines: SettlementFormulaLine[] = [
    { label: '场地费', formula: courtFormula },
    { label: '球费', formula: `${o.ballCount} 个 × ${fmtYuan(o.ballPriceCents)}/个 = ${fmtYuan(o.ballFeeCents)}` },
    ...extraFees.map((f) => ({
      label: '额外费用',
      formula: `${f.name} = ${fmtYuan(f.amountCents)}`,
    })),
    {
      label: '总费用',
      formula: totalFormula,
      emphasis: 'total',
    },
    {
      label: '人均',
      formula: n > 0
        ? `${fmtYuan(o.totalCents)} ÷ ${n} 人 ${perSymbol} ${fmtYuan(o.perPersonCents)}`
        : '暂无参与人',
      emphasis: 'per',
    },
  ]

  const notes: string[] = []
  if (slotMinutes % 60 !== 0) {
    notes.push('场地费按小时单价折算时长，每片先折算到分再乘片数')
  }
  if (o.hostAmountCents != null && o.hostAmountCents !== o.perPersonCents) {
    // 兼容旧结算快照（旧口径：四舍五入，尾差归房主）
    notes.push(`旧口径尾差：房主应付 ${fmtYuan(o.hostAmountCents)} = ${fmtYuan(o.totalCents)} − ${Math.max(0, n - 1)} × ${fmtYuan(o.perPersonCents)}`)
  } else if (remainder > 0) {
    notes.push(`人均向下取整到分：${n} 人合计 ${fmtYuan(o.perPersonCents * n)}，比总额少 ${fmtYuan(remainder)}`)
  } else if (remainder < 0) {
    notes.push(`旧口径四舍五入：${n} 人合计比总额多 ${fmtYuan(-remainder)}`)
  }
  notes.push('金额以分为单位计算')
  return { lines, notes }
}

/** 分 → `¥12.34` */
export function fmtYuan(cents: number): string {
  const c = Math.round(Number(cents) || 0)
  const sign = c < 0 ? '-' : ''
  const a = Math.abs(c)
  return `${sign}¥${Math.floor(a / 100)}.${String(a % 100).padStart(2, '0')}`
}

/** 元（用户输入，可带小数）→ 分；空值/非法值用 fallback */
export function yuanToCents(v: unknown, fallbackCents: number): number {
  // 空字符串 Number('') === 0 —— 不能当成"填了 0 元"，否则清空输入框会把单价变成 0
  if (v === null || v === undefined || String(v).trim() === '') return fallbackCents
  const n = Number(v)
  if (!Number.isFinite(n) || n < 0) return fallbackCents
  return Math.round(n * 100)
}

/**
 * 一片场地的时间段总分钟数（多片场地取最大值，与后端 slot_minutes_for 一致）。
 * 没登记时间段的老赛事按 2 小时（120 分钟）。
 */
export function slotMinutesOf(courts: any[]): number {
  if (!Array.isArray(courts) || !courts.length) return DEFAULT_SLOT_MINUTES
  let best = 0
  for (const c of courts) {
    let m = 0
    for (const s of (c?.time_slots || [])) {
      const [sh, sm] = String(s?.start_time || '').split(':').map(Number)
      const [eh, em] = String(s?.end_time || '').split(':').map(Number)
      if ([sh, sm, eh, em].some(x => Number.isNaN(x))) continue
      m += Math.max(0, (eh * 60 + em) - (sh * 60 + sm))
    }
    if (m > best) best = m
  }
  return best || DEFAULT_SLOT_MINUTES
}
