<script setup lang="ts">
import { onLaunch } from '@dcloudio/uni-app'

onLaunch(() => {
  // 初始化仅保留轻量挂载，不在启动阶段触发网络阻塞
})
</script>

<style lang="scss">
@import '@/styles/theme.scss';

page {
  background: $paper-bg;
  color: $ink-primary;
  font-family: -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif;
}
</style>
