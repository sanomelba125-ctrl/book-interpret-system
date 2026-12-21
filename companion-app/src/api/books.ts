import type { BookConceptsDto, BookSummaryDto, ChapterItemDto, TimedResult } from '@/types/api'
import { request, requestWithTiming } from '@/utils/request'

export function listBooks(baseUrl?: string): Promise<BookSummaryDto[]> {
  return request<BookSummaryDto[]>('/books', { baseUrl })
}

export function listBooksWithTiming(baseUrl?: string): Promise<TimedResult<BookSummaryDto[]>> {
  return requestWithTiming<BookSummaryDto[]>('/books', { baseUrl })
}

export function listBookChapters(bookId: string, baseUrl?: string): Promise<ChapterItemDto[]> {
  return request<ChapterItemDto[]>(`/books/${encodeURIComponent(bookId)}/chapters`, { baseUrl })
}

export function getBookConcepts(
  bookId: string,
  taskId?: string,
  baseUrl?: string,
): Promise<BookConceptsDto> {
  return request<BookConceptsDto>(`/books/${encodeURIComponent(bookId)}/concepts`, {
    params: taskId ? { taskId } : undefined,
    baseUrl,
  })
}
