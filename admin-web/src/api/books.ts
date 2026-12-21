import type { AxiosRequestConfig } from 'axios'
import type {
  BookConceptsDto,
  BookDetailDto,
  BookSummaryDto,
  ChapterItemDto,
  DeleteBookResultDto,
  UpdateBookRequest,
  UpdatePolicyRequest,
  UploadBookParams,
} from '@/types/api'
import { httpDelete, httpGet, httpPatch, request } from '@/utils/request'

export function listBooks(config?: AxiosRequestConfig): Promise<BookSummaryDto[]> {
  return httpGet<BookSummaryDto[]>('/books', undefined, config)
}

export function getBookDetail(bookId: string, config?: AxiosRequestConfig): Promise<BookDetailDto> {
  return httpGet<BookDetailDto>(`/books/${encodeURIComponent(bookId)}`, undefined, config)
}

export function uploadBook(
  params: UploadBookParams,
  config?: AxiosRequestConfig,
): Promise<BookSummaryDto> {
  const form = new FormData()
  form.append('file', params.file)
  if (params.bookId) form.append('bookId', params.bookId)
  if (params.title) form.append('title', params.title)
  if (params.author) form.append('author', params.author)
  if (params.copyrightPolicy) form.append('copyrightPolicy', params.copyrightPolicy)
  if (params.overwrite !== undefined) form.append('overwrite', String(params.overwrite))

  return request<BookSummaryDto>({
    ...config,
    method: 'POST',
    url: '/books/upload',
    data: form,
    timeout: 60_000,
  })
}

export function updateBook(
  bookId: string,
  payload: UpdateBookRequest,
  config?: AxiosRequestConfig,
): Promise<BookSummaryDto> {
  return httpPatch<BookSummaryDto>(`/books/${encodeURIComponent(bookId)}`, payload, config)
}

export function deleteBook(
  bookId: string,
  config?: AxiosRequestConfig,
): Promise<DeleteBookResultDto> {
  return httpDelete<DeleteBookResultDto>(`/books/${encodeURIComponent(bookId)}`, config)
}

export function updateBookPolicy(
  bookId: string,
  payload: UpdatePolicyRequest,
  config?: AxiosRequestConfig,
): Promise<BookSummaryDto> {
  return httpPatch<BookSummaryDto>(`/books/${encodeURIComponent(bookId)}/policy`, payload, config)
}

export function listBookChapters(
  bookId: string,
  config?: AxiosRequestConfig,
): Promise<ChapterItemDto[]> {
  return httpGet<ChapterItemDto[]>(`/books/${encodeURIComponent(bookId)}/chapters`, undefined, config)
}

export function getBookConcepts(
  bookId: string,
  taskId?: string,
  config?: AxiosRequestConfig,
): Promise<BookConceptsDto> {
  const params = taskId ? { taskId } : undefined
  return httpGet<BookConceptsDto>(`/books/${encodeURIComponent(bookId)}/concepts`, params, config)
}
