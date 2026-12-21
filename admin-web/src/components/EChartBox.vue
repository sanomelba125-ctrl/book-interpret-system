<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { echarts, type EChartsCoreOption } from '@/utils/chartTheme'

const props = withDefaults(
  defineProps<{
    option: EChartsCoreOption | null
    height?: string
    emptyText?: string
  }>(),
  {
    height: '300px',
    emptyText: '暂无可视化数据',
  },
)

const containerRef = ref<HTMLDivElement | null>(null)
let instance: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

function renderChart(): void {
  if (!containerRef.value || !props.option) {
    if (instance) {
      instance.clear()
    }
    return
  }
  if (!instance) {
    instance = echarts.init(containerRef.value)
  }
  instance.setOption(props.option, { notMerge: true })
  instance.resize()
}

watch(
  () => props.option,
  () => {
    renderChart()
  },
  { deep: true },
)

onMounted(() => {
  renderChart()
  if (containerRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => {
      instance?.resize()
    })
    resizeObserver.observe(containerRef.value)
  }
})

onBeforeUnmount(() => {
  if (resizeObserver) {
    resizeObserver.disconnect()
    resizeObserver = null
  }
  if (instance) {
    instance.dispose()
    instance = null
  }
})
</script>

<template>
  <div class="echart-box" :style="{ height }">
    <div v-show="option !== null" ref="containerRef" class="echart-canvas" />
    <div v-if="option === null" class="echart-empty">{{ emptyText }}</div>
  </div>
</template>

<style scoped>
.echart-box {
  width: 100%;
  position: relative;
}

.echart-canvas {
  width: 100%;
  height: 100%;
}

.echart-empty {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  font-size: 13px;
  border: 1px dashed var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
}
</style>
