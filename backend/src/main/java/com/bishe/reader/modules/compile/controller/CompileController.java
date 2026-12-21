package com.bishe.reader.modules.compile.controller;

import com.bishe.reader.common.result.ApiResponse;
import com.bishe.reader.modules.compile.dto.AiHealthDto;
import com.bishe.reader.modules.compile.dto.ChapterRefreshRequest;
import com.bishe.reader.modules.compile.dto.CompileAcceptedDto;
import com.bishe.reader.modules.compile.dto.CompileBookRequest;
import com.bishe.reader.modules.compile.dto.TaskStatusDto;
import com.bishe.reader.modules.compile.dto.TaskSummaryItemDto;
import com.bishe.reader.modules.compile.service.CompileService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import java.util.List;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@Tag(name = "编译任务代理与监控")
@RestController
@RequestMapping("/api/v1")
public class CompileController {

    private final CompileService compileService;

    public CompileController(CompileService compileService) {
        this.compileService = compileService;
    }

    @Operation(summary = "异步触发整书/指定章节编译（源文件由服务端从 DB 读取）")
    @PostMapping("/books/{bookId}/compile")
    public ResponseEntity<ApiResponse<CompileAcceptedDto>> compileBook(
            @PathVariable String bookId,
            @Valid @RequestBody(required = false) CompileBookRequest request) {
        CompileAcceptedDto accepted = compileService.triggerBookCompile(bookId, request);
        return ResponseEntity.status(HttpStatus.ACCEPTED).body(ApiResponse.accepted(accepted));
    }

    @Operation(summary = "异步触发单章 / agg_prompt_version 增量刷新")
    @PostMapping("/books/{bookId}/chapters/{chapterNo}/refresh")
    public ResponseEntity<ApiResponse<CompileAcceptedDto>> refreshChapter(
            @PathVariable String bookId,
            @PathVariable Integer chapterNo,
            @Valid @RequestBody(required = false) ChapterRefreshRequest request) {
        CompileAcceptedDto accepted =
                compileService.triggerChapterRefresh(bookId, chapterNo, request);
        return ResponseEntity.status(HttpStatus.ACCEPTED).body(ApiResponse.accepted(accepted));
    }

    @Operation(summary = "查询编译任务进度、四级哈希与聚合遥测（直读 MySQL）")
    @GetMapping("/tasks/{taskId}")
    public ApiResponse<TaskStatusDto> getTask(@PathVariable String taskId) {
        return ApiResponse.ok(compileService.getTaskStatus(taskId));
    }

    @Operation(summary = "查询图书历史编译任务列表（支持 limit 限制）")
    @GetMapping("/books/{bookId}/tasks")
    public ApiResponse<List<TaskSummaryItemDto>> listBookTasks(
            @PathVariable String bookId,
            @RequestParam(value = "limit", defaultValue = "50") @Min(1) @Max(200) int limit) {
        return ApiResponse.ok(compileService.listBookTasks(bookId, limit));
    }

    @Operation(summary = "代理 AI 引擎脱敏健康检查")
    @GetMapping("/system/ai-health")
    public ApiResponse<AiHealthDto> aiHealth() {
        return ApiResponse.ok(compileService.getAiHealth());
    }
}
