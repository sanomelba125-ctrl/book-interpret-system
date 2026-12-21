<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  getChapterParagraphs,
  getChapterReading,
  getParagraphPreview,
} from '@/api/reading'
import type {
  ChapterParagraphsDto,
  ChapterReadingDto,
  ParagraphPreviewDto,
} from '@/types/api'
import {
  isRestrictedPolicy,
  POLICY_META,
  truncateQuote100,
  VERDICT_META,
} from '@/utils/copyright'
import { isApiError } from '@/utils/errors'
import { formatPercent } from '@/utils/time'

const route = useRoute()
const router = useRouter()

const bookId = computed(() => String(route.params.bookId ?? ''))
const chapterNo = computed(() => {
  const raw = String(route.params.chapterNo ?? '').trim()
  if (!/^\d+$/.test(raw)) return 1
  const n = Number(raw)
  return Number.isInteger(n) && n >= 1 ? n : 1
})

const loading = ref(false)
const reading = ref<ChapterReadingDto | null>(null)
const errorText = ref<string | null>(null)
const bookContentOnly = ref(false)

const isReadingRestricted = computed(
  () =>
    !reading.value ||
    reading.value.restricted ||
    isRestrictedPolicy(reading.value.copyrightPolicy),
)

const visibleBlocks = computed(() => {
  const list = reading.value?.blocks ?? []
  if (!bookContentOnly.value) return list
  return list.filter((b) => b.blockType === 'BOOK_CONTENT')
})

function isSafeHttpsUrl(url: string | null | undefined): boolean {
  if (typeof url !== 'string') return false
  const trimmed = url.trim()
  if (!trimmed) return false
  try {
    const parsed = new URL(trimmed)
    return (
      parsed.protocol === 'https:' &&
      parsed.hostname.length > 0 &&
      !parsed.username &&
      !parsed.password
    )
  } catch {
    return false
  }
}

let readingSeq = 0
let guardSeq = 0
let previewSeq = 0
let drawerSeq = 0

async function loadReading(): Promise<void> {
  const seq = ++readingSeq
  guardSeq += 1
  previewSeq += 1
  drawerSeq += 1
  checkingGuard.value = false
  guardCheckResult.value = null
  drawerVisible.value = false
  drawerLoading.value = false
  chapterParagraphs.value = null
  previewVisible.value = false
  previewLoading.value = false
  previewData.value = null
  errorText.value = null
  if (!bookId.value) {
    reading.value = null
    loading.value = false
    return
  }
  const targetBookId = bookId.value
  const targetChapterNo = chapterNo.value
  loading.value = true
  try {
    const data = await getChapterReading(targetBookId, targetChapterNo, undefined, { silent: true })
    if (seq !== readingSeq) {
      return
    }
    reading.value = data
  } catch (err) {
    if (seq !== readingSeq) {
      return
    }
    reading.value = null
    errorText.value = err instanceof Error ? err.message : '加载章节解读失败'
  } finally {
    if (seq === readingSeq) {
      loading.value = false
    }
  }
}

/* ==================== 公版原文抽屉 ==================== */
const drawerVisible = ref(false)
const drawerLoading = ref(false)
const chapterParagraphs = ref<ChapterParagraphsDto | null>(null)

async function openOriginalDrawer(): Promise<void> {
  if (isReadingRestricted.value) {
    return
  }
  const seq = ++drawerSeq
  const targetBookId = bookId.value
  const targetChapterNo = chapterNo.value
  drawerVisible.value = true
  drawerLoading.value = true
  chapterParagraphs.value = null
  try {
    const data = await getChapterParagraphs(targetBookId, targetChapterNo)
    if (seq !== drawerSeq) {
      return
    }
    chapterParagraphs.value = data
  } catch {
    if (seq === drawerSeq) {
      drawerVisible.value = false
    }
  } finally {
    if (seq === drawerSeq) {
      drawerLoading.value = false
    }
  }
}

/* ==================== 受限沙箱 403 合规自检 ==================== */
const checkingGuard = ref(false)
const guardCheckResult = ref<{ ok: boolean; text: string } | null>(null)

async function verifySandboxGuard(): Promise<void> {
  const seq = ++guardSeq
  const targetBookId = bookId.value
  const targetChapterNo = chapterNo.value
  checkingGuard.value = true
  guardCheckResult.value = null
  try {
    await getChapterParagraphs(targetBookId, targetChapterNo, { silent: true })
    if (seq !== guardSeq) {
      return
    }
    guardCheckResult.value = {
      ok: false,
      text: '警告：服务端未拦截 /paragraphs 请求，请立即检查版权策略配置。',
    }
  } catch (err) {
    if (seq !== guardSeq) {
      return
    }
    if (isApiError(err) && err.status === 403 && err.errorCode === 'COPYRIGHT_SANDBOX_RESTRICTED') {
      guardCheckResult.value = {
        ok: true,
        text: '拦截生效：HTTP 403 COPYRIGHT_SANDBOX_RESTRICTED（未下发原文全文）。',
      }
    } else {
      guardCheckResult.value = {
        ok: false,
        text: `异常响应：${err instanceof Error ? err.message : '未知错误'}`,
      }
    }
  } finally {
    if (seq === guardSeq) {
      checkingGuard.value = false
    }
  }
}

/* ==================== 短引文与 recall_link 跳段弹窗 ==================== */
const previewVisible = ref(false)
const previewLoading = ref(false)
const previewData = ref<ParagraphPreviewDto | null>(null)
const previewReason = ref('')
const previewTargetChapter = ref<number | null>(null)

async function openPreview(paraId: string, reason = '', targetChapter?: number): Promise<void> {
  const seq = ++previewSeq
  previewVisible.value = true
  previewLoading.value = true
  previewData.value = null
  previewReason.value = reason
  previewTargetChapter.value = targetChapter ?? null
  try {
    const data = await getParagraphPreview(bookId.value, paraId)
    if (seq !== previewSeq) {
      return
    }
    previewData.value = data
  } catch {
    if (seq === previewSeq) {
      previewVisible.value = false
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

function goChapter(target: number): void {
  previewVisible.value = false
  void router.push(`/books/${encodeURIComponent(bookId.value)}/chapters/${target}/preview`)
}

watch([bookId, chapterNo], () => {
  void loadReading()
}, { immediate: true })
</script>

<template>
  <div class="preview-page">
    <section v-loading="loading" class="workbench-card">
      <div class="top-row">
        <div>
          <el-button link size="small" @click="router.push(`/books/${encodeURIComponent(bookId)}`)">
            ← 返回图书详情
          </el-button>
          <h1 class="page-title">
            {{ reading?.chapterTitle || `第 ${chapterNo} 章` }}
          </h1>
          <div class="meta-row tabular-nums">
            <span>{{ reading?.bookTitle || bookId }}</span>
            <span class="mono">{{ bookId }}</span>
            <el-tag
              v-if="reading"
              :type="POLICY_META[reading.copyrightPolicy]?.tagType ?? 'warning'"
              size="small"
              effect="plain"
            >
              {{ POLICY_META[reading.copyrightPolicy]?.label ?? reading.copyrightPolicy }}
            </el-tag>
            <span v-if="reading">忠实度 {{ formatPercent(reading.faithfulnessScore) }}</span>
            <span v-if="reading">完整性 {{ formatPercent(reading.completenessScore) }}</span>
            <span v-if="reading">重写 {{ reading.rewriteRounds }} 轮</span>
            <span v-if="reading">降级块 {{ reading.degradedBlockCount }}</span>
          </div>
        </div>

        <div class="top-ops">
          <el-switch v-model="bookContentOnly" active-text="仅看原书精读" />
          <el-button
            size="small"
            :disabled="!reading?.prevChapterNo"
            @click="reading?.prevChapterNo && goChapter(reading.prevChapterNo)"
          >
            上一章
          </el-button>
          <el-button
            size="small"
            :disabled="!reading?.nextChapterNo"
            @click="reading?.nextChapterNo && goChapter(reading.nextChapterNo)"
          >
            下一章
          </el-button>
          <el-button v-if="reading && !isReadingRestricted" type="primary" size="small" @click="openOriginalDrawer">
            查看本章原文
          </el-button>
        </div>
      </div>

      <div v-if="reading && isReadingRestricted" class="sandbox-bar">
        <div class="sandbox-text">
          受限沙箱模式：前端不提供原文全文入口，短引文与跳段预览严格限制 ≤100 字。
        </div>
        <el-button size="small" type="warning" plain :loading="checkingGuard" @click="verifySandboxGuard">
          验证 403 越权拦截
        </el-button>
      </div>

      <el-alert
        v-if="guardCheckResult"
        :title="guardCheckResult.text"
        :type="guardCheckResult.ok ? 'success' : 'error'"
        :closable="false"
        show-icon
        class="mt-10"
      />
      <el-alert v-if="errorText" :title="errorText" type="warning" :closable="false" show-icon class="mt-10" />
    </section>

    <div v-if="reading" class="reading-grid">
      <!-- 主列：双源隔离解读块 -->
      <section class="blocks-col">
        <h2 class="col-heading">双源解读块（{{ visibleBlocks.length }}）</h2>

        <article
          v-for="block in visibleBlocks"
          :key="block.blockId"
          class="block-card"
          :class="block.blockType === 'EXTERNAL_EXTENSION' ? 'is-external' : 'is-book'"
        >
          <div class="block-head tabular-nums">
            <div class="head-left">
              <span class="source-pill" :class="block.blockType === 'EXTERNAL_EXTENSION' ? 'is-ext' : 'is-orig'">
                {{ block.blockType === 'EXTERNAL_EXTENSION' ? '书外拓展 · 非原书正文' : '原书精读' }}
              </span>
              <span class="mono block-id">{{ block.blockId }}</span>
            </div>
            <el-tag v-if="block.rewriteRound > 0" size="small" type="info" effect="plain">
              已重写 R{{ block.rewriteRound }}
            </el-tag>
          </div>

          <el-alert
            v-if="block.degradedToQuote"
            title="低置信度降级块：已自动收束为原书短引文（≤100 字），避免幻觉扩散。"
            type="warning"
            :closable="false"
            show-icon
            class="mb-10"
          />

          <p class="block-body">{{ block.content }}</p>

          <div v-if="block.shortQuotes?.length" class="quotes-box">
            <div v-for="(q, idx) in block.shortQuotes" :key="idx" class="quote-item">
              <span class="quote-text">“{{ truncateQuote100(q) }}”</span>
              <span class="quote-len tabular-nums">{{ Array.from(truncateQuote100(q)).length }}/100</span>
            </div>
          </div>

          <div v-if="block.citedParaIds?.length || block.recallLinks?.length" class="links-row">
            <button
              v-for="pid in block.citedParaIds"
              :key="pid"
              type="button"
              class="para-chip mono"
              @click="openPreview(pid)"
            >
              引文 · {{ pid }}
            </button>
            <button
              v-for="(rl, idx) in block.recallLinks"
              :key="idx"
              type="button"
              class="recall-chip"
              @click="openPreview(rl.targetParaId, rl.reason, rl.targetChapterNo)"
            >
              回溯：{{ rl.anchorText }}（第 {{ rl.targetChapterNo }} 章）
            </button>
          </div>
        </article>
      </section>

      <!-- 侧列：第二轨批判核验卡片 -->
      <aside class="critique-col">
        <h2 class="col-heading">第二轨批判核验（{{ reading.critiqueCards?.length ?? 0 }}）</h2>
        <el-empty
          v-if="!reading.critiqueCards?.length"
          description="本章暂无批判核验卡片"
          :image-size="64"
          class="workbench-card"
        />

        <article v-for="card in reading.critiqueCards" :key="card.cardId" class="critique-card">
          <div class="critique-head">
            <el-tag :type="VERDICT_META[card.verdict]?.tagType ?? 'info'" size="small">
              {{ VERDICT_META[card.verdict]?.label ?? card.verdict }}
            </el-tag>
            <span class="mono card-id">{{ card.cardId }}</span>
          </div>

          <div class="claim-text">{{ card.claimText }}</div>

          <div class="skeleton-box">
            <div class="sk-row"><span class="sk-k">前提</span><span>{{ card.argumentSkeleton.premise }}</span></div>
            <div class="sk-row"><span class="sk-k">证据类型</span><span>{{ card.argumentSkeleton.evidenceType }}</span></div>
            <div class="sk-row"><span class="sk-k">结论</span><span>{{ card.argumentSkeleton.conclusion }}</span></div>
          </div>

          <p class="reasoning-text">{{ card.reasoning }}</p>

          <div v-if="card.evidences?.length" class="evidence-list">
            <div v-for="ev in card.evidences" :key="ev.evidenceId" class="ev-item">
              <div class="ev-head tabular-nums">
                <span class="ev-source">{{ ev.source }}</span>
                <span v-if="ev.relevanceScore !== null" class="ev-score">
                  相关度 {{ ev.relevanceScore.toFixed(2) }}
                </span>
              </div>
              <a
                v-if="isSafeHttpsUrl(ev.url)"
                :href="ev.url"
                target="_blank"
                rel="noopener noreferrer"
                class="ev-title"
              >
                {{ ev.title }}
              </a>
              <span v-else class="ev-title is-static">{{ ev.title }}</span>
              <p class="ev-snippet">{{ ev.snippet }}</p>
            </div>
          </div>
        </article>
      </aside>
    </div>

    <!-- 公版原文抽屉 -->
    <el-drawer v-model="drawerVisible" title="公版图书本章原文" size="540px">
      <div v-loading="drawerLoading">
        <div v-for="para in chapterParagraphs?.paragraphs ?? []" :key="para.paraId" class="orig-para">
          <div class="orig-para-meta mono tabular-nums">
            S{{ para.sectionNo }} · {{ para.paraId }}（{{ para.charLen }} 字）
          </div>
          <p class="orig-para-text">{{ para.text }}</p>
        </div>
      </div>
    </el-drawer>

    <!-- 跳段与短引文预览弹窗 -->
    <el-dialog v-model="previewVisible" title="段落坐标与短引文预览" width="580px" destroy-on-close>
      <div v-loading="previewLoading" class="dlg-body">
        <template v-if="previewData">
          <div class="meta-row tabular-nums mb-10">
            <span>第 {{ previewData.chapterNo }} 章 · 第 {{ previewData.sectionNo }} 节</span>
            <span class="mono">{{ previewData.paraId }}</span>
            <el-tag :type="previewData.restricted ? 'warning' : 'success'" size="small" effect="plain">
              {{ previewData.restricted ? '受限沙箱' : '公版全量' }}
            </el-tag>
          </div>
          <div v-if="previewReason" class="reason-box mb-10">
            回溯理由：{{ previewReason }}
          </div>
          <div class="quote-preview-box">
            <div class="q-label tabular-nums">
              短引文（{{ Array.from(truncateQuote100(previewData.shortQuote)).length }} / 100 字）
            </div>
            <p class="q-text">{{ truncateQuote100(previewData.shortQuote) }}</p>
          </div>
          <div
            v-if="!previewData.restricted && !isRestrictedPolicy(previewData.copyrightPolicy) && previewData.fullText"
            class="full-preview-box"
          >
            <div class="q-label">公版原文全文</div>
            <p class="q-text">{{ previewData.fullText }}</p>
          </div>
          <div v-else-if="previewData.restricted || isRestrictedPolicy(previewData.copyrightPolicy)" class="restricted-hint">
            受限沙箱策略已拦截原文全文（fullText 为空）。
          </div>
        </template>
      </div>
      <template #footer>
        <el-button @click="previewVisible = false">关闭</el-button>
        <el-button
          v-if="previewTargetChapter && previewTargetChapter !== chapterNo"
          type="primary"
          @click="goChapter(previewTargetChapter)"
        >
          跳转至第 {{ previewTargetChapter }} 章
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.preview-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.top-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.meta-row {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.top-ops {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.sandbox-bar {
  margin-top: 12px;
  padding: 10px 14px;
  border: 1px solid #f59e0b;
  border-radius: var(--radius-sm);
  background: #fffbeb;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.sandbox-text {
  font-size: 13px;
  color: #92400e;
}

.reading-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(320px, 1fr);
  gap: 16px;
  align-items: start;
}

.col-heading {
  margin: 0 0 12px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-secondary);
}

.blocks-col,
.critique-col {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.block-card {
  border-radius: var(--radius-md);
  border: 1px solid var(--border-color);
  padding: 16px 18px;
  background: var(--bg-surface);
}

.block-card.is-external {
  background: #f4f6fa;
  border-left: 4px solid var(--brand-primary);
  margin-left: 18px;
}

.block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.head-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.source-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
}

.source-pill.is-orig {
  background: #ecfdf5;
  color: #1f6f54;
}

.source-pill.is-ext {
  background: #eef2ff;
  color: #2f4f8f;
}

.block-id {
  font-size: 11px;
  color: var(--text-muted);
}

.block-body {
  margin: 0;
  font-size: 14px;
  line-height: 1.8;
  color: var(--text-primary);
  white-space: pre-wrap;
}

.quotes-box {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.quote-item {
  border-left: 3px solid var(--border-strong);
  background: var(--bg-canvas);
  padding: 8px 10px;
  font-size: 13px;
  color: var(--text-secondary);
  display: flex;
  justify-content: space-between;
  gap: 10px;
}

.quote-len {
  font-size: 11px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.links-row {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.para-chip,
.recall-chip {
  font-size: 12px;
  border-radius: 999px;
  padding: 3px 10px;
  cursor: pointer;
}

.para-chip {
  border: 1px solid var(--border-color);
  background: var(--bg-canvas);
  color: var(--text-secondary);
}

.para-chip:hover {
  border-color: var(--brand-primary);
  color: var(--brand-primary);
}

.recall-chip {
  border: 1px solid #c7d2fe;
  background: #eef2ff;
  color: #2f4f8f;
}

.critique-card {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-surface);
  padding: 16px;
}

.critique-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.card-id {
  font-size: 11px;
  color: var(--text-muted);
}

.claim-text {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.5;
  margin-bottom: 10px;
}

.skeleton-box {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
}

.sk-row {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr);
  gap: 8px;
}

.sk-k {
  color: var(--text-muted);
}

.reasoning-text {
  margin: 10px 0 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.evidence-list {
  margin-top: 10px;
  border-top: 1px solid var(--border-color);
  padding-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ev-item {
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
  background: var(--bg-canvas);
}

.ev-head {
  display: flex;
  justify-content: space-between;
  font-size: 11px;
  color: var(--text-muted);
  margin-bottom: 2px;
}

.ev-source {
  text-transform: uppercase;
  font-weight: 600;
}

.ev-title {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--brand-primary);
  text-decoration: none;
  margin-bottom: 4px;
}

.ev-title:hover {
  text-decoration: underline;
}

.ev-title.is-static {
  color: var(--text-primary);
}

.ev-snippet {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-secondary);
}

.orig-para {
  padding: 10px 0;
  border-bottom: 1px solid var(--border-color);
}

.orig-para-meta {
  font-size: 11px;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.orig-para-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.75;
  color: var(--text-primary);
}

.dlg-body {
  min-height: 80px;
}

.reason-box {
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: #eef2ff;
  font-size: 12px;
  color: var(--brand-primary);
}

.quote-preview-box,
.full-preview-box {
  padding: 12px;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: var(--bg-canvas);
  margin-bottom: 10px;
}

.q-label {
  font-size: 12px;
  color: var(--text-muted);
  margin-bottom: 4px;
}

.q-text {
  margin: 0;
  font-size: 14px;
  line-height: 1.75;
  color: var(--text-primary);
}

.restricted-hint {
  font-size: 12px;
  color: var(--semantic-warning);
}

.mt-10 {
  margin-top: 10px;
}

.mb-10 {
  margin-bottom: 10px;
}

@media (max-width: 1100px) {
  .reading-grid {
    grid-template-columns: 1fr;
  }

  .block-card.is-external {
    margin-left: 0;
  }
}
</style>
