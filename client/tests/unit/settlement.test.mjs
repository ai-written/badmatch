/**
 * 费用结算前端预览计算的单测（`cd client && npm run test:unit`）。
 *
 * 重点钉住两件事：
 * 1. 与后端 server/app/core/settlement.py 同一套口径（每 2 小时单价、时长折算、人均向下取整到分）；
 * 2. 金额用整数分计算，不出现 0.1+0.2 这类浮点尾巴。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_COURT_PRICE_CENTS, DEFAULT_BALL_PRICE_CENTS, DEFAULT_SLOT_MINUTES,
  roundHalfUpDiv, calcCourtFeeCents, calcSettlementPreview, fmtYuan, yuanToCents, slotMinutesOf,
  buildSettlementFormula, formatDurationLabel,
} from '../../src/utils/settlement.ts'

test('默认单价与后端一致：场地 ¥80/片/2小时，球 ¥5/个', () => {
  assert.equal(DEFAULT_COURT_PRICE_CENTS, 8000)
  assert.equal(DEFAULT_BALL_PRICE_CENTS, 500)
  assert.equal(DEFAULT_SLOT_MINUTES, 120)
})

test('场地费折算用的四舍五入到分（half up）', () => {
  assert.equal(roundHalfUpDiv(1, 2), 1)
  assert.equal(roundHalfUpDiv(5, 2), 3)
  assert.equal(roundHalfUpDiv(10000, 3), 3333)
})

test('场地费按 2 小时单价折算时长', () => {
  assert.equal(calcCourtFeeCents(1, 4000, 120), 4000)
  assert.equal(calcCourtFeeCents(2, 4000, 120), 8000)
  assert.equal(calcCourtFeeCents(1, 4000, 180), 6000)   // 3 小时 = 1.5 倍
  assert.equal(calcCourtFeeCents(1, 4000, 90), 3000)
  assert.equal(calcCourtFeeCents(1, 3333, 180), 5000)   // 49.995 → 50.00
  assert.equal(calcCourtFeeCents(0, 4000, 120), 0)
})

test('预览：2 片场地 + 10 个球 / 8 人', () => {
  const p = calcSettlementPreview({
    courtCount: 2, courtPriceCents: 4000, slotMinutes: 120,
    ballCount: 10, ballPriceCents: 500, participantCount: 8,
  })
  assert.deepEqual(p, {
    courtFeeCents: 8000, ballFeeCents: 5000, extraFeeCents: 0, totalCents: 13000, perPersonCents: 1625,
  })
})

test('预览：额外费用计入总额并参与人均', () => {
  // 4 个球 × ¥5 + 额外球费 ¥8 = ¥28，2 人 → 人均 ¥14
  const p = calcSettlementPreview({
    courtCount: 0, courtPriceCents: 8000, slotMinutes: 120,
    ballCount: 4, ballPriceCents: 500, extraFeeCents: 800,
    participantCount: 2,
  })
  assert.deepEqual(p, {
    courtFeeCents: 0, ballFeeCents: 2000, extraFeeCents: 800, totalCents: 2800, perPersonCents: 1400,
  })
})

test('预览：除不尽时人均向下取整到分，所有人同价', () => {
  const p = calcSettlementPreview({
    courtCount: 1, courtPriceCents: 10000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500, participantCount: 3,
  })
  assert.equal(p?.totalCents, 10000)
  assert.equal(p?.perPersonCents, 3333)
  // ¥100 ÷ 7 = 14.2857… → 每人约 ¥14.28
  const seven = calcSettlementPreview({
    courtCount: 1, courtPriceCents: 10000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500, participantCount: 7,
  })
  assert.equal(seven?.perPersonCents, 1428)
  assert.equal(seven?.perPersonCents * 7, 9996)
  // 极小总额：3 分 / 5 人 → 人均 0 分，零头不摊
  const tiny = calcSettlementPreview({
    courtCount: 1, courtPriceCents: 3, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500, participantCount: 5,
  })
  assert.equal(tiny?.perPersonCents, 0)
  assert.equal(calcSettlementPreview({
    courtCount: 1, courtPriceCents: 4000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500, participantCount: 0,
  }), null)
})

test('金额格式化与元→分换算', () => {
  assert.equal(fmtYuan(13000), '¥130.00')
  assert.equal(fmtYuan(3334), '¥33.34')
  assert.equal(fmtYuan(5), '¥0.05')
  assert.equal(fmtYuan(0), '¥0.00')
  assert.equal(yuanToCents('40', 0), 4000)
  assert.equal(yuanToCents('37.5', 0), 3750)
  assert.equal(yuanToCents('', 4000), 4000)
  assert.equal(yuanToCents('-3', 4000), 4000)
})

test('时间段分钟数：按场地分组求和取最大，缺省 120', () => {
  assert.equal(slotMinutesOf([]), 120)
  assert.equal(slotMinutesOf([{ time_slots: [] }]), 120)
  assert.equal(slotMinutesOf([
    { time_slots: [{ start_time: '19:00:00', end_time: '21:00:00' }] },
    { time_slots: [{ start_time: '19:00:00', end_time: '21:00:00' }] },
  ]), 120)
  assert.equal(slotMinutesOf([
    { time_slots: [
      { start_time: '19:00:00', end_time: '20:00:00' },
      { start_time: '20:00:00', end_time: '21:30:00' },
    ] },
  ]), 150)
})

test('分享图计算过程：场地费 + 球费 → 总费用 → 人均', () => {
  const { lines, notes } = buildSettlementFormula({
    courtCount: 2, courtPriceCents: 8000, slotMinutes: 120,
    ballCount: 10, ballPriceCents: 500,
    courtFeeCents: 16000, ballFeeCents: 5000, totalCents: 21000,
    perPersonCents: 2625, hostAmountCents: 2625, participantCount: 8,
  })
  assert.deepEqual(lines.map(l => l.label), ['场地费', '球费', '总费用', '人均'])
  assert.equal(lines[0].formula, '2 片 × ¥80.00/片/2小时 = ¥160.00')
  assert.equal(lines[1].formula, '10 个 × ¥5.00/个 = ¥50.00')
  assert.equal(lines[2].formula, '¥160.00 + ¥50.00 = ¥210.00')
  assert.equal(lines[3].formula, '¥210.00 ÷ 8 人 = ¥26.25')
  assert.deepEqual(notes, ['金额以分为单位计算'])
})

test('分享图计算过程：时长不是 2 小时时写明折算比例', () => {
  const { lines, notes } = buildSettlementFormula({
    courtCount: 1, courtPriceCents: 8000, slotMinutes: 180,
    ballCount: 0, ballPriceCents: 500,
    courtFeeCents: 12000, ballFeeCents: 0, totalCents: 12000,
    perPersonCents: 3000, hostAmountCents: 3000, participantCount: 4,
  })
  assert.equal(lines[0].formula, '1 片 × ¥80.00 × (3 小时 ÷ 2 小时) = ¥120.00')
  assert.equal(notes[0], '场地费按 2 小时单价折算时长，每片先折算到分再乘片数')
  assert.equal(formatDurationLabel(90), '90 分钟')
  assert.equal(formatDurationLabel(120), '2 小时')
})

test('分享图计算过程：除不尽时用约等于并说明合计少于总额', () => {
  const floor = buildSettlementFormula({
    courtCount: 1, courtPriceCents: 10000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500,
    courtFeeCents: 10000, ballFeeCents: 0, totalCents: 10000,
    perPersonCents: 3333, hostAmountCents: 3333, participantCount: 3,
  })
  assert.equal(floor.lines[3].formula, '¥100.00 ÷ 3 人 ≈ ¥33.33')
  assert.equal(floor.notes[0], '人均向下取整到分：3 人合计 ¥99.99，比总额少 ¥0.01')
  assert.equal(floor.notes[1], '金额以分为单位计算')
})

test('分享图计算过程：兼容旧快照的尾差说明', () => {
  const legacyHost = buildSettlementFormula({
    courtCount: 1, courtPriceCents: 10000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500,
    courtFeeCents: 10000, ballFeeCents: 0, totalCents: 10000,
    perPersonCents: 3333, hostAmountCents: 3334, participantCount: 3,
  })
  assert.equal(legacyHost.notes[0], '旧口径尾差：房主应付 ¥33.34 = ¥100.00 − 2 × ¥33.33')

  const legacyOver = buildSettlementFormula({
    courtCount: 1, courtPriceCents: 500, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500,
    courtFeeCents: 500, ballFeeCents: 0, totalCents: 500,
    perPersonCents: 167, hostAmountCents: null, participantCount: 3,
  })
  assert.equal(legacyOver.notes[0], '旧口径四舍五入：3 人合计比总额多 ¥0.01')
})

test('分享图计算过程：额外费用逐项列出并计入总额', () => {
  const { lines } = buildSettlementFormula({
    courtCount: 0, courtPriceCents: 8000, slotMinutes: 120,
    ballCount: 4, ballPriceCents: 500,
    courtFeeCents: 0, ballFeeCents: 2000,
    totalCents: 4800, perPersonCents: 1200, participantCount: 4,
    extraFees: [
      { name: '额外球费', amountCents: 800 },
      { name: '场地停车费', amountCents: 2000 },
    ],
  })
  assert.deepEqual(lines.map(l => l.label), ['场地费', '球费', '额外费用', '额外费用', '总费用', '人均'])
  assert.equal(lines[2].formula, '额外球费 = ¥8.00')
  assert.equal(lines[3].formula, '场地停车费 = ¥20.00')
  assert.equal(lines[4].formula, '¥0.00 + ¥20.00 + ¥28.00 = ¥48.00')
  assert.equal(lines[5].formula, '¥48.00 ÷ 4 人 = ¥12.00')
})
