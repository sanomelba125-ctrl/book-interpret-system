<script setup lang="ts">
import { computed } from 'vue'
import { type ReaderTheme, useSettingsStore } from '@/stores/settings'
import type { CritiqueCardDto, VerdictType } from '@/types/api'
import { VERDICT_LABEL } from '@/utils/copyright'
import { isSafeHttpsUrl, openExternalHttpsUrl } from '@/utils/url'

interface Props {
  cards: CritiqueCardDto[]
  theme?: ReaderTheme
}

const props = defineProps<Props>()
const settings = useSettingsStore()

const themeClass = computed(() => `theme-${props.theme ?? settings.readerTheme}`)

function getVerdictLabel(verdict: VerdictType): string {
  return VERDICT_LABEL[verdict] ?? verdict
}

function getVerdictClass(verdict: VerdictType): string {
  switch (verdict) {
    case 'SUPPORTED':
      return 'verdict-supported'
    case 'DISPUTED':
      return 'verdict-disputed'
    case 'REFUTED':
      return 'verdict-refuted'
    default:
      return 'verdict-insufficient'
  }
}

function handleOpenEvidence(url: string): void {
  if (!isSafeHttpsUrl(url)) {
    return
  }
  openExternalHttpsUrl(url)
}
</script>

<template>
  <view class="critique-section" :class="themeClass">
    <view class="section-header">
      <text class="section-title">批判性核验</text>
      <text class="section-count">{{ cards.length }} 条论断</text>
    </view>

    <view v-if="!cards.length" class="empty-card">
      <text class="empty-text">本章节暂无外部文献批判核验卡</text>
    </view>

    <view v-else class="card-list">
      <view v-for="card in cards" :key="card.cardId" class="critique-card">
        <view class="card-top">
          <view class="verdict-pill" :class="getVerdictClass(card.verdict)">
            <text class="verdict-text">{{ getVerdictLabel(card.verdict) }}</text>
          </view>
          <text class="card-id">{{ card.cardId }}</text>
        </view>

        <text class="claim-text">{{ card.claimText }}</text>

        <view class="skeleton-box">
          <view class="skeleton-row">
            <text class="skeleton-label">前提</text>
            <text class="skeleton-value">{{ card.argumentSkeleton.premise || '—' }}</text>
          </view>
          <view class="skeleton-row">
            <text class="skeleton-label">证据类型</text>
            <text class="skeleton-value">{{ card.argumentSkeleton.evidenceType || '—' }}</text>
          </view>
          <view class="skeleton-row last-row">
            <text class="skeleton-label">结论</text>
            <text class="skeleton-value">{{ card.argumentSkeleton.conclusion || '—' }}</text>
          </view>
        </view>

        <view v-if="card.reasoning && card.reasoning.trim()" class="reasoning-box">
          <text class="reasoning-label">裁决说明</text>
          <text class="reasoning-text">{{ card.reasoning }}</text>
        </view>

        <view v-if="card.evidences.length" class="evidence-section">
          <text class="evidence-heading">核验来源（{{ card.evidences.length }}）</text>
          <view v-for="ev in card.evidences" :key="ev.evidenceId" class="evidence-item">
            <view class="evidence-meta">
              <text class="source-tag">{{ ev.source }}</text>
              <text v-if="ev.relevanceScore != null" class="score-tag">
                相关度 {{ ev.relevanceScore.toFixed(2) }}
              </text>
            </view>
            <text class="evidence-title">{{ ev.title }}</text>
            <text v-if="ev.snippet && ev.snippet.trim()" class="evidence-snippet">
              {{ ev.snippet }}
            </text>
            <view
              v-if="isSafeHttpsUrl(ev.url)"
              class="link-btn"
              @tap="handleOpenEvidence(ev.url)"
            >
              <text class="link-btn-text">打开 HTTPS 原文链接</text>
            </view>
            <text v-else class="unsafe-link-note">链接未通过 HTTPS 安全校验，已禁用跳转</text>
          </view>
        </view>
      </view>
    </view>
  </view>
</template>

<style lang="scss" scoped>
.critique-section {
  --bg: #faf8f4;
  --surface: #ffffff;
  --border: #e7e2d8;
  --ink: #1f2937;
  --ink-sub: #4b5563;
  --ink-muted: #6b7280;
  --accent: #2f4f8f;
  --ok-bg: #ecfdf5;
  --ok-text: #1f6f54;
  --warn-bg: #fffbeb;
  --warn-text: #9a6311;
  --err-bg: #fef2f2;
  --err-text: #b42318;
  --mute-bg: #f3f1ec;
  --mute-text: #57534e;

  margin-top: 28rpx;
  display: flex;
  flex-direction: column;
  gap: 18rpx;
}

.critique-section.theme-sepia {
  --bg: #f4ece0;
  --surface: #fbf6ec;
  --border: #dfd3be;
  --ink: #3c2f23;
  --ink-sub: #5c4b3a;
  --ink-muted: #7a6855;
  --accent: #6c4a2b;
  --mute-bg: #ece0cc;
  --mute-text: #655543;
}

.critique-section.theme-night {
  --bg: #16181d;
  --surface: #1f232b;
  --border: #2f3542;
  --ink: #e5e7eb;
  --ink-sub: #cbd5e1;
  --ink-muted: #94a3b8;
  --accent: #7da2e8;
  --ok-bg: #153126;
  --ok-text: #7bd6ae;
  --warn-bg: #362916;
  --warn-text: #f3c677;
  --err-bg: #381d1d;
  --err-text: #f49b94;
  --mute-bg: #272c36;
  --mute-text: #9aa5b5;
}

.section-header {
  display: flex;
  flex-direction: row;
  align-items: baseline;
  justify-content: space-between;
  padding-bottom: 10rpx;
  border-bottom: 1px solid var(--border);
}

.section-title {
  font-size: 32rpx;
  font-weight: 600;
  color: var(--ink);
}

.section-count {
  font-size: 24rpx;
  color: var(--ink-muted);
}

.empty-card {
  padding: 28rpx 24rpx;
  border-radius: 14rpx;
  border: 1px solid var(--border);
  background: var(--surface);
}

.empty-text {
  font-size: 26rpx;
  color: var(--ink-muted);
}

.card-list {
  display: flex;
  flex-direction: column;
  gap: 20rpx;
}

.critique-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 16rpx;
  padding: 24rpx;
  display: flex;
  flex-direction: column;
  gap: 16rpx;
}

.card-top {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12rpx;
}

.verdict-pill {
  padding: 6rpx 16rpx;
  border-radius: 999rpx;
}

.verdict-text {
  font-size: 22rpx;
  font-weight: 600;
}

.verdict-supported {
  background: var(--ok-bg);
  color: var(--ok-text);
}

.verdict-disputed {
  background: var(--warn-bg);
  color: var(--warn-text);
}

.verdict-refuted {
  background: var(--err-bg);
  color: var(--err-text);
}

.verdict-insufficient {
  background: var(--mute-bg);
  color: var(--mute-text);
}

.card-id {
  font-size: 22rpx;
  color: var(--ink-muted);
}

.claim-text {
  font-size: 29rpx;
  font-weight: 500;
  line-height: 1.6;
  color: var(--ink);
}

.skeleton-box {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 12rpx;
  padding: 4rpx 18rpx;
}

.skeleton-row {
  display: flex;
  flex-direction: row;
  align-items: flex-start;
  gap: 16rpx;
  padding: 14rpx 0;
  border-bottom: 1px solid var(--border);
}

.skeleton-row.last-row {
  border-bottom: none;
}

.skeleton-label {
  width: 112rpx;
  flex-shrink: 0;
  font-size: 23rpx;
  font-weight: 600;
  color: var(--ink-muted);
  line-height: 1.55;
}

.skeleton-value {
  flex: 1;
  min-width: 0;
  font-size: 25rpx;
  line-height: 1.55;
  color: var(--ink-sub);
}

.reasoning-box {
  display: flex;
  flex-direction: column;
  gap: 6rpx;
  padding-left: 16rpx;
  border-left: 4rpx solid var(--accent);
}

.reasoning-label {
  font-size: 22rpx;
  font-weight: 600;
  color: var(--accent);
}

.reasoning-text {
  font-size: 26rpx;
  line-height: 1.65;
  color: var(--ink-sub);
}

.evidence-section {
  display: flex;
  flex-direction: column;
  gap: 12rpx;
  padding-top: 6rpx;
}

.evidence-heading {
  font-size: 24rpx;
  font-weight: 600;
  color: var(--ink-sub);
}

.evidence-item {
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 12rpx;
  padding: 16rpx 18rpx;
  display: flex;
  flex-direction: column;
  gap: 8rpx;
}

.evidence-meta {
  display: flex;
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 10rpx;
}

.source-tag {
  font-size: 21rpx;
  font-weight: 600;
  color: var(--accent);
}

.score-tag {
  font-size: 21rpx;
  color: var(--ink-muted);
}

.evidence-title {
  font-size: 26rpx;
  font-weight: 500;
  line-height: 1.5;
  color: var(--ink);
}

.evidence-snippet {
  font-size: 24rpx;
  line-height: 1.55;
  color: var(--ink-muted);
}

.link-btn {
  align-self: flex-start;
  margin-top: 4rpx;
  padding: 8rpx 16rpx;
  border-radius: 8rpx;
  border: 1px solid var(--accent);
}

.link-btn-text {
  font-size: 22rpx;
  font-weight: 500;
  color: var(--accent);
}

.unsafe-link-note {
  font-size: 22rpx;
  color: var(--ink-muted);
}
</style>
