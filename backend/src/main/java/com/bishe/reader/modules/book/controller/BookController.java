package com.bishe.reader.modules.book.controller;

import com.bishe.reader.common.result.ApiResponse;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.modules.book.dto.BookConceptsDto;
import com.bishe.reader.modules.book.dto.BookDetailDto;
import com.bishe.reader.modules.book.dto.BookSummaryDto;
import com.bishe.reader.modules.book.dto.ChapterItemDto;
import com.bishe.reader.modules.book.dto.UpdateBookRequest;
import com.bishe.reader.modules.book.dto.UpdatePolicyRequest;
import com.bishe.reader.modules.book.service.BookService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import java.util.List;
import java.util.Map;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RequestPart;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

@Tag(name = "图书与版权策略管理")
@RestController
@RequestMapping("/api/v1/books")
public class BookController {

    private final BookService bookService;

    public BookController(BookService bookService) {
        this.bookService = bookService;
    }

    @Operation(summary = "上传 EPUB/TXT 图书（默认受限沙箱策略；已存在 bookId 需显式 overwrite=true）")
    @PostMapping(value = "/upload", consumes = MediaType.MULTIPART_FORM_DATA_VALUE)
    public ApiResponse<BookSummaryDto> upload(
            @RequestPart("file") MultipartFile file,
            @RequestParam(value = "bookId", required = false) String bookId,
            @RequestParam(value = "title", required = false) String title,
            @RequestParam(value = "author", required = false) String author,
            @RequestParam(value = "copyrightPolicy", required = false) String copyrightPolicy,
            @RequestParam(value = "overwrite", defaultValue = "false") boolean overwrite) {
        return ApiResponse.ok(
                bookService.uploadBook(file, bookId, title, author, copyrightPolicy, overwrite));
    }

    @Operation(summary = "列出全部图书及最新编译状态")
    @GetMapping
    public ApiResponse<List<BookSummaryDto>> listBooks() {
        return ApiResponse.ok(bookService.listBooks());
    }

    @Operation(summary = "获取图书详情与最新任务摘要")
    @GetMapping("/{bookId}")
    public ApiResponse<BookDetailDto> getBook(@PathVariable String bookId) {
        return ApiResponse.ok(bookService.getBookDetail(bookId));
    }

    @Operation(summary = "更新图书标题/作者并清理该书只读缓存")
    @PatchMapping("/{bookId}")
    public ApiResponse<BookSummaryDto> updateBook(
            @PathVariable String bookId, @Valid @RequestBody UpdateBookRequest request) {
        return ApiResponse.ok(bookService.updateBook(bookId, request));
    }

    @Operation(summary = "删除图书及其关联解析/编译/解读数据与本地源文件")
    @DeleteMapping("/{bookId}")
    public ApiResponse<Map<String, Object>> deleteBook(@PathVariable String bookId) {
        String deletedId = bookService.deleteBook(bookId);
        return ApiResponse.ok(Map.of("bookId", deletedId, "deleted", true));
    }

    @Operation(summary = "变更图书版权策略并清理该书只读缓存（活跃编译中禁止变更）")
    @PatchMapping("/{bookId}/policy")
    public ApiResponse<BookSummaryDto> updatePolicy(
            @PathVariable String bookId, @Valid @RequestBody UpdatePolicyRequest request) {
        return ApiResponse.ok(bookService.updatePolicy(bookId, request.getCopyrightPolicy()));
    }

    @Operation(summary = "获取图书章节目录与最新质检状态（Caffeine 缓存）")
    @GetMapping("/{bookId}/chapters")
    public ApiResponse<List<ChapterItemDto>> listChapters(@PathVariable String bookId) {
        return ApiResponse.ok(bookService.listChapters(Ids.requireBookId(bookId)));
    }

    @Operation(summary = "获取图书轻量全局概念记忆表（GCEMB <= 80，Caffeine 缓存）")
    @GetMapping("/{bookId}/concepts")
    public ApiResponse<BookConceptsDto> listConcepts(
            @PathVariable String bookId,
            @RequestParam(value = "taskId", required = false) String taskId) {
        return ApiResponse.ok(
                bookService.listConcepts(Ids.requireBookId(bookId), Ids.optionalTaskId(taskId)));
    }
}
