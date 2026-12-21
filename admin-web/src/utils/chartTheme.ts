import * as echarts from 'echarts/core'
import { BarChart, LineChart, PieChart } from 'echarts/charts'
import {
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TitleComponent,
  TooltipComponent,
} from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { EChartsCoreOption } from 'echarts/core'

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  MarkLineComponent,
  TitleComponent,
  CanvasRenderer,
])

export const CHART_COLORS = {
  indigo: '#2F4F8F',
  indigoSoft: '#6B86C4',
  emerald: '#1F6F54',
  amber: '#9A6311',
  crimson: '#B42318',
  slate: '#64748B',
  muted: '#94A3B8',
  grid: '#E2E8F0',
  text: '#1E293B',
  subtext: '#475569',
} as const

export const CHART_FONT_FAMILY =
  "'Inter', 'PingFang SC', 'Microsoft YaHei', system-ui, -apple-system, sans-serif"

export { echarts, type EChartsCoreOption }
