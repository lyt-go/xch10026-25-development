<template>
  <section class="wf-panel" data-testid="supplement-workflow">
    <header class="wf-head">
      <div>
        <h4>原补查单 · 材料交回与地层续办</h4>
        <p class="wf-sub">现场交回实际样品 → 接件人核对已收/未收 → 地层审核员从原单登记待验/已验；台账审核页接件通知已断开。</p>
      </div>
      <div class="wf-head-actions">
        <span class="wf-channel" :class="channelOk ? 'off' : 'on'">
          台账审核页接件通知：{{ channelOk ? '已断开' : '通道状态未知' }}
        </span>
        <button class="btn" type="button" data-testid="wf-refresh" :disabled="loading" @click="reload">
          {{ loading ? '刷新中…' : '刷新交接状态' }}
        </button>
      </div>
    </header>

    <div v-if="!fixedTarget" class="wf-select-row">
      <label>
        选择原补查单/施工单：
        <select v-model="selectedId" data-testid="wf-order-select" @change="onSelectChange">
          <option v-for="o in orders" :key="o.id" :value="o.id">
            {{ o['单号'] }}｜{{ o['钻孔编号'] }} {{ o['待补层段'] }}｜{{ o.status }}
          </option>
        </select>
      </label>
      <span class="wf-hint">从地层台账进入时，也可在下方地层详情中打开对应原单。</span>
    </div>

    <p v-if="error" class="wf-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="wf-notice" :class="notice.ok ? 'ok' : 'bad'" data-testid="wf-message">
      {{ notice.text }}
    </p>

    <div v-if="!view && !loading" class="wf-empty">暂无关联的补查单。可先在剖面图页发起层段补采申请。</div>

    <template v-if="view">
      <!-- 单据概要 -->
      <div class="wf-summary">
        <div class="wf-sum-item"><label>补查/施工单号</label><strong data-testid="wf-order-no">{{ view.order_no }}</strong></div>
        <div class="wf-sum-item"><label>关联补采回执</label><span data-testid="wf-receipt-no">{{ view.receipt_no || '—' }}</span></div>
        <div class="wf-sum-item"><label>剖面 / 钻孔</label><span>{{ view.profile_no }} / {{ view.borehole }}</span></div>
        <div class="wf-sum-item"><label>待补层段</label><span>{{ view.interval }}</span></div>
        <div class="wf-sum-item">
          <label>缺项原因类型</label>
          <span class="wf-badge" :class="view.reason_category === 'never_sampled' ? 'amber' : 'blue'">
            {{ view.reason_label }}
          </span>
        </div>
        <div class="wf-sum-item">
          <label>单据状态</label><span class="wf-badge" :class="statusClass(view.status)">{{ view.status }}</span>
        </div>
        <div class="wf-sum-item">
          <label>实际交接状态</label>
          <span class="wf-badge" :class="handoverClass(view.handover_status)" data-testid="wf-handover">
            {{ view.handover?.状态 }}（已到 {{ view.handover?.received_count }}/应到 {{ view.handover?.expected_count }}）
          </span>
        </div>
        <div class="wf-sum-item"><label>领单 / 接件 / 审核</label>
          <span>{{ view.leader || '—' }} / {{ view.receiver || '—' }} / {{ view.reviewer || '—' }}</span>
        </div>
      </div>
      <p class="wf-reason">{{ view.reason_label }}原因：{{ reasonText }}</p>

      <div class="wf-actions-row">
        <button v-if="canPickup" class="btn" type="button" data-testid="wf-pickup"
                :disabled="busy === 'pickup'" @click="doPickup">
          {{ busy === 'pickup' ? '处理中…' : '现场领单（只领单）' }}
        </button>
        <button v-if="canRereport" class="btn accent" type="button" data-testid="wf-rereport"
                :disabled="busy === 'rereport'" @click="doRereport">
          {{ busy === 'rereport' ? '处理中…' : '撤回层段补报' }}
        </button>
        <button v-if="canIndependentReview" class="btn primary" type="button" data-testid="wf-independent-review"
                :disabled="busy === 'review'" @click="doIndependentReview">
          {{ busy === 'review' ? '复核中…' : '独立复核通过新分层' }}
        </button>
        <span v-if="view.new_stratum" class="wf-hint">
          新核定层段：{{ view.new_stratum.code }}（{{ view.new_stratum.status }}）
        </span>
      </div>

      <!-- 已收 / 未收样品清单 -->
      <h5 class="wf-block-title">原单样品清单（已收到 / 尚未收到）</h5>
      <div class="wf-table-scroll">
        <table class="data-table wf-table" data-testid="wf-materials-table">
          <thead>
            <tr>
              <th>计划样品号</th><th>采样区间</th><th>类型</th><th>交接状态</th>
              <th>实际样品号 / 区间</th><th>接件核对</th><th>审核验样</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="req in view.expected" :key="req.req_id" :data-testid="`wf-req-${req.req_id}`">
              <td>{{ req['计划样品号'] }}</td>
              <td>{{ req['采样区间'] }}</td>
              <td>{{ req['样品类型'] }}</td>
              <td>
                <span v-if="req.received" class="wf-badge green">已收到</span>
                <span v-else class="wf-badge red">尚未收到</span>
              </td>
              <td>
                <template v-if="req.actual_sample">
                  {{ req.actual_sample.sample_no }}<br />
                  <small>{{ req.actual_sample.interval }}（交回单 {{ req.actual_sample.return_no }}）</small>
                </template>
                <span v-else class="wf-muted">—</span>
              </td>
              <td>
                <span v-if="req.actual_sample?.check" class="wf-badge"
                      :class="req.actual_sample.check.accepted ? 'green' : 'red'">
                  {{ req.actual_sample.check.accepted ? '核对通过' : '核对退回' }}
                </span>
                <span v-else class="wf-muted">待核对</span>
              </td>
              <td>
                <span v-if="req.actual_sample?.inspection" class="wf-badge"
                      :class="req.actual_sample.inspection.result === '已验' ? 'green' : 'amber'">
                  {{ req.actual_sample.inspection.result }}
                </span>
                <span v-else class="wf-muted">未登记</span>
              </td>
            </tr>
            <tr v-for="(s, idx) in view.extra" :key="`extra-${idx}`">
              <td class="wf-muted">计划外</td>
              <td>{{ s.interval }}</td>
              <td>{{ s.sample_type || '—' }}</td>
              <td><span class="wf-badge blue">实际交回</span></td>
              <td>{{ s.sample_no }}</td>
              <td>
                <span v-if="s.check" class="wf-badge" :class="s.check.accepted ? 'green' : 'red'">
                  {{ s.check.accepted ? '核对通过' : '核对退回' }}
                </span>
                <span v-else class="wf-muted">待核对</span>
              </td>
              <td>
                <span v-if="s.inspection" class="wf-badge"
                      :class="s.inspection.result === '已验' ? 'green' : 'amber'">{{ s.inspection.result }}</span>
                <span v-else class="wf-muted">未登记</span>
              </td>
            </tr>
            <tr v-if="!view.expected.length && !view.returned_samples.length">
              <td colspan="7" class="empty-state">该单暂无样品槽位与交回记录</td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 交回记录 -->
      <h5 class="wf-block-title">现场材料交回记录（从该单查询）</h5>
      <div v-if="view.returns.length" class="wf-returns">
        <article v-for="ret in view.returns" :key="ret.id" class="wf-return-card" data-testid="wf-return-record">
          <header>
            <strong>{{ ret['交回单号'] }}</strong>
            <span class="wf-badge" :class="ret.status === '已核对' ? 'green' : 'amber'">{{ ret.status }}</span>
            <span>{{ ret['现场负责人'] }} · {{ ret['交回时间'] }}</span>
            <span>共 {{ ret['样品数量'] }} 件</span>
          </header>
          <ul>
            <li v-for="s in ret['样品明细']" :key="s.sample_no">
              {{ s.sample_no }}｜{{ s.interval }}｜{{ s.sample_type || '土样' }}
              <template v-if="s['核对']">｜核对：{{ s['核对'].accepted ? '通过' : '退回' }}{{ s['核对'].remark ? `（${s['核对'].remark}）` : '' }}</template>
              <template v-if="s['验样']">｜验样：{{ s['验样'].result }}（{{ s['验样'].reviewer }}）</template>
            </li>
          </ul>
          <p v-if="ret['核对结论']" class="wf-muted">核对结论：{{ ret['核对结论'] }}</p>
        </article>
      </div>
      <p v-else class="wf-empty-inline">还没有现场材料交回登记；只领单/已取样不等于材料已到。</p>

      <!-- 操作区 -->
      <div class="wf-forms">
        <!-- 现场交回登记 -->
        <form class="wf-form-card" data-testid="wf-return-form" @submit.prevent="submitReturn">
          <h6>① 现场材料交回登记（现场负责人）</h6>
          <label class="wf-field">
            <span>现场负责人</span>
            <input v-model="leader" data-testid="wf-return-leader" placeholder="如：周现场" />
          </label>
          <div class="wf-sample-rows">
            <div v-for="(row, idx) in returnRows" :key="idx" class="wf-sample-row">
              <input v-model="row.sample_no" data-testid="wf-return-sample-no" placeholder="实际样品号，如 Z8-S810-1" />
              <input v-model="row.interval" data-testid="wf-return-interval" placeholder="采样区间，如 8.0–8.7m" />
              <input v-model="row.sample_type" data-testid="wf-return-type" placeholder="样品类型" />
              <button class="btn ghost" type="button" @click="removeReturnRow(idx)">删</button>
            </div>
          </div>
          <div class="wf-form-actions">
            <button class="btn" type="button" @click="addReturnRow">+ 添加样品</button>
            <button class="btn primary" type="submit" data-testid="wf-return-submit" :disabled="busy === 'return'">
              {{ busy === 'return' ? '提交中…' : '登记并实际交出材料' }}
            </button>
          </div>
        </form>

        <!-- 接件核对 -->
        <form class="wf-form-card" data-testid="wf-check-form" @submit.prevent="submitCheck">
          <h6>② 接件人另行核对材料</h6>
          <label class="wf-field">
            <span>接件人</span>
            <input v-model="receiver" data-testid="wf-check-receiver" placeholder="如：吴接件" />
          </label>
          <div v-if="view.returned_samples.length" class="wf-check-list">
            <label v-for="s in view.returned_samples" :key="s.sample_no" class="wf-check-item">
              <input type="checkbox" :checked="checkState[s.sample_no]?.accepted ?? true"
                     @change="setCheckAccepted(s.sample_no, ($event.target as HTMLInputElement).checked)"
                     data-testid="wf-check-accepted" />
              <span class="wf-check-code">{{ s.sample_no }}（{{ s.interval }}）</span>
              <input v-model="checkState[s.sample_no].remark" data-testid="wf-check-remark" placeholder="核对意见（可选）" />
            </label>
          </div>
          <p v-else class="wf-empty-inline">尚无交回样品可核对。</p>
          <div class="wf-form-actions">
            <button class="btn primary" type="submit" data-testid="wf-check-submit"
                    :disabled="busy === 'check' || !view.returned_samples.length">
              {{ busy === 'check' ? '核对中…' : '提交核对结果' }}
            </button>
          </div>
        </form>

        <!-- 审核员验样续办 -->
        <form class="wf-form-card" data-testid="wf-inspect-form" @submit.prevent="submitInspect">
          <h6>③ 地层审核员从原单续办：登记待验 / 已验</h6>
          <label class="wf-field">
            <span>地层审核员</span>
            <input v-model="reviewer" data-testid="wf-inspect-reviewer" placeholder="如：高审核" />
          </label>
          <div v-if="view.returned_samples.length" class="wf-inspect-list">
            <div v-for="s in view.returned_samples" :key="s.sample_no" class="wf-inspect-item">
              <span class="wf-check-code">{{ s.sample_no }}</span>
              <select v-model="inspectState[s.sample_no]" data-testid="wf-inspect-result">
                <option value="">登记状态…</option>
                <option value="待验">待验</option>
                <option value="已验">已验</option>
              </select>
              <span v-if="s.inspection" class="wf-badge" :class="s.inspection.result === '已验' ? 'green' : 'amber'">
                原登记：{{ s.inspection.result }}
              </span>
            </div>
          </div>
          <p v-else class="wf-empty-inline">没有实际交回样品，审核员不能凭空登记验样。</p>
          <div class="wf-form-actions">
            <button class="btn primary" type="submit" data-testid="wf-inspect-submit"
                    :disabled="busy === 'inspect' || !view.returned_samples.length">
              {{ busy === 'inspect' ? '登记中…' : '登记待验/已验' }}
            </button>
          </div>
        </form>
      </div>

      <!-- 事件时间线 -->
      <h5 class="wf-block-title">原单流转记录</h5>
      <ol class="wf-events" data-testid="wf-events">
        <li v-for="(ev, idx) in (view.events || []).slice(-10).reverse()" :key="idx">
          <time>{{ ev.time }}</time><span>{{ ev.text }}</span>
        </li>
      </ol>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { listEntries } from '@/api/backend-service'
import {
  fetchOrderMaterials,
  fetchStratumSupplement,
  returnMaterials,
  receiveCheck,
  inspectSamples,
  pickupOrder,
  rereportLayer,
  independentReview,
} from '@/api/supplement'

const props = defineProps<{
  orderId?: number | string
  stratumId?: number | string
  selectable?: boolean
}>()
const emit = defineEmits<{ (e: 'changed'): void }>()

const loading = ref(false)
const error = ref('')
const notice = ref<{ ok: boolean; text: string } | null>(null)
const orders = ref<any[]>([])
const selectedId = ref<number | null>(null)
const view = ref<any>(null)

const leader = ref('')
const receiver = ref('')
const reviewer = ref('')
const returnRows = ref<Array<{ sample_no: string; interval: string; sample_type: string }>>([
  { sample_no: '', interval: '', sample_type: '原状土样' },
])
const checkState = reactive<Record<string, { accepted: boolean; remark: string }>>({})
const inspectState = reactive<Record<string, string>>({})
const busy = ref('')

const fixedTarget = computed(() =>
  props.orderId !== undefined && props.orderId !== null && props.orderId !== ''
  || (props.stratumId !== undefined && props.stratumId !== null && props.stratumId !== ''),
)
const channelOk = computed(() =>
  Array.isArray(view.value?.notification_channels)
  && view.value.notification_channels.some((c: any) => c.channel === 'ledger_review' && c.connected === false),
)
const orderMeta = computed<Record<string, any>>(() => {
  // materials 视图已携带单据关键人信息，保留计算位以便扩展。
  return view.value || {}
})
const reasonText = computed(() => view.value?.reason || view.value?.reason_label || '')
const canPickup = computed(() => view.value?.status === '已开立')
const canRereport = computed(() =>
  !!view.value?.linked_stratum?.id && view.value?.new_stratum?.status !== '已复核')
const canIndependentReview = computed(() => view.value?.new_stratum?.status === '已补报')

function statusClass(status: string): string {
  const map: Record<string, string> = {
    已开立: 'gray', 已领单: 'blue', 已取样: 'blue', 已交回: 'amber',
    已核对: 'green', 验样中: 'amber', 已闭环: 'green',
    已登记: 'amber', 已复核: 'green', 已补报: 'amber',
  }
  return map[status] || 'gray'
}
function handoverClass(status: string): string {
  if (status === '已交清') return 'green'
  if (status === '部分交接') return 'amber'
  return 'red'
}

function syncForms(v: any) {
  for (const s of v?.returned_samples || []) {
    const code = String(s.sample_no)
    if (!checkState[code]) {
      checkState[code] = { accepted: s.check ? !!s.check.accepted : true, remark: s.check?.remark || '' }
    }
    if (inspectState[code] === undefined || inspectState[code] === '') {
      inspectState[code] = s.inspection?.result || ''
    }
  }
}

async function reload() {
  loading.value = true
  error.value = ''
  try {
    if (props.orderId !== undefined && props.orderId !== null && props.orderId !== '') {
      view.value = await fetchOrderMaterials(props.orderId)
    } else if (props.stratumId !== undefined && props.stratumId !== null && props.stratumId !== '') {
      const bundle = await fetchStratumSupplement(props.stratumId)
      view.value = bundle?.primary_order || null
      if (bundle?.orders?.length) {
        orders.value = bundle.orders
        selectedId.value = bundle.primary_order?.order_id ?? null
      }
    } else if (selectedId.value != null) {
      view.value = await fetchOrderMaterials(selectedId.value)
    } else {
      const page = await listEntries('supplement_order', {})
      orders.value = page.items
      if (orders.value.length) {
        selectedId.value = Number(orders.value[0].id)
        view.value = await fetchOrderMaterials(selectedId.value)
      } else {
        view.value = null
      }
    }
    syncForms(view.value)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '补查单数据加载失败'
  } finally {
    loading.value = false
  }
}

function onSelectChange() {
  notice.value = null
  void reload()
}

function addReturnRow() {
  returnRows.value.push({ sample_no: '', interval: '', sample_type: '原状土样' })
}
function removeReturnRow(idx: number) {
  returnRows.value.splice(idx, 1)
  if (!returnRows.value.length) addReturnRow()
}
function setCheckAccepted(code: string, accepted: boolean) {
  if (!checkState[code]) checkState[code] = { accepted, remark: '' }
  else checkState[code].accepted = accepted
}

async function afterMutation(res: any, busyKey: string) {
  busy.value = ''
  if (!res || res.ok === false) {
    notice.value = { ok: false, text: res?.message || '操作失败' }
    return false
  }
  notice.value = { ok: true, text: res.message || '操作完成' }
  await reload()
  emit('changed')
  return true
}

async function submitReturn() {
  const samples = returnRows.value
    .filter((r) => r.sample_no.trim())
    .map((r) => ({
      sample_no: r.sample_no.trim(),
      interval: r.interval.trim(),
      sample_type: r.sample_type.trim(),
    }))
  if (!samples.length) {
    notice.value = { ok: false, text: '请至少填写一个实际样品号和采样区间' }
    return
  }
  busy.value = 'return'
  const res = await returnMaterials(view.value.order_id, {
    field_leader: leader.value.trim() || '现场负责人',
    samples,
  })
  const ok = await afterMutation(res, 'return')
  if (ok) returnRows.value = [{ sample_no: '', interval: '', sample_type: '原状土样' }]
}

async function submitCheck() {
  const checks = (view.value.returned_samples || []).map((s: any) => {
    const code = String(s.sample_no)
    return {
      sample_no: code,
      accepted: checkState[code]?.accepted ?? true,
      remark: checkState[code]?.remark || '',
    }
  })
  busy.value = 'check'
  const res = await receiveCheck(view.value.order_id, {
    receiver: receiver.value.trim() || '接件人',
    checks,
  })
  await afterMutation(res, 'check')
}

async function submitInspect() {
  const inspections = (view.value.returned_samples || [])
    .filter((s: any) => inspectState[String(s.sample_no)])
    .map((s: any) => ({ sample_no: String(s.sample_no), result: inspectState[String(s.sample_no)] }))
  if (!inspections.length) {
    notice.value = { ok: false, text: '请为实际交回的样品选择待验或已验' }
    return
  }
  busy.value = 'inspect'
  const res = await inspectSamples(view.value.order_id, {
    reviewer: reviewer.value.trim() || '地层审核员',
    inspections,
  })
  await afterMutation(res, 'inspect')
}

async function doPickup() {
  busy.value = 'pickup'
  const res = await pickupOrder(view.value.order_id, { actor: '现场负责人' })
  await afterMutation(res, 'pickup')
}

async function doRereport() {
  busy.value = 'rereport'
  const res = await rereportLayer(view.value.order_id, { reporter: '地层记录人' })
  await afterMutation(res, 'rereport')
}

async function doIndependentReview() {
  const newId = view.value.new_stratum?.id
  if (!newId) return
  busy.value = 'review'
  const res = await independentReview(newId, { reviewer: '独立复核人' })
  await afterMutation(res, 'review')
}

onMounted(() => {
  void reload()
})

watch(
  () => [props.orderId, props.stratumId],
  () => {
    selectedId.value = null
    view.value = null
    void reload()
  },
)
</script>

<style scoped>
.wf-panel { margin: 14px 0; padding: 14px 16px; background: #fff; border: 1px solid #cfdbd5; border-radius: 10px; }
.wf-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.wf-head h4 { margin: 0; font-size: 15px; color: #163e32; }
.wf-sub { margin: 4px 0 0; font-size: 12px; color: #50665e; max-width: 720px; }
.wf-head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.wf-channel { font-size: 12px; padding: 3px 10px; border-radius: 999px; border: 1px solid; }
.wf-channel.off { color: #166534; background: #dcfce7; border-color: #86efac; }
.wf-channel.on { color: #92400e; background: #fef3c7; border-color: #fcd34d; }
.wf-select-row { display: flex; align-items: center; gap: 10px; margin: 12px 0; flex-wrap: wrap; font-size: 13px; }
.wf-select-row select { padding: 6px 10px; border: 1px solid #cfdbd5; border-radius: 6px; min-width: 320px; }
.wf-hint { font-size: 12px; color: #50665e; }
.wf-error { color: #b42318; background: #fef3f2; border: 1px solid #fecdca; padding: 8px 10px; border-radius: 6px; font-size: 13px; }
.wf-notice { padding: 8px 10px; border-radius: 6px; font-size: 13px; white-space: pre-line; }
.wf-notice.ok { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.wf-notice.bad { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.wf-empty, .wf-empty-inline { font-size: 13px; color: #64748b; padding: 10px 0; }
.wf-summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-top: 12px; }
.wf-sum-item { display: flex; flex-direction: column; gap: 3px; background: #f6f9f7; border: 1px solid #e2ebe6; border-radius: 8px; padding: 8px 10px; font-size: 13px; }
.wf-sum-item label { font-size: 11px; color: #50665e; }
.wf-reason { font-size: 12.5px; color: #334155; background: #f8fafc; border-left: 3px solid #175849; padding: 8px 10px; border-radius: 4px; margin: 10px 0; line-height: 1.6; }
.wf-actions-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin: 10px 0; }
.wf-block-title { font-size: 13.5px; color: #163e32; margin: 16px 0 8px; border-bottom: 1px dashed #cfdbd5; padding-bottom: 4px; }
.wf-table-scroll { overflow-x: auto; }
.wf-table { font-size: 12.5px; }
.wf-table small { color: #64748b; }
.wf-badge { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600; white-space: nowrap; }
.wf-badge.green { background: #dcfce7; color: #166534; }
.wf-badge.red { background: #fee2e2; color: #991b1b; }
.wf-badge.amber { background: #fef3c7; color: #92400e; }
.wf-badge.blue { background: #dbeafe; color: #1e40af; }
.wf-badge.gray { background: #e5e7eb; color: #374151; }
.wf-muted { color: #94a3b8; font-size: 12px; }
.wf-returns { display: grid; gap: 8px; }
.wf-return-card { border: 1px solid #e2ebe6; border-radius: 8px; padding: 10px 12px; background: #fbfdfc; }
.wf-return-card header { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; font-size: 12.5px; }
.wf-return-card ul { margin: 6px 0 0; padding-left: 18px; font-size: 12.5px; line-height: 1.8; }
.wf-forms { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px; margin-top: 14px; }
.wf-form-card { border: 1px solid #cfdbd5; border-radius: 10px; padding: 12px; background: #f6f9f7; display: flex; flex-direction: column; gap: 8px; }
.wf-form-card h6 { margin: 0; font-size: 13px; color: #163e32; }
.wf-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #50665e; }
.wf-field input, .wf-inspect-item select { padding: 7px 9px; border: 1px solid #cfdbd5; border-radius: 6px; font-size: 13px; background: #fff; }
.wf-sample-rows { display: flex; flex-direction: column; gap: 6px; }
.wf-sample-row { display: grid; grid-template-columns: 1.2fr 1.3fr 0.9fr auto; gap: 6px; }
.wf-sample-row input { padding: 6px 8px; border: 1px solid #cfdbd5; border-radius: 6px; font-size: 12.5px; min-width: 0; }
.wf-form-actions { display: flex; gap: 8px; justify-content: flex-end; flex-wrap: wrap; margin-top: auto; }
.wf-check-list, .wf-inspect-list { display: flex; flex-direction: column; gap: 6px; max-height: 220px; overflow-y: auto; }
.wf-check-item { display: grid; grid-template-columns: auto 1fr 1.2fr; gap: 8px; align-items: center; font-size: 12.5px; }
.wf-check-item input[type='text'], .wf-check-item input:not([type='checkbox']) { padding: 5px 8px; border: 1px solid #cfdbd5; border-radius: 6px; font-size: 12.5px; min-width: 0; }
.wf-check-code { font-weight: 600; color: #163e32; }
.wf-inspect-item { display: flex; align-items: center; gap: 8px; font-size: 12.5px; }
.wf-inspect-item select { min-width: 110px; }
.wf-events { list-style: none; margin: 0; padding: 0; max-height: 220px; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; }
.wf-events li { display: flex; gap: 10px; font-size: 12.5px; line-height: 1.5; background: #f8fafc; border-radius: 6px; padding: 6px 10px; }
.wf-events time { color: #50665e; flex-shrink: 0; font-variant-numeric: tabular-nums; }
</style>
