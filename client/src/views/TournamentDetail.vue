<template>
  <div class="detail-page vh-page">
    <div class="detail-scroll">
    <van-pull-refresh v-model="refreshing" @refresh="onRefresh" class="pull-fill">
      <div class="pull-inner">
    <van-loading v-if="!tournament && !loadFailed" class="loading" />
    <div v-else-if="!tournament && loadFailed" class="load-failed">
      <van-icon name="warning-o" size="24" />
      <p>赛事加载失败</p>
      <p class="load-failed-sub">赛事可能已被删除，或网络异常</p>
      <van-button size="small" round plain type="primary" @click="goBack">返回</van-button>
    </div>
    <template v-else>
      <!-- 头图：导航 + 赛事名 + 关键信息（原先是一张白色 info-card，信息一致，
           只是搬到了渐变上，并把"已结束"这类状态做成半透明胶囊） -->
      <AppHero :height="132">
        <div class="detail-nav">
          <button class="nav-back" @click="goBack">‹ 返回</button>
          <span class="nav-title">赛事详情</span>
          <!-- 分享海报：报名中用来说服球友报名，进行中用来把赛程/积分榜发出去。
               删除入口：超管任意状态都能删，创建者/管理员只限报名中（与后端 assert_can_delete 一致）
               编辑入口：房主/管理员/超管，且只限报名中（与后端 assert_can_edit 一致）——
               开赛后赛程已按当时人数排好，改人数/名称不会让赛程跟着变 -->
          <span class="nav-right">
            <van-icon v-if="canSharePoster" name="share-o" size="19" @click="openPoster" />
            <van-icon v-if="canEdit" name="edit" size="19" @click="openEdit" />
            <van-icon v-if="canDelete" name="delete-o" size="20" @click="doDelete" />
          </span>
        </div>

        <div class="detail-title">
          <span class="hero-title d-name">{{ tournament.title }}</span>
          <span class="d-st" :class="`s-${tournament.status}`">{{ tournament.status === 'open' ? (openLocked ? '即将开放' : '报名中') : tournament.status === 'ongoing' ? '进行中' : '已结束' }}</span>
        </div>

      </AppHero>

      <div class="ui-sheet ui-sheet--flush">

      <!-- 赛事信息白卡：放在渐变**下面**而不是压在上面 —— 图的底部是高光浅蓝，
           白字压上去对比度只有 2 左右，读起来很吃力 -->
      <div class="info-card">
        <p class="info-desc" v-if="tournament.description">{{ tournament.description }}</p>
        <div class="info-grid">
          <div class="ig-item"><van-icon name="location-o" /><span>{{ tournament.location || '待定' }}</span></div>
          <div class="ig-item" v-if="courtNames"><van-icon name="guide-o" /><span>场地号{{ courtNames }}</span></div>
          <div class="ig-item"><van-icon name="clock-o" /><span>{{ fmtDateTime(tournament.start_date, tournament.end_date) }}</span></div>
          <div class="ig-item"><van-icon name="friends-o" /><span>{{ tournament.registered_count }}/{{ tournament.max_participants }} 人</span></div>
          <div class="ig-item"><van-icon name="orders-o" /><span>{{ totalMatchesText }}</span></div>
          <div class="ig-item" v-if="isCourtFirst"><van-icon name="sync" /><span>边打边排</span></div>
          <!-- 混双（每场一男一女搭档）：开赛时房主选择开启，榜单/对阵表都不变，这里给个标记 -->
          <div class="ig-item" v-if="tournament.mixed_doubles"><van-icon name="friends" /><span>混双</span></div>
          <div class="ig-item"><van-icon name="medal-o" /><span>{{ tournament.points_to_win || 11 }} 分制</span></div>
        </div>
      </div>

      <p class="detail-desc" v-if="tournament.description">{{ tournament.description }}</p>

      <!-- 费用结算（结束后显示）：房主/管理员填写或修改；参与人看到自己应付多少。
           自动收尾（比赛打完 / 人数不足）没有点击动作，房主从这里补填。 -->
      <div class="settle-card" v-if="tournament.status === 'finished' && (settlement || canManage)">
        <div class="settle-head">
          <span class="settle-title">费用结算</span>
          <span class="settle-head-actions">
            <van-icon v-if="settlement" name="share-o" size="18" class="settle-share" @click="openSettlementShare" />
            <span v-if="settlement && canManage" class="settle-edit" @click="openSettlementForm">修改</span>
          </span>
        </div>
        <template v-if="settlement">
          <div class="settle-total">
            <span class="settle-amount">{{ fmtYuan(settlement.total_cents) }}</span>
            <span class="settle-per">{{ settlement.participant_count }} 人平摊 · {{ settlementPerApprox ? '人均约' : '人均' }} {{ fmtYuan(settlement.per_person_cents) }}</span>
          </div>
          <div class="settle-lines">
            <div class="settle-line">
              <span>场地 {{ settlement.court_count }} 片 × {{ fmtYuan(settlement.court_price_cents) }}/片/小时 × {{ formatDurationLabel(settlement.slot_minutes) }}</span>
              <span>{{ fmtYuan(settlement.court_fee_cents) }}</span>
            </div>
            <div class="settle-line">
              <span>球 {{ settlement.ball_count }} 个 × {{ fmtYuan(settlement.ball_price_cents) }}</span>
              <span>{{ fmtYuan(settlement.ball_fee_cents) }}</span>
            </div>
            <div class="settle-line" v-for="(fee, idx) in (settlement.extra_fees || [])" :key="idx">
              <span>额外 · {{ fee.name }}</span>
              <span>{{ fmtYuan(fee.amount_cents) }}</span>
            </div>
          </div>
          <div class="settle-mine" v-if="mySettlementAmount != null">
            你应付 <b>{{ fmtYuan(mySettlementAmount) }}</b>
          </div>
          <div class="settle-people">
            <span
              v-for="p in settlement.participants" :key="p.user_id"
              class="settle-person" :class="{ me: p.user_id === auth.user?.id }"
            >
              {{ p.username }} {{ fmtYuan(p.amount_cents) }}
            </span>
          </div>
        </template>
        <template v-else>
          <p class="settle-empty">本场费用尚未结算</p>
          <van-button v-if="canManage" size="small" type="primary" round plain @click="openSettlementForm">填写费用</van-button>
        </template>
      </div>

      <div class="action-block" v-if="tournament.status === 'open'">
        <div v-if="openLocked" class="reg-countdown">距报名开放还有 {{ countdownText }}</div>
        <van-button type="primary" block round :loading="submitting" :disabled="submitting || tournament.is_registered || openLocked || regFull" @click="doRegister">
          {{ tournament.is_registered ? '已报名' : (regFull ? '人数已满' : '立即报名') }}
        </van-button>
        <van-button v-if="tournament.is_registered && tournament.status === 'open'" plain block round style="margin-top:8px" :loading="submitting" :disabled="submitting" @click="doCancelRegister">
          取消报名
        </van-button>
      </div>

      <div class="action-block" v-if="tournament.is_registered && tournament.status === 'ongoing'">
        <van-button type="warning" plain block round :loading="submitting" :disabled="submitting" @click="doWithdraw">
          退出比赛
        </van-button>
      </div>

      <!-- 一次性把全部还没裁判的场次分完：房主/管理员/超管，或**本赛事在场选手**
           （与对阵表按批次那个入口同一套候选人池，后端 can_assign 同一套判据）。
           分完后 pending_referee_count 归零，这个入口和对阵表里的按钮都会自动消失 -->
      <div class="action-block" v-if="canAssignAllReferees">
        <van-button plain type="primary" block round :loading="submitting" :disabled="submitting" @click="doAssignReferees">
          一次性分配裁判（{{ tournament.pending_referee_count }} 场）
        </van-button>
      </div>

      <div class="player-section">
        <div class="player-head">
          <span class="ph-title">已报名 ({{ tournament.registered_count }})</span>
          <span class="ph-actions">
            <span class="ph-action" @click="copyTournamentLink">
              <van-icon name="link-o" /> 复制链接
            </span>
            <span v-if="tournament.cancelled_count > 0" class="ph-action" @click="openCancellations">
              <van-icon name="records" /> 取消/退赛 {{ tournament.cancelled_count }}
            </span>
          </span>
        </div>
        <div class="player-grid" v-if="registrations.length > 0">
          <div v-for="r in registrations" :key="r.id" class="player-chip" @click.stop="onPlayerChip(r)">
            <div class="avatar-badge-sm">
              <van-image lazy-load round width="40" height="40" :src="r.avatar || defaultAvatar" />
              <span v-if="r.user_id === tournament.creator_id" class="host-badge">房主</span>
            </div>
            <span class="player-name">{{ r.username }}</span>
            <span class="player-time">{{ formatTime(r.created_at) }}</span>
          </div>
        </div>
        <p v-else-if="regsFailed" class="empty-hint">报名列表加载失败，请下拉重试</p>
        <p v-else class="empty-hint">暂无报名</p>
      </div>

      <div class="creator-block" v-if="canManage && tournament.status === 'ongoing'">
        <!-- 开场次排少了 / 还有时间：可以再追加几场（后端只为每人新增场次相等的组合放行） -->
        <van-button plain type="primary" block round :loading="submitting" :disabled="submitting" @click="openAddMatches">追加比赛</van-button>
        <!-- 换一份赛程（房主/管理员/超管）：**只有一场都没开打时才给**——重排会把当前这份
             赛程整批删掉重排，有人在打/打过就不能这么做（后端同一套判据，会回 400）。
             按钮刻意不叫"重排未打完的场次"：那个说法自相矛盾（打到一半的场次是不能重排的）。
             服务端每次都会洗牌，所以连点会得到不同的赛程（不是"点了没反应"） -->
        <van-button v-if="tournament.started_match_count === 0" plain type="primary" block round
                    :loading="submitting" :disabled="submitting" style="margin-top:10px"
                    @click="doReschedule">重排赛程</van-button>
        <!-- 一次性把全部还没裁判的场次分完（房主/管理员/超管，或本赛事在场选手）。
             入口在上面的 action-block 里（普通选手也要能看到），这里不再重复 -->
        <van-button type="danger" block round :loading="submitting" :disabled="submitting" style="margin-top:10px" @click="doEndTournament">提前结束赛事</van-button>
      </div>

      <div class="nav-block" v-if="tournament.status !== 'open'">
        <van-grid :column-num="2" clickable :border="false">
          <van-grid-item icon="clock-o" text="对阵表" @click="$router.push(`/tournament/${tournament.id}/schedule`)" />
          <van-grid-item icon="chart-trending-o" text="积分榜" @click="$router.push(`/tournament/${tournament.id}/rankings`)" />
        </van-grid>
      </div>

      <div class="creator-block" v-if="canManage && tournament.status === 'open'">
        <!-- 报名中才给改：改名称/地点/时间/人数/计分制/总场次（最大人数不能低于已报名人数）。
             顶栏那个编辑图标是同一个入口，这里再给一个带文字的更显眼 -->
        <van-button plain type="primary" block round :loading="submitting" :disabled="submitting" @click="openEdit" style="margin-bottom:10px">编辑赛事信息</van-button>
        <van-button type="danger" block round :loading="submitting" :disabled="submitting || tournament.registered_count < 4" @click="doStart">
          开始比赛<template v-if="tournament.registered_count < 4">（还需 {{ 4 - tournament.registered_count }} 人）</template>
        </van-button>
      </div>

    <van-popup v-model:show="showPlayerStats" round position="bottom" class="stats-popup vh-sheet vh-65" lock-scroll>
       <div class="popup-content vh-sheet-body" @touchmove.stop>
          <div class="popup-player-head">
            <van-image lazy-load round width="56" height="56" :src="playerDetail.avatar || defaultAvatar" />
            <h3>{{ playerDetail.username }}</h3>
          </div>

          <!-- 参赛排名趋势：点「参赛次数」切到这个视图（同一个弹窗内切换，
               不套第二层 popup —— 手机上两层弹窗的滚动/遮罩很容易出问题） -->
          <template v-if="statsView === 'history'">
            <div class="history-bar">
              <span class="history-back" @click="statsView = 'detail'">‹ 返回战绩</span>
            </div>
            <van-loading v-if="historyLoading" class="sheet-loading" />
            <div v-else-if="historyFailed" class="history-failed" @click="loadHistory()">
              加载失败，点这里重试
            </div>
            <RankHistoryChart v-else :items="historyItems" />
          </template>

          <template v-else>
            <van-cell-group inset v-if="playerStats.total_matches > 0">
              <van-cell title="总场次" :value="String(playerStats.total_matches)" />
              <van-cell title="胜场" :value="String(playerStats.total_wins)" />
              <van-cell title="负场" :value="String(playerStats.total_matches - playerStats.total_wins)" />
              <van-cell title="胜率" :value="`${playerStats.win_rate}%`">
                <template #label>双打胜率，按参与场次统计</template>
              </van-cell>
              <!-- 点了看「历史每一场的名次 / 该场人数」折线图 -->
              <van-cell
                title="参赛次数" :value="String(playerStats.tournaments_played)"
                :is-link="playerStats.tournaments_played > 0"
                :clickable="playerStats.tournaments_played > 0"
                @click="openHistory"
              >
                <template v-if="playerStats.tournaments_played > 0" #label>点击看排名趋势</template>
              </van-cell>
            </van-cell-group>
            <van-empty v-else :description="statsFailed ? '战绩加载失败，请重试' : '暂无比赛记录'" />
          </template>
       </div>
      </van-popup>

      <!-- 取消报名 / 赛中退赛记录：两者都是标记失效、不删记录，所以谁退出过查得到 -->
      <van-popup v-model:show="showCancellations" round position="bottom" class="vh-sheet vh-50" lock-scroll>
        <div class="picker-toolbar">
          <span @click="showCancellations = false">关闭</span>
          <span class="picker-title">取消报名 / 退赛记录（{{ cancellations.length }}）</span>
        </div>
        <div class="vh-sheet-body cancel-body">
          <div v-for="c in cancellations" :key="c.user_id" class="cancel-row">
            <van-image lazy-load round width="32" height="32" :src="c.avatar || defaultAvatar" />
            <div class="cancel-main">
              <div class="cancel-line">
                <span class="cancel-name">{{ c.username }}</span>
                <!-- 区分两种离场方式：报名阶段取消 vs 开赛后退出（后者一般已经打过比赛） -->
                <span class="cancel-kind" :class="{ withdraw: c.kind === 'withdraw' }">
                  {{ c.kind === 'withdraw' ? '退赛' : '取消' }}
                </span>
              </div>
              <div class="cancel-sub">
                <span class="cancel-time">{{ c.cancelled_at ? formatTime(c.cancelled_at) : '时间未知' }}</span>
                <!-- 谁操作的：本人自取消不写；房主/管理员代操作要写清楚，
                     否则当事人打开一看会以为自己退的 -->
                <span v-if="cancelByText(c)" class="cancel-by">{{ cancelByText(c) }}</span>
              </div>
            </div>
          </div>
          <van-empty v-if="cancellationsFailed" description="加载失败，请重试" />
          <van-empty v-else-if="cancellations.length === 0" description="暂无取消 / 退赛记录" />
        </div>
      </van-popup>

      </div>

    </template>
      </div>
    </van-pull-refresh>
    </div>
  </div>
      <!-- 场次重选弹窗 -->
      <van-popup v-model:show="showMatchPicker" position="bottom" round class="vh-sheet vh-45">
        <div class="picker-toolbar">
          <span @click="showMatchPicker = false">取消</span>
          <span class="picker-title">当前报名 {{ tournament.registered_count }} 人，请选择总场次</span>
        </div>
        <!-- 弹层外壳固定，只有这一层滚动（.vh-sheet-body） -->
        <div class="vh-sheet-body">
        <van-cell-group inset style="margin-top:10px">
          <van-cell
            v-for="opt in matchOptions" :key="opt.total"
            :title="`${opt.total} 场`" :label="`每人 ${opt.per_person} 场`"
            @click="selectMatchStart(opt.total)" :class="{ active: matchTotal === opt.total }"
          />
        </van-cell-group>
        </div>
      </van-popup>

      <!-- 追加比赛：可选档位由服务端算（保证每人新增场次相同），前端只负责展示 -->
      <van-popup v-model:show="showAddMatches" position="bottom" round class="vh-sheet vh-45">
        <div class="picker-toolbar">
          <span @click="showAddMatches = false">取消</span>
          <span class="picker-title">当前 {{ addOptions.players }} 人在场，请选择追加场次</span>
        </div>
        <div class="vh-sheet-body">
        <van-cell-group inset style="margin-top:10px">
          <van-cell
            v-for="opt in addOptions.options" :key="opt.added"
            :title="`追加 ${opt.added} 场`"
            :label="`每人再打 ${opt.per_person_added} 场，共 ${opt.total} 场`"
            @click="doAddMatches(opt.added)"
          />
        </van-cell-group>
        <p class="add-hint">
          为保证每人场次相同，追加场次只能是 {{ addOptions.step }} 的倍数。
          新比赛接在最后一个轮次之后，已经打过的比赛不受影响。
        </p>
        </div>
      </van-popup>

    <van-popup v-model:show="showTransferPicker" round position="bottom" class="vh-sheet vh-50" lock-scroll>
      <div class="popup-content vh-sheet-body" @touchmove.stop>
        <h3>选择新房主</h3>
        <div class="popup-grid">
          <div
            v-for="r in otherActivePlayers"
            :key="r.id"
            class="transfer-player"
            :class="{ selected: selectedNewCreator === r.user_id }"
            @click="selectedNewCreator = r.user_id"
          >
            <van-image lazy-load round width="40" height="40" :src="r.avatar || defaultAvatar" />
            <span>{{ r.username }}</span>
          </div>
        </div>
        <van-empty v-if="!canTransfer" image-size="60" description="暂无其他报名者可接手" />
        <div style="padding: 12px 16px;">
          <van-button type="primary" block round :disabled="!selectedNewCreator" @click="doTransferAndWithdraw">确认转让并退出</van-button>
        </div>
      </div>
    </van-popup>

    <!-- 结束赛事：顺手填「使用球数」（可留空，结束后在费用结算卡片补填） -->
    <van-popup v-model:show="showEndSheet" position="bottom" round class="vh-sheet vh-45">
      <div class="picker-toolbar">
        <span @click="showEndSheet = false">取消</span>
        <span class="picker-title">结束赛事</span>
      </div>
      <div class="vh-sheet-body">
        <p class="settle-hint">提前结束赛事？结束后无法恢复。</p>
        <van-cell-group inset>
          <van-field v-model="endBallCount" label="使用球数" type="digit" placeholder="可留空，结束后再填">
            <template #extra><span class="settle-unit">个</span></template>
          </van-field>
        </van-cell-group>
        <p class="settle-hint">
          填写后立即按「场地 {{ defaultCourtCount }} 片 × {{ fmtYuan(tournament?.court_price_cents ?? DEFAULT_COURT_PRICE_CENTS) }}/片/小时 × {{ formatDurationLabel(slotMinutes) }}
          + 球数 × {{ fmtYuan(tournament?.ball_price_cents ?? DEFAULT_BALL_PRICE_CENTS) }}」均摊并通知参与人；
          留空则结束后在详情页「费用结算」里填写。
        </p>
        <div class="settle-actions">
          <van-button type="danger" block round :loading="submitting" :disabled="submitting" @click="confirmEndTournament">确认结束</van-button>
        </div>
      </div>
    </van-popup>

    <!-- 费用结算填写 / 修改（结束后，房主 / 管理员 / 超管） -->
    <van-popup v-model:show="showSettlementSheet" position="bottom" round class="vh-sheet vh-65" lock-scroll>
      <div class="picker-toolbar">
        <span @click="showSettlementSheet = false">取消</span>
        <span class="picker-title">费用结算</span>
      </div>
      <div class="vh-sheet-body">
        <van-cell-group inset style="margin-top:10px">
          <van-field v-model="settleForm.court_count" label="场地数" type="digit" placeholder="1">
            <template #extra><span class="settle-unit">片</span></template>
          </van-field>
          <van-field v-model="settleForm.court_price" label="场地单价" type="number" placeholder="40">
            <template #extra><span class="settle-unit">元/片/1小时</span></template>
          </van-field>
          <van-field v-model="settleForm.ball_count" label="使用球数" type="digit" placeholder="0">
            <template #extra><span class="settle-unit">个</span></template>
          </van-field>
          <van-field v-model="settleForm.ball_price" label="球单价" type="number" placeholder="5">
            <template #extra><span class="settle-unit">元/个</span></template>
          </van-field>
        </van-cell-group>
        <div class="extra-fee-block">
          <div class="extra-fee-head">
            <span>额外费用（可选）</span>
            <span class="extra-add" @click="addExtraFee">+ 添加一项</span>
          </div>
          <div v-for="(f, idx) in settleForm.extra_fees" :key="f.key" class="extra-fee-row">
            <input v-model="f.name" class="extra-name" type="text" maxlength="30" placeholder="项目，如 额外球费" />
            <input v-model="f.amount" class="extra-amount" type="number" inputmode="decimal" min="0" step="0.01" placeholder="金额" />
            <span class="extra-unit">元</span>
            <van-icon name="cross" class="extra-del" @click="removeExtraFee(idx)" />
          </div>
          <p v-if="!settleForm.extra_fees.length" class="extra-empty">
            不同价位的球或其他支出可以在这里加一项：比如 5 个球里有 1 个是 8 元的，
            球数填 4、球单价填 5，再添加「额外球费」8 元。
          </p>
        </div>
        <div class="settle-preview" v-if="settlePreview">
          共 <b>{{ fmtYuan(settlePreview.totalCents) }}</b>（场地 {{ fmtYuan(settlePreview.courtFeeCents) }} + 球 {{ fmtYuan(settlePreview.ballFeeCents) }}<template v-if="settlePreview.extraFeeCents > 0"> + 额外 {{ fmtYuan(settlePreview.extraFeeCents) }}</template>），
          {{ rosterCount }} 人平摊，{{ settlePreviewApprox ? '人均约' : '人均' }} <b>{{ fmtYuan(settlePreview.perPersonCents) }}</b>
        </div>
        <p class="settle-hint">
          参与人数 = 开赛名单（含赛中退赛），共 {{ rosterCount }} 人；房主不参赛不摊。
          额外费用同样计入总额平摊；人均向下取整到分，除不尽时合计可能略少于总额。
          本场时长 {{ formatDurationLabel(slotMinutes) }}，场地费按「片数 × 单价/小时 × 时长」自动计算。
        </p>
        <div class="settle-actions">
          <van-button type="primary" block round :loading="submitting" :disabled="submitting" @click="submitSettlement">确认结算</van-button>
        </div>
      </div>
    </van-popup>

    <!-- 房主/管理员点报名者的头像：看战绩，或把 TA 移出名单
         （报名中 = 代取消报名；进行中 = 代退赛，未开打的轮次会重排） -->
    <van-action-sheet
      v-model:show="showPlayerActions"
      :title="playerActionTarget?.username"
      :actions="playerActions"
      cancel-text="取消"
      close-on-click-action
      @select="onPlayerActionSelect"
    />

    <!-- 报名海报预览（遮罩组件与积分榜分享图共用） -->
    <ShareImageOverlay
      v-if="posterUrl"
      :url="posterUrl"
      :file="posterFile"
      :file-name="POSTER_FILE"
      :share-title="tournament?.title || '羽毛球局'"
      :tip="posterTip"
      :notice="posterNotice"
      @close="closePoster"
    />

    <!-- 费用结算分享图（含场地费/球费/总额/人均的计算过程 + 每人应付） -->
    <ShareImageOverlay
      v-if="settlementShareUrl"
      :url="settlementShareUrl"
      :file="settlementShareFile"
      :file-name="SETTLEMENT_CARD_FILE"
      :share-title="settlementShareTitle"
      @close="closeSettlementShare"
    />

</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import api from '@/api/client'
import { useWebSocket } from '@/composables/useWebSocket'
import { useResumeRefresh } from '@/composables/useResumeRefresh'
import { useGoBack } from '@/composables/useGoBack'
import { copyText } from '@/utils/clipboard'
import { renderSignupPoster, POSTER_FILE } from '@/utils/poster'
import { renderSettlementCard, SETTLEMENT_CARD_FILE } from '@/utils/settlementCard'
import ShareImageOverlay from '@/components/ShareImageOverlay.vue'
import RankHistoryChart from '@/components/RankHistoryChart.vue'
import AppHero from '@/components/AppHero.vue'
import { detectIsIOS, isWeChatUA } from '@/utils/shareEnv'
import { showToast, showConfirmDialog, showLoadingToast, showFailToast } from 'vant'
import { useCostNotify } from '@/composables/useCostNotify'
import {
  DEFAULT_COURT_PRICE_CENTS, DEFAULT_BALL_PRICE_CENTS,
  calcSettlementPreview, fmtYuan, slotMinutesOf, yuanToCents, formatDurationLabel,
} from '@/utils/settlement'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const { goBack } = useGoBack()
const tid = Number(route.params.id)
const { lastMessage } = useWebSocket(tid)
// 自己刚提交结算的那次广播不弹顶部通知（页面已 toast + 卡片已刷新）
let ownSettleAt = 0
// 收到「费用已结算 / 已更新」广播时给参与人弹顶部通知（非参与人不弹）
useCostNotify(tid, lastMessage, { shouldNotify: () => Date.now() - ownSettleAt > 5000 })

const refreshing = ref(false)
const tournament = ref<any>(null)
// 写操作进行中：防止连点导致重复提交与矛盾提示
// （例如连点「立即报名」会先后弹出「报名成功」和「已报名」两条 toast）
const submitting = ref(false)
// 赛事不存在/加载失败：原先只有 loading 分支，404 会永远转圈
const loadFailed = ref(false)
const registrations = ref<any[]>([])
// 报名列表拉取失败（与「暂无报名」区分开）
const regsFailed = ref(false)
const showPlayerStats = ref(false)
const showMatchPicker = ref(false)
const showTransferPicker = ref(false)
// 除自己外没有其他报名者：房主此时无法「转让后退出」（弹窗里没有候选），
// 需要走「直接退出 + 赛事自动结束」这条路（后端在剩余人数不足 4 人时会自动结束）。
// 已禁用的账号不能当新房主（他登录不进来，赛事会没人能推进流程），从候选里排除。
const otherActivePlayers = computed(() =>
  (registrations.value || []).filter(r =>
    r.user_id !== auth.user?.id && r.is_active !== false && r.user_is_active !== false)
)
const canTransfer = computed(() => otherActivePlayers.value.length > 0)
const selectedNewCreator = ref(0)
const matchOptions = ref<{ total: number; per_person: number }[]>([])
const matchTotal = ref(0)
// 这次开赛是否走混双（在「开始比赛」那一步由 chooseMixedDoubles 定下来）：
// 人数未满时先弹混双选择、再弹场次选择，所以状态要跨这两步保留
const mixedForStart = ref(false)
// 追加比赛：可选项由服务端算（约束是「每人新增场次相同」，见后端 extra-match-options）
const showAddMatches = ref(false)
const addOptions = ref<{
  players: number
  step: number
  current_total: number
  options: { added: number; per_person_added: number; total: number }[]
}>({ players: 0, step: 0, current_total: 0, options: [] })
const playerDetail = ref<any>({})
const playerStats = ref<any>({})
const statsFailed = ref(false)
const defaultAvatar = 'https://img.yzcdn.cn/vant/cat.jpeg'

// --- 定时开放报名倒计时（以服务端时间校准客户端时钟偏差）---
let clockOffset = 0
let countdownTimer: ReturnType<typeof setInterval> | null = null
const nowTick = ref(Date.now())
const remainingMs = computed(() => {
  const openAt = tournament.value?.registration_open_at
  if (!openAt) return 0
  return Math.max(0, new Date(openAt).getTime() - clockOffset - nowTick.value)
})
const openLocked = computed(() => remainingMs.value > 0)
// 报名人数已满时禁用「立即报名」：仅靠后端返回 400 会让用户点了才知道
const regFull = computed(() => {
  const t = tournament.value
  if (!t) return false
  return (t.registered_count ?? 0) >= (t.max_participants ?? 0)
})
const countdownText = computed(() => {
  if (!openLocked.value) return ''
  const s = Math.floor(remainingMs.value / 1000)
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return d > 0 ? `${d}天 ${pad(h)}:${pad(m)}:${pad(sec)}` : `${pad(h)}:${pad(m)}:${pad(sec)}`
})
function syncServerClock(serverNow?: string) {
  if (serverNow) clockOffset = new Date(serverNow).getTime() - Date.now()
}
function startCountdown() {
  stopCountdown()
  countdownTimer = setInterval(() => { nowTick.value = Date.now() }, 1000)
}
function stopCountdown() {
  if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null }
}
function onVisibilityChange() {
  // 从后台切回时立即刷新，避免浏览器节流定时器导致按钮延迟放开
  if (!document.hidden) nowTick.value = Date.now()
}

const isCreator = computed(() => auth.user?.id === tournament.value?.creator_id)
// 开赛 / 提前结束赛事：创建者、管理员或超级管理员（兜底，房主临时不在也能推进流程）
const canManage = computed(() => isCreator.value || auth.user?.role === 'admin' || auth.user?.role === 'superadmin')
const canDelete = computed(() => {
  if (!auth.user || !tournament.value) return false
  // 与后端 assert_can_delete 同一套规则：
  // 超级管理员可删任意状态的赛事（建错的局/脏数据总得有人收尾）；
  // 创建者与管理员只限报名中的 —— 已开赛/已结束的赛事会连轮次、比赛、战绩一起级联删除
  if (auth.user.role === 'superadmin') return true
  if (tournament.value.status !== 'open') return false
  return auth.user.role === 'admin' || auth.user.id === tournament.value.creator_id
})
const statusType = computed(() => tournament.value?.status === 'open' ? 'primary' : tournament.value?.status === 'ongoing' ? 'success' : 'default')
// 编辑赛事：与后端 assert_can_edit 同一套规则 —— 房主/管理员/超管，且只限报名中。
// 已开赛/已结束一律只读（赛程已按当时人数排好，改人数不会让赛程跟着变；
// 要调赛程只有「追加比赛 / 重排赛程」这两个入口）
const canEdit = computed(() => canManage.value && tournament.value?.status === 'open')
// 一次性分配裁判：进行中 + 还有场次缺裁判 + （管理者 或 本赛事在场选手）。
// `is_on_site` 由后端按「未退赛 + 账号未禁用」算好（与裁判候选人池同一口径），
// 前端不用自己去猜报名/战绩哪张表为准
const canAssignAllReferees = computed(() => {
  const t = tournament.value
  if (!t || t.status !== 'ongoing') return false
  if ((t.pending_referee_count ?? 0) <= 0) return false
  return canManage.value || !!t.is_on_site
})

/* ---------------- 费用结算 ---------------- */
// 结算快照随赛事详情一起返回（未结算为 null）
const settlement = computed<any>(() => tournament.value?.settlement || null)
// 人均向下取整后合计可能与总额差几分钱：页面显示「人均约」而不是精确等于
const settlementPerApprox = computed(() => {
  const s = settlement.value
  return !!s && Number(s.total_cents) !== Number(s.per_person_cents) * Number(s.participant_count)
})
// 我在结算里的应付金额（不在开赛名单里 → null，不显示「你应付」）
const mySettlementAmount = computed<number | null>(() => {
  const s = settlement.value
  const uid = auth.user?.id
  if (!s || !uid) return null
  const mine = (s.participants || []).find((p: any) => p.user_id === uid)
  return mine ? mine.amount_cents : null
})
// 本场时长（分钟，按一片场地的时间段算；场地费按每小时单价 × 时长自动计算）
const slotMinutes = computed(() => slotMinutesOf(tournament.value?.courts || []))
// 默认片数 = 赛事登记的场地数（没登记场地行按 1 片）
const defaultCourtCount = computed(() => (tournament.value?.courts?.length || 0) || 1)
// 开赛名单人数（含赛中退赛）—— 结算平摊的口径
const rosterCount = computed(() => Number(tournament.value?.roster_count || 0))
const showEndSheet = ref(false)
const endBallCount = ref('')
const showSettlementSheet = ref(false)
interface ExtraFeeDraft {
  key: number
  name: string
  amount: string
}
let extraFeeKey = 0
function makeExtraFeeDraft(name = '', amount = ''): ExtraFeeDraft {
  extraFeeKey += 1
  return { key: extraFeeKey, name, amount }
}
const settleForm = reactive({
  court_count: '1',
  court_price: '40',
  ball_count: '',
  ball_price: '5',
  extra_fees: [] as ExtraFeeDraft[],
})
const MAX_EXTRA_FEES = 20
function addExtraFee() {
  if (settleForm.extra_fees.length >= MAX_EXTRA_FEES) {
    showToast(`额外费用最多添加 ${MAX_EXTRA_FEES} 项`)
    return
  }
  settleForm.extra_fees.push(makeExtraFeeDraft())
}
function removeExtraFee(index: number) {
  settleForm.extra_fees.splice(index, 1)
}
/** 预览用：把当前额外费用草稿里合法的正数金额加起来（空行忽略） */
const settleExtraFeeCents = computed(() => {
  let sum = 0
  for (const f of settleForm.extra_fees) {
    const raw = String(f.amount ?? '').trim()
    if (!raw) continue
    const n = Number(raw)
    if (Number.isFinite(n) && n > 0) sum += Math.round(n * 100)
  }
  return sum
})
/** 提交前校验并整理额外费用；有不合法的行就提示并返回 null */
function collectExtraFees(): { name: string; amount_cents: number }[] | null {
  if (settleForm.extra_fees.length > MAX_EXTRA_FEES) {
    showToast(`额外费用最多添加 ${MAX_EXTRA_FEES} 项`)
    return null
  }
  const items: { name: string; amount_cents: number }[] = []
  for (const f of settleForm.extra_fees) {
    const name = String(f.name ?? '').trim()
    const raw = String(f.amount ?? '').trim()
    if (!name && !raw) continue
    if (!name) {
      showToast('请填写额外费用的项目名称')
      return null
    }
    if (!raw) {
      showToast(`请填写「${name}」的金额`)
      return null
    }
    const n = Number(raw)
    if (!Number.isFinite(n) || n <= 0) {
      showToast(`「${name}」的金额请填写大于 0 的数字`)
      return null
    }
    const cents = Math.round(n * 100)
    if (cents > 10_000_000) {
      showToast(`「${name}」的金额不能超过 ¥100000`)
      return null
    }
    items.push({ name, amount_cents: cents })
  }
  return items
}
// 弹窗里的实时预览（与后端同一套口径，见 utils/settlement.ts；权威结果以服务端为准）。
// 球数没填时不给预览 —— 不然会拿「0 个球」算出一个看似已确定的人均，容易误读
const settlePreview = computed(() => {
  const n = rosterCount.value
  if (n <= 0) return null
  const ballRaw = String(settleForm.ball_count ?? '').trim()
  if (!/^\d+$/.test(ballRaw)) return null
  const courtCount = Math.max(1, parseInt(String(settleForm.court_count), 10) || 0)
  const ballCount = parseInt(ballRaw, 10)
  return calcSettlementPreview({
    courtCount,
    courtPriceCents: yuanToCents(settleForm.court_price, DEFAULT_COURT_PRICE_CENTS),
    slotMinutes: slotMinutes.value,
    ballCount,
    ballPriceCents: yuanToCents(settleForm.ball_price, DEFAULT_BALL_PRICE_CENTS),
    extraFeeCents: settleExtraFeeCents.value,
    participantCount: n,
  })
})
const settlePreviewApprox = computed(() => {
  const p = settlePreview.value
  return !!p && p.totalCents !== p.perPersonCents * rosterCount.value
})
function openSettlementForm() {
  const t = tournament.value
  const s = t?.settlement
  settleForm.court_count = String(s?.court_count ?? defaultCourtCount.value)
  settleForm.court_price = String(
    (s?.court_price_cents ?? t?.court_price_cents ?? DEFAULT_COURT_PRICE_CENTS) / 100
  )
  settleForm.ball_count = s ? String(s.ball_count) : ''
  settleForm.ball_price = String(
    (s?.ball_price_cents ?? t?.ball_price_cents ?? DEFAULT_BALL_PRICE_CENTS) / 100
  )
  settleForm.extra_fees = (s?.extra_fees || []).map((f: any) => makeExtraFeeDraft(
    String(f?.name ?? ''),
    String((Number(f?.amount_cents) || 0) / 100),
  ))
  showSettlementSheet.value = true
}
async function submitSettlement() {
  const courtRaw = String(settleForm.court_count ?? '').trim()
  const ballRaw = String(settleForm.ball_count ?? '').trim()
  if (!/^\d+$/.test(courtRaw) || Number(courtRaw) < 1) {
    showToast('场地数请填至少 1 片')
    return
  }
  if (!/^\d+$/.test(ballRaw)) {
    showToast('请填写使用球数（没有用球填 0）')
    return
  }
  if (Number(courtRaw) > 10) {
    showToast('场地数最多 10 片')
    return
  }
  if (Number(ballRaw) > 9999) {
    showToast('使用球数最多 9999 个')
    return
  }
  const extraFees = collectExtraFees()
  if (!extraFees) return
  await withSubmitting(async () => {
    await api.post(`/tournaments/${route.params.id}/settlement`, {
      court_count: Number(courtRaw),
      court_price_cents: yuanToCents(settleForm.court_price, DEFAULT_COURT_PRICE_CENTS),
      ball_count: Number(ballRaw),
      ball_price_cents: yuanToCents(settleForm.ball_price, DEFAULT_BALL_PRICE_CENTS),
      extra_fees: extraFees,
    })
    ownSettleAt = Date.now()
    showSettlementSheet.value = false
    showToast(settlement.value ? '费用已更新' : '费用已结算')
    await fetchDetail()
  })
}

/* ---------------- 费用结算分享图 ---------------- */
const settlementShareUrl = ref('')
const settlementShareFile = ref<File | null>(null)
const settlementShareTitle = computed(() => {
  const t = tournament.value?.title
  return t ? `${t} · 费用结算` : '费用结算'
})

function closeSettlementShare() {
  if (settlementShareUrl.value) URL.revokeObjectURL(settlementShareUrl.value)
  settlementShareUrl.value = ''
  settlementShareFile.value = null
}

async function openSettlementShare() {
  const t = tournament.value
  const s = settlement.value
  if (!t || !s) return
  const toast = showLoadingToast({ message: '正在生成图片…', forbidClick: true, duration: 0 })
  try {
    const card = await renderSettlementCard({
      title: t.title || '羽毛球局',
      courtCount: s.court_count,
      courtPriceCents: s.court_price_cents,
      slotMinutes: s.slot_minutes,
      ballCount: s.ball_count,
      ballPriceCents: s.ball_price_cents,
      courtFeeCents: s.court_fee_cents,
      ballFeeCents: s.ball_fee_cents,
      extraFees: (s.extra_fees || []).map((f: any) => ({
        name: f.name,
        amountCents: f.amount_cents,
      })),
      totalCents: s.total_cents,
      perPersonCents: s.per_person_cents,
      hostAmountCents: s.host_amount_cents,
      participantCount: s.participant_count,
      hostUserId: t.creator_id,
      participants: (s.participants || []).map((p: any) => ({
        ...p,
        is_me: p.user_id === auth.user?.id,
      })),
    })
    closeSettlementShare()   // 释放上一张的 object URL
    settlementShareUrl.value = card.url
    settlementShareFile.value = new File([card.blob], SETTLEMENT_CARD_FILE, { type: 'image/png' })
  } catch {
    showFailToast('生成图片失败，请重试')
  } finally {
    toast.close()
  }
}

function openEdit() {
  router.push(`/tournament/${tid}/edit`)
}
/** 总场次：开赛前 total_matches 为空（由后端在开赛时按人数自动算），此时如实说明 */
const totalMatchesText = computed(() => {
  const n = tournament.value?.total_matches
  return n ? `共 ${n} 场` : '开赛时自动计算'
})
/**
 * 「边打边排」赛事：多场地才有这个模式，单场地永远按完整赛程跑。
 * 只信 schedule_mode 是不够的 —— 历史数据一旦被误标（迁移回填踩过），
 * 单场地赛事上会多出一行"打完一场自动排下一场"，与实际行为不符。
 */
const isCourtFirst = computed(() => {
  const t = tournament.value as any
  return t?.schedule_mode === 'court_first' && (t?.courts?.length || 0) >= 2
})

const WEEKDAYS2 = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
function fmtDateTime(start: string, end: string) {
  if (!start || !end) return ''
  const d = new Date(start)
  const y = d.getFullYear()
  const m = d.getMonth() + 1
  const day = d.getDate()
  const w = WEEKDAYS2[d.getDay()]
  return `${y}年${m}月${day}日(${w}) ${start.slice(11, 16)}~${end.slice(11, 16)}`
}
function formatTime(d: string) { if (!d) return ''; return d.replace('T', ' ').slice(5, 16) }

/** 「取消/退赛记录」里"谁操作的"：本人自取消不显示；房主/管理员代操作要写明。
 *  字段来自后端 registrations.cancelled_by_id（与审计 detail.by 同一份语义）。 */
function cancelByText(c: any) {
  if (!c || !c.cancelled_by || c.cancelled_by === 'self') return ''
  const who = c.cancelled_by_username || '他人'
  if (c.cancelled_by === 'host') return `由房主 ${who} 代`
  if (c.cancelled_by === 'admin') return `由管理员 ${who} 代`
  return `由 ${who} 代`
}

async function viewPlayer(r: any) {
  playerDetail.value = r
  showPlayerStats.value = true
  statsFailed.value = false
  playerStats.value = {}
  // 每次重新打开都回到「战绩」页，并且丢掉上一个人的趋势数据 ——
  // 否则点开乙会先看到甲的名次折线（比空图更糟：看着像乙的战绩）
  statsView.value = 'detail'
  historyItems.value = []
  historyLoaded.value = false
  historyLoading.value = false
  historyFailed.value = false
  try {
    const res = await api.get(`/auth/stats/${r.user_id}`)
    // 请求期间用户又点了别人的头像：这份响应已经过期，丢掉。
    // 不丢的话，甲的"参赛次数 12"会显示在乙的名字下面。
    if (playerDetail.value.user_id !== r.user_id) return
    playerStats.value = res.data
  } catch {
    // 不能把「拉取失败」显示成「暂无比赛记录」——那是两回事
    if (playerDetail.value.user_id !== r.user_id) return
    statsFailed.value = true
  }
}

/* ---------------- 参赛排名趋势（点「参赛次数」） ----------------
 * 后端按「他打过的每一场赛事」各给一个点（名次 + 该场在赛人数），
 * 折线图纵轴是相对位置（第1名在顶），点位换算在 utils/rankHistory.ts。
 * 数据第一次点才拉，同一个人本次弹窗内复用；失败可点重试。
 */
const statsView = ref<'detail' | 'history'>('detail')
const historyItems = ref<any[]>([])
const historyLoaded = ref(false)
const historyLoading = ref(false)
const historyFailed = ref(false)

async function loadHistory(force = false) {
  if (historyLoaded.value && !force) return
  const uid = playerDetail.value.user_id
  if (!uid) return
  historyLoading.value = !historyItems.value.length
  historyFailed.value = false
  try {
    const res = await api.get(`/auth/stats/${uid}/history`,
      { skipLoading: true } as any)
    // 请求期间用户又点开了别人：这份是上一个人的数据，必须丢掉。
    // 否则 historyLoaded 会被置 true —— 再点开新的人时 loadHistory 直接 return，
    // 新人的弹窗里就画着上一个人的折线（最坏的一类 bug：数据看着对，人不对）。
    if (playerDetail.value.user_id !== uid) return
    historyItems.value = res.data?.items || []
    historyLoaded.value = true
  } catch {
    if (playerDetail.value.user_id !== uid) return
    // 已有旧数据时不要切成失败态：旧图比"错误提示"有用
    if (!historyItems.value.length) historyFailed.value = true
  } finally {
    // 同上：只由"当前这个人"的请求收尾，别把新请求的 loading 灭掉
    if (playerDetail.value.user_id === uid) historyLoading.value = false
  }
}

function openHistory() {
  if (!(playerStats.value.tournaments_played > 0)) return
  statsView.value = 'history'
  loadHistory()
}

// ---- 房主/管理员把某人移出名单（报名中 = 代取消报名；进行中 = 代退赛）----
// 后端同一套权限：赛事创建者、管理员、超级管理员；且只有「报名中/进行中」有这条路
// （已结束的赛事谁也不能改）。
const showPlayerActions = ref(false)
const playerActionTarget = ref<any>(null)

/** 这一行能不能被"移出"：自己的行不给（自己走「取消报名 / 退出比赛」），
 *  房主自己也不给（后端同样拦：他被移掉只会让页面上的"房主"徽标凭空消失）。 */
function canRemovePlayer(r: any) {
  const st = tournament.value?.status
  if (!canManage.value || (st !== 'open' && st !== 'ongoing')) return false
  if (!r || r.user_id === auth.user?.id) return false
  if (r.user_id === tournament.value?.creator_id) return false
  return true
}

const playerActions = computed(() => {
  const open = tournament.value?.status === 'open'
  return [
    { name: '查看战绩' },
    { name: open ? '移出报名名单' : '移出比赛（退赛）', color: '#ee0a24' },
  ]
})

function onPlayerChip(r: any) {
  if (!canRemovePlayer(r)) { viewPlayer(r); return }
  playerActionTarget.value = r
  showPlayerActions.value = true
}

async function onPlayerActionSelect(action: any) {
  const target = playerActionTarget.value
  if (!target) return
  if (action.name === '查看战绩') { viewPlayer(target); return }
  await removePlayer(target)
}

async function removePlayer(r: any) {
  const open = tournament.value?.status === 'open'
  const iAmCreator = auth.user?.id === tournament.value?.creator_id
  const asWhom = iAmCreator ? '你是房主' : '你是管理员'
  try {
    await showConfirmDialog({
      title: open ? '移出报名名单' : '移出比赛',
      message: open
        ? `${asWhom}，把 ${r.username} 从报名名单移出？他会收到站内提醒，记录保留在「取消/退赛」里。`
        : `${asWhom}，把 ${r.username} 移出比赛？未开打的场次会按剩余人数重排（已开打的轮次不动）。`,
    })
  } catch { return }
  await withSubmitting(async () => {
    const url = open
      ? `/tournaments/${route.params.id}/cancel-registration/${r.user_id}`
      : `/tournaments/${route.params.id}/withdraw/${r.user_id}`
    const res = await api.post(url)
    showToast({ message: res.data?.message || '已移出', duration: 2600 })
    await refreshBoth()
  })
}

async function fetchDetail(skipLoading = false) {
  try {
    const res = await api.get(`/tournaments/${route.params.id}`, { skipLoading } as any)
    tournament.value = res.data
    syncServerClock(res.data.server_now)
    loadFailed.value = false
  } catch (e: any) {
    // 赛事被删除或直链失效时，原先页面会永远停在 loading 转圈；
    // 这里给出明确的失败态（含返回入口）
    if (!tournament.value) loadFailed.value = true
    throw e
  }
}
async function fetchRegistrations(skipLoading = false) {
  try {
    const res = await api.get(`/tournaments/${route.params.id}/registrations`, { skipLoading } as any)
    registrations.value = res.data
    regsFailed.value = false
  } catch (e) {
    // 不能把「拉取失败」显示成「暂无报名」：那是两回事（与战绩处同一标准）
    if (registrations.value.length === 0) regsFailed.value = true
    throw e
  }
}

/* ---------------- 报名链接分享 / 取消报名记录 ---------------- */
const showCancellations = ref(false)
const cancellations = ref<any[]>([])
const cancellationsFailed = ref(false)

/** 组装要发出去的链接：带上自己的邀请码与来源标记（没有邀请码就只带标记）。
 *
 *  - 来源标记统一改成 from=copy：这条链接是从「复制链接」发出去的，若原来是从海报
 *    扫码进来的（地址里是 from=poster），这里要覆盖掉，否则访问日志会把它算成海报带来的。
 *  - 为什么要带邀请码：报名页/对阵表都要登录，而站点是邀请注册制，新球友拿到不带
 *    邀请码的链接会卡在空白的注册表单前。地址栏里通常是没有 invite 的（只有从海报
 *    二维码进来才会带），所以这里补上；已经有就原样返回（多半是别人的码，不去覆盖）。
 */
function shareableLink(): { link: string; attached: boolean } {
  const url = new URL(location.href)
  url.searchParams.set('from', 'copy')
  const code = auth.user?.invite_code
  if (url.searchParams.has('invite') || !code) return { link: url.toString(), attached: false }
  url.searchParams.set('invite', code)
  return { link: url.toString(), attached: true }
}

/** 复制当前页面链接（赛事详情就是报名页），发给球友 */
async function copyTournamentLink() {
  const { link, attached } = shareableLink()
  const ok = await copyText(link)
  if (!ok) {
    showToast('复制失败，请长按地址栏复制')
    return
  }
  // 文案按状态走：进行中/已结束已经没有「报名」这回事了
  const s = tournament.value?.status
  const action = s === 'finished' ? '看战绩' : s === 'ongoing' ? '看赛程' : '报名'
  showToast(attached
    ? `链接已复制（已带上你的邀请码），发给球友${action}`
    : `链接已复制，发给球友${action}`)
}

/* ---------------- 报名海报（发到微信群） ----------------
 * 群里发一张写清「时间 / 地点 / 还剩几个名额」的图，比甩一个"点开先跳登录"的链接
 * 有用得多——报名页要登录，而群里的人多半还没注册。
 * 二维码由后端出图，里面带了当前用户的邀请码：新球友扫码后会被路由守卫带到登录页
 * 并自动预填邀请码（见 router/index.ts），注册完再回到本页。
 */
const posterUrl = ref('')
const posterFile = ref<File | null>(null)
const isWeChat = isWeChatUA(navigator.userAgent)
// iPhone/iPad 的保存/分享路径与安卓完全不同（见 components/ShareImageOverlay.vue）
const isIOS = detectIsIOS(navigator.userAgent, navigator.platform, navigator.maxTouchPoints)

/** 发起人取房主昵称；报名列表还没加载出来时拿不到，海报就整行不画 */
const hostName = computed(() => {
  const cid = tournament.value?.creator_id
  if (!cid) return null
  return registrations.value.find(r => r.user_id === cid)?.username || null
})
/** 报名中（说服球友报名）与进行中（把赛程/积分榜发出去）都值得分享 */
const canSharePoster = computed(() => {
  const s = tournament.value?.status
  return s === 'open' || s === 'ongoing'
})
/** 已开赛（进行中/已结束）：海报的二维码指向对阵表，文案也该跟着变。
    「已结束」目前没有海报入口，但这里一并处理，免得将来放开入口时文案是错的 */
const isStarted = computed(() => {
  const s = tournament.value?.status
  return s === 'ongoing' || s === 'finished'
})
const posterStatusText = computed(() => {
  const t = tournament.value
  if (!t) return ''
  if (t.status === 'ongoing') return '进行中'
  if (t.status === 'finished') return '已结束'
  if (openLocked.value) return '报名即将开放'
  return regFull.value ? '报名已满' : '报名中'
})
/** 开赛后「还剩几个名额」已无意义，那一行换成实际参赛人数 */
const posterQuotaLabel = computed(() => (isStarted.value ? '人数' : '名额'))
const posterQuotaText = computed(() => {
  const t = tournament.value
  if (!t) return ''
  if (isStarted.value) return `${t.registered_count} 人参赛`
  const left = Math.max(0, (t.max_participants ?? 0) - (t.registered_count ?? 0))
  const base = `${t.registered_count}/${t.max_participants} 人`
  return left > 0 ? `${base}（还剩 ${left} 个）` : base
})
const posterQrTitle = computed(() => (isStarted.value ? '扫码看赛程' : '扫码报名'))
/**
 * 场地名：多场地赛事要全部列出来（"1号场、2号场"）。
 * 只显示第一个会让人以为这局只开一片场地 —— 而"两片场地同时开打"和"一片场地"。
 * 场上同时在打几场、每个人几场，完全是两回事。
 */
function courtNamesOf(t: any): string {
  const names = (t?.courts || []).map((c: any) => c?.name).filter(Boolean)
  return names.join('、')
}
const courtNames = computed(() => courtNamesOf(tournament.value))
const posterPlaceText = computed(() => {
  const t = tournament.value
  if (!t) return ''
  const court = courtNamesOf(t)
  return [t.location || '地点待定', court ? `场地号${court}` : ''].filter(Boolean).join(' ')
})
// 邀请码只有管理员能生成（见 auth.generate_invite），普通成员的海报里就没有邀请码：
// 这种情况下必须说清楚，否则新球友扫码后卡在注册表单前，发海报的人只会以为功能坏了
const hasInviteCode = computed(() => !!auth.user?.invite_code)
// 邀请码只对「拉新报名」有意义，进行中的海报不必再提这件事。
// 它跟「怎么保存/分享」无关，所以走 notice（单独一行），不去顶掉遮罩里那套
// 「iOS 要选存储图像」「微信内为什么不能一键分享」的提示语
const posterNotice = computed(() =>
  tournament.value?.status === 'open' && !hasInviteCode.value
    ? '本场报名页需要登录：你还没有邀请码（仅管理员可生成），新球友请先向管理员索取'
    : ''
)
const posterTip = computed(() => {
  // iOS 不覆盖：遮罩里有专门的 iOS 文案（安卓的「保存图片」在 iPhone 上只会落进
  // 「文件」App，长按菜单也不叫「保存」），这里插一句反而把 iOS 用户引错
  if (isIOS || !isWeChat) return undefined
  return isStarted.value
    ? '长按图片保存，回到微信群发给球友；球友扫码可直接看对阵表'
    : '长按图片保存，回到微信群发给球友；球友扫码即可报名'
})

async function openPoster() {
  const t = tournament.value
  if (!t) return
  const toast = showLoadingToast({ message: '正在生成海报…', forbidClick: true, duration: 0 })
  // 二维码是二进制响应：用 blob 取回来再转成 blob: URL 交给 canvas。
  // 跨域图片会让 canvas 变 tainted、toBlob 直接抛 SecurityError，blob: 不会。
  let qrObjectUrl = ''
  try {
    const res = await api.get(`/tournaments/${t.id}/poster-qr`, {
      responseType: 'blob', skipLoading: true,
    } as any)
    qrObjectUrl = URL.createObjectURL(res.data as Blob)
    const poster = await renderSignupPoster({
      title: t.title,
      statusText: posterStatusText.value,
      timeText: fmtDateTime(t.start_date, t.end_date),
      placeText: posterPlaceText.value,
      quotaLabel: posterQuotaLabel.value,
      quotaText: posterQuotaText.value,
      qrTitle: posterQrTitle.value,
      hostName: hostName.value,
      qrSrc: qrObjectUrl,
    })
    closePoster()   // 释放上一张
    posterUrl.value = poster.url
    posterFile.value = new File([poster.blob], POSTER_FILE, { type: 'image/png' })
  } catch {
    showFailToast('生成海报失败，请重试')
  } finally {
    toast.close()
    // 二维码已经画进 canvas（像素已落定），这个对象 URL 可以立刻释放
    if (qrObjectUrl) URL.revokeObjectURL(qrObjectUrl)
  }
}

function closePoster() {
  if (posterUrl.value) URL.revokeObjectURL(posterUrl.value)
  posterUrl.value = ''
  posterFile.value = null
}

async function fetchCancellations() {
  try {
    const res = await api.get(`/tournaments/${route.params.id}/cancellations`, { skipLoading: true } as any)
    cancellations.value = res.data || []
    cancellationsFailed.value = false
  } catch (e) {
    cancellationsFailed.value = true
    throw e
  }
}

/** 懒加载：只有点了才请求，平时不额外打接口（入口也只在有取消记录时才出现） */
async function openCancellations() {
  showCancellations.value = true
  try {
    await fetchCancellations()
  } catch {
    // 失败态由 cancellationsFailed 呈现，这里不再弹 toast（避免和空态重复提示）
  }
}
/** 写操作统一包一层：进行中忽略重复点击，结束后必定复位 */
async function withSubmitting(fn: () => Promise<void>) {
  if (submitting.value) return
  submitting.value = true
  try {
    await fn()
  } catch {
    // 错误提示交给 axios 拦截器
  } finally {
    submitting.value = false
  }
}

// 刚刚主动刷新过的时间戳：写操作成功后会自己拉一次，紧接着服务端广播又会触发
// 「静默刷新」，白跑两个请求。用这个时间窗把紧随其后的广播刷新合并掉。
let lastRefreshAt = 0
const BROADCAST_REFRESH_SKIP_MS = 1200
async function refreshBoth(skipLoading = false) {
  lastRefreshAt = Date.now()
  await Promise.all([fetchDetail(skipLoading), fetchRegistrations(skipLoading)])
}
function refreshBothIfNotJustRefreshed() {
  if (Date.now() - lastRefreshAt < BROADCAST_REFRESH_SKIP_MS) return
  Promise.all([fetchDetail(true), fetchRegistrations(true)]).catch(() => {})
}

async function doRegister() {
  await withSubmitting(async () => {
    await api.post(`/tournaments/${route.params.id}/register`)
    showToast('报名成功')
    await refreshBoth()
  })
}
async function doCancelRegister() {
  await withSubmitting(async () => {
    await api.post(`/tournaments/${route.params.id}/cancel-register`)
    showToast('已取消报名')
    await refreshBoth()
  })
}

async function doWithdraw() {
  await withSubmitting(async () => {
    const iAmCreator = auth.user?.id === tournament.value?.creator_id
    if (iAmCreator && canTransfer.value) {
      // 有可转让对象：先选新房主再退出
      showTransferPicker.value = true
      return
    }
    if (iAmCreator) {
      // 自己是唯一报名者：没有新房主可选，只能直接退出。
      // 退出后剩余人数不足 4 人，服务端会自动结束赛事。
      try {
        await showConfirmDialog({
          title: '确认退出',
          message: '你是唯一报名者，退出后赛事将自动结束，确定退出？',
        })
      } catch { return }
    } else {
      // 已开打的轮次不会被重排（会连带丢掉正在进行的比分），只重排一场没打的；
      // 剩下的场次够不够再排一档、有没有悬空场次要房主处理，都由服务端在返回里说清楚
      try {
        await showConfirmDialog({
          title: '确认退出',
          message: '退出后：还没开打的场次会按剩余人数重新排，已经开打的轮次保持不变。确定退出？',
        })
      } catch { return }
    }
    const res = await api.post(`/tournaments/${route.params.id}/withdraw/${auth.user!.id}`)
    showToast({ message: res.data?.message || '已退出比赛', duration: 3000 })
    await refreshBoth()
  })
}

async function doTransferAndWithdraw() {
  if (!selectedNewCreator.value) return
  await withSubmitting(async () => {
    try {
      const target = registrations.value.find(r => r.user_id === selectedNewCreator.value)
      await showConfirmDialog({
        title: '转让房主并退出',
        message: `退出后房主将转让给 ${target?.username || '所选用户'}，确定退出？`,
      })
    } catch { return }
    const res = await api.post(`/tournaments/${route.params.id}/withdraw/${auth.user!.id}`, { new_creator_id: selectedNewCreator.value })
    showToast({ message: res.data?.message || '已退出比赛', duration: 3000 })
    showTransferPicker.value = false
    await refreshBoth()
  })
}
async function fetchMatchOptionsForStart() {
  const n = tournament.value?.registered_count || 0
  if (n < 4) return
  try {
    // 场地数一并传：总场次上限按场地数分档（1 片 30 / 2 片 60 / 3 片 100）
    const courts = Math.max(1, tournament.value?.courts?.length || 0)
    const res = await api.get(`/tournaments/match-options/${n}?courts=${courts}`)
    matchOptions.value = res.data.options || []
  } catch {}
}

function selectMatchStart(total: number) {
  matchTotal.value = total
  showMatchPicker.value = false
  doStartWithTotal()
}

/* ---------------- 赛中追加比赛（开场次排少了 / 还有时间） ----------------
 * 只让用户从服务端给的档位里选：追加数必须是「每人新增场次相同」的倍数，
 * 前端自己算人数容易和后端校验口径对不上（界面能选、点了报错）。
 */
async function openAddMatches() {
  try {
    const res = await api.get(`/tournaments/${route.params.id}/extra-match-options`)
    addOptions.value = res.data
  } catch {
    return   // 失败提示交给拦截器
  }
  if (!addOptions.value.options?.length) {
    // 两种原因分开说，别让人以为是网络问题
    showToast(addOptions.value.players < 4
      ? '在场选手不足 4 人，无法再排比赛'
      : `总场次已达上限（现在 ${addOptions.value.current_total} 场）`)
    return
  }
  showAddMatches.value = true
}

async function doAddMatches(added: number) {
  showAddMatches.value = false
  await withSubmitting(async () => {
    const res = await api.post(`/tournaments/${route.params.id}/add-matches`, { matches: added })
    const actual = Number(res.data?.added ?? added)
    // 服务端排不出请求的场次时会按步长往上试，实际追加数要如实告知
    showToast(actual === added ? `已追加 ${actual} 场比赛` : `所选场次排不出，已追加 ${actual} 场`)
    await fetchDetail()
  })
}

/** 重排赛程：**只在一场都没开打时可用**（入口本身也按这个条件显示）。
 *  把当前这份赛程整批换掉（房主/管理员/超管，后端同一套判据）；服务端每次都会洗牌，
 *  所以连点两次会得到不同的赛程。换完后**在场选手和房主都会收到站内消息**
 *  （原对阵与场次编号作废），原来认领这些场次裁判的人还会被取消并需要重新认领。 */
async function doReschedule() {
  try {
    await showConfirmDialog({
      title: '重排赛程',
      message: '会把当前这份还没开打的赛程整批换掉（每人场次不变）。'
        + '在场选手都会收到站内消息（旧场次编号作废），已经认领这些场次的裁判也会被取消并收到通知。',
      confirmButtonText: '重排',
      cancelButtonText: '取消',
    })
  } catch {
    return   // 取消
  }
  await withSubmitting(async () => {
    const res = await api.post(`/tournaments/${route.params.id}/reschedule`)
    const replaced = Number(res.data?.replaced_matches ?? 0)
    const refs = Number(res.data?.released_referees ?? 0)
    showToast(`已重排 ${replaced} 场${refs > 0 ? `，${refs} 位裁判需重新认领` : ''}`)
    await fetchDetail()
  })
}

/** 一次性分配裁判：把**全部**还没打完、还没裁判的场次一次分完。
 *  房主/管理员/超管、以及本赛事在场选手都可点（后端 can_assign 同一套判据）；
 *  分完后 pending_referee_count 归零，这个入口和对阵表里的「分配裁判」按钮都会自动消失。 */
async function doAssignReferees() {
  const n = tournament.value?.pending_referee_count || 0
  try {
    await showConfirmDialog({
      title: '一次性分配裁判',
      message: `给全部 ${n} 场还没裁判的比赛分配场下人员？会优先分给执裁次数最少的人（并列随机），`
        + '被分配到的人会收到站内消息。',
      confirmButtonText: '分配',
      cancelButtonText: '取消',
    })
  } catch {
    return   // 取消
  }
  await withSubmitting(async () => {
    const res = await api.post(`/tournaments/${route.params.id}/auto-assign-referees`, { scope: 'all' })
    const assigned = res.data?.assigned?.length ?? 0
    const skipped = res.data?.skipped?.length ?? 0
    if (assigned === 0) showToast(res.data?.message || '没有需要分配的场次')
    else if (skipped > 0) showToast(`已分配 ${assigned} 场；${skipped} 场没有可用的场下人员`)
    else showToast(`已分配 ${assigned} 场裁判`)
    await fetchDetail()
  })
}

/** 开赛时问一句「要不要开混双」，返回值就是这次开赛用的 mixed_doubles。

 *  只有服务端说"现在可以开"（mixed_doubles_available：男女人数相等 + 每人都设置了性别 +
 *  男女各≥2）才弹这个框；条件不满足就**完全不弹**，直接按普通双打开赛（= 改动前的行为）。
 *  两条出路都是明确的按钮（确认=混双 / 取消=普通双打），点了遮罩不会关掉弹窗，
 *  免得"手滑点外面"被当成选了普通双打却毫无自觉。
 */
async function chooseMixedDoubles() {
  if (!tournament.value?.mixed_doubles_available) return false
  const men = tournament.value?.male_count ?? 0
  const women = tournament.value?.female_count ?? 0
  try {
    await showConfirmDialog({
      title: '开启混双模式？',
      message: `当前报名 ${men} 男 ${women} 女，人数相等，可以开混双：每对搭档必须一男一女，`
        + '对手也一男一女。不开就是普通双打（不分性别）。',
      confirmButtonText: '开启混双',
      cancelButtonText: '普通双打',
      closeOnClickOverlay: false,
    })
    return true
  } catch {
    return false
  }
}

async function doStartWithTotal() {
  await withSubmitting(async () => {
    const res = await api.post(`/tournaments/${route.params.id}/start`, {
      total_matches: Number(matchTotal.value),
      mixed_doubles: mixedForStart.value,
    })
    const actual = res.data?.total_matches ?? res.data?.matches
    // 服务端在个别组合下排不出请求的场次（贪婪排程的边界），会退到可行的最小场次，
    // 此时要告知用户实际场次，避免与自己的选择不符却毫无提示
    if (actual != null && Number(actual) !== Number(matchTotal.value)) {
      showToast(`所选场次无法排出，已按 ${actual} 场开赛`)
    } else {
      showToast('比赛已开始')
    }
    await fetchDetail()
  })
}

async function doStart() {
  const count = tournament.value?.registered_count || 0
  const max = tournament.value?.max_participants || 0
  // 先问混双（条件不满足时这一步直接返回 false，什么都不弹）
  mixedForStart.value = await chooseMixedDoubles()
  if (count < max) {
    // 人数未满：让创建者先选总场次（服务端只对显式传入的场次做校验）
    await fetchMatchOptionsForStart()
    if (matchOptions.value.length === 0) {
      showToast('暂无可选的场次，请确认人数')
      return
    }
    showMatchPicker.value = true
    return
  }
  await withSubmitting(async () => {
    const res = await api.post(`/tournaments/${route.params.id}/start`, {
      mixed_doubles: mixedForStart.value,
    })
    const actual = res.data?.total_matches ?? res.data?.matches
    if (actual != null && Number(actual) !== Number(tournament.value?.total_matches ?? actual)) {
      showToast(`所选场次无法排出，已按 ${actual} 场开赛`)
    } else {
      showToast('比赛已开始')
    }
    await fetchDetail()
  })
}
async function doDelete() {
  await withSubmitting(async () => {
    // 已开赛/已结束的赛事连轮次、比赛、战绩一起删（只有超管能走到这一支），
    // 代价比删一个报名中的局大得多，确认文案要说清
    const notOpen = tournament.value && tournament.value.status !== 'open'
    const message = notOpen
      ? '该赛事已开赛或已结束，删除会连同全部轮次、比赛与战绩一起永久删除，确定要删除？'
      : '删除后不可恢复，确定要删除？'
    try { await showConfirmDialog({ title: '确认删除', message }) } catch { return }
    await api.delete(`/tournaments/${route.params.id}`)
    showToast('已删除')
    router.replace('/')
  })
}

// 提前结束：先弹底部面板（顺手填「使用球数」，可留空；结束后在费用结算卡片补填）
function doEndTournament() {
  endBallCount.value = ''
  showEndSheet.value = true
}
async function confirmEndTournament() {
  const raw = String(endBallCount.value ?? '').trim()
  if (raw !== '' && !/^\d+$/.test(raw)) {
    showToast('球数请填非负整数')
    return
  }
  if (raw !== '' && Number(raw) > 9999) {
    showToast('使用球数最多 9999 个')
    return
  }
  await withSubmitting(async () => {
    // 留空 = 只结束不结算（自动收尾路径同样如此），之后在详情页补填
    const body = raw === '' ? {} : { ball_count: Number(raw) }
    const res = await api.post(`/tournaments/${route.params.id}/end-tournament`, body)
    if (res.data?.settled) ownSettleAt = Date.now()
    showEndSheet.value = false
    showToast(res.data?.settled ? '赛事已结束，费用已结算' : '赛事已结束')
    await fetchDetail()
  })
}

async function onRefresh() {
  try {
    await refreshBoth(true)
  } catch {
    // 失败时保持现有内容，交给拦截器提示
  } finally {
    // 幂等重启：即使首屏加载失败导致定时器没建起来，下拉刷新也能救回来
    startCountdown()
    refreshing.value = false
  }
}

// 后台静默刷新：只在「影响本页」的广播上触发。
// 不能无条件刷新——每记一分都会广播 match_updated，那会让每场记分都空拉两个接口。
// 另外用时间窗合并「写操作成功后自己拉的那一次」紧随其后的广播刷新：
// 例如创建者点开始比赛，POST 成功后自己拉一次，广播到达又拉一次，白跑两个请求。
watch(lastMessage, (msg) => {
  const t = msg?.type
  // schedule_updated：赛中追加了比赛（总场次变了，本页要跟着刷）
  // tournament_updated：有人改了赛事信息（名称/地点/时间/人数）—— 报名或开赛前很常见
  if (t === 'registration_updated' || t === 'tournament_started'
      || t === 'tournament_finished' || t === 'schedule_updated'
      || t === 'tournament_updated' || t === 'cost_settled') {
    refreshBothIfNotJustRefreshed()
  }
  // 取消记录弹层开着时跟着刷新：别人刚取消，这边列表要立刻变
  if (t === 'registration_updated' && showCancellations.value) {
    fetchCancellations().catch(() => {})
  }
})

// 锁屏/切后台回到前台时补一次刷新：本页虽订阅了 WebSocket，
// 但连接被冻结后既收不到 close 也不会立刻恢复（存活判定在 30s 心跳上做，
// 最坏要一个多心跳周期），期间赛事可能已被别人开始/结束，页面却还是旧状态。
useResumeRefresh(async () => {
  await Promise.all([fetchDetail(true), fetchRegistrations(true)])
})

onMounted(async () => {
  // 定时器与监听必须建在 await 之前：
  // 如果首次加载失败（网络抖动、5xx、超时），await 会抛出，
  // 后面的 startCountdown() 就永远不执行 —— 倒计时冻结在初始值、
  // openLocked 恒为 true，「立即报名」会永久禁用，只能刷新浏览器才恢复。
  startCountdown()
  document.addEventListener('visibilitychange', onVisibilityChange)
  try {
    await Promise.all([auth.fetchMe(), fetchDetail(), fetchRegistrations()])
  } catch {
    // 拦截器已弹错误提示；下拉刷新可恢复
  }
})
onUnmounted(() => {
  stopCountdown()
  document.removeEventListener('visibilitychange', onVisibilityChange)
  // 海报的 object URL 不释放会一直占着内存（与积分榜分享图同一处理）
  closePoster()
  closeSettlementShare()
})
</script>

<style scoped>
.detail-page { display: flex; flex-direction: column; background: #f4f9ff; }
.detail-scroll { flex: 1; overflow-y: auto; }
.pull-fill { min-height: 100%; }
.pull-inner { padding-bottom: 60px; background: #f4f9ff; }
.stats-popup { overflow: hidden !important; }
.loading { display: flex; justify-content: center; margin-top: 100px; }
.load-failed {
  display: flex; flex-direction: column; align-items: center; gap: 6px;
  padding: 100px 24px 0; color: #969799; font-size: 14px; text-align: center;
}
.load-failed p { margin: 0; }
.load-failed-sub { font-size: 12px; color: #c8c9cc; margin-bottom: 8px !important; }
/* ---- 赛事信息白卡（渐变下面） ---- */
.info-card {
  margin: 0 12px 12px; padding: 15px; background: #fff; border-radius: 18px;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
.info-desc { color: #5b626d; font-size: 12.5px; margin-bottom: 12px; line-height: 1.55; }
.info-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 11px 12px; }
.ig-item { display: flex; align-items: center; gap: 5px; font-size: 13px; color: #5b626d; min-width: 0; }
.ig-item .van-icon { font-size: 13px; flex-shrink: 0; color: #8a94a6; }
.ig-item span { overflow: hidden; text-overflow: ellipsis; }
.info-grid .ig-item:first-child { grid-column: 1 / -1; }

/* ---- 头图内排版 ---- */

.detail-nav { display: flex; align-items: center; justify-content: space-between; padding-top: 2px; }
/* 头图之后的内容统一上提一截并给大圆角，和首页/积分榜同一个接缝处理 */
.nav-back {
  background: none; border: 0; padding: 0; cursor: pointer;
  font-size: 13px; color: #fff; font-family: inherit;
}
.nav-title { font-size: 16px; font-weight: 700; letter-spacing: .3px; text-shadow: 0 1px 3px rgba(8, 44, 96, .26); }
.detail-title { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-top: 16px; }
.d-name {
  font-size: 22px; font-weight: 800; letter-spacing: -.5px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.d-st {
  flex-shrink: 0; font-size: 10.5px; font-weight: 800; letter-spacing: .2px;
  padding: 3px 9px; border-radius: 8px;
  background: rgba(255, 255, 255, .22); border: 1px solid rgba(255, 255, 255, .35); color: #fff;
}
.d-st.s-finished { background: rgba(255, 255, 255, .16); }
.hero-line span { min-width: 0; }
.detail-desc {
  margin: 12px 12px 0; padding: 10px 12px; font-size: 12.5px; color: #5b626d;
  background: rgba(255, 255, 255, .8); border-radius: 12px; line-height: 1.55;
}
.reg-countdown { text-align: center; color: #ff976a; font-size: 14px; margin-bottom: 10px; font-variant-numeric: tabular-nums; }
.info-head h2 { font-size: 18px; font-weight: 700; }
.info-desc { color: #666; font-size: 13px; margin-bottom: 12px; }
.info-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px 12px; }
.ig-item { display: flex; align-items: center; gap: 4px; font-size: 12px; color: #888; }
.ig-item .van-icon { font-size: 13px; flex-shrink: 0; }
.action-block { padding: 10px 12px; }
.player-section {
  margin: 0 12px 12px; padding: 15px; background: #fff; border-radius: 18px;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
.player-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.ph-title { font-size: 15px; font-weight: 600; }
.ph-actions { display: flex; align-items: center; gap: 12px; }
.ph-action { display: inline-flex; align-items: center; gap: 2px; font-size: 12px; color: #1989fa; }
.player-grid { display: flex; flex-wrap: wrap; gap: 8px; }
.player-chip { display: flex; flex-direction: column; align-items: center; gap: 3px; width: 70px; cursor: pointer; }
.player-name { font-size: 12px; color: #666; text-align: center; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 64px; }
.avatar-badge-sm { position: relative; display: inline-block; }
/* inline-block 的头像下方会留出基线间隙（实测 4px），外层盒子因此比头像高 4px：
   角标锚的是上边（top 负值）**不受影响**，收益是头像与下方昵称之间不再多这段空隙。
   块级化即可消除，且不动行高（避免影响容器内其它文字） */
.avatar-badge-sm :deep(.van-image) { display: block; }
.host-badge {
  position: absolute; top: -2px; left: -2px;
  font-size: 8px; color: #fff; background: #e74c3c;
  padding: 0 3px; border-radius: 6px; line-height: 14px; white-space: nowrap;
}
.player-time { font-size: 10px; color: #bbb; }
.player-chip.more { justify-content: center; font-size: 13px; color: #999; cursor: default; }
.empty-hint { font-size: 13px; color: #ccc; text-align: center; padding: 10px 0; }
/* 追加比赛弹层里的说明：说清为什么只能按倍数追加，以及不会动已有比赛 */
.add-hint { margin: 12px 16px; font-size: 12px; color: #969799; line-height: 1.6; }
/* 对阵表 / 积分榜两个入口：做成一张左右分栏的白卡（与首页卡片同一套圆角与阴影） */
.nav-block {
  margin: 0 12px 12px; border-radius: 18px; overflow: hidden;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
.nav-block :deep(.van-grid) { border-radius: 16px; overflow: hidden; }
.nav-block :deep(.van-grid-item__content) { padding: 16px 8px; background: #fff; }
.nav-block :deep(.van-grid-item__content::after) { border-color: #f1f5fb; }
.nav-block :deep(.van-grid-item__icon) { color: #1677e0; font-size: 24px; }
.nav-block :deep(.van-grid-item__text) { color: #46505f; font-weight: 600; margin-top: 6px; }
/* 导航栏右侧可能同时有「分享海报」和「删除」两个图标，拉开间距免得点错 */
.nav-right { display: inline-flex; align-items: center; gap: 14px; }
.creator-block { padding: 10px 12px; }
/* ---- 费用结算卡片 ---- */
.settle-card {
  margin: 0 12px 12px; padding: 15px; background: #fff; border-radius: 18px;
  box-shadow: 0 4px 14px rgba(17, 45, 90, .07);
}
.settle-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.settle-title { font-size: 15px; font-weight: 600; color: #2b3444; }
.settle-head-actions { display: inline-flex; align-items: center; gap: 12px; }
.settle-share { color: #1989fa; padding: 2px; cursor: pointer; }
.settle-edit { font-size: 13px; color: #1989fa; cursor: pointer; padding: 2px 0 2px 8px; }
.settle-total { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 10px; margin-bottom: 10px; }
.settle-amount { font-size: 24px; font-weight: 800; color: #e5602c; font-variant-numeric: tabular-nums; }
.settle-per { font-size: 12.5px; color: #78849a; }
.settle-lines { border-top: 1px dashed #eef2f7; padding-top: 8px; margin-bottom: 8px; }
.settle-line { display: flex; justify-content: space-between; gap: 10px; font-size: 12.5px; color: #5b626d; line-height: 1.9; }
.settle-mine {
  display: flex; align-items: baseline; gap: 6px; font-size: 14px; color: #2b3444;
  padding: 8px 10px; margin-bottom: 8px; border-radius: 10px; background: #fff7ef;
}
.settle-mine b { font-size: 18px; color: #e5602c; font-variant-numeric: tabular-nums; }
.settle-people { display: flex; flex-wrap: wrap; gap: 6px; }
.settle-person {
  font-size: 11.5px; color: #5b626d; background: #f2f5f9; border-radius: 10px;
  padding: 2px 8px; font-variant-numeric: tabular-nums;
}
.settle-person.me { color: #fff; background: #4a7ab0; }
.settle-empty { font-size: 13px; color: #969799; margin: 0 0 10px; }
.settle-hint { margin: 12px 16px; font-size: 12px; color: #969799; line-height: 1.6; }
.settle-unit { font-size: 12px; color: #9aa4b2; }
.extra-fee-block { margin: 10px 16px 0; padding: 10px 12px; border-radius: 12px; background: #f7f8fa; }
.extra-fee-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 6px; font-size: 13px; color: #5b626d; }
.extra-add { color: #1989fa; font-weight: 600; cursor: pointer; padding: 2px 0 2px 8px; }
.extra-fee-row { display: flex; align-items: center; gap: 6px; padding: 4px 0; }
.extra-fee-row input {
  min-width: 0; height: 32px; padding: 0 8px; border: 0; outline: 0; border-radius: 8px;
  background: #fff; color: #2b3444; font-family: inherit; font-size: 13px;
}
.extra-name { flex: 1; }
.extra-amount { width: 76px; text-align: right; font-variant-numeric: tabular-nums; }
.extra-unit { flex-shrink: 0; font-size: 12px; color: #9aa4b2; }
.extra-del { flex-shrink: 0; padding: 4px; color: #c8c9cc; font-size: 16px; cursor: pointer; }
.extra-empty { margin: 4px 0 0; font-size: 12px; color: #969799; line-height: 1.6; }
.settle-preview {
  margin: 12px 16px 0; padding: 10px 12px; border-radius: 12px; background: #f4f9ff;
  font-size: 13px; color: #46505f; line-height: 1.6;
}
.settle-preview b { color: #e5602c; font-variant-numeric: tabular-nums; }
.settle-actions { padding: 8px 16px 16px; }
/* 滚动交给 .vh-sheet-body（main.css）：外壳 flex 列固定，内部只滚一次 */
.popup-content { padding: 20px; }
.popup-content h3 { margin-bottom: 14px; font-size: 16px; }
.popup-grid { display: flex; flex-wrap: wrap; gap: 10px; }
.popup-player { display: flex; flex-direction: column; align-items: center; gap: 4px; width: 68px; cursor: pointer; }
.popup-player span { font-size: 12px; color: #666; }
.popup-time { font-size: 10px !important; color: #bbb !important; }
.popup-player-head { display: flex; flex-direction: column; align-items: center; margin-bottom: 16px; }
/* 取消报名记录弹层 */
.cancel-body { padding: 4px 16px 16px; }
.cancel-row { display: flex; align-items: center; gap: 10px; padding: 10px 0; border-bottom: 1px solid #f5f5f5; }
.cancel-row:last-child { border-bottom: none; }
.cancel-main { flex: 1; min-width: 0; }
.cancel-line { display: flex; align-items: center; gap: 8px; }
.cancel-sub { display: flex; align-items: center; gap: 8px; margin-top: 2px; }
/* 代操作（房主/管理员把人移出）用告警色标出来：当事人得知道不是自己退的 */
.cancel-by { font-size: 11px; color: #ed6a0c; }
.cancel-name { flex: 1; font-size: 14px; color: #333; }
.cancel-kind {
  font-size: 11px; padding: 1px 6px; border-radius: 8px;
  color: #969799; background: #f2f3f5;
}
.cancel-kind.withdraw { color: #ed6a0c; background: #fff7e8; }
.cancel-time { font-size: 12px; color: #999; }
.transfer-player {
  display: flex; flex-direction: column; align-items: center; gap: 4px;
  width: 68px; cursor: pointer; padding: 6px; border-radius: 8px;
}
.transfer-player.selected { background: #e8f4ff; }
.transfer-player span { font-size: 12px; color: #666; }
.popup-player-head h3 { margin-top: 8px; }

/* 参赛排名趋势：返回条 + 加载/失败态 */
.history-bar { display: flex; align-items: center; padding: 0 2px 10px; }
.history-back { font-size: 13px; color: #1989fa; cursor: pointer; padding: 2px 0; }
.history-failed { padding: 40px 0; text-align: center; color: #969799; font-size: 13px; }
.sheet-loading { display: flex; justify-content: center; padding: 40px 0; }

.picker-toolbar { display: flex; align-items: center; justify-content: space-between; padding: 12px 16px; font-size: 15px; }
.picker-title { font-weight: 600; }
.van-cell.active { background: #e8f4ff; }
</style>
