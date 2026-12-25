/**
 * 费用结算前端预览计算的单测（`cd client && npm run test:unit`）。
 *
 * 重点钉住两件事：
 * 1. 与后端 server/app/core/settlement.py 同一套口径（每 2 小时单价、时长折算、四舍五入到分）；
 * 2. 金额用整数分计算，不出现 0.1+0.2 这类浮点尾巴。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  DEFAULT_COURT_PRICE_CENTS, DEFAULT_BALL_PRICE_CENTS, DEFAULT_SLOT_MINUTES,
  roundHalfUpDiv, calcCourtFeeCents, calcSettlementPreview, fmtYuan, yuanToCents, slotMinutesOf,
} from '../../src/utils/settlement.ts'

test('默认单价与后端一致：场地 ¥40/片/2小时，球 ¥5/个', () => {
  assert.equal(DEFAULT_COURT_PRICE_CENTS, 4000)
  assert.equal(DEFAULT_BALL_PRICE_CENTS, 500)
  assert.equal(DEFAULT_SLOT_MINUTES, 120)
})

test('四舍五入到分（half up）', () => {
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
    courtFeeCents: 8000, ballFeeCents: 5000, totalCents: 13000, perPersonCents: 1625,
  })
})

test('预览：除不尽时人均向下舍到分（尾差由后端记在房主那份）', () => {
  const p = calcSettlementPreview({
    courtCount: 1, courtPriceCents: 10000, slotMinutes: 120,
    ballCount: 0, ballPriceCents: 500, participantCount: 3,
  })
  assert.equal(p?.totalCents, 10000)
  assert.equal(p?.perPersonCents, 3333)
  // 极小总额：3 分 / 5 人，四舍五入会得到 1 分/人（4 人就是 4 分 > 总额），应退回向下取整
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
