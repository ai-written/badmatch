/**
 * 费用结算的前端计算与格式化。
 *
 * 与后端 `server/app/core/settlement.py` 是**同一套口径**，这里只用于结算弹窗里的
 * 实时预览（让房主在提交前看到总额/人均）；权威结果始终以服务端返回的
 * `tournament.settlement` 为准，两边公式必须保持一致（有单测钉住）。
 *
 * 金额一律用「分」的整数传递与计算，不用浮点。
 */

export const DEFAULT_COURT_PRICE_CENTS = 4000  // ¥40 / 片 / 2 小时
export const DEFAULT_BALL_PRICE_CENTS = 500    // ¥5 / 个
export const DEFAULT_SLOT_MINUTES = 120        // 2 小时

/** 非负整数四舍五入除法（0.5 进位），与后端 round_half_up_div 一致 */
export function roundHalfUpDiv(num: number, den: number): number {
  if (den <= 0) return 0
  return Math.floor((num * 2 + den) / (2 * den))
}

/** 场地费（分）= 片数 × 每片费用；每片 = 每 2 小时单价 × 时长/120，到分取整 */
export function calcCourtFeeCents(courtCount: number, courtPriceCents: number, slotMinutes: number): number {
  if (courtCount <= 0 || courtPriceCents <= 0) return 0
  const minutes = Math.max(0, Math.round(slotMinutes || DEFAULT_SLOT_MINUTES))
  return roundHalfUpDiv(courtPriceCents * minutes, 120) * Math.floor(courtCount)
}

export interface SettlementPreviewInput {
  courtCount: number
  courtPriceCents: number
  slotMinutes: number
  ballCount: number
  ballPriceCents: number
  participantCount: number
}

export interface SettlementPreview {
  courtFeeCents: number
  ballFeeCents: number
  totalCents: number
  perPersonCents: number
}

/** 预览总额与人均；人数为 0 时返回 null（后端会直接拒绝） */
export function calcSettlementPreview(o: SettlementPreviewInput): SettlementPreview | null {
  const n = Math.floor(o.participantCount || 0)
  if (n <= 0) return null
  const courtFeeCents = calcCourtFeeCents(o.courtCount, o.courtPriceCents, o.slotMinutes)
  const ballFeeCents = Math.max(0, Math.floor(o.ballCount || 0)) * Math.max(0, Math.floor(o.ballPriceCents || 0))
  const totalCents = courtFeeCents + ballFeeCents
  // 与后端一致：四舍五入到分；极端小总额下若 per×(n-1) 会超过总额（房主那份会变负数），
  // 退回向下取整（见 server/app/core/settlement.py）
  let perPersonCents = roundHalfUpDiv(totalCents, n)
  if (perPersonCents * (n - 1) > totalCents) perPersonCents = Math.floor(totalCents / n)
  return {
    courtFeeCents,
    ballFeeCents,
    totalCents,
    perPersonCents,
  }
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
