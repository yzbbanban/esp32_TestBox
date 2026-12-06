<script setup>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import * as echarts from 'echarts'

const IS_DEV = import.meta.env.DEV
const API_HOST = window.location.hostname || 'localhost'
const WS_PROTO = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
// 本地开发直连 8765/8766；线上宝塔 Nginx 生产部署走同源 /ws 与 /api 反向代理（完美支持 HTTPS/WSS）
const WS_URL = IS_DEV ? `ws://${API_HOST}:8765` : `${WS_PROTO}//${window.location.host}/ws`
const HTTP_BASE = IS_DEV ? `http://${API_HOST}:8766` : ''

// 连接与设备在线状态
const wsConnected = ref(false)
const deviceOnline = ref(false)
const lastSeenTs = ref(0)
const deviceIp = ref('')

// 实时传感器与继电器状态
const temperature = ref(null)
const humidity = ref(null)
const systemState = ref('NORMAL')
const relayOn = ref(false)
const relayMode = ref('AUTO')
const relayManual = ref(false)

// 阈值配置（双向同步）
const configTMin = ref(15)
const configTMax = ref(30)
const configHMin = ref(40)
const configHMax = ref(80)
const isEditingConfig = ref(false)

// 手机告警推送配置
const notifyEnabled = ref(true)
const notifyBarkUrl = ref('')
const notifyWebhookUrl = ref('')
const notifyCooldownMin = ref(10)
const isEditingNotify = ref(false)
const isTestingNotify = ref(false)

// 历史曲线与告警日志
const activeRange = ref('realtime')
const alarms = ref([])

// Toast 轻提示
const toasts = ref([])
let toastSeed = 0
const showToast = (text, type = 'info') => {
  const id = ++toastSeed
  toasts.value.push({ id, text, type })
  setTimeout(() => {
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }, 3200)
}

// 计算告警文案
const isTempAlarm = computed(
  () =>
    temperature.value !== null &&
    (temperature.value > configTMax.value || temperature.value < configTMin.value)
)
const isHumAlarm = computed(
  () =>
    humidity.value !== null &&
    (humidity.value > configHMax.value || humidity.value < configHMin.value)
)

const tempAlarmText = computed(() => {
  if (temperature.value === null) return ''
  if (temperature.value > configTMax.value) return '温度高于上限'
  if (temperature.value < configTMin.value) return '温度低于下限'
  return ''
})

const humAlarmText = computed(() => {
  if (humidity.value === null) return ''
  if (humidity.value > configHMax.value) return '湿度高于上限'
  if (humidity.value < configHMin.value) return '湿度低于下限'
  return ''
})

const lastSeenText = computed(() => {
  if (!lastSeenTs.value) return '暂无上报'
  return formatTimestamp(lastSeenTs.value, true)
})

const formatTimestamp = (ts, withDate = false) => {
  const d = new Date(ts * 1000)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  const ss = String(d.getSeconds()).padStart(2, '0')
  if (!withDate) return `${hh}:${mm}:${ss}`
  const mon = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${mon}-${day} ${hh}:${mm}:${ss}`
}

// ECharts 实例与数据
let chart = null
const chartTimes = []
const chartTemps = []
const chartHums = []

const renderChart = () => {
  if (!chart) return
  chart.setOption({
    backgroundColor: 'transparent',
    tooltip: {
      trigger: 'axis',
      backgroundColor: 'rgba(15, 23, 42, 0.94)',
      borderColor: 'rgba(148, 163, 184, 0.25)',
      textStyle: { color: '#f1f5f9', fontSize: 12 },
    },
    legend: {
      data: ['温度 (℃)', '湿度 (%)'],
      top: 4,
      right: 12,
      textStyle: { color: '#94a3b8', fontSize: 12 },
    },
    grid: { left: 46, right: 46, top: 42, bottom: 28 },
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: chartTimes,
      axisLine: { lineStyle: { color: '#334155' } },
      axisLabel: { color: '#94a3b8', fontSize: 11 },
    },
    yAxis: [
      {
        type: 'value',
        name: '℃',
        nameTextStyle: { color: '#f97316', fontSize: 11 },
        splitLine: { lineStyle: { color: 'rgba(148,163,184,0.1)', type: 'dashed' } },
        axisLabel: { color: '#94a3b8', fontSize: 11 },
      },
      {
        type: 'value',
        name: '%',
        min: 0,
        max: 100,
        nameTextStyle: { color: '#06b6d4', fontSize: 11 },
        splitLine: { show: false },
        axisLabel: { color: '#94a3b8', fontSize: 11 },
      },
    ],
    series: [
      {
        name: '温度 (℃)',
        type: 'line',
        yAxisIndex: 0,
        smooth: true,
        showSymbol: false,
        data: chartTemps,
        lineStyle: { color: '#f97316', width: 2.5 },
        itemStyle: { color: '#f97316' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(249, 115, 22, 0.28)' },
            { offset: 1, color: 'rgba(249, 115, 22, 0.01)' },
          ]),
        },
        markLine: {
          silent: true,
          symbol: 'none',
          lineStyle: { color: 'rgba(239, 68, 68, 0.55)', type: 'dashed' },
          label: { color: '#fca5a5', fontSize: 10, formatter: '上限 {c}℃' },
          data: [{ yAxis: Number(configTMax.value) }],
        },
      },
      {
        name: '湿度 (%)',
        type: 'line',
        yAxisIndex: 1,
        smooth: true,
        showSymbol: false,
        data: chartHums,
        lineStyle: { color: '#06b6d4', width: 2.5 },
        itemStyle: { color: '#06b6d4' },
        areaStyle: {
          color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: 'rgba(6, 182, 212, 0.25)' },
            { offset: 1, color: 'rgba(6, 182, 212, 0.01)' },
          ]),
        },
      },
    ],
  })
}

const loadHistoryList = (items, includeDate = false) => {
  chartTimes.length = 0
  chartTemps.length = 0
  chartHums.length = 0
  for (const row of items) {
    chartTimes.push(formatTimestamp(row.ts, includeDate))
    chartTemps.push(row.temperature)
    chartHums.push(row.humidity)
  }
  renderChart()
}

const switchRange = async (rangeKey) => {
  activeRange.value = rangeKey
  try {
    const res = await fetch(`${HTTP_BASE}/api/history?range=${rangeKey}`)
    const data = await res.json()
    loadHistoryList(data.items || [], rangeKey === '24h' || rangeKey === '7d')
  } catch (e) {
    showToast('拉取历史数据失败，请检查后端服务', 'error')
  }
}

const exportCsv = () => {
  const rangeParam = activeRange.value === 'realtime' ? '24h' : activeRange.value
  window.open(`${HTTP_BASE}/api/export.csv?range=${rangeParam}`, '_blank')
  showToast('正在导出 CSV 历史数据...', 'success')
}

// 同步配置
const applyServerConfig = (cfg) => {
  if (!cfg) return
  if (!isEditingConfig.value) {
    if (cfg.t_min !== undefined) configTMin.value = cfg.t_min
    if (cfg.t_max !== undefined) configTMax.value = cfg.t_max
    if (cfg.h_min !== undefined) configHMin.value = cfg.h_min
    if (cfg.h_max !== undefined) configHMax.value = cfg.h_max
  }
  if (cfg.relay_mode !== undefined) relayMode.value = cfg.relay_mode
  if (cfg.relay_manual !== undefined) relayManual.value = Boolean(cfg.relay_manual)
}

const applyServerNotify = (n) => {
  if (!n || isEditingNotify.value) return
  if (n.enabled !== undefined) notifyEnabled.value = Boolean(n.enabled)
  if (n.bark_url !== undefined) notifyBarkUrl.value = n.bark_url
  if (n.webhook_url !== undefined) notifyWebhookUrl.value = n.webhook_url
  if (n.cooldown_min !== undefined) notifyCooldownMin.value = n.cooldown_min
}

// WebSocket 连接与自动重连
let ws = null
let reconnectTimer = null
let isUnmounted = false

const connectWs = () => {
  if (isUnmounted) return
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return
  }
  clearTimeout(reconnectTimer)
  ws = new WebSocket(WS_URL)

  ws.onopen = () => {
    wsConnected.value = true
  }

  ws.onmessage = (event) => {
    try {
      const msg = JSON.parse(event.data)

      if (msg.type === 'init') {
        deviceOnline.value = Boolean(msg.device_online)
        lastSeenTs.value = msg.last_seen || 0
        applyServerConfig(msg.config)
        applyServerNotify(msg.notify)
        if (msg.latest) {
          temperature.value = msg.latest.temperature
          humidity.value = msg.latest.humidity
          systemState.value = msg.latest.state || 'NORMAL'
          relayOn.value = Boolean(msg.latest.relay_on)
          deviceIp.value = msg.latest.ip || ''
        }
        alarms.value = msg.alarms || []
        if (activeRange.value === 'realtime') {
          loadHistoryList(msg.history || [], false)
        }
      } else if (msg.type === 'telemetry') {
        deviceOnline.value = Boolean(msg.device_online)
        lastSeenTs.value = msg.last_seen || 0
        const d = msg.data
        temperature.value = d.temperature
        humidity.value = d.humidity
        systemState.value = d.state || 'NORMAL'
        relayOn.value = Boolean(d.relay_on)
        if (d.ip) deviceIp.value = d.ip
        applyServerConfig(msg.config)

        if (activeRange.value === 'realtime') {
          if (chartTimes.length >= 60) {
            chartTimes.shift()
            chartTemps.shift()
            chartHums.shift()
          }
          chartTimes.push(formatTimestamp(d.ts, false))
          chartTemps.push(d.temperature)
          chartHums.push(d.humidity)
          renderChart()
        }

        if (msg.alarm_event) {
          alarms.value.unshift(msg.alarm_event)
          if (alarms.value.length > 50) alarms.value.pop()
          showToast(msg.alarm_event.message, 'error')
        }
      } else if (msg.type === 'status') {
        deviceOnline.value = Boolean(msg.device_online)
        lastSeenTs.value = msg.last_seen || lastSeenTs.value
        if (!deviceOnline.value) {
          showToast('ESP32 设备心跳超时，已离线', 'error')
        }
      } else if (msg.type === 'config_updated') {
        applyServerConfig(msg.config)
        renderChart()
      } else if (msg.type === 'notify_updated') {
        applyServerNotify(msg.notify)
      } else if (msg.type === 'notify_test_result') {
        isTestingNotify.value = false
        showToast(msg.detail || (msg.ok ? '测试推送成功' : '测试推送失败'), msg.ok ? 'success' : 'error')
      }
    } catch (e) {
      console.error('WS消息解析失败:', e)
    }
  }

  ws.onclose = (ev) => {
    wsConnected.value = false
    console.warn('WebSocket 断开:', ev.code, ev.reason)
    if (!isUnmounted) {
      reconnectTimer = setTimeout(connectWs, 3000)
    }
  }
}

const sendConfig = () => {
  if (Number(configTMin.value) >= Number(configTMax.value)) {
    showToast('温度下限必须小于上限', 'error')
    return
  }
  if (Number(configHMin.value) >= Number(configHMax.value)) {
    showToast('湿度下限必须小于上限', 'error')
    return
  }
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast('WebSocket 未连接，无法下发配置', 'error')
    return
  }
  ws.send(
    JSON.stringify({
      action: 'set_config',
      t_min: Number(configTMin.value),
      t_max: Number(configTMax.value),
      h_min: Number(configHMin.value),
      h_max: Number(configHMax.value),
    })
  )
  isEditingConfig.value = false
  showToast('阈值配置已下发至 ESP32', 'success')
}

const sendRelayControl = (mode, manualState) => {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast('WebSocket 未连接，无法控制继电器', 'error')
    return
  }
  relayMode.value = mode
  relayManual.value = manualState
  ws.send(
    JSON.stringify({
      action: 'set_relay',
      relay_mode: mode,
      relay_manual: manualState,
    })
  )
  const label = mode === 'AUTO' ? '已切换为自动温湿联动模式' : manualState ? '已手动开启继电器' : '已手动关闭继电器'
  showToast(label, 'success')
}

const saveNotifyConfig = () => {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast('WebSocket 未连接，无法保存推送配置', 'error')
    return
  }
  ws.send(
    JSON.stringify({
      action: 'set_notify',
      enabled: notifyEnabled.value,
      bark_url: notifyBarkUrl.value.trim(),
      webhook_url: notifyWebhookUrl.value.trim(),
      cooldown_min: Math.max(1, Number(notifyCooldownMin.value) || 10),
    })
  )
  isEditingNotify.value = false
  showToast('手机推送配置已保存', 'success')
}

const sendTestNotify = () => {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast('WebSocket 未连接，无法测试推送', 'error')
    return
  }
  saveNotifyConfig()
  isTestingNotify.value = true
  ws.send(JSON.stringify({ action: 'test_notify' }))
}

const handleResize = () => {
  chart && chart.resize()
}

onMounted(() => {
  const dom = document.getElementById('main-chart')
  chart = echarts.init(dom)
  renderChart()
  connectWs()
  window.addEventListener('resize', handleResize)
})

onBeforeUnmount(() => {
  isUnmounted = true
  clearTimeout(reconnectTimer)
  window.removeEventListener('resize', handleResize)
  ws && ws.close()
  chart && chart.dispose()
})
</script>

<template>
  <div class="page">
    <!-- Toast 容器 -->
    <div class="toast-stack">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="`toast-${t.type}`">
        {{ t.text }}
      </div>
    </div>

    <!-- 顶部栏 -->
    <header class="topbar">
      <div class="brand">
        <div class="brand-dot" :class="{ online: deviceOnline }"></div>
        <div>
          <h1>ESP32 智能温控箱监控中心</h1>
          <p class="subtitle">
            <span>最近上报：{{ lastSeenText }}</span>
            <span v-if="deviceIp" class="sep">·</span>
            <span v-if="deviceIp">设备 IP：{{ deviceIp }}</span>
          </p>
        </div>
      </div>

      <div class="status-pills">
        <span class="pill" :class="wsConnected ? 'pill-ok' : 'pill-err'">
          <i class="dot"></i>
          {{ wsConnected ? '服务已连接' : '服务重连中...' }}
        </span>
        <span class="pill" :class="deviceOnline ? 'pill-ok' : 'pill-warn'">
          <i class="dot"></i>
          {{ deviceOnline ? 'ESP32 在线' : 'ESP32 离线' }}
        </span>
      </div>
    </header>

    <!-- 核心 KPI + 继电器控制区 -->
    <section class="kpi-grid">
      <!-- 温度卡片 -->
      <div class="panel kpi-card" :class="{ 'is-alarm': isTempAlarm }">
        <div class="kpi-head">
          <span class="kpi-label">实时温度</span>
          <span class="badge badge-orange">区间 {{ configTMin }}~{{ configTMax }}℃</span>
        </div>
        <div class="kpi-value text-orange">
          {{ temperature !== null ? temperature : '--' }}
          <span class="unit">℃</span>
        </div>
        <div class="kpi-foot">
          <span v-if="isTempAlarm" class="alarm-tag">⚠️ {{ tempAlarmText }}</span>
          <span v-else class="ok-tag">状态正常</span>
        </div>
      </div>

      <!-- 湿度卡片 -->
      <div class="panel kpi-card" :class="{ 'is-alarm': isHumAlarm }">
        <div class="kpi-head">
          <span class="kpi-label">实时湿度</span>
          <span class="badge badge-cyan">区间 {{ configHMin }}~{{ configHMax }}%</span>
        </div>
        <div class="kpi-value text-cyan">
          {{ humidity !== null ? humidity : '--' }}
          <span class="unit">%</span>
        </div>
        <div class="kpi-foot">
          <span v-if="isHumAlarm" class="alarm-tag">⚠️ {{ humAlarmText }}</span>
          <span v-else class="ok-tag">状态正常</span>
        </div>
      </div>

      <!-- 继电器控制卡片 -->
      <div class="panel relay-card">
        <div class="kpi-head">
          <span class="kpi-label">继电器执行器 (GPIO 5)</span>
          <span class="badge" :class="relayOn ? 'badge-green' : 'badge-muted'">
            {{ relayOn ? '运行中 ON' : '已关闭 OFF' }}
          </span>
        </div>

        <div class="mode-switch">
          <button
            class="seg-btn"
            :class="{ active: relayMode === 'AUTO' }"
            @click="sendRelayControl('AUTO', false)"
          >
            自动联动 (AUTO)
          </button>
          <button
            class="seg-btn"
            :class="{ active: relayMode === 'MANUAL' }"
            @click="sendRelayControl('MANUAL', relayOn)"
          >
            手动控制 (MAN)
          </button>
        </div>

        <div v-if="relayMode === 'MANUAL'" class="manual-actions">
          <button
            class="action-btn btn-on"
            :class="{ current: relayManual }"
            @click="sendRelayControl('MANUAL', true)"
          >
            强制开启
          </button>
          <button
            class="action-btn btn-off"
            :class="{ current: !relayManual }"
            @click="sendRelayControl('MANUAL', false)"
          >
            强制关闭
          </button>
        </div>
        <p v-else class="auto-hint">
          自动策略：超 {{ configTMax }}℃ 或 {{ configHMax }}% 开启，回落至
          {{ configTMax - 1 }}℃ 且 {{ configHMax - 3 }}% 关闭
        </p>
      </div>
    </section>

    <!-- 阈值配置面板 -->
    <section class="panel config-bar">
      <div class="config-title">告警阈值配置（双向同步至 ESP32 Flash）</div>
      <div class="config-controls">
        <div class="field">
          <label>温度范围 (℃)</label>
          <div class="range-inputs">
            <input type="number" v-model="configTMin" @focus="isEditingConfig = true" />
            <span>—</span>
            <input type="number" v-model="configTMax" @focus="isEditingConfig = true" />
          </div>
        </div>
        <div class="field">
          <label>湿度范围 (%)</label>
          <div class="range-inputs">
            <input type="number" v-model="configHMin" @focus="isEditingConfig = true" />
            <span>—</span>
            <input type="number" v-model="configHMax" @focus="isEditingConfig = true" />
          </div>
        </div>
        <button class="primary-btn" @click="sendConfig">下发并保存</button>
      </div>
    </section>

    <!-- 手机告警推送配置面板 -->
    <section class="panel notify-panel">
      <div class="panel-header">
        <div class="notify-head-left">
          <h2>📱 手机告警推送（Bark / 飞书 / 钉钉 / 企微）</h2>
          <label class="switch-label">
            <input type="checkbox" v-model="notifyEnabled" @change="saveNotifyConfig" />
            <span>{{ notifyEnabled ? '已启用' : '已暂停' }}</span>
          </label>
        </div>
        <div class="notify-actions">
          <button class="export-btn" :disabled="isTestingNotify" @click="sendTestNotify">
            {{ isTestingNotify ? '发送中...' : '发送测试通知' }}
          </button>
          <button class="primary-btn" @click="saveNotifyConfig">保存推送配置</button>
        </div>
      </div>

      <div class="notify-grid">
        <div class="notify-field">
          <label>Bark 推送链接（iPhone）</label>
          <input
            type="text"
            v-model="notifyBarkUrl"
            placeholder="例如：https://api.day.app/你的专属Key"
            @focus="isEditingNotify = true"
          />
        </div>
        <div class="notify-field">
          <label>飞书 / 钉钉 / 企业微信机器人 Webhook</label>
          <input
            type="text"
            v-model="notifyWebhookUrl"
            placeholder="粘贴群机器人 Webhook URL（自动识别平台）"
            @focus="isEditingNotify = true"
          />
        </div>
        <div class="notify-field notify-cooldown">
          <label>防轰炸冷却 (分钟)</label>
          <input
            type="number"
            min="1"
            max="1440"
            v-model="notifyCooldownMin"
            @focus="isEditingNotify = true"
          />
        </div>
      </div>
    </section>

    <!-- 历史趋势图表 -->
    <section class="panel chart-panel">
      <div class="panel-header">
        <h2>温湿度历史趋势曲线</h2>
        <div class="chart-tools">
          <div class="range-tabs">
            <button
              v-for="tab in [
                { key: 'realtime', label: '实时' },
                { key: '1h', label: '近 1 小时' },
                { key: '24h', label: '近 24 小时' },
                { key: '7d', label: '近 7 天' },
              ]"
              :key="tab.key"
              class="tab-btn"
              :class="{ active: activeRange === tab.key }"
              @click="switchRange(tab.key)"
            >
              {{ tab.label }}
            </button>
          </div>
          <button class="export-btn" @click="exportCsv">导出 CSV</button>
        </div>
      </div>
      <div id="main-chart" class="chart-box"></div>
    </section>

    <!-- 告警事件日志 -->
    <section class="panel log-panel">
      <div class="panel-header">
        <h2>最近告警事件日志</h2>
        <span class="log-count">共 {{ alarms.length }} 条记录</span>
      </div>
      <div v-if="alarms.length === 0" class="empty-log">暂无告警记录，环境指标一切正常</div>
      <div v-else class="log-table-wrap">
        <table class="log-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>告警类型</th>
              <th>温度</th>
              <th>湿度</th>
              <th>详情说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in alarms" :key="item.id">
              <td class="mono">{{ formatTimestamp(item.ts, true) }}</td>
              <td><span class="badge badge-red">{{ item.state }}</span></td>
              <td class="mono text-orange">{{ item.temperature }} ℃</td>
              <td class="mono text-cyan">{{ item.humidity }} %</td>
              <td>{{ item.message }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.page {
  max-width: 1180px;
  margin: 0 auto;
  padding: 24px 20px 48px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* Toast */
.toast-stack {
  position: fixed;
  top: 20px;
  right: 20px;
  z-index: 999;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.toast {
  padding: 10px 16px;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 500;
  backdrop-filter: blur(10px);
  box-shadow: 0 10px 25px rgba(0, 0, 0, 0.35);
  border: 1px solid rgba(148, 163, 184, 0.2);
}
.toast-success { background: rgba(22, 101, 52, 0.92); color: #dcfce7; border-color: rgba(34, 197, 94, 0.45); }
.toast-error { background: rgba(127, 29, 29, 0.92); color: #fee2e2; border-color: rgba(239, 68, 68, 0.5); }
.toast-info { background: rgba(30, 41, 59, 0.92); color: #e2e8f0; }

/* Topbar */
.topbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
  padding: 16px 20px;
  background: linear-gradient(135deg, #13213a 0%, #0f172a 100%);
  border: 1px solid var(--border-subtle);
  border-radius: 14px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 14px;
}
.brand-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #64748b;
  box-shadow: 0 0 0 4px rgba(100, 116, 139, 0.2);
}
.brand-dot.online {
  background: #22c55e;
  box-shadow: 0 0 12px rgba(34, 197, 94, 0.75);
}
.brand h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  letter-spacing: 0.3px;
}
.subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-secondary);
}
.sep { margin: 0 8px; }

.status-pills {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 6px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid transparent;
}
.pill .dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}
.pill-ok { background: rgba(34, 197, 94, 0.14); color: #4ade80; border-color: rgba(34, 197, 94, 0.3); }
.pill-warn { background: rgba(245, 158, 11, 0.14); color: #fbbf24; border-color: rgba(245, 158, 11, 0.3); }
.pill-err { background: rgba(239, 68, 68, 0.14); color: #f87171; border-color: rgba(239, 68, 68, 0.3); }

/* Panels */
.panel {
  background: var(--bg-card);
  border: 1px solid var(--border-subtle);
  border-radius: 14px;
  padding: 18px 20px;
}

/* KPI Grid */
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
@media (max-width: 860px) {
  .kpi-grid { grid-template-columns: 1fr; }
}

.kpi-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 154px;
  transition: border-color 0.25s, box-shadow 0.25s;
}
.kpi-card.is-alarm {
  border-color: rgba(239, 68, 68, 0.65);
  background: linear-gradient(160deg, rgba(127, 29, 29, 0.35), var(--bg-card));
  animation: pulseAlarm 1.6s infinite;
}
@keyframes pulseAlarm {
  0%, 100% { box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.25); }
  50% { box-shadow: 0 0 18px 2px rgba(239, 68, 68, 0.35); }
}

.kpi-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.kpi-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}
.kpi-value {
  font-size: 46px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
  margin: 12px 0 8px;
}
.unit {
  font-size: 18px;
  font-weight: 500;
  opacity: 0.75;
  margin-left: 2px;
}
.text-orange { color: #fb923c; }
.text-cyan { color: #22d3ee; }

.kpi-foot { font-size: 12px; }
.ok-tag { color: #4ade80; }
.alarm-tag { color: #fca5a5; font-weight: 600; }

.badge {
  font-size: 11px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 999px;
}
.badge-orange { background: rgba(249, 115, 22, 0.16); color: #fdba74; }
.badge-cyan { background: rgba(6, 182, 212, 0.16); color: #67e8f9; }
.badge-green { background: rgba(34, 197, 94, 0.18); color: #4ade80; }
.badge-red { background: rgba(239, 68, 68, 0.18); color: #fca5a5; }
.badge-muted { background: rgba(148, 163, 184, 0.14); color: #94a3b8; }

/* Relay Card */
.relay-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 12px;
}
.mode-switch {
  display: grid;
  grid-template-columns: 1fr 1fr;
  background: #0b1220;
  padding: 4px;
  border-radius: 10px;
  border: 1px solid var(--border-subtle);
  gap: 4px;
}
.seg-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  padding: 8px 6px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
}
.seg-btn.active {
  background: #2563eb;
  color: #fff;
}
.manual-actions {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.action-btn {
  padding: 9px 10px;
  border-radius: 8px;
  border: 1px solid var(--border-subtle);
  background: #0f172a;
  color: var(--text-primary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s;
}
.btn-on:hover, .btn-on.current {
  background: rgba(34, 197, 94, 0.22);
  border-color: #22c55e;
  color: #4ade80;
}
.btn-off:hover, .btn-off.current {
  background: rgba(239, 68, 68, 0.2);
  border-color: #ef4444;
  color: #fca5a5;
}
.auto-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-secondary);
}

/* Config Bar */
.config-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
}
.config-title {
  font-size: 14px;
  font-weight: 600;
}
.config-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 16px;
}
.field {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}
.range-inputs {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.range-inputs input {
  width: 64px;
  padding: 6px 8px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: #0b1220;
  color: #f8fafc;
  text-align: center;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.range-inputs input:focus {
  outline: none;
  border-color: #3b82f6;
}
.primary-btn {
  padding: 8px 18px;
  border-radius: 8px;
  border: none;
  background: linear-gradient(135deg, #2563eb, #0284c7);
  color: #fff;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.primary-btn:hover { filter: brightness(1.1); }

/* Notify Panel */
.notify-head-left {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.switch-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-secondary);
  cursor: pointer;
}
.switch-label input {
  accent-color: #22c55e;
  width: 15px;
  height: 15px;
}
.notify-actions {
  display: flex;
  gap: 10px;
  align-items: center;
}
.notify-grid {
  display: grid;
  grid-template-columns: 1fr 1fr 140px;
  gap: 12px;
}
@media (max-width: 860px) {
  .notify-grid { grid-template-columns: 1fr; }
}
.notify-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.notify-field label {
  font-size: 12px;
  color: var(--text-secondary);
}
.notify-field input {
  padding: 8px 10px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: #0b1220;
  color: #f8fafc;
  font-size: 13px;
}
.notify-field input:focus {
  outline: none;
  border-color: #3b82f6;
}

/* Chart Panel */
.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 12px;
}
.panel-header h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}
.chart-tools {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.range-tabs {
  display: inline-flex;
  background: #0b1220;
  padding: 3px;
  border-radius: 9px;
  border: 1px solid var(--border-subtle);
}
.tab-btn {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  padding: 5px 12px;
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
}
.tab-btn.active {
  background: #1e3a8a;
  color: #fff;
  font-weight: 600;
}
.export-btn {
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid rgba(56, 189, 248, 0.35);
  background: rgba(6, 182, 212, 0.12);
  color: #67e8f9;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.export-btn:hover { background: rgba(6, 182, 212, 0.24); }
.chart-box {
  width: 100%;
  height: 310px;
}

/* Alarm Logs */
.log-count {
  font-size: 12px;
  color: var(--text-secondary);
}
.empty-log {
  text-align: center;
  padding: 24px 0;
  color: var(--text-secondary);
  font-size: 13px;
}
.log-table-wrap {
  overflow-x: auto;
}
.log-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.log-table th,
.log-table td {
  text-align: left;
  padding: 10px 12px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.1);
}
.log-table th {
  color: var(--text-secondary);
  font-weight: 600;
  font-size: 12px;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-variant-numeric: tabular-nums;
}
</style>
