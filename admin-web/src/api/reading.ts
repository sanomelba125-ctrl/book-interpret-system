import type { AxiosRequestConfig } from 'axios'
import type {
  ChapterParagraphsDto,
  ChapterReadingDto,
  ParagraphPreviewDto,
} from '@/types/api'
import { httpGet } from '@/utils/request'

export function getChapterReading(
  bookId: string,
  chapterNo: number,
  taskId?: string,
  config?: AxiosRequestConfig,
): Promise<ChapterReadingDto> {
  const params = taskId ? { taskId } : undefined
  return httpGet<ChapterReadingDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/reading`,
    params,
    config,
  )
}

export function getParagraphPreview(
  bookId: string,
  paraId: string,
  config?: AxiosRequestConfig,
): Promise<ParagraphPreviewDto> {
  return httpGet<ParagraphPreviewDto>(
    `/books/${encodeURIComponent(bookId)}/paragraphs/${encodeURIComponent(paraId)}/preview`,
    undefined,
    config,
  )
}

/** 仅限 PUBLIC_DOMAIN 图书调用；受限沙箱书将被服务端 403 硬拦截。 */
export function getChapterParagraphs(
  bookId: string,
  chapterNo: number,
  config?: AxiosRequestConfig,
): Promise<ChapterParagraphsDto> {
  return httpGet<ChapterParagraphsDto>(
    `/books/${encodeURIComponent(bookId)}/chapters/${chapterNo}/paragraphs`,
    undefined,
    config,
  )
}
