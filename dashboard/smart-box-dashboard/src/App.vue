<script setup>
import { ref, computed, onMounted } from 'vue'
import * as echarts from 'echarts'

const temperature = ref('--')
const humidity = ref('--')
const connectionStatus = ref('正在连接 WebSocket...')
const isConnected = ref(false)

// 4个阈值配置 (默认区间：温度 15~30℃，湿度 40~80%)
const configTMin = ref(15)
const configTMax = ref(30)
const configHMin = ref(40)
const configHMax = ref(80)

const wsClient = ref(null)

// 计算报警状态
const isTempAlarm = computed(() => temperature.value !== '--' && (temperature.value > configTMax.value || temperature.value < configTMin.value))
const isHumAlarm = computed(() => humidity.value !== '--' && (humidity.value > configHMax.value || humidity.value < configHMin.value))

// 计算具体的报警文案
const tempAlarmText = computed(() => {
  if (temperature.value > configTMax.value) return '⚠️ 温度过高'
  if (temperature.value < configTMin.value) return '⚠️ 温度过低'
  return ''
})
const humAlarmText = computed(() => {
  if (humidity.value > configHMax.value) return '⚠️ 湿度过高'
  if (humidity.value < configHMin.value) return '⚠️ 湿度过低'
  return ''
})

let myChart = null
const timeList = []
const tempDataList = []
const humDataList = []

// 下发 4 个配置参数
const sendConfig = () => {
  if (wsClient.value && wsClient.value.readyState === WebSocket.OPEN) {
    const payload = {
      action: "set_config",
      t_min: configTMin.value,
      t_max: configTMax.value,
      h_min: configHMin.value,
      h_max: configHMax.value
    }
    wsClient.value.send(JSON.stringify(payload))
    alert('阈值配置已通过 WebSocket 下发！')
  } else {
    alert('WebSocket 未连接，无法下发配置！')
  }
}

onMounted(() => {
  const chartDom = document.getElementById('main-chart')
  myChart = echarts.init(chartDom)

  const option = {
    title: { text: '环境温湿度实时曲线', left: 'center', textStyle: { fontSize: 14 }, top: 10 },
    tooltip: { trigger: 'axis' },
    legend: { data: ['温度 (℃)', '湿度 (%)'], top: 35 },
    xAxis: { type: 'category', boundaryGap: false, data: timeList },
    yAxis: { type: 'value' },
    series: [
      { name: '温度 (℃)', type: 'line', data: tempDataList, smooth: true, itemStyle: { color: '#ff7675' } },
      { name: '湿度 (%)', type: 'line', data: humDataList, smooth: true, itemStyle: { color: '#74b9ff' } }
    ],
    grid: { left: '10%', right: '10%', bottom: '15%', top: '25%' }
  }
  myChart.setOption(option)

  wsClient.value = new WebSocket('ws://localhost:8765')
  wsClient.value.onopen = () => {
    connectionStatus.value = '已连接'
    isConnected.value = true
  }
  wsClient.value.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data)
      if (data.temperature !== undefined && data.humidity !== undefined) {
        temperature.value = data.temperature
        humidity.value = data.humidity

        const now = new Date().toLocaleTimeString()
        if (timeList.length >= 20) {
          timeList.shift()
          tempDataList.shift()
          humDataList.shift()
        }
        timeList.push(now)
        tempDataList.push(data.temperature)
        humDataList.push(data.humidity)

        myChart.setOption({
          xAxis: { data: timeList },
          series: [ { data: tempDataList }, { data: humDataList } ]
        })
      }
    } catch (e) {
      console.error('解析失败:', e)
    }
  }
  wsClient.value.onclose = () => {
    connectionStatus.value = '连接断开'
    isConnected.value = false
  }
})
</script>

<template>
  <div class="dashboard-container">
    <div class="card">
      <h2>🌱 智能微型测试箱监控大屏</h2>

      <div class="status-bar" :class="{ 'connected': isConnected, 'disconnected': !isConnected }">
        {{ connectionStatus }}
      </div>

      <div class="data-grid">
        <div class="data-box" :class="{ 'alarm-box': isTempAlarm }">
          <span class="label">实时温度</span>
          <span class="value">{{ temperature }} <small>℃</small></span>
          <div v-if="isTempAlarm" class="alarm-text">{{ tempAlarmText }}</div>
        </div>

        <div class="data-box" :class="{ 'alarm-box': isHumAlarm }">
          <span class="label">实时湿度</span>
          <span class="value">{{ humidity }} <small>%</small></span>
          <div v-if="isHumAlarm" class="alarm-text">{{ humAlarmText }}</div>
        </div>
      </div>

      <!-- 更新后的控制面板：支持上下限区间 -->
      <div class="control-panel">
        <div class="input-group">
          <label>温度(℃):</label>
          <input type="number" v-model="configTMin" class="small-input" /> -
          <input type="number" v-model="configTMax" class="small-input" />
        </div>
        <div class="input-group">
          <label>湿度(%):</label>
          <input type="number" v-model="configHMin" class="small-input" /> -
          <input type="number" v-model="configHMax" class="small-input" />
        </div>
        <button class="save-btn" @click="sendConfig">下发配置</button>
      </div>

      <div id="main-chart" style="width: 100%; height: 250px; margin-top: 15px;"></div>
    </div>
  </div>
</template>

<style scoped>
/* 保持原有样式，仅替换/新增以下部分 */
.dashboard-container { font-family: Arial, sans-serif; background-color: #f4f4f9; min-height: 100vh; display: flex; justify-content: center; align-items: center; margin: 0; padding: 20px; }
.card { background: white; padding: 30px; border-radius: 12px; box-shadow: 0 4px 15px rgba(0, 0, 0, 0.1); width: 550px; text-align: center; }
h2 { color: #333; margin-bottom: 15px; font-size: 20px; }
.status-bar { font-size: 13px; padding: 6px; border-radius: 6px; margin-bottom: 15px; font-weight: bold; }
.connected { background-color: #e8f5e9; color: #2e7d32; }
.disconnected { background-color: #ffebee; color: #c62828; }
.data-grid { display: flex; justify-content: space-around; gap: 15px; margin-bottom: 20px; }
.data-box { background: #f9f9fb; flex: 1; padding: 15px; border-radius: 8px; border: 1px solid #eee; transition: all 0.3s ease; position: relative; }
.label { display: block; font-size: 12px; color: #666; margin-bottom: 5px; }
.value { font-size: 28px; font-weight: bold; color: #2c3e50; }
.value small { font-size: 14px; font-weight: normal; color: #888; }
.alarm-box { background-color: #fff0f0; border-color: #ffcccc; box-shadow: 0 0 10px rgba(255, 0, 0, 0.2); animation: pulse 1.5s infinite; }
.alarm-text { color: #d63031; font-size: 12px; font-weight: bold; margin-top: 8px; }

@keyframes pulse {
  0% { box-shadow: 0 0 0 0 rgba(255, 118, 117, 0.4); }
  70% { box-shadow: 0 0 0 10px rgba(255, 118, 117, 0); }
  100% { box-shadow: 0 0 0 0 rgba(255, 118, 117, 0); }
}

.control-panel { display: flex; justify-content: space-between; align-items: center; background: #fdfdfd; padding: 10px; border-radius: 8px; border: 1px dashed #ccc; font-size: 13px; }
.input-group label { color: #555; margin-right: 2px; }
.small-input { width: 45px; padding: 4px; border: 1px solid #ccc; border-radius: 4px; text-align: center; font-size: 12px; }
.save-btn { background-color: #0984e3; color: white; border: none; padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 12px; font-weight: bold; }
.save-btn:hover { background-color: #74b9ff; }
</style>