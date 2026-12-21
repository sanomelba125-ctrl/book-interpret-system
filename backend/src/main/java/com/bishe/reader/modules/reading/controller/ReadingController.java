package com.bishe.reader.modules.reading.controller;

import com.bishe.reader.common.result.ApiResponse;
import com.bishe.reader.common.util.Ids;
import com.bishe.reader.modules.reading.dto.ChapterParagraphsDto;
import com.bishe.reader.modules.reading.dto.ChapterReadingDto;
import com.bishe.reader.modules.reading.dto.ParagraphPreviewDto;
import com.bishe.reader.modules.reading.service.ReadingService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@Tag(name = "双源阅读资产只读分发")
@RestController
@RequestMapping("/api/v1/books/{bookId}")
public class ReadingController {

    private final ReadingService readingService;

    public ReadingController(ReadingService readingService) {
        this.readingService = readingService;
    }

    @Operation(summary = "获取章节双源解读块与批判核验卡（Caffeine 缓存，短引文强制 <= 100 字）")
    @GetMapping("/chapters/{chapterNo}/reading")
    public ApiResponse<ChapterReadingDto> getChapterReading(
            @PathVariable String bookId,
            @PathVariable Integer chapterNo,
            @RequestParam(value = "taskId", required = false) String taskId) {
        return ApiResponse.ok(
                readingService.getChapterReading(
                        Ids.requireBookId(bookId),
                        Ids.requireChapterNo(chapterNo),
                        Ids.optionalTaskId(taskId)));
    }

    @Operation(summary = "recall_link 跳段预览（受限沙箱书仅返回 <= 100 字短引文且 fullText=null）")
    @GetMapping("/paragraphs/{paraId}/preview")
    public ApiResponse<ParagraphPreviewDto> getParagraphPreview(
            @PathVariable String bookId, @PathVariable String paraId) {
        return ApiResponse.ok(
                readingService.getParagraphPreview(
                        Ids.requireBookId(bookId), Ids.requireParaId(paraId)));
    }

    @Operation(summary = "获取章节原文段落（受限沙箱书硬拦截返回 403）")
    @GetMapping("/chapters/{chapterNo}/paragraphs")
    public ApiResponse<ChapterParagraphsDto> getChapterParagraphs(
            @PathVariable String bookId, @PathVariable Integer chapterNo) {
        return ApiResponse.ok(readingService.getChapterParagraphs(bookId, chapterNo));
    }
}
