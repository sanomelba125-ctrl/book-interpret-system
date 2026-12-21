package com.bishe.reader.modules.dashboard.controller;

import com.bishe.reader.common.result.ApiResponse;
import com.bishe.reader.modules.dashboard.dto.BlockDiffDto;
import com.bishe.reader.modules.dashboard.dto.DashboardMetricsDto;
import com.bishe.reader.modules.dashboard.dto.DashboardOverviewDto;
import com.bishe.reader.modules.dashboard.service.DashboardService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@Tag(name = "PC 质检看板与 Diff 审校")
@RestController
@RequestMapping("/api/v1")
public class DashboardController {

    private final DashboardService dashboardService;

    public DashboardController(DashboardService dashboardService) {
        this.dashboardService = dashboardService;
    }

    @Operation(summary = "获取全库图书、质检评分、批判裁决与成本聚合概览")
    @GetMapping("/dashboard/overview")
    public ApiResponse<DashboardOverviewDto> getOverview() {
        return ApiResponse.ok(dashboardService.getOverview());
    }

    @Operation(summary = "查询指定任务与章节的坐标级重写 Diff 留痕")
    @GetMapping("/tasks/{taskId}/chapters/{chapterNo}/diffs")
    public ApiResponse<List<BlockDiffDto>> getChapterDiffs(
            @PathVariable String taskId, @PathVariable Integer chapterNo) {
        return ApiResponse.ok(dashboardService.getChapterDiffs(taskId, chapterNo));
    }

    @Operation(summary = "获取图书 ECharts 聚合质检指标与裁决分布")
    @GetMapping("/dashboard/books/{bookId}/metrics")
    public ApiResponse<DashboardMetricsDto> getBookMetrics(
            @PathVariable String bookId,
            @RequestParam(value = "taskId", required = false) String taskId) {
        return ApiResponse.ok(dashboardService.getBookMetrics(bookId, taskId));
    }
}
