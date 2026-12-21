export type CopyrightPolicy = 'PUBLIC_DOMAIN' | 'RESTRICTED_SANDBOX'

export type BlockType = 'BOOK_CONTENT' | 'EXTERNAL_EXTENSION'

export type VerdictType = 'SUPPORTED' | 'DISPUTED' | 'REFUTED' | 'INSUFFICIENT'

export type TaskStatus =
  | 'NOT_STARTED'
  | 'PENDING'
  | 'QUEUED'
  | 'RUNNING'
  | 'COMPLETED'
  | 'COMPLETED_CACHED'
  | 'COMPLETED_DEGRADED'
  | 'EVALUATED_PASS'
  | 'EVALUATED_DEGRADED'
  | 'FAILED'
  | (string & {})

export type BackendErrorCode =
  | 'BAD_REQUEST'
  | 'INVALID_BOOK_ID'
  | 'INVALID_PARA_ID'
  | 'INVALID_TASK_ID'
  | 'INVALID_CHAPTER_NO'
  | 'EMPTY_FILE'
  | 'UNSUPPORTED_FILE_TYPE'
  | 'INVALID_FILE_CONTENT'
  | 'INVALID_COPYRIGHT_POLICY'
  | 'AI_ENGINE_REJECTED'
  | 'UNAUTHORIZED'
  | 'COPYRIGHT_SANDBOX_RESTRICTED'
  | 'BOOK_NOT_FOUND'
  | 'CHAPTER_NOT_FOUND'
  | 'TASK_NOT_FOUND'
  | 'PARAGRAPH_NOT_FOUND'
  | 'READING_NOT_READY'
  | 'NOT_FOUND'
  | 'METHOD_NOT_ALLOWED'
  | 'NOT_ACCEPTABLE'
  | 'BOOK_ALREADY_EXISTS'
  | 'BOOK_COMPILE_IN_PROGRESS'
  | 'TASK_OWNERSHIP_CONFLICT'
  | 'SOURCE_FILE_MISSING'
  | 'AI_ENGINE_BUSY'
  | 'FILE_TOO_LARGE'
  | 'UNSUPPORTED_MEDIA_TYPE'
  | 'STORAGE_ERROR'
  | 'DATABASE_ERROR'
  | 'INTERNAL_ERROR'
  | 'AI_ENGINE_UNAVAILABLE'
  | 'AI_ENGINE_ERROR'
  | 'INTERNAL_AUTH_NOT_CONFIGURED'
  | 'NETWORK_ERROR'
  | 'TIMEOUT_ERROR'

export interface ApiResponse<T> {
  code: number
  errorCode?: BackendErrorCode | string
  message: string
  data: T
  timestamp: number
}

export interface BookSummaryDto {
  bookId: string
  title: string
  author: string
  copyrightPolicy: CopyrightPolicy
  hasSourceFile: boolean
  totalChapters: number
  completedChapterCount: number
  latestTaskId: string | null
  latestTaskStatus: TaskStatus | null
  latestTaskUpdatedAt: string | null
  createdAt: string | null
}

export interface ChapterItemDto {
  chapterNo: number
  chapterTitle: string
  sectionCount: number
  paraCount: number
  charCount: number
  latestTaskId: string | null
  status: TaskStatus
  faithfulnessScore: number | null
  completenessScore: number | null
  concisenessRatio: number | null
  rewriteRounds: number
  elapsedMs: number
  hasReading: boolean
  degradedBlockCount: number
  critiqueCardCount: number
}

export interface ConceptItemDto {
  seqNo: number
  concept: string
  aliases: string[]
  firstChapterNo: number
  firstParaId: string
  briefDef: string
}

export interface BookConceptsDto {
  bookId: string
  bookTitle: string
  copyrightPolicy: CopyrightPolicy
  taskId: string | null
  totalCount: number
  concepts: ConceptItemDto[]
}

export interface RecallLinkDto {
  anchorText: string
  targetChapterNo: number
  targetParaId: string
  reason: string
}

export interface InterpretationBlockDto {
  blockId: string
  seqNo: number
  blockType: BlockType
  content: string
  citedParaIds: string[]
  shortQuotes: string[]
  recallLinks: RecallLinkDto[]
  degradedToQuote: boolean
  rewriteRound: number
}

export interface ArgumentSkeletonDto {
  premise: string
  evidenceType: string
  conclusion: string
}

export interface EvidenceDto {
  evidenceId: string
  source: string
  title: string
  url: string
  snippet: string
  relevanceScore: number | null
}

export interface CritiqueCardDto {
  cardId: string
  claimText: string
  argumentSkeleton: ArgumentSkeletonDto
  verdict: VerdictType
  reasoning: string
  evidences: EvidenceDto[]
}

export interface ChapterReadingDto {
  bookId: string
  bookTitle: string
  copyrightPolicy: CopyrightPolicy
  restricted: boolean
  taskId: string
  chapterNo: number
  chapterTitle: string
  sectionCount: number
  paraCount: number
  charCount: number
  prevChapterNo: number | null
  nextChapterNo: number | null
  degradedBlockCount: number
  status: TaskStatus
  faithfulnessScore: number | null
  completenessScore: number | null
  concisenessRatio: number | null
  rewriteRounds: number
  blocks: InterpretationBlockDto[]
  critiqueCards: CritiqueCardDto[]
}

export interface ParagraphPreviewDto {
  bookId: string
  chapterNo: number
  sectionNo: number
  paraId: string
  copyrightPolicy: CopyrightPolicy
  restricted: boolean
  shortQuote: string
  fullText: string | null
  charLen: number
}

export interface ParagraphItemDto {
  paraId: string
  sectionNo: number
  text: string
  charLen: number
}

export interface ChapterParagraphsDto {
  bookId: string
  chapterNo: number
  copyrightPolicy: CopyrightPolicy
  paragraphs: ParagraphItemDto[]
}

export interface TimedResult<T> {
  data: T
  elapsedMs: number
}
