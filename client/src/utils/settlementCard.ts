/**
 * 「费用结算」分享图生成（纯 canvas 手绘，基础件复用 utils/canvasKit.ts）。
 *
 * 与积分榜分享图同一套交互（ShareImageOverlay：iOS 存相册、安卓系统分享等），
 * 这里只负责出图。图上除了总额/人均，还要把计算过程写清楚：
 *   场地费 = 片数 × 每小时单价 × 赛事时长（小时）
 *   球费   = 球数 × 每球单价
 *   总费用 = 场地费 + 球费
 *   人均   = 总费用 ÷ 参与人数（向下取整到分，所有人同价；合计可能略少于总额）
 * 最后列出每个人的应付金额，方便直接发群里对账。
 *
 * 金额全部取自服务端返回的结算快照（不在这里重新算），避免图上数字和页面不一致。
 */
import {
  CANVAS_W as W, PAD, MAX_CANVAS_PIXELS,
  font, ellipsis, roundRect, formatTime, displayHost,
} from './canvasKit'
import {
  buildSettlementFormula, fmtYuan, type SettlementFormulaInput,
} from './settlement'

export interface SettlementShareParticipant {
  user_id: number
  username: string
  amount_cents: number
  /** 当前登录用户，会在图里高亮（与页面一致） */
  is_me?: boolean
}

export interface SettlementShareOptions extends SettlementFormulaInput {
  title: string
  participants: SettlementShareParticipant[]
  /** 房主 id：在名单里时给对应行加「房主」标记 */
  hostUserId?: number | null
  generatedAt?: Date
}

export interface SettlementShareResult {
  blob: Blob
  /** 预览用的 object URL，用完请 URL.revokeObjectURL */
  url: string
  width: number
  height: number
}

export const SETTLEMENT_CARD_FILE = '费用结算.png'

const SCALE = 2
const HEADER_H = 176
const SUMMARY_TOP_GAP = 26
const SUMMARY_H = 122
const SECTION_GAP = 24
const CALC_PAD_TOP = 22
const CALC_PAD_X = 24
const CALC_TITLE_H = 50
const CALC_ROW_H = 74
const CALC_DIVIDER_H = 16
const CALC_NOTE_H = 38
const CALC_PAD_BOTTOM = 18
const PEOPLE_TITLE_H = 56
const CELL_H = 64
const CELL_GAP = 12
const COL_GAP = 12
const FOOTER_H = 92

/** 文字太长时逐级缩小字号，仍放不下再截断加省略号 */
function fillFit(
  ctx: CanvasRenderingContext2D,
  text: string,
  x: number,
  y: number,
  maxWidth: number,
  size: number,
  weight: string,
  color: string,
) {
  let s = size
  ctx.font = font(s, weight)
  while (s > 18 && ctx.measureText(text).width > maxWidth) {
    s -= 2
    ctx.font = font(s, weight)
  }
  ctx.fillStyle = color
  ctx.fillText(ellipsis(ctx, text, maxWidth), x, y)
}

export async function renderSettlementCard(opt: SettlementShareOptions): Promise<SettlementShareResult> {
  const participants = opt.participants || []
  const n = Math.max(0, Math.floor(opt.participantCount || participants.length || 0))
  const { lines, notes } = buildSettlementFormula({
    courtCount: opt.courtCount,
    courtPriceCents: opt.courtPriceCents,
    slotMinutes: opt.slotMinutes,
    ballCount: opt.ballCount,
    ballPriceCents: opt.ballPriceCents,
    courtFeeCents: opt.courtFeeCents,
    ballFeeCents: opt.ballFeeCents,
    totalCents: opt.totalCents,
    perPersonCents: opt.perPersonCents,
    hostAmountCents: opt.hostAmountCents,
    participantCount: n,
    extraFees: opt.extraFees,
  })

  const rows = Math.ceil(participants.length / 2)
  const peopleH = PEOPLE_TITLE_H + (rows > 0 ? rows * CELL_H + (rows - 1) * CELL_GAP : 0)
  const calcRowsH = lines.reduce((h, line) => h + CALC_ROW_H + (line.emphasis === 'total' ? CALC_DIVIDER_H : 0), 0)
  const calcH = CALC_PAD_TOP + CALC_TITLE_H + calcRowsH + notes.length * CALC_NOTE_H + CALC_PAD_BOTTOM

  const summaryTop = HEADER_H + SUMMARY_TOP_GAP
  const calcTop = summaryTop + SUMMARY_H + SECTION_GAP
  const peopleTop = calcTop + calcH + SECTION_GAP
  const footerTop = peopleTop + peopleH + SECTION_GAP
  const height = footerTop + FOOTER_H

  const canvas = document.createElement('canvas')
  const scale = W * height * SCALE * SCALE > MAX_CANVAS_PIXELS ? 1 : SCALE
  canvas.width = W * scale
  canvas.height = height * scale
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('当前浏览器不支持 canvas')
  ctx.scale(scale, scale)
  ctx.textBaseline = 'middle'

  /* ---- 头部：渐变底 + 品牌 + 赛事名 ---- */
  const grad = ctx.createLinearGradient(0, 0, W, HEADER_H)
  grad.addColorStop(0, '#1989fa')
  grad.addColorStop(1, '#0b6fd0')
  ctx.fillStyle = grad
  ctx.fillRect(0, 0, W, HEADER_H)
  ctx.fillStyle = '#ffffff'
  ctx.fillRect(0, HEADER_H, W, height - HEADER_H)

  ctx.textAlign = 'left'
  ctx.fillStyle = 'rgba(255,255,255,.78)'
  ctx.font = font(22)
  ctx.fillText('爱玩羽社 · 羽毛球循环赛', PAD, 48)

  ctx.fillStyle = '#ffffff'
  ctx.font = font(38, 'bold')
  ctx.fillText(ellipsis(ctx, opt.title || '羽毛球局', W - PAD * 2), PAD, 100)

  ctx.fillStyle = 'rgba(255,255,255,.9)'
  ctx.font = font(24)
  ctx.fillText(`费用结算 · ${n} 人平摊`, PAD, 146)

  /* ---- 人均（重点）/ 总费用 ---- */
  const perApprox = n > 0 && opt.totalCents !== opt.perPersonCents * n
  ctx.textAlign = 'left'
  ctx.fillStyle = '#969799'
  ctx.font = font(22)
  ctx.fillText(`人均${perApprox ? '约' : ''}`, PAD, summaryTop + 14)
  ctx.fillStyle = '#e5602c'
  ctx.font = font(58, 'bold')
  ctx.fillText(fmtYuan(opt.perPersonCents), PAD, summaryTop + 62)

  ctx.textAlign = 'right'
  ctx.fillStyle = '#5b626d'
  ctx.font = font(24)
  ctx.fillText(`${n} 人平摊`, W - PAD, summaryTop + 38)
  ctx.fillStyle = '#2b3444'
  ctx.font = font(26, 'bold')
  ctx.fillText(`总费用 ${fmtYuan(opt.totalCents)}`, W - PAD, summaryTop + 78)

  /* ---- 计算过程卡片 ---- */
  const cardX = PAD
  const cardW = W - PAD * 2
  roundRect(ctx, cardX, calcTop, cardW, calcH, 20)
  ctx.fillStyle = '#f7f9fc'
  ctx.fill()
  ctx.strokeStyle = '#e7eef7'
  ctx.lineWidth = 1
  ctx.stroke()

  let y = calcTop + CALC_PAD_TOP
  const titleCy = y + CALC_TITLE_H / 2
  roundRect(ctx, cardX + CALC_PAD_X, titleCy - 11, 5, 22, 2.5)
  ctx.fillStyle = '#1989fa'
  ctx.fill()
  ctx.textAlign = 'left'
  ctx.fillStyle = '#2b3444'
  ctx.font = font(24, 'bold')
  ctx.fillText('计算过程', cardX + CALC_PAD_X + 16, titleCy)
  y += CALC_TITLE_H

  lines.forEach((line) => {
    if (line.emphasis === 'total') {
      ctx.strokeStyle = '#e3eaf4'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(cardX + CALC_PAD_X, y + CALC_DIVIDER_H / 2 + 0.5)
      ctx.lineTo(cardX + cardW - CALC_PAD_X, y + CALC_DIVIDER_H / 2 + 0.5)
      ctx.stroke()
      y += CALC_DIVIDER_H
    }
    // 颜色语义：人均用橙红色（与左上角主金额一致），总费用用蓝色
    const labelColor = line.emphasis === 'total' ? '#1677e0'
      : line.emphasis === 'per' ? '#e5602c' : '#8a94a6'
    const formulaColor = line.emphasis === 'total' ? '#1677e0'
      : line.emphasis === 'per' ? '#e5602c' : '#2b3444'
    const weight = line.emphasis ? 'bold' : 'normal'
    ctx.textAlign = 'left'
    ctx.fillStyle = labelColor
    ctx.font = font(20, weight)
    ctx.fillText(line.label, cardX + CALC_PAD_X, y + 18)
    fillFit(
      ctx, line.formula, cardX + CALC_PAD_X, y + 48,
      cardW - CALC_PAD_X * 2, line.emphasis ? 27 : 25, weight, formulaColor,
    )
    y += CALC_ROW_H
  })

  for (const note of notes) {
    ctx.textAlign = 'left'
    fillFit(
      ctx, note, cardX + CALC_PAD_X, y + CALC_NOTE_H / 2,
      cardW - CALC_PAD_X * 2, 20, 'normal', '#8a94a6',
    )
    y += CALC_NOTE_H
  }

  /* ---- 各人应付（两列，最多 64 人也不会把图拉得太长） ---- */
  let py = peopleTop
  ctx.textAlign = 'left'
  ctx.fillStyle = '#2b3444'
  ctx.font = font(26, 'bold')
  ctx.fillText('各人应付', PAD, py + PEOPLE_TITLE_H / 2)
  ctx.textAlign = 'right'
  ctx.fillStyle = '#8a94a6'
  ctx.font = font(22)
  ctx.fillText(`共 ${participants.length} 人`, W - PAD, py + PEOPLE_TITLE_H / 2)
  py += PEOPLE_TITLE_H

  const cellW = (W - PAD * 2 - COL_GAP) / 2
  participants.forEach((p, i) => {
    const col = i % 2
    const row = Math.floor(i / 2)
    const x = PAD + col * (cellW + COL_GAP)
    const top = py + row * (CELL_H + CELL_GAP)
    const cy = top + CELL_H / 2

    roundRect(ctx, x, top, cellW, CELL_H, 12)
    ctx.fillStyle = p.is_me ? '#e8f3ff' : '#f7f8fa'
    ctx.fill()
    if (p.is_me) {
      ctx.strokeStyle = '#9fc9ff'
      ctx.lineWidth = 1
      ctx.stroke()
    }

    const isHost = opt.hostUserId != null && p.user_id === opt.hostUserId
    const amount = fmtYuan(p.amount_cents)
    ctx.font = font(24, 'bold')
    const amountW = ctx.measureText(amount).width
    const badgeW = isHost ? 46 : 0
    const nameMax = Math.max(20, cellW - 32 - amountW - 12 - badgeW)

    ctx.textAlign = 'left'
    ctx.fillStyle = p.is_me ? '#1677e0' : '#3a4350'
    ctx.font = font(23)
    const name = ellipsis(ctx, p.username || '?', nameMax)
    ctx.fillText(name, x + 16, cy)

    if (isHost) {
      const nameW = ctx.measureText(name).width
      const bx = x + 16 + nameW + 6
      roundRect(ctx, bx, cy - 11, badgeW - 6, 22, 6)
      ctx.fillStyle = '#fff1e6'
      ctx.fill()
      ctx.fillStyle = '#e5602c'
      ctx.font = font(15, 'bold')
      ctx.textAlign = 'center'
      ctx.fillText('房主', bx + (badgeW - 6) / 2, cy + 1)
    }

    ctx.textAlign = 'right'
    ctx.fillStyle = p.is_me ? '#1677e0' : '#2b3444'
    ctx.font = font(24, 'bold')
    ctx.fillText(amount, x + cellW - 16, cy)
  })

  /* ---- 页脚 ---- */
  ctx.strokeStyle = '#f2f3f5'
  ctx.lineWidth = 1
  ctx.beginPath()
  ctx.moveTo(0, footerTop + 0.5)
  ctx.lineTo(W, footerTop + 0.5)
  ctx.stroke()
  ctx.fillStyle = '#969799'
  ctx.font = font(20)
  ctx.textAlign = 'left'
  ctx.fillText(`生成于 ${formatTime(opt.generatedAt ?? new Date())}`, PAD, footerTop + FOOTER_H / 2)
  const host = displayHost()
  if (host) {
    ctx.textAlign = 'right'
    ctx.fillText(host, W - PAD, footerTop + FOOTER_H / 2)
  }

  const blob = await new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('导出图片失败'))), 'image/png')
  })
  return { blob, url: URL.createObjectURL(blob), width: W, height }
}
