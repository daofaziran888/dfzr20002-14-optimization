<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>配额与冲突看板</h2>
        <p class="page-desc">实时查看面积配额、功率超载、排期冲突和 DAG 拓扑状态</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="refresh-quota" type="button" @click="refresh">
          刷新看板
        </button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>

    <!-- 综合状态 -->
    <div class="overall-status" :class="summary?.overall_ok ? 'status-ok' : 'status-warn'">
      <span class="status-dot"></span>
      {{ summary?.overall_ok ? '全场正常' : '存在异常项' }}
    </div>

    <!-- DAG 状态 -->
    <section class="dashboard-card">
      <h4>DAG 拓扑状态</h4>
      <div v-if="dagStatus">
        <p>
          <span :class="dagStatus.has_cycle ? 'text-danger' : 'text-success'">
            {{ dagStatus.has_cycle ? '检测到环：' + (dagStatus.cycle || []).join(' → ') : '拓扑无环' }}
          </span>
          | 共 {{ dagStatus.node_count }} 个节点
        </p>
        <div v-if="dagStatus.topological_order?.length" class="dag-order">
          <span class="dag-label">拓扑顺序：</span>
          <span v-for="(name, idx) in dagStatus.topological_order" :key="name" class="dag-node">
            {{ idx + 1 }}. {{ name }}
          </span>
        </div>
      </div>
      <p v-else class="empty-state">加载中...</p>
    </section>

    <!-- 面积配额 -->
    <section class="dashboard-card">
      <h4>面积配额</h4>
      <div v-if="summary?.area_quotas?.length">
        <article
          v-for="item in summary.area_quotas"
          :key="item.venue_id"
          class="quota-item"
          :class="item.ok ? 'quota-ok' : 'quota-warn'"
        >
          <strong>{{ item.venue }}</strong>
          <span v-if="(item.quota as Record<string, number>).venue_area">
            可用 {{ (item.quota as Record<string, number>).venue_area }}㎡
            | 已用 {{ (item.quota as Record<string, number>).total_booth_area }}㎡
            | 剩余 {{ (item.quota as Record<string, number>).remaining }}㎡
          </span>
          <span v-if="!item.ok" class="text-danger">⚠ {{ item.reason }}</span>
        </article>
      </div>
      <p v-else class="empty-state">暂无面积配额数据</p>
    </section>

    <!-- 功率配额 -->
    <section class="dashboard-card">
      <h4>功率配额</h4>
      <div v-if="summary?.power_quotas?.length">
        <article
          v-for="item in summary.power_quotas"
          :key="item.quota.booth_no"
          class="quota-item"
          :class="item.ok ? 'quota-ok' : 'quota-warn'"
        >
          <strong>展位 {{ item.quota.booth_no }}</strong>
          <span>
            设计负荷 {{ item.quota.design_load }}kW
            | 回路总功率 {{ item.quota.total_circuit_power }}kW
          </span>
          <span v-if="!item.ok" class="text-danger">⚠ {{ item.reason }}</span>
        </article>
      </div>
      <p v-else class="empty-state">暂无功率配额数据</p>
    </section>

    <!-- 可调试容量 -->
    <section class="dashboard-card">
      <h4>影音可调试容量</h4>
      <div v-if="debugOverview?.circuits?.length">
        <article
          v-for="item in debugOverview.circuits"
          :key="item.circuit_no"
          class="quota-item"
          :class="item.ok ? 'quota-ok' : 'quota-warn'"
          :data-testid="`debug-capacity-${item.circuit_no}`"
        >
          <strong>{{ item.circuit_no }}</strong>
          <span>
            {{ item.verified ? '已核验' : '未核验' }}
            | 额定 {{ item.rated_power }}kW
            | 峰值预约 {{ item.peak_booked_power }}kW
            | 可调试 {{ item.remaining }}kW
          </span>
          <span v-for="booking in item.bookings" :key="booking.booking_id" class="trial-chip">
            {{ booking.equipment }} {{ booking.power }}kW
            @{{ booking.slots.join('/') }}（{{ booking.state }}）
          </span>
          <span v-if="!item.ok" class="text-danger">⚠ {{ item.reason }}</span>
        </article>
      </div>
      <p v-else class="empty-state">暂无回路可调试容量数据</p>
    </section>

    <!-- 同场试音冲突 -->
    <section class="dashboard-card">
      <h4>同场试音冲突（{{ debugOverview?.conflicts?.length ?? 0 }}）</h4>
      <div v-if="debugOverview?.conflicts?.length">
        <article
          v-for="conflict in debugOverview.conflicts"
          :key="`${conflict.circuit_no}-${conflict.slot}`"
          class="quota-item quota-warn"
        >
          <strong>{{ conflict.circuit_no }} @ {{ conflict.slot }}</strong>
          <span>可安排 {{ conflict.planned_power }}/{{ conflict.rated_power }}kW</span>
          <span v-for="win in conflict.allocated" :key="win.booking_id" class="text-success">
            ✔ {{ win.equipment }}（{{ win.operator }}，凭据 {{ win.credential }}）
          </span>
          <span v-for="late in conflict.deferred" :key="late.booking_id" class="text-danger">
            ⏳ {{ late.equipment }} → {{ late.handling || late.slot || '待处理' }}
          </span>
          <span v-if="conflict.reason" class="text-danger">{{ conflict.reason }}</span>
        </article>
      </div>
      <p v-else class="empty-state">暂无同场试音冲突</p>
    </section>

    <!-- 排期冲突 -->
    <section class="dashboard-card">
      <h4>排期冲突（{{ summary?.schedule_conflict_count ?? 0 }}）</h4>
      <div v-if="summary?.schedule_conflicts?.length">
        <article
          v-for="(conflict, idx) in summary.schedule_conflicts"
          :key="idx"
          class="quota-item quota-warn"
        >
          <strong>{{ conflict.exhibit }}</strong>
          <span>{{ conflict.conflict }}</span>
        </article>
      </div>
      <p v-else class="empty-state">暂无排期冲突</p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { fetchQuotaSummary, fetchDAGStatus, fetchDebugCapacity } from '@/api/exhibition-client'
import type { QuotaSummary, DAGStatus, DebugCapacityOverview } from '@/data/exhibition-types'

const summary = ref<QuotaSummary | null>(null)
const dagStatus = ref<DAGStatus | null>(null)
const debugOverview = ref<DebugCapacityOverview | null>(null)
const errorMessage = ref('')

async function refresh() {
  errorMessage.value = ''
  try {
    const [quota, dag, debug] = await Promise.all([
      fetchQuotaSummary(),
      fetchDAGStatus(),
      fetchDebugCapacity(),
    ])
    summary.value = quota
    dagStatus.value = dag
    debugOverview.value = debug
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '看板数据加载失败'
  }
}

onMounted(refresh)
</script>

<style scoped>
.overall-status {
  display: flex; align-items: center; gap: 8px;
  padding: 12px 16px; border-radius: 8px; margin-bottom: 16px;
  font-size: 16px; font-weight: 600;
}
.status-ok { background: #f6ffed; color: #52c41a; }
.status-warn { background: #fff7e6; color: #fa8c16; }
.status-dot {
  width: 10px; height: 10px; border-radius: 50%;
  display: inline-block;
}
.status-ok .status-dot { background: #52c41a; }
.status-warn .status-dot { background: #fa8c16; }
.dashboard-card {
  background: #f8f9fa; border-radius: 8px;
  padding: 16px; margin-bottom: 16px;
}
.dashboard-card h4 { margin: 0 0 12px; color: #333; }
.quota-item {
  display: flex; gap: 16px; align-items: center; flex-wrap: wrap;
  padding: 10px; border-radius: 6px; margin-bottom: 8px;
  font-size: 13px;
}
.quota-ok { background: #f6ffed; }
.quota-warn { background: #fff7e6; }
.dag-order { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px; }
.dag-label { font-size: 12px; color: #999; }
.dag-node {
  font-size: 12px; padding: 2px 8px; background: #e8f4ff;
  border-radius: 4px; color: #1890ff;
}
.trial-chip {
  font-size: 12px; padding: 2px 8px; background: #fff; border: 1px solid #d8dee6;
  border-radius: 4px; color: #475569;
}
.text-success { color: #52c41a; }
.text-danger { color: #f5222d; }
</style>