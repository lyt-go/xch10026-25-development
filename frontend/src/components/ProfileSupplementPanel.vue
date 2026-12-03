<template>
  <section class="pp-panel" data-testid="profile-supplement-panel">
    <header class="pp-head">
      <div>
        <h3>东线剖面 · 缺项补采与核定段采用闭环</h3>
        <p class="pp-desc">
          剖面提交只消费已核验层段：没有可用分层时返回缺项原因与补采回执；
          可采用核准旧段先完成剖面，也可等补报新分层通过独立复核后用新成果提交。
          采用旧资料不会抹掉现场已取样/已交回记录。
        </p>
      </div>
      <div class="pp-head-actions">
        <span class="pp-channel">台账审核页接件通知已断开 · 审核员从原补查单续办</span>
        <button class="btn" type="button" data-testid="profile-wf-refresh" :disabled="loading" @click="reload">
          {{ loading ? '刷新中…' : '刷新剖面联动状态' }}
        </button>
      </div>
    </header>

    <p v-if="error" class="pp-error" role="alert">{{ error }}</p>

    <div v-if="bundle?.profile" class="pp-profile-card">
      <div class="pp-profile-line">
        <strong data-testid="profile-no">{{ bundle.profile['剖面编号'] }}</strong>
        <span>{{ bundle.profile['所属项目'] }}｜{{ bundle.line }}｜途经 {{ bundle.boreholes.join('、') }}</span>
        <span class="wf-badge" :class="profileStatusClass(bundle.status)" data-testid="profile-status">{{ bundle.status }}</span>
        <span class="pp-editor">编绘人：{{ bundle.profile['编绘人'] }}</span>
      </div>

      <div class="pp-submit-bar">
        <button class="btn" type="button" data-testid="profile-submit-default"
                :disabled="busy === 'submit'" @click="doSubmit('')">
          默认提交（消费现行核定层段）
        </button>
        <button class="btn primary" type="button" data-testid="profile-submit-legacy"
                :disabled="busy === 'submit'" @click="doSubmit('legacy_approved')">
          用核准旧段提交（Z8 8–10 采用 Z8-03-OLD）
        </button>
        <button class="btn accent" type="button" data-testid="profile-submit-new"
                :disabled="busy === 'submit'" @click="doSubmit('new_approved')">
          用补报独立复核新成果提交（Z8-06）
        </button>
      </div>

      <p v-if="result" class="pp-result" :class="result.ok ? 'ok' : 'bad'" data-testid="profile-submit-result">
        {{ result.message }}
        <span v-if="result.receipts?.length" class="pp-receipts">
          <span v-for="rc in result.receipts" :key="rc.receipt_no" class="pp-receipt-chip">
            回执 {{ rc.receipt_no }} → {{ rc.order_no }}（{{ rc.reason_label }}
            {{ rc.reused ? '·复用在办' : '·新开立' }}）
          </span>
        </span>
      </p>

      <div v-if="bundle.adoptions?.length" class="pp-adopt">
        <h5>原剖面采用记录（提交接口消费的核定层段）</h5>
        <div class="wf-table-scroll">
          <table class="data-table">
            <thead>
              <tr><th>层序编号</th><th>钻孔</th><th>区间</th><th>岩土名称</th><th>状态</th><th>核定方式/资料类型</th><th>采用方式</th></tr>
            </thead>
            <tbody>
              <tr v-for="a in bundle.adoptions" :key="`${a.stratum_id}-${a.层序编号}`" data-testid="profile-adoption-row">
                <td>{{ a['层序编号'] }}</td>
                <td>{{ a['钻孔编号'] }}</td>
                <td>{{ fmt(a.top) }}–{{ fmt(a.bottom) }}m</td>
                <td>{{ a['岩土名称'] }}</td>
                <td><span class="wf-badge green">{{ a.status }}</span></td>
                <td>{{ a['核定方式'] || '—' }} / {{ a['资料类型'] }}</td>
                <td>{{ a['采用方式'] }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-if="bundle.submission_history?.length" class="pp-history">
        <h5>提交历史</h5>
        <ul>
          <li v-for="(h, i) in [...bundle.submission_history].reverse()" :key="i">
            {{ h.time }}｜{{ h.label }}｜操作人 {{ h.operator }}｜采用：{{ (h.adopted_codes || []).join('、') }}
          </li>
        </ul>
      </div>
    </div>

    <h4 class="pp-gap-title">剖面详情关联的待补孔段与施工单</h4>
    <div v-for="seg in bundle?.pending_segments || []" :key="seg.key" class="pp-gap-card"
         :data-testid="`gap-card-${seg.borehole}`">
      <div class="pp-gap-head">
        <strong>{{ seg.borehole }} {{ seg.interval }}</strong>
        <span class="wf-badge" :class="seg.reason_category === 'never_sampled' ? 'amber' : 'blue'">
          {{ seg.reason_category中文 || (seg.reason_category === 'never_sampled' ? '从未采集' : '已采但撤回') }}
        </span>
        <span v-if="seg.handover" class="wf-badge" :class="handoverClass(seg.handover.状态)">
          施工单交接：{{ seg.handover.状态 }}（{{ seg.handover.received_count }}/{{ seg.handover.expected_count }}）
        </span>
        <span v-else class="wf-badge gray">尚无施工单</span>
      </div>
      <p class="pp-gap-reason">{{ seg.reason }}</p>
      <div class="pp-gap-meta">
        <span>对应记录：{{ seg.current_code ? `地层 ${seg.current_code}（已撤回）` : '无分层/取样记录' }}</span>
        <span>补采回执：{{ seg.receipt_no || '未出具' }}</span>
        <span>施工单：{{ seg.order_no || '未开立' }}</span>
      </div>
      <div class="pp-gap-actions">
        <button class="btn" type="button" :data-testid="`profile-apply-${seg.borehole}`"
                :disabled="busy === `apply-${seg.borehole}`"
                @click="doApply(seg)">
          {{ busy === `apply-${seg.borehole}` ? '处理中…' : (seg.order_no ? '重复申报/定位在办补采' : '发起层段补采申请') }}
        </button>
        <span v-if="applyHint[seg.borehole]" class="pp-apply-hint" :class="applyHint[seg.borehole].ok ? 'ok' : 'bad'">
          {{ applyHint[seg.borehole].text }}
        </span>
      </div>

      <SupplementWorkflow
        v-if="seg.order_id || seg.order_view?.order_id"
        :key="`${seg.borehole}-${seg.order_id || seg.order_view?.order_id}`"
        :order-id="seg.order_id || seg.order_view?.order_id"
        @changed="reload"
      />
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import SupplementWorkflow from './SupplementWorkflow.vue'
import { applySupplement, fetchEastLineBundle, fetchProfileWorkflow, submitProfile } from '@/api/supplement'

const props = defineProps<{ profileId?: number | string }>()

const bundle = ref<any>(null)
const loading = ref(false)
const error = ref('')
const result = ref<any>(null)
const busy = ref('')
const applyHint = ref<Record<string, { ok: boolean; text: string }>>({})

function fmt(v: any): string {
  const n = Number(v)
  if (Number.isNaN(n)) return String(v ?? '')
  return Number.isInteger(n) ? String(n) : String(n)
}
function profileStatusClass(status: string): string {
  return status === '已提交' || status === '已审核' ? 'green' : status === '编绘中' ? 'blue' : 'gray'
}
function handoverClass(status: string): string {
  if (status === '已交清') return 'green'
  if (status === '部分交接') return 'amber'
  return 'red'
}

async function reload() {
  loading.value = true
  error.value = ''
  try {
    bundle.value = props.profileId != null
      ? await fetchProfileWorkflow(props.profileId)
      : await fetchEastLineBundle()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '剖面工作流数据加载失败'
  } finally {
    loading.value = false
  }
}

async function doSubmit(mode: string) {
  if (!bundle.value?.profile?.id) return
  busy.value = 'submit'
  result.value = null
  try {
    const res = await submitProfile(bundle.value.profile.id, mode ? { mode } : {})
    result.value = res
    await reload()
  } catch (e) {
    result.value = { ok: false, message: e instanceof Error ? e.message : '提交失败' }
  } finally {
    busy.value = ''
  }
}

async function doApply(seg: any) {
  busy.value = `apply-${seg.borehole}`
  try {
    const res = await applySupplement(bundle.value.profile.id, {
      borehole: seg.borehole,
      top: seg.top,
      bottom: seg.bottom,
    })
    applyHint.value[seg.borehole] = {
      ok: !!res.ok,
      text: res.ok ? res.message || '补采申请已受理' : res.message || '申请失败',
    }
    await reload()
  } catch (e) {
    applyHint.value[seg.borehole] = { ok: false, text: e instanceof Error ? e.message : '申请失败' }
  } finally {
    busy.value = ''
  }
}

onMounted(reload)
</script>

<style scoped>
.pp-panel { margin: 14px 0; padding: 16px; background: #fff; border: 1px solid #cfdbd5; border-radius: 12px; }
.pp-head { display: flex; justify-content: space-between; gap: 14px; flex-wrap: wrap; align-items: flex-start; }
.pp-head h3 { margin: 0 0 6px; font-size: 16px; color: #163e32; }
.pp-desc { margin: 0; font-size: 12.5px; color: #50665e; max-width: 820px; line-height: 1.7; }
.pp-head-actions { display: flex; flex-direction: column; gap: 8px; align-items: flex-end; }
.pp-channel { font-size: 12px; color: #166534; background: #dcfce7; border: 1px solid #86efac; padding: 3px 10px; border-radius: 999px; white-space: nowrap; }
.pp-error { color: #b42318; background: #fef3f2; border: 1px solid #fecdca; padding: 8px 10px; border-radius: 6px; font-size: 13px; }
.pp-profile-card { margin-top: 12px; border: 1px solid #e2ebe6; border-radius: 10px; padding: 12px; background: #fbfdfc; }
.pp-profile-line { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 13.5px; }
.pp-editor { color: #50665e; font-size: 12.5px; }
.pp-submit-bar { display: flex; gap: 8px; flex-wrap: wrap; margin: 12px 0; }
.pp-result { padding: 10px 12px; border-radius: 8px; font-size: 13px; line-height: 1.7; white-space: pre-line; }
.pp-result.ok { background: #ecfdf3; border: 1px solid #abefc6; color: #067647; }
.pp-result.bad { background: #fef3f2; border: 1px solid #fecdca; color: #b42318; }
.pp-receipts { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 6px; }
.pp-receipt-chip { background: #fff; border: 1px solid #cfdbd5; border-radius: 999px; padding: 2px 10px; font-size: 12px; color: #163e32; }
.pp-adopt, .pp-history { margin-top: 12px; }
.pp-adopt h5, .pp-history h5, .pp-gap-title { font-size: 14px; color: #163e32; margin: 14px 0 8px; }
.pp-history ul { margin: 0; padding-left: 20px; font-size: 12.5px; color: #334155; line-height: 1.9; }
.pp-gap-title { border-top: 1px dashed #cfdbd5; padding-top: 14px; }
.pp-gap-card { border: 1px solid #cfdbd5; border-radius: 10px; padding: 12px 14px; margin-bottom: 14px; background: #fff; }
.pp-gap-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 14px; }
.pp-gap-reason { font-size: 13px; color: #334155; line-height: 1.7; margin: 8px 0; }
.pp-gap-meta { display: flex; gap: 16px; flex-wrap: wrap; font-size: 12.5px; color: #50665e; }
.pp-gap-actions { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin: 10px 0 4px; }
.pp-apply-hint { font-size: 12.5px; }
.pp-apply-hint.ok { color: #067647; }
.pp-apply-hint.bad { color: #b42318; }
.wf-badge { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600; white-space: nowrap; }
.wf-badge.green { background: #dcfce7; color: #166534; }
.wf-badge.red { background: #fee2e2; color: #991b1b; }
.wf-badge.amber { background: #fef3c7; color: #92400e; }
.wf-badge.blue { background: #dbeafe; color: #1e40af; }
.wf-badge.gray { background: #e5e7eb; color: #374151; }
.wf-table-scroll { overflow-x: auto; }
</style>
